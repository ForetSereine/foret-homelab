"""Serveur MCP foret-homelab : état et actions sûres sur le homelab d'Owen."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from . import executeur, wol
from .audit import Audit
from .auth import PORTEE, FournisseurOAuth, lire_secret_totp
from .config import Config

INSTRUCTIONS = """foret-homelab pilote le homelab d'Owen depuis son PC fixe sous Windows : deux Dell PowerEdge R340 (dell-1 = NAS OpenMediaVault en RAID 5, dell-2 = services Docker dont AIsidian, Planque et SimpleX) et une passerelle Debian. Les commandes passent par SSH avec sa clé.
Règles :
- Commence par `etat_homelab` pour voir ce qui est allumé. dell-1 et dell-2 sont éteints la nuit : une machine injoignable le soir ou tôt le matin est normale, et `reveiller` peut les allumer (compter 2 à 3 minutes pour un R340).
- Les outils Docker, Restic et Tailscale passent par dell-2 : s'il est éteint, propose de le réveiller.
- Les actions (`reveiller`, `redemarrer_conteneur`, `lancer_sauvegarde`, `lancer_action`) changent l'état du homelab : annonce à Owen ce que tu vas faire et pourquoi, puis fais-le. Aucune commande libre n'est possible, c'est voulu.
- Tout est journalisé ; `journal_actions` montre l'historique.
- Réponds en français. Ne recopie jamais de secret (mot de passe, jeton, adresse SimpleX) dans une note ou une réponse.
- Un problème réglé avec ces outils va dans le journal des erreurs d'AIsidian (skill depannage-owen)."""

CMD_ETAT = "uptime; free -h | head -2; df -h -x tmpfs -x devtmpfs -x overlay | head -12"
SEPARATEUR = "===FORET-HOMELAB-FIN==="

LECTURE = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
ACTION = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


def _client() -> str | None:
    jeton = get_access_token()
    return jeton.client_id if jeton else None


