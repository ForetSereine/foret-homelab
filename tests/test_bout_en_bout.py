"""Test de bout en bout : enregistrement OAuth, connexion mot de passe + TOTP, puis appels d'outils MCP.

Les commandes système sont remplacées par de faux binaires (tests/faux_bin).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pyotp
import pytest
import uvicorn

from foret_homelab.auth import hacher_mot_de_passe
from foret_homelab.config import depuis_dict
from foret_homelab.serveur import analyser_mdstat, creer_app

ICI = Path(__file__).parent
MDP = "un-mot-de-passe-de-test"


def port_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def faux_sshd():
    """Port TCP ouvert qui fait croire que serveur-2 est allumé."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(50)
    yield s.getsockname()[1]
    s.close()


def machines(port_services: int) -> list[dict]:
    return [
        {"nom": "serveur-2", "role": "services", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.1", "port_test": port_services,
         "disques": ["/dev/sda"], "mac": "aa:bb:cc:dd:ee:01", "broadcast": "127.0.0.1"},
        {"nom": "serveur-1", "role": "NAS", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.2", "port_test": port_libre(),
         "mac": "aa:bb:cc:dd:ee:ff", "broadcast": "127.0.0.1", "raid": True},
    ]


@pytest.fixture(scope="module")
def serveur(tmp_path_factory, faux_sshd):
    os.environ["PATH"] = f"{ICI / 'faux_bin'}:{os.environ['PATH']}"
    dossier = tmp_path_factory.mktemp("donnees")
    secret = pyotp.random_base32()
    (dossier / "totp").write_text(secret)
    port = port_libre()
    base = f"http://127.0.0.1:{port}"
    cfg = depuis_dict({
        "serveur": {"url_publique": base, "prefixe": "/homelab", "port": port, "dossier_donnees": str(dossier)},
        "auth": {"mot_de_passe_hash": hacher_mot_de_passe(MDP, n=2**10), "fichier_totp": str(dossier / "totp")},
        "machines": machines(faux_sshd),
        "docker": {"conteneurs_redemarrables": ["app-mcp-1"]},
        "restic": {"commande_snapshots": ["docker", "exec", "app-backup-1", "restic", "snapshots", "--json"],
                   "age_max_h": 1000000},
        "tailscale": {"commande_statut": ["tailscale", "funnel", "status"]},
        "actions": [{"nom": "test-echo", "description": "test", "machine": "serveur-2", "commandes": [["echo", "bonjour"]]}],
    })
    app, _ = creer_app(cfg)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"base": base, "totp": pyotp.TOTP(secret), "dossier": dossier}
    srv.should_exit = True
    t.join(5)


def obtenir_jeton(s) -> str:
    base = s["base"]
    with httpx.Client(follow_redirects=False) as c:
        # 1. Sans jeton : 401 avec l'adresse des métadonnées de la ressource
        r = c.post(f"{base}/homelab/mcp", json={})
        assert r.status_code == 401
        assert "oauth-protected-resource/homelab/mcp" in r.headers["www-authenticate"]

        prm = c.get(f"{base}/.well-known/oauth-protected-resource/homelab/mcp").json()
        assert prm["resource"] == f"{base}/homelab/mcp"
        meta = c.get(f"{base}/.well-known/oauth-authorization-server/homelab").json()
        assert meta["issuer"] == f"{base}/homelab"
        assert meta["authorization_endpoint"] == f"{base}/homelab/authorize"

        # 2. Enregistrement dynamique du client
        reg = c.post(meta["registration_endpoint"], json={
            "client_name": "Test Claude", "redirect_uris": ["http://127.0.0.1:9/callback"],
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })
        assert reg.status_code == 201, reg.text
        client_id = reg.json()["client_id"]

        # 3. Autorisation avec PKCE
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        r = c.get(meta["authorization_endpoint"], params={
            "response_type": "code", "client_id": client_id, "redirect_uri": "http://127.0.0.1:9/callback",
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "etat123",
            "resource": f"{base}/homelab/mcp",
        })
        assert r.status_code == 302, r.text
        page = r.headers["location"]
        assert page.startswith(f"{base}/homelab/connexion?demande=")
        demande = parse_qs(urlparse(page).query)["demande"][0]
        txt = c.get(page).text
        assert "Test Claude" in txt and "127.0.0.1:9" in txt

        # 4. Mauvais mot de passe refusé, bon mot de passe + TOTP accepté
        r = c.post(f"{base}/homelab/connexion", data={"demande": demande, "mdp": "faux", "totp": s["totp"].now()})
        assert r.status_code == 401
        r = c.post(f"{base}/homelab/connexion", data={"demande": demande, "mdp": MDP, "totp": s["totp"].now()})
        assert r.status_code == 302
        retour = parse_qs(urlparse(r.headers["location"]).query)
        assert retour["state"] == ["etat123"]

        # 5. Échange du code (PKCE vérifié par le SDK)
        tok = c.post(meta["token_endpoint"], data={
            "grant_type": "authorization_code", "code": retour["code"][0], "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9/callback", "code_verifier": verifier,
            "resource": f"{base}/homelab/mcp",
        })
        assert tok.status_code == 200, tok.text
        jetons = tok.json()
        # le code ne sert qu'une fois
        again = c.post(meta["token_endpoint"], data={
            "grant_type": "authorization_code", "code": retour["code"][0], "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9/callback", "code_verifier": verifier,
        })
        assert again.status_code == 400

        # 6. Rafraîchissement avec rotation
        r2 = c.post(meta["token_endpoint"], data={"grant_type": "refresh_token", "client_id": client_id,
                                                  "refresh_token": jetons["refresh_token"]})
        assert r2.status_code == 200, r2.text
        ancien = c.post(meta["token_endpoint"], data={"grant_type": "refresh_token", "client_id": client_id,
                                                      "refresh_token": jetons["refresh_token"]})
        assert ancien.status_code == 400
        return r2.json()["access_token"]


