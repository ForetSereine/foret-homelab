"""Outil demander_qwen : fichiers autorisés, découpage, tâches longues. Lemonade est simulé."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from foret_homelab import ia_locale
from foret_homelab.config import ErreurConfig, depuis_dict
from foret_homelab.serveur import creer_serveur


class FauxLemonade(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, corps):
        donnees = json.dumps(corps).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)

    def do_GET(self):
        self._json(200, {"data": [{"id": "Qwen3-Embedding-0.6B"}, {"id": "user.Qwen3-8B-GGUF-Q4_K_M"}]})

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = corps["messages"][1]["content"]
        texte = message.split("<texte>\n", 1)[1].split("\n</texte>")[0]
        s = self.server
        s.requetes.append({"corps": corps, "message": message, "texte": texte})
        if len(texte) > s.limite:
            return self._json(400, {"error": {"message": "the request exceeds the available context size"}})
        if s.pause:
            s.pause.wait(10)
        if "relevés" in message:
            rep = "SYNTHESE " + " ".join(l for l in texte.splitlines() if "ERREUR" in l)
        else:
            erreurs = [l for l in texte.splitlines() if "ERREUR" in l]
            rep = "\n".join(erreurs) or "RIEN"
        self._json(200, {"choices": [{"message": {"content": f"<think>hmm</think>{rep}"}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 100}})


@pytest.fixture
def lemonade():
    s = ThreadingHTTPServer(("127.0.0.1", 0), FauxLemonade)
    s.requetes, s.limite, s.pause = [], 10**9, None
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


@pytest.fixture
def cfg(tmp_path, lemonade):
    permis, vault = tmp_path / "permis", tmp_path / "vault"
    (vault / "00-Inbox").mkdir(parents=True)
    permis.mkdir()
    (tmp_path / "secret.txt").write_text("ERREUR secrete", encoding="utf-8")
    return depuis_dict({
        "dossier_donnees": str(tmp_path / "donnees"),
        "machines": [{"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1"}],
        "ia_locale": {"actif": True, "url": f"http://127.0.0.1:{lemonade.server_port}/api/v1",
                      "dossiers": [str(permis)], "vault": str(vault)},
    })


def appeler(mcp, **args) -> str:
    res = asyncio.run(mcp.call_tool("demander_qwen", args))
    return "\n".join(c.text for c in res.content if hasattr(c, "text"))


def outils(mcp) -> set[str]:
    return {t.name for t in asyncio.run(mcp.list_tools())}


def test_absent_sans_config_et_en_mode_http(tmp_path, cfg):
    class FauxFournisseur:
        async def route_connexion(self, requete):
            return None

    assert "demander_qwen" in outils(creer_serveur(cfg))
    assert "demander_qwen" not in outils(creer_serveur(replace(cfg, ia_locale=replace(cfg.ia_locale, actif=False))))
    public = replace(cfg, url_publique="http://127.0.0.1:1")
    assert "demander_qwen" not in outils(creer_serveur(public, avec_auth=True, fournisseur=FauxFournisseur()))


def test_ia_distante_refusee():
    for url in ("http://192.168.1.11:13305/api/v1", "https://exemple.com/v1", "http://localhost.exemple.com/v1"):
        with pytest.raises(ErreurConfig):
            depuis_dict({"machines": [{"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "x"}], "ia_locale": {"url": url}})


def test_petit_fichier(tmp_path, cfg, lemonade):
    (tmp_path / "permis" / "app.log").write_text("ok\nERREUR disque plein\n", encoding="utf-16")
    sortie = appeler(creer_serveur(cfg), question="Quelles erreurs ?", fichier="app.log")
    assert sortie.startswith("ERREUR disque plein") and "hmm" not in sortie
    assert "user.Qwen3-8B-GGUF-Q4_K_M" in sortie
    assert len(lemonade.requetes) == 1 and lemonade.requetes[0]["corps"]["enable_thinking"] is False


def test_chemins_refuses(tmp_path, cfg, lemonade):
    permis = tmp_path / "permis"
    (permis / ".ssh").mkdir()
    (permis / ".ssh" / "config").write_text("x")
    (permis / "id_ed25519").write_text("x")
    (permis / "cert.pem").write_text("x")
    (permis / "lien.txt").symlink_to(tmp_path / "secret.txt")
    mcp = creer_serveur(cfg)
    for f in ("../secret.txt", str(tmp_path / "secret.txt"), "lien.txt", ".ssh/config", "id_ed25519", "cert.pem",
              "vault/../secret.txt", "/etc/passwd", "/etc/absent",
              r"\\serveur\partage\a.txt", str(permis / "lien.txt")):
        assert appeler(mcp, question="q", fichier=f).startswith("Échec"), f
    assert "refusé" in appeler(mcp, question="q", fichier=str(permis / "lien.txt"))
    assert "refusé" in appeler(mcp, question="q", fichier="/etc/absent")
    assert "introuvable" in appeler(mcp, question="q", fichier="absent.txt")
    assert "fichier manquant" in appeler(mcp, question="q")
    (permis / "photo.png").write_bytes(b"\x89PNG\x00\x00")
    assert "pas un fichier texte" in appeler(mcp, question="q", fichier="photo.png")
    assert not lemonade.requetes


def test_gros_fichier_decoupe_et_synthese(tmp_path, cfg, lemonade):
    lignes = [f"ligne normale numero {i}" for i in range(6000)]
    lignes[10], lignes[5990] = "ERREUR debut", "ERREUR fin"
    (tmp_path / "permis" / "gros.log").write_text("\n".join(lignes), encoding="utf-8")
    sortie = appeler(creer_serveur(cfg), question="Erreurs ?", fichier="gros.log")
    assert sortie.startswith("SYNTHESE ERREUR debut ERREUR fin")
    lus = "".join(r["texte"] for r in lemonade.requetes[:-1])
    assert lus.replace("\n", "") == "".join(lignes)  # rien perdu, rien lu deux fois


def test_contexte_trop_petit_recoupe(tmp_path, cfg, lemonade):
    lemonade.limite = 9000
    (tmp_path / "permis" / "a.log").write_text("ERREUR un\n" + "x" * 79 + "\n" + ("y" * 79 + "\n") * 350 + "ERREUR deux\n")
    sortie = appeler(creer_serveur(cfg), question="Erreurs ?", fichier="a.log")
    assert "ERREUR un" in sortie and "ERREUR deux" in sortie
    lemonade.limite = 10
    assert "contexte du modèle trop petit" in appeler(creer_serveur(cfg), question="q", fichier="a.log")


def test_vault_avec_filtre_et_noms(tmp_path, cfg, lemonade):
    vault = tmp_path / "vault"
    (vault / "00-Inbox" / "nfs.md").write_text("intro\nERREUR Restic : NFS refusé\nfin", encoding="utf-8")
    (vault / "00-Inbox" / "autre.md").write_text("rien ici", encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "x.json").write_text("restic")
    mcp = creer_serveur(cfg)
    sortie = appeler(mcp, question="Quoi sur Restic ?", fichier="vault", filtre="restic")
    assert "NFS refusé" in sortie and "1 fichier(s)" in sortie
    assert "00-Inbox/nfs.md" in lemonade.requetes[-1]["texte"] and "rien ici" not in lemonade.requetes[-1]["texte"]
    n = len(lemonade.requetes)
    assert "Qwen n'a pas été appelé" in appeler(mcp, question="q", fichier="vault", filtre="introuvable")
    assert len(lemonade.requetes) == n
    appeler(mcp, question="Trie", fichier="vault")
    assert lemonade.requetes[-1]["texte"] == "Nombre exact de fichiers : 2\n00-Inbox/autre.md\n00-Inbox/nfs.md"
    assert "filtre invalide" in appeler(mcp, question="q", fichier="vault", filtre="(")


def test_tache_longue(tmp_path, cfg, lemonade, monkeypatch):
    monkeypatch.setattr(ia_locale, "ATTENTE_S", 0.3)
    lemonade.pause = threading.Event()
    (tmp_path / "permis" / "a.log").write_text("ERREUR lente password=abc12345")

    async def scenario():
        ia = ia_locale.IA(cfg.ia_locale)
        debut = await ia.demander("Erreurs ?", "a.log")
        assert "En cours" in debut
        numero = debut.split('tache="')[1].split('"')[0]
        lemonade.pause.set()
        assert "ERREUR lente" in await ia.reprendre(numero)
        assert "inconnue" in await ia.reprendre(numero)

    asyncio.run(scenario())
    assert "abc12345" not in appeler(creer_serveur(cfg), question="Erreurs ?", fichier="a.log")


def test_lemonade_eteint(tmp_path, cfg):
    (tmp_path / "permis" / "a.log").write_text("x")
    eteint = replace(cfg, ia_locale=replace(cfg.ia_locale, url="http://127.0.0.1:9/api/v1"))
    assert "Lemonade ne répond pas" in appeler(creer_serveur(eteint), question="q", fichier="a.log")
    autre = replace(cfg, ia_locale=replace(cfg.ia_locale, modele="Mistral"))
    assert "Qwen3-8B" in appeler(creer_serveur(autre), question="q", fichier="a.log")


def test_detection_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))
    monkeypatch.setattr(ia_locale.sys, "platform", "linux")
    assert ia_locale.detecter_vault() is None
    (tmp_path / "conf" / "obsidian").mkdir(parents=True)
    (tmp_path / "autre").mkdir()
    (tmp_path / "v" / "00-Inbox").mkdir(parents=True)
    (tmp_path / "conf" / "obsidian" / "obsidian.json").write_text(json.dumps(
        {"vaults": {"a": {"path": str(tmp_path / "autre"), "ts": 9, "open": True}, "b": {"path": str(tmp_path / "v"), "ts": 1}}}))
    assert ia_locale.detecter_vault() == Path(tmp_path / "v")