def creer_serveur(cfg: Config, avec_auth: bool = False, fournisseur: FournisseurOAuth | None = None) -> MCPServer:
    """avec_auth=False : mode local (stdio, Claude Desktop). avec_auth=True : mode HTTP public avec OAuth."""
    audit = Audit(cfg.dossier_donnees / "audit.log")

    if not avec_auth:
        mcp = MCPServer(name="foret-homelab", title="Homelab ForetSereine", instructions=INSTRUCTIONS, version="0.2.1")
    elif fournisseur is None:
        fournisseur = FournisseurOAuth(
            issuer=cfg.issuer,
            ressource=cfg.url_mcp,
            mot_de_passe_hash=cfg.mot_de_passe_hash,
            secret_totp=lire_secret_totp(cfg.fichier_totp),
            dossier=cfg.dossier_donnees,
            duree_acces_s=cfg.duree_jeton_acces_s,
            duree_refresh_s=cfg.duree_jeton_refresh_s,
        )

    if avec_auth:
        mcp = MCPServer(
            name="foret-homelab",
            title="Homelab ForetSereine",
            instructions=INSTRUCTIONS,
            version="0.2.1",
            auth_server_provider=fournisseur,
            auth=AuthSettings(
                issuer_url=cfg.issuer,
                resource_server_url=cfg.url_mcp,
                validate_token_resource=True,
                client_registration_options=ClientRegistrationOptions(
                    enabled=True, valid_scopes=[PORTEE], default_scopes=[PORTEE]
                ),
                revocation_options=RevocationOptions(enabled=True),
                required_scopes=[PORTEE],
            ),
        )
        mcp.custom_route("/connexion", methods=["GET", "POST"])(fournisseur.route_connexion)

    def machine(nom: str):
        m = cfg.machines.get(nom)
        if not m:
            raise ValueError(f"machine inconnue : {nom}. Connues : {', '.join(cfg.machines)}")
        return m

    async def joignable(m) -> bool:
        if m.acces == "local":
            return True
        if not m.hote:
            return False
        return await executeur.port_ouvert(m.hote, m.port_test)

    async def services():
        """Machine qui porte Docker, Restic et Tailscale (dell-2). Pas de test de port avant SSH :
        chaque connexion compte si le serveur limite les connexions SSH (ufw limit, fail2ban)."""
        m = cfg.services
        if m.acces == "ssh":
            return m
        return m if await joignable(m) else None

    async def sur_services(commande, delai_s: float) -> "executeur.Resultat | str":
        m = await services()
        if not m:
            return eteinte()
        r = await executeur.executer(m, commande, delai_s)
        if r.injoignable:
            return injoignable(m, r)
        return r

    def injoignable(m, r) -> str:
        return (f"{m.nom} injoignable en SSH ({r.erreur.strip()}). Soit il est éteint (propose `reveiller`), "
                "soit il limite les connexions SSH répétées : réessayer dans 30 secondes.")

    def eteinte() -> str:
        return f"{cfg.machine_services} ne répond pas (éteint ?). Propose à Owen de le réveiller avec `reveiller`."

    # ------------------------------------------------------------------ lecture

    @mcp.tool(annotations=LECTURE)
    async def etat_homelab() -> str:
        """Vue d'ensemble : quelles machines répondent, et pour celles qu'on peut interroger, durée d'allumage, charge, mémoire et espace disque."""
        lignes = ["État du homelab (heure des serveurs dans la sortie de uptime)"]
        for m in cfg.machines.values():
            titre = f"\n## {m.nom} ({m.role or 'sans rôle'})"
            if m.acces != "ssh":  # local ou simple surveillance : test de port
                ok = await joignable(m)
                lignes.append(f"{titre} : {'répond' if ok else 'ne répond pas'}")
                if ok and m.acces == "local":
                    r = await executeur.executer(m, ["sh", "-c", CMD_ETAT], 15)
                    lignes.append(r.texte())
                continue
            # SSH : une seule connexion, qui sert aussi de test
            r = await executeur.executer(m, ["sh", "-c", CMD_ETAT], 15)
            if r.injoignable:
                lignes.append(f"{titre} : ne répond pas en SSH ({r.erreur.strip()})")
            else:
                lignes.append(f"{titre} : répond\n{r.texte()}")
        return "\n".join(lignes)

    @mcp.tool(annotations=LECTURE)
    async def conteneurs() -> str:
        """Liste les conteneurs Docker de dell-2 avec leur état et leur santé (healthy, unhealthy, exited…)."""
        r = await sur_services(["docker", "ps", "-a", "--format", "{{json .}}"], 20)
        if isinstance(r, str):
            return r
        if not r.ok:
            return r.texte()
        sortie = []
        for l in r.sortie.splitlines():
            try:
                c = json.loads(l)
            except json.JSONDecodeError:
                continue
            sortie.append(f"- {c.get('Names')} : {c.get('Status')} (image {c.get('Image')})")
        return "\n".join(sortie) or "Aucun conteneur."

    @mcp.tool(annotations=LECTURE)
    async def journaux_conteneur(nom: str, depuis: str = "1h", lignes: int = 200, filtre: str = "") -> str:
        """Dernières lignes du journal d'un conteneur de dell-2. `depuis` : durée Docker (30m, 2h, 24h). `filtre` : expression régulière optionnelle (insensible à la casse). Les secrets reconnus sont masqués."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", nom):
            return "Nom de conteneur invalide."
        if not re.fullmatch(r"\d{1,4}[smhd]?", depuis):
            return "`depuis` doit ressembler à 30m, 2h ou 24h."
        lignes = max(1, min(int(lignes), 2000))
        r = await sur_services(["docker", "logs", "--since", depuis, "--tail", str(lignes), nom], 30)
        if isinstance(r, str):
            return r
        texte = r.sortie + r.erreur  # docker logs écrit souvent sur stderr
        if filtre:
            try:
                motif = re.compile(filtre, re.IGNORECASE)
            except re.error as e:
                return f"Filtre invalide : {e}"
            texte = "\n".join(l for l in texte.splitlines() if motif.search(l))
        if r.code not in (0,) and not texte.strip():
            return r.texte()
        return executeur.tronquer(executeur.masquer(texte.strip() or "(rien sur cette période)"))

    @mcp.tool(annotations=LECTURE)
    async def sante_disques(nom_machine: str) -> str:
        """Résumé SMART des disques déclarés d'une machine (état global, température, heures, secteurs réalloués ou en attente, défauts SAS)."""
        m = machine(nom_machine)
        if m.acces == "aucun":
            return f"{m.nom} n'est pas interrogeable."
        if not m.disques:
            return f"Aucun disque déclaré pour {m.nom} dans la configuration."
        # Une seule connexion SSH pour tous les disques (chemins déjà validés par la config).
        script = "; ".join(f"sudo -n smartctl -H -A -i -j {d}; echo {SEPARATEUR}" for d in m.disques)
        r = await executeur.executer(m, ["sh", "-c", script], 30 + 15 * len(m.disques))
        if r.injoignable:
            return injoignable(m, r)
        morceaux = r.sortie.split(SEPARATEUR)
        sortie = []
        for d, brut in zip(m.disques, morceaux):
            try:
                j = json.loads(brut)
            except json.JSONDecodeError:
                sortie.append(f"- {d} : lecture impossible")
                continue
            sortie.append("- " + resumer_smart(d, j))
        if len(sortie) < len(m.disques) or any("lecture impossible" in l for l in sortie):
            sortie.append(r.texte() if r.erreur.strip() else "")
        return "\n".join(l for l in sortie if l)

    @mcp.tool(annotations=LECTURE)
    async def etat_raid(nom_machine: str = "dell-1") -> str:
        """État du RAID logiciel (mdadm) : contenu de /proc/mdstat et disques manquants."""
        m = machine(nom_machine)
        if not m.raid:
            return f"Pas de RAID déclaré pour {m.nom}."
        r = await executeur.executer(m, ["cat", "/proc/mdstat"], 15)
        if r.injoignable:
            return injoignable(m, r)
        if not r.ok:
            return r.texte()
        return analyser_mdstat(r.sortie) + "\n\n" + r.sortie.strip()

    @mcp.tool(annotations=LECTURE)
    async def sauvegardes(nombre: int = 10) -> str:
        """Derniers instantanés Restic du vault AIsidian et âge du plus récent (alerte s'il est trop vieux, nuits d'extinction prises en compte par Owen)."""
        if not cfg.commande_snapshots:
            return "restic.commande_snapshots n'est pas configurée."
        r = await sur_services(cfg.commande_snapshots, 60)
        if isinstance(r, str):
            return r
        if not r.ok:
            return r.texte()
        try:
            snaps = json.loads(r.sortie)
        except json.JSONDecodeError:
            return r.texte()
        return resumer_snapshots(snaps, max(1, min(nombre, 50)), cfg.age_max_sauvegarde_h)

    @mcp.tool(annotations=LECTURE)
    async def exposition_tailscale() -> str:
        """Ce que Tailscale Serve et Funnel publient sur dell-2 (ports, chemins, public ou tailnet)."""
        r = await sur_services(cfg.commande_exposition, 15)
        return r if isinstance(r, str) else r.texte()

    @mcp.tool(annotations=LECTURE)
    async def lister_actions() -> str:
        """Actions prédéfinies qu'on peut lancer avec `lancer_action`, et conteneurs qu'on a le droit de redémarrer."""
        lignes = ["Actions prédéfinies :"]
        for a in cfg.actions.values():
            lignes.append(f"- {a.nom} ({a.machine}) : {a.description}")
        if len(lignes) == 1:
            lignes.append("- aucune")
        lignes.append("\nConteneurs redémarrables : " + (", ".join(cfg.conteneurs_redemarrables) or "aucun"))
        reveil = [m.nom for m in cfg.machines.values() if m.mac and m.acces != "local"]
        lignes.append("Machines réveillables (Wake-on-LAN) : " + (", ".join(reveil) or "aucune"))
        return "\n".join(lignes)

    @mcp.tool(annotations=LECTURE)
    async def journal_actions(nombre: int = 20) -> str:
        """Historique des actions lancées par ce serveur (date, client, outil, résultat)."""
        entrees = audit.dernieres(max(1, min(nombre, 200)))
        if not entrees:
            return "Aucune action enregistrée."
        return "\n".join(f"- {e['date']} {e['outil']} {json.dumps(e['details'], ensure_ascii=False)} → {e['resultat']}" for e in entrees)

    # ------------------------------------------------------------------ actions

    @mcp.tool(annotations=ACTION)
    async def reveiller(nom_machine: str) -> str:
        """Envoie un paquet Wake-on-LAN à une machine éteinte (dell-1, dell-2…). Compter 2 à 3 minutes de démarrage pour un R340."""
        m = machine(nom_machine)
        if m.acces == "local":
            return "Ce serveur tourne sur cette machine : elle est forcément allumée."
        if not m.mac:
            return f"Pas d'adresse MAC configurée pour {m.nom}."
        if await joignable(m):
            res = f"{m.nom} répond déjà, rien envoyé."
        else:
            wol.envoyer(m.mac, m.broadcast)
            res = f"Paquet magique envoyé à {m.nom}. Compter 1 à 3 minutes de démarrage (un R340 est lent à passer le POST), puis relancer `etat_homelab`."
        audit.ecrire("reveiller", {"machine": m.nom}, res, _client())
        return res

    @mcp.tool(annotations=ACTION)
    async def redemarrer_conteneur(nom: str) -> str:
        """Redémarre un conteneur Docker de dell-2, uniquement s'il est dans la liste autorisée (voir `lister_actions`)."""
        if nom not in cfg.conteneurs_redemarrables:
            res = f"Refusé : {nom} n'est pas dans la liste des conteneurs redémarrables."
            audit.ecrire("redemarrer_conteneur", {"conteneur": nom}, res, _client())
            return res
        r = await sur_services(["docker", "restart", nom], 120)
        res = r if isinstance(r, str) else (f"{nom} redémarré." if r.ok else r.texte())
        audit.ecrire("redemarrer_conteneur", {"conteneur": nom}, res, _client())
        return res

    @mcp.tool(annotations=ACTION)
    async def lancer_sauvegarde() -> str:
        """Lance tout de suite une sauvegarde Restic du vault AIsidian vers le NAS (commande fixée dans la configuration)."""
        if not cfg.commande_sauvegarde:
            return "restic.commande_sauvegarde n'est pas configurée."
        r = await sur_services(cfg.commande_sauvegarde, 900)
        res = r if isinstance(r, str) else (("Sauvegarde terminée.\n" if r.ok else "Échec de la sauvegarde.\n") + r.texte())
        audit.ecrire("lancer_sauvegarde", {}, res, _client())
        return res

    @mcp.tool(annotations=ACTION)
    async def lancer_action(nom: str) -> str:
        """Lance une action prédéfinie de la configuration (liste avec `lister_actions`). Les commandes s'enchaînent et s'arrêtent à la première erreur."""
        a = cfg.actions.get(nom)
        if not a:
            return f"Action inconnue : {nom}. Voir `lister_actions`."
        m = machine(a.machine)
        if m.acces != "ssh" and not await joignable(m):
            res = f"{m.nom} ne répond pas, action non lancée."
            audit.ecrire("lancer_action", {"action": nom}, res, _client())
            return res
        comptes = []
        for i, cmd in enumerate(a.commandes, 1):
            r = await executeur.executer(m, cmd, a.delai_s)
            if r.injoignable and i == 1:
                res = injoignable(m, r) + " Action non lancée."
                audit.ecrire("lancer_action", {"action": nom}, res, _client())
                return res
            comptes.append(f"[{i}/{len(a.commandes)}] {' '.join(cmd)}\n{r.texte()}")
            if not r.ok:
                comptes.append("Arrêt : cette étape a échoué.")
                break
        res = "\n".join(comptes)
        audit.ecrire("lancer_action", {"action": nom}, res, _client())
        return res

    return mcp


