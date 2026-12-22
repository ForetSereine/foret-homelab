"""Lecture et validation du fichier de configuration TOML."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

ACCES_VALIDES = {"local", "ssh", "aucun"}
_MAC = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
_NOM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


class ErreurConfig(ValueError):
    """Configuration invalide."""


@dataclass(frozen=True)
class Machine:
    nom: str
    role: str = ""
    hote: str = ""
    acces: str = "aucun"  # local | ssh | aucun
    ssh_utilisateur: str = ""
    ssh_port: int = 22
    mac: str = ""
    broadcast: str = "255.255.255.255"
    port_test: int = 22  # port TCP testé pour savoir si la machine répond
    disques: tuple[str, ...] = ()
    raid: bool = False


@dataclass(frozen=True)
class Action:
    nom: str
    description: str
    machine: str
    commandes: tuple[tuple[str, ...], ...]
    delai_s: int = 120


@dataclass(frozen=True)
class IALocale:
    """IA locale du PC (Lemonade), pour l'outil demander_qwen."""
    actif: bool = False
    url: str = "http://localhost:13305/api/v1"
    modele: str = "Qwen3-8B"
    contexte_tokens: int = 16384
    dossiers: tuple[str, ...] = ()        # seuls dossiers lisibles
    vault: str = ""                       # chemin du vault Obsidian, ou "auto"


def dossier_par_defaut() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "foret-homelab"
    return Path("/var/lib/foret-homelab")


