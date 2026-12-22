"""Corrections de la 0.6.0, tirées du journal d'audit."""

from __future__ import annotations

import asyncio
import json

import pytest

from foret_homelab import serveur
from foret_homelab.executeur import masquer
from tests.test_admin import appeler, config, faux_binaires  # noqa: F401


@pytest.mark.parametrize("brut,secret", [
    ("COUCHDB_PASSWORD=abc123", "abc123"),
    ('{"password": "abc 123", "a": 1}', "abc 123"),
    ("FILMCRAFT_CONTROL_TOKEN=deadbeef", "deadbeef"),
    ("password=abc123", "abc123"),
    ("https://compte:motsecret@hote/x", "motsecret"),
    ("jeton ghp_abcdefghijklmnopqrstuvwxyz0123456789", "ghp_abc"),
    ("Authorization: Bearer abcdefghijkl", "abcdefghijkl"),
    ("Authorization: Basic YWJjOmRlZg==", "YWJj"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNz\n-----END OPENSSH PRIVATE KEY-----", "b3Blb"),
    ("smp://abc@xyz.onion", "xyz"),
])
def test_secrets_masques(brut, secret):
    assert secret not in masquer(brut) and "masqué" in masquer(brut)


@pytest.mark.parametrize("texte", [
    "Failed password for root from 10.0.0.5 port 22", "dernière il y a 0.4 h, 30 au total",
    "http://127.0.0.1:8080/x", "app-mcp-1 | Up 3 hours", "basic functionality restored",
])
def test_texte_ordinaire_intact(texte):
    assert masquer(texte) == texte


def test_historique_court(tmp_path):
    e = {"date": "2026-12-19T17:56:00+0100", "outil": "commande_admin", "resultat": "ok\nligne",
         "details": {"machine": "serveur-2", "root": True, "raison": "Monte les disques", "commande": "x" * 3000}}
    assert len(serveur.ligne_historique(e, False)) < 200 and "Monte les disques" in serveur.ligne_historique(e, False)
    assert "$ xxx" in serveur.ligne_historique(e, True)
    mcp = serveur.creer_serveur(config(tmp_path))
    e["details"]["commande"] = "DB_PASSWORD=azerty env"
    (tmp_path / "audit.log").write_text(json.dumps(e) + "\n", encoding="utf-8")
    assert "azerty" not in appeler(mcp, "lister_actions", historique=5, complet=True)


SYS = "{}.0 1\n0.10 0.1 0.1 1/1 1\nMem: 16000 1300 0 0 0 0\n"


def test_tableau_demarrage_et_sauvegarde_illisible():
    sec = {"sys": SYS.format(120), "docker": "a|Up 5 seconds (health: starting)\nb|Up 1 minute (unhealthy)\nc|Up 2 hours",
           "restic": "Fatal: unable to open repository at /repo: stale file handle"}
    t = serveur.tableau_machine("serveur-2", sec, 2)
    assert "1 actifs" in t and "en démarrage : a" in t and "⚠ b" in t and "démarrage récent" in t
    assert "lecture impossible (Fatal: unable to open repository" in t
    sec = {"sys": SYS.format(7200), "docker": "c|Up 2 hours", "restic": 'warning: x\n[{"time":"2026-12-12T17:05:00Z","short_id":"51991778"}]'}
    t = serveur.tableau_machine("serveur-2", sec, 1e9)
    assert "aucun problème" in t and "dernière il y a" in t and "récent" not in t


def test_inspections_et_journal(tmp_path):
    mcp = serveur.creer_serveur(config(tmp_path))
    assert "app-mcp-1" in appeler(mcp, "inspecter", nom_machine="serveur-2", quoi="conteneurs")
    for mauvais in ("a; id", "-u", "$(id)"):
        assert "invalide" in appeler(mcp, "journal_service", nom_machine="serveur-2", service=mauvais)
    assert "depuis" in appeler(mcp, "journal_service", nom_machine="serveur-2", service="smbd", depuis="hier")


def test_syntaxe_des_inspections():
    import subprocess
    for quoi, cmd in serveur.INSPECTIONS.items():
        assert subprocess.run(["sh", "-n", "-c", cmd]).returncode == 0, quoi


def test_toutes_eteintes(tmp_path):
    from foret_homelab.config import depuis_dict
    cfg = depuis_dict({"dossier_donnees": str(tmp_path), "machines": [{"nom": n, "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.2"} for n in ("serveur-1", "serveur-2")]})
    assert "hors du réseau de la maison" in appeler(serveur.creer_serveur(cfg), "etat_homelab")


def test_qwen_brut_sans_ia(tmp_path):
    from foret_homelab.config import depuis_dict
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.md").write_text("avant\nnet use X: ici\nAPI_TOKEN=zzz\n" + "loin\n" * 30, encoding="utf-8")
    cfg = depuis_dict({"dossier_donnees": str(tmp_path), "machines": [{"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1"}],
                       "ia_locale": {"actif": True, "url": "http://127.0.0.1:1/api/v1", "dossiers": [str(d)]}})
    mcp = serveur.creer_serveur(cfg)
    t = appeler(mcp, "demander_qwen", fichier="a.md", filtre="net use", brut=True)
    assert "net use X: ici" in t and "zzz" not in t and t.count("loin") <= 4
    assert "filtre" in appeler(mcp, "demander_qwen", fichier="a.md", brut=True)
    assert "Rien trouvé" in appeler(mcp, "demander_qwen", fichier="a.md", filtre="introuvable", brut=True)


def test_reveiller_tous(tmp_path):
    from foret_homelab.config import depuis_dict
    cfg = depuis_dict({"dossier_donnees": str(tmp_path), "machines": [
        {"nom": f"serveur-{i}", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1", "port_test": 1, "mac": f"aa:bb:cc:dd:ee:0{i}", "broadcast": "127.0.0.1"} for i in (1, 2)]})
    t = appeler(serveur.creer_serveur(cfg), "reveiller", nom_machine="tous")
    assert "serveur-1" in t and "serveur-2" in t


def test_compte_ssh_obligatoire_et_noms_tires_de_la_config(tmp_path):
    from foret_homelab.config import ErreurConfig, charger, depuis_dict
    from pathlib import Path
    with pytest.raises(ErreurConfig, match="ssh_utilisateur"):
        depuis_dict({"machines": [{"nom": "a", "acces": "ssh", "hote": "127.0.0.1"}]})
    cfg = depuis_dict({"dossier_donnees": str(tmp_path), "machines": [
        {"nom": "nas", "role": "stockage", "acces": "ssh", "ssh_utilisateur": "u", "hote": "127.0.0.1", "raid": True},
        {"nom": "docker", "acces": "ssh", "ssh_utilisateur": "u", "hote": "127.0.0.1"}]})
    assert cfg.machine_services == "docker"
    consignes = serveur.creer_serveur(cfg).instructions
    assert "nas (stockage), docker" in consignes and "{" not in consignes
    exemple = charger(Path(__file__).parent.parent / "config.example.toml")
    assert exemple.machine_services == "serveur-2" and exemple.commande_sauvegarde