# ---------------------------------------------------------------------- analyse

def resumer_smart(disque: str, j: dict) -> str:
    modele = j.get("model_name") or j.get("scsi_model_name") or j.get("product") or "?"
    ok = (j.get("smart_status") or {}).get("passed")
    temp = (j.get("temperature") or {}).get("current")
    heures = (j.get("power_on_time") or {}).get("hours")
    morceaux = [f"{disque} ({modele}) : {'OK' if ok else 'ÉCHEC' if ok is False else 'état inconnu'}"]
    if temp is not None:
        morceaux.append(f"{temp} °C")
    if heures is not None:
        morceaux.append(f"{heures} h")
    attrs = {a.get("id"): a for a in (j.get("ata_smart_attributes") or {}).get("table", [])}
    for ident, libelle in ((5, "réalloués"), (197, "en attente"), (198, "incorrigibles")):
        if ident in attrs:
            val = (attrs[ident].get("raw") or {}).get("value", 0)
            morceaux.append(f"{libelle} {val}")
    if "scsi_grown_defect_list" in j:
        morceaux.append(f"défauts acquis {j['scsi_grown_defect_list']}")
    erreurs = j.get("scsi_error_counter_log") or {}
    non_corr = sum((v or {}).get("total_uncorrected_errors", 0) for v in erreurs.values() if isinstance(v, dict))
    if erreurs:
        morceaux.append(f"erreurs non corrigées {non_corr}")
    return ", ".join(morceaux)