def test_flux_complet(serveur):
    jeton = obtenir_jeton(serveur)
    assert jeton not in (serveur["dossier"] / "oauth.json").read_text(), "jeton stocké en clair"

    async def appels():
        from mcp.client.session import ClientSession
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        http = create_mcp_http_client(headers={"Authorization": f"Bearer {jeton}"})
        async with http, streamable_http_client(f"{serveur['base']}/homelab/mcp", http_client=http) as (lire, ecrire, *_):
            async with ClientSession(lire, ecrire) as session:
                await session.initialize()
                outils = {o.name for o in (await session.list_tools()).tools}
                assert {"etat_homelab", "reveiller", "lancer_action", "sauvegardes", "lister_actions"} <= outils
                assert "conteneurs" not in outils and len(outils) == 10

                async def appel(outil, **args):
                    res = await session.call_tool(outil, args)
                    return "\n".join(getattr(b, "text", "") for b in res.content)

                logs = await appel("journaux_conteneur", nom="app-mcp-1")
                assert "supersecret123" not in logs and "[masqué]" in logs and "erreur NFS" in logs
                assert "ping  (×3)" in logs
                assert "Refusé" in await appel("redemarrer_conteneur", nom="web-web-1")
                assert "redémarré" in await appel("redemarrer_conteneur", nom="app-mcp-1")
                assert "Paquet magique envoyé" in await appel("reveiller", nom_machine="serveur-1")
                assert "répond déjà" in await appel("reveiller", nom_machine="serveur-2")
                assert "MODELE-TEST" in await appel("sante_disques", nom_machine="serveur-2")
                assert "a1b2c3d4" in await appel("sauvegardes")
                assert "[1/1] OK" in await appel("lancer_action", nom="test-echo")
                assert "Action inconnue" in await appel("lancer_action", nom="rm-rf")
                assert "/homelab" in await appel("exposition_tailscale")
                etat = await appel("etat_homelab")
                assert "serveur-2 ✓" in etat and "serveur-1 ✗ ne répond pas" in etat
                assert "app-backup-1 (Up 2 minutes (unhealthy))" in etat and "2 actifs, 1 terminés normalement" in etat
                assert "Sauvegarde : dernière il y a" in etat and "RAM" in etat
                assert len(etat) < 900, f"tableau de bord trop long : {len(etat)} caractères"
                journal = await appel("lister_actions", historique=10)
                assert "redemarrer_conteneur" in journal and "reveiller" in journal

    asyncio.run(appels())


def test_jeton_invalide_refuse(serveur):
    r = httpx.post(f"{serveur['base']}/homelab/mcp", json={}, headers={"Authorization": "Bearer faux"})
    assert r.status_code == 401


def test_mdstat():
    sain = "md0 : active raid5 sdd[2] sdc[1] sdb[0]\n      1171486720 blocks level 5 [3/3] [UUU]\n"
    degrade = "md0 : active raid5 sdc[1] sdb[0]\n      1171486720 blocks level 5 [3/2] [UU_]\n"
    assert "sain" in analyser_mdstat(sain)
    assert "DÉGRADÉ" in analyser_mdstat(degrade)