@dataclass(frozen=True)
class Config:
    machines: dict[str, Machine]
    machine_services: str                 # machine qui porte Docker, Restic et Tailscale
    dossier_donnees: Path
    url_publique: str = ""                # mode HTTP seulement
    prefixe: str = "/homelab"
    ecoute: str = "127.0.0.1"
    port: int = 8091
    mot_de_passe_hash: str = ""
    fichier_totp: Path = Path("totp.secret")
    duree_jeton_acces_s: int = 172800
    duree_jeton_refresh_s: int = 30 * 86400
    conteneurs_redemarrables: tuple[str, ...] = ()
    commande_snapshots: tuple[str, ...] = ()
    commande_sauvegarde: tuple[str, ...] = ()
    age_max_sauvegarde_h: float = 2
    commande_exposition: tuple[str, ...] = ()
    actions: dict[str, Action] = field(default_factory=dict)
    admin_actif: bool = False             # outil commande_admin (mode stdio seulement, validation à l'écran)
    admin_machines: tuple[str, ...] = ()
    admin_delai_validation_s: int = 180
    ia_locale: IALocale = IALocale()      # outil demander_qwen (mode stdio seulement)

    @property
    def issuer(self) -> str:
        return self.url_publique.rstrip("/") + self.prefixe

    @property
    def url_mcp(self) -> str:
        return self.issuer + "/mcp"

    @property
    def services(self) -> Machine:
        return self.machines[self.machine_services]

    def verifier_mode_http(self) -> None:
        """Le mode HTTP public demande une URL https et un mot de passe + TOTP."""
        url = self.url_publique
        if not (url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
            raise ErreurConfig("mode HTTP : serveur.url_publique doit commencer par https://")
        if self.prefixe == "/":
            raise ErreurConfig("mode HTTP : serveur.prefixe ne peut pas être vide (la racine du 443 reste libre pour un autre service)")
        if not self.mot_de_passe_hash.startswith("scrypt$"):
            raise ErreurConfig("mode HTTP : auth.mot_de_passe_hash manquant, lance `foret-homelab init`")


def _argv(valeur, contexte: str) -> tuple[str, ...]:
    if not valeur:
        return ()
    if not isinstance(valeur, list) or not all(isinstance(x, str) and x for x in valeur):
        raise ErreurConfig(f"{contexte} doit être une liste de chaînes non vides (argv), pas une ligne de shell")
    return tuple(valeur)


def _ia_locale(brut: dict) -> IALocale:
    url = str(brut.get("url", IALocale.url)).rstrip("/")
    adresse = urlparse(url)
    if adresse.scheme != "http" or adresse.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ErreurConfig("ia_locale.url doit pointer sur cette machine (http://localhost:…)")
    modele = str(brut.get("modele", IALocale.modele)).strip()
    if not modele:
        raise ErreurConfig("ia_locale.modele ne peut pas être vide")
    contexte = int(brut.get("contexte_tokens", IALocale.contexte_tokens))
    if contexte < 4096:
        raise ErreurConfig("ia_locale.contexte_tokens : 4096 minimum")
    return IALocale(
        actif=bool(brut.get("actif", False)),
        url=url,
        modele=modele,
        contexte_tokens=contexte,
        dossiers=_argv(brut.get("dossiers"), "ia_locale.dossiers"),
        vault=str(brut.get("vault", "")).strip(),
    )


def charger(chemin: str | Path) -> Config:
    chemin = Path(chemin)
    try:
        brut = tomllib.loads(chemin.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ErreurConfig(f"fichier de configuration introuvable : {chemin}") from e
    return depuis_dict(brut)


def depuis_dict(brut: dict) -> Config:
    srv = brut.get("serveur", {})
    auth = brut.get("auth", {})

    url = str(srv.get("url_publique", "")).rstrip("/")
    prefixe = "/" + str(srv.get("prefixe", "/homelab")).strip("/")

    machines: dict[str, Machine] = {}
    for m in brut.get("machines", []):
        nom = m.get("nom", "")
        if not _NOM.match(nom):
            raise ErreurConfig(f"nom de machine invalide : {nom!r}")
        acces = m.get("acces", "aucun")
        if acces not in ACCES_VALIDES:
            raise ErreurConfig(f"{nom} : acces doit valoir {sorted(ACCES_VALIDES)}")
        mac = m.get("mac", "")
        if mac and not _MAC.match(mac):
            raise ErreurConfig(f"{nom} : adresse MAC invalide")
        if mac and not mac.replace(":", "").replace("-", "").strip("0"):
            mac = ""  # 00:00:00:00:00:00 = pas encore renseignée
        if acces == "ssh" and not m.get("hote"):
            raise ErreurConfig(f"{nom} : un accès ssh demande un hote")
        if acces == "ssh" and not m.get("ssh_utilisateur"):
            raise ErreurConfig(f"{nom} : ajouter ssh_utilisateur = \"…\" (compte SSH sur cette machine)")
        disques = tuple(m.get("disques", []))
        for d in disques:
            if not re.fullmatch(r"/dev/[A-Za-z0-9/_-]+", d):
                raise ErreurConfig(f"{nom} : chemin de disque invalide {d!r}")
        machines[nom] = Machine(
            nom=nom,
            role=m.get("role", ""),
            hote=m.get("hote", ""),
            acces=acces,
            ssh_utilisateur=m.get("ssh_utilisateur", ""),
            ssh_port=int(m.get("ssh_port", 22)),
            mac=mac,
            broadcast=m.get("broadcast", "255.255.255.255"),
            port_test=int(m.get("port_test", 22)),
            disques=disques,
            raid=bool(m.get("raid", False)),
        )
    if sum(1 for m in machines.values() if m.acces == "local") > 1:
        raise ErreurConfig("une seule machine peut avoir acces = \"local\"")

    actions: dict[str, Action] = {}
    for a in brut.get("actions", []):
        nom = a.get("nom", "")
        if not _NOM.match(nom):
            raise ErreurConfig(f"nom d'action invalide : {nom!r}")
        if a.get("machine") not in machines:
            raise ErreurConfig(f"action {nom} : machine inconnue {a.get('machine')!r}")
        cmds = tuple(_argv(c, f"action {nom}") for c in a.get("commandes", []))
        if not cmds:
            raise ErreurConfig(f"action {nom} : aucune commande")
        actions[nom] = Action(nom, a.get("description", ""), a["machine"], cmds, int(a.get("delai_s", 120)))

    docker = brut.get("docker", {})
    restic = brut.get("restic", {})
    tailscale = brut.get("tailscale", {})

    services = brut.get("services", {}).get("machine")
    if services is None:
        locales = [m.nom for m in machines.values() if m.acces == "local"]
        distantes = [m.nom for m in sorted(machines.values(), key=lambda m: m.raid) if m.acces == "ssh"]  # le NAS en dernier
        services = (locales + distantes + [""])[0]
    if services not in machines or machines[services].acces == "aucun":
        raise ErreurConfig(f"services.machine = {services!r} : doit être une machine déclarée avec acces local ou ssh")

    admin = brut.get("admin", {})
    admin_machines = tuple(admin.get("machines", []))
    for n in admin_machines:
        if n not in machines or machines[n].acces == "aucun":
            raise ErreurConfig(f"admin.machines : {n!r} doit être une machine déclarée avec acces local ou ssh")

    dossier = srv.get("dossier_donnees") or brut.get("dossier_donnees")
    return Config(
        machine_services=services,
        url_publique=url,
        prefixe=prefixe,
        ecoute=srv.get("ecoute", "127.0.0.1"),
        port=int(srv.get("port", 8091)),
        dossier_donnees=Path(os.path.expandvars(dossier)) if dossier else dossier_par_defaut(),
        mot_de_passe_hash=auth.get("mot_de_passe_hash", ""),
        fichier_totp=Path(auth.get("fichier_totp", "/etc/foret-homelab/totp.secret")),
        duree_jeton_acces_s=int(auth.get("duree_jeton_acces_s", 172800)),
        duree_jeton_refresh_s=int(auth.get("duree_jeton_refresh_s", 30 * 86400)),
        machines=machines,
        conteneurs_redemarrables=tuple(docker.get("conteneurs_redemarrables", [])),
        commande_snapshots=_argv(restic.get("commande_snapshots"), "restic.commande_snapshots"),
        commande_sauvegarde=_argv(restic.get("commande_sauvegarde"), "restic.commande_sauvegarde"),
        age_max_sauvegarde_h=float(restic.get("age_max_h", 2)),
        commande_exposition=_argv(tailscale.get("commande_statut", ["tailscale", "serve", "status"]), "tailscale.commande_statut"),
        actions=actions,
        admin_actif=bool(admin.get("actif", False)),
        admin_machines=admin_machines,
        admin_delai_validation_s=max(15, min(int(admin.get("delai_validation_s", 180)), 900)),
        ia_locale=_ia_locale(brut.get("ia_locale", {})),
    )
