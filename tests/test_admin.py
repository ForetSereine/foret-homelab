"""Outil commande_admin : rien ne s'exécute sans validation, jamais en mode HTTP, journalisé."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from foret_homelab.config import ErreurConfig, depuis_dict
from foret_homelab.serveur import creer_serveur

ICI = Path(__file__).parent


@pytest.fixture(autouse=True)
def faux_binaires(monkeypatch):
    monkeypatch.setenv("PATH", f"{ICI / 'faux_bin'}:{os.environ['PATH']}")


def config(dossier: Path, admin: dict | None = None):
    brut = {
        "dossier_donnees": str(dossier),
        "machines": [
            {"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1"},
            {"nom": "serveur-1", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1"},
        ],
    }
    if admin is not None:
        brut["admin"] = admin
    return depuis_dict(brut)


class Validateur:
    def __init__(self, reponse: bool):
        self.reponse = reponse
        self.demandes: list[str] = []

    async def __call__(self, titre, texte, delai_s):
        self.demandes.append(texte)
        return self.reponse


def appeler(mcp, outil, **args) -> str:
    res = asyncio.run(mcp.call_tool(outil, args))
    return "\n".join(c.text for c in res.content if hasattr(c, "text"))


def outils(mcp) -> set[str]:
    return {t.name for t in asyncio.run(mcp.list_tools())}


def test_inactif_par_defaut(tmp_path):
    assert "commande_admin" not in outils(creer_serveur(config(tmp_path)))
    assert "inspecter" in outils(creer_serveur(config(tmp_path)))


def test_refus_rien_execute(tmp_path):
    temoin = tmp_path / "temoin"
    v = Validateur(False)
    mcp = creer_serveur(config(tmp_path, {"actif": True, "machines": ["serveur-2"]}), autoriser=v)
    sortie = appeler(mcp, "commande_admin", nom_machine="serveur-2", commande=f"touch {temoin}", raison="test")
    assert "Refusé" in sortie
    assert not temoin.exists()
    assert f"touch {temoin}" in v.demandes[0] and "serveur-2" in v.demandes[0]


def test_accord_execute_avec_guillemets_et_tube(tmp_path):
    v = Validateur(True)
    mcp = creer_serveur(config(tmp_path, {"actif": True, "machines": ["serveur-2"]}), autoriser=v)
    sortie = appeler(mcp, "commande_admin", nom_machine="serveur-2",
                     commande="echo \"un 'deux'\" | tr a-z A-Z", raison="test de citation")
    assert "UN 'DEUX'" in sortie
    journal = [json.loads(l) for l in (tmp_path / "audit.log").read_text(encoding="utf-8").splitlines()]
    assert journal[-1]["outil"] == "commande_admin"
    assert journal[-1]["details"]["commande"].startswith("echo")


def test_machine_hors_liste(tmp_path):
    v = Validateur(True)
    mcp = creer_serveur(config(tmp_path, {"actif": True, "machines": ["serveur-2"]}), autoriser=v)
    sortie = appeler(mcp, "commande_admin", nom_machine="serveur-1", commande="true", raison="test")
    assert "Refusé" in sortie and not v.demandes


def test_raison_obligatoire_et_longueur(tmp_path):
    v = Validateur(True)
    mcp = creer_serveur(config(tmp_path, {"actif": True, "machines": ["serveur-2"]}), autoriser=v)
    assert "raison" in appeler(mcp, "commande_admin", nom_machine="serveur-2", commande="true", raison="  ")
    assert "trop longue" in appeler(mcp, "commande_admin", nom_machine="serveur-2", commande="x" * 4000, raison="r")
    assert not v.demandes


def test_jamais_en_mode_http(tmp_path):
    from dataclasses import replace

    class FauxFournisseur:  # l'authentification n'est pas testée ici, seulement la liste des outils
        async def route_connexion(self, requete):
            return None

    cfg = replace(config(tmp_path, {"actif": True, "machines": ["serveur-2"]}), url_publique="http://127.0.0.1:1")
    noms = outils(creer_serveur(cfg, avec_auth=True, fournisseur=FauxFournisseur()))
    assert "commande_admin" not in noms and "inspecter" not in noms and "etat_homelab" in noms


def test_admin_machine_inconnue(tmp_path):
    with pytest.raises(ErreurConfig):
        config(tmp_path, {"actif": True, "machines": ["serveur-9"]})


def test_inspecter(tmp_path):
    mcp = creer_serveur(config(tmp_path))
    assert "quoi doit valoir" in appeler(mcp, "inspecter", nom_machine="serveur-2", quoi="rm")
    assert "PRETTY_NAME" in appeler(mcp, "inspecter", nom_machine="serveur-2", quoi="systeme")