def test_config_refuse_ligne_de_shell():
    from foret_homelab.config import ErreurConfig
    with pytest.raises(ErreurConfig):
        depuis_dict({
            "serveur": {"url_publique": "https://x.ts.net"},
            "auth": {"mot_de_passe_hash": "scrypt$1$1$1$a$b"},
            "machines": [{"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "10.0.0.2"}],
            "actions": [{"nom": "x", "machine": "serveur-2", "commandes": ["echo a; id"]}],
        })


def test_mode_local_stdio(tmp_path, faux_sshd):
    """Mode PC fixe : Claude Desktop lance `foret-homelab stdio`, sans OAuth, tout passe par SSH."""
    config = tmp_path / "config.toml"
    m = machines(faux_sshd)
    config.write_text(f"""
dossier_donnees = "{tmp_path.as_posix()}"

[services]
machine = "serveur-2"

[[machines]]
nom = "serveur-2"
acces = "ssh"
ssh_utilisateur = "compte"
hote = "127.0.0.1"
port_test = {faux_sshd}
mac = "aa:bb:cc:dd:ee:01"
broadcast = "127.0.0.1"
disques = ["/dev/sda"]

[[machines]]
nom = "serveur-1"
acces = "ssh"
ssh_utilisateur = "compte"
hote = "127.0.0.2"
port_test = {m[1]['port_test']}
mac = "aa:bb:cc:dd:ee:ff"
broadcast = "127.0.0.1"
raid = true

[docker]
conteneurs_redemarrables = ["app-mcp-1"]

[restic]
commande_snapshots = ["docker", "exec", "app-backup-1", "restic", "snapshots", "--json"]
age_max_h = 1000000
""", encoding="utf-8")

    async def appels():
        import sys
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        env = dict(os.environ, PATH=f"{ICI / 'faux_bin'}:{os.environ['PATH']}")
        params = StdioServerParameters(command=sys.executable, args=["-m", "foret_homelab", "stdio", "--config", str(config)], env=env)
        async with stdio_client(params) as (lire, ecrire):
            async with ClientSession(lire, ecrire) as session:
                init = await session.initialize()
                assert "Machines : serveur-2, serveur-1" in (init.instructions or "")

                async def appel(outil, **args):
                    res = await session.call_tool(outil, args)
                    return "\n".join(getattr(b, "text", "") for b in res.content)

                assert "app-backup-1" in await appel("etat_homelab")
                assert "a1b2c3d4" in await appel("sauvegardes")
                assert "Paquet magique envoyé à serveur-1" in await appel("reveiller", nom_machine="serveur-1")
                assert "répond déjà" in await appel("reveiller", nom_machine="serveur-2")
                assert "serveur-1 ✗ ne répond pas" in await appel("etat_homelab")
                assert "MODELE-TEST" in await appel("sante_disques", nom_machine="serveur-2")
                assert "reveiller" in await appel("lister_actions", historique=5)

    asyncio.run(appels())
    assert (tmp_path / "audit.log").exists()


def test_services_eteint(tmp_path):
    os.environ["PATH"] = f"{ICI / 'faux_bin'}:{os.environ['PATH']}"
    """serveur-2 éteint : les outils Docker le disent au lieu de planter."""
    from foret_homelab.serveur import creer_serveur
    cfg = depuis_dict({"dossier_donnees": str(tmp_path),
                       "machines": [{"nom": "serveur-2", "acces": "ssh", "ssh_utilisateur": "compte", "hote": "127.0.0.2", "port_test": port_libre()}]})
    mcp = creer_serveur(cfg)

    async def go():
        res = await mcp.call_tool("journaux_conteneur", {"nom": "x"})
        return str(res)
    assert "reveiller" in asyncio.run(go())


def test_une_seule_connexion_ssh_par_outil(tmp_path, faux_sshd):
    """Les outils ne doivent pas multiplier les connexions (limite ufw/fail2ban sur serveur-2)."""
    os.environ["PATH"] = f"{ICI / 'faux_bin'}:{os.environ['PATH']}"
    journal = tmp_path / "ssh.log"
    os.environ["FAUX_SSH_LOG"] = str(journal)
    from foret_homelab.serveur import creer_serveur
    cfg = depuis_dict({"dossier_donnees": str(tmp_path), "machines": machines(faux_sshd),
                       "restic": {"commande_snapshots": ["docker", "exec", "b", "restic", "snapshots", "--json"], "age_max_h": 1e9}})
    mcp = creer_serveur(cfg)

    async def go():
        for outil, args in (("journaux_conteneur", {"nom": "x"}), ("sauvegardes", {}), ("sante_disques", {"nom_machine": "serveur-2"})):
            avant = journal.read_text().count("\n") if journal.exists() else 0
            await mcp.call_tool(outil, args)
            apres = journal.read_text().count("\n")
            assert apres - avant == 1, f"{outil} a ouvert {apres - avant} connexions SSH"
        # tableau de bord : une seule connexion SSH par machine (2 machines)
        avant = journal.read_text().count("\n")
        await mcp.call_tool("etat_homelab", {})
        assert journal.read_text().count("\n") - avant == 2
    asyncio.run(go())
    del os.environ["FAUX_SSH_LOG"]