def analyser_mdstat(texte: str) -> str:
    alertes = []
    for nom, etat in re.findall(r"^(md\d+)\s*:.*?\n.*?\[([U_]+)\]", texte, re.M | re.S):
        if "_" in etat:
            alertes.append(f"{nom} DÉGRADÉ [{etat}] : {etat.count('_')} disque(s) manquant(s)")
        else:
            alertes.append(f"{nom} sain [{etat}]")
    if re.search(r"recovery|resync|reshape", texte):
        alertes.append("Reconstruction en cours.")
    return "\n".join(alertes) or "Aucun volume RAID trouvé."


def resumer_snapshots(snaps: list[dict], nombre: int, age_max_h: float) -> str:
    if not snaps:
        return "Aucun instantané dans le dépôt."
    def date(s):
        return datetime.fromisoformat(s["time"].replace("Z", "+00:00"))
    snaps = sorted(snaps, key=date)
    dernier = date(snaps[-1])
    age_h = (datetime.now(timezone.utc) - dernier).total_seconds() / 3600
    alerte = f" ⚠ plus vieux que {age_max_h:g} h" if age_h > age_max_h else ""
    lignes = [f"{len(snaps)} instantané(s) listé(s). Le plus récent a {age_h:.1f} h{alerte}."]
    for s in snaps[-nombre:][::-1]:
        lignes.append(f"- {date(s).astimezone().strftime('%Y-%m-%d %H:%M')} id {s.get('short_id', s.get('id', '?')[:8])} ({', '.join(s.get('paths', []))})")
    return "\n".join(lignes)


# ---------------------------------------------------------------------- application ASGI

class Prefixe:
    """Retire le préfixe public (/homelab) et rabat les métadonnées OAuth à suffixe sur leur route.

    Avec `tailscale funnel --set-path=/homelab http://127.0.0.1:8091/homelab`, le chemin
    d'origine arrive intact ; ce middleware fonctionne aussi si le préfixe a déjà été retiré.
    """

    def __init__(self, app, prefixe: str):
        self.app = app
        self.prefixe = prefixe.rstrip("/")
        suffixe = self.prefixe
        self.reecritures = {
            f"/.well-known/oauth-authorization-server{suffixe}": "/.well-known/oauth-authorization-server",
            f"/.well-known/openid-configuration{suffixe}": "/.well-known/oauth-authorization-server",
            f"{suffixe}/.well-known/oauth-authorization-server": "/.well-known/oauth-authorization-server",
            f"{suffixe}/.well-known/openid-configuration": "/.well-known/oauth-authorization-server",
        }

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            chemin = scope["path"]
            nouveau = self.reecritures.get(chemin)
            if nouveau is None and (chemin == self.prefixe or chemin.startswith(self.prefixe + "/")):
                nouveau = chemin[len(self.prefixe):] or "/"
            if nouveau is not None:
                scope = dict(scope, path=nouveau, raw_path=nouveau.encode())
        await self.app(scope, receive, send)


def creer_app(cfg: Config, fournisseur: FournisseurOAuth | None = None):
    """Mode HTTP public (facultatif) : OAuth mot de passe + TOTP, derrière Tailscale Funnel."""
    cfg.verifier_mode_http()
    mcp = creer_serveur(cfg, avec_auth=True, fournisseur=fournisseur)
    hote = urlparse(cfg.url_publique).netloc
    securite = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[hote, "127.0.0.1:*", "localhost:*"],
        allowed_origins=[f"https://{hote}", "https://claude.ai", "https://claude.com", "http://127.0.0.1:*", "http://localhost:*"],
    )
    app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=securite, host=cfg.ecoute)
    return Prefixe(app, cfg.prefixe), mcp
