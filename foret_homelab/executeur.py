"""Exécution de commandes fixes (argv, jamais de shell), en local ou par SSH."""

from __future__ import annotations

import asyncio
import re
import shlex
from dataclasses import dataclass

from .config import Machine

TAILLE_MAX = 8_000

# (motif, remplacement), appliqués dans l'ordre.
_MOTIFS_SECRETS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[clé privée masquée]"),
    (re.compile(r"(?i)(authorization[\"']?\s*[=:]\s*[\"']?)[^\"'\r\n]+"), r"\1[masqué]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [masqué]"),
    # Nom qui CONTIENT un mot sensible : COUCHDB_PASSWORD=…, "api_key": "…", --db-password=…
    (re.compile(r"(?i)([\w-]*(?:password|passwd|passphrase|mot_de_passe|pwd|token|secret|api[_-]?key|private[_-]?key)[\w-]*"
                r"[\"']?\s*[=:]\s*)(?!\[masqué\]|bearer \[)(\"[^\"]*\"|'[^']*'|[^\s,;}]+)"), r"\1[masqué]"),
    (re.compile(r"\b([a-z][a-z0-9+.-]*://[^\s/:@]+):[^\s/@]+@", re.I), r"\1:[masqué]@"),  # https://compte:motdepasse@hôte
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|tskey-[\w-]{10,}|sk-[\w-]{20,})"), "[jeton masqué]"),
    (re.compile(r"(?:smp|xftp)://[^\s\"']+"), "[adresse masquée]"),  # serveurs de messagerie privée
]


def masquer(texte: str) -> str:
    """Masque ce qui ressemble à un secret avant de le renvoyer à Claude."""
    for motif, remplacement in _MOTIFS_SECRETS:
        texte = motif.sub(remplacement, texte)
    return texte


def tronquer(texte: str, limite: int = TAILLE_MAX) -> str:
    if len(texte) <= limite:
        return texte
    return f"[… {len(texte) - limite} caractères coupés au début …]\n" + texte[-limite:]


@dataclass
class Resultat:
    code: int
    sortie: str
    erreur: str

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def injoignable(self) -> bool:
        """SSH n'a pas pu joindre la machine (éteinte, réseau, ou limite de connexions)."""
        e = self.erreur.lower()
        return self.code == 255 and any(x in e for x in (
            "connection timed out", "no route to host", "connection refused",
            "network is unreachable", "operation timed out", "could not resolve"))

    def texte(self) -> str:
        morceaux = []
        if self.sortie.strip():
            morceaux.append(self.sortie.rstrip())
        if self.erreur.strip():
            morceaux.append("[stderr] " + self.erreur.rstrip())
        if not self.ok:
            morceaux.append(f"[code de sortie {self.code}]")
        return tronquer(masquer("\n".join(morceaux) or "(aucune sortie)"))


def argv_pour(machine: Machine, commande: tuple[str, ...] | list[str]) -> list[str]:
    commande = list(commande)
    if machine.acces == "local":
        return commande
    if machine.acces == "ssh":
        return [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=yes",
            "-p", str(machine.ssh_port),
            f"{machine.ssh_utilisateur}@{machine.hote}",
            "--",
            shlex.join(commande),
        ]
    raise PermissionError(f"{machine.nom} n'est pas pilotable (acces = aucun)")


async def executer(machine: Machine, commande, delai_s: float = 30) -> Resultat:
    argv = argv_pour(machine, commande)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return Resultat(127, "", f"programme introuvable : {argv[0]}")
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=delai_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        suite = " ; la commande peut continuer à tourner sur la machine : vérifier avant de la relancer" if machine.acces == "ssh" else ""
        return Resultat(124, "", f"délai dépassé ({delai_s:.0f} s){suite}")
    return Resultat(proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


async def port_ouvert(hote: str, port: int, delai_s: float = 2.0) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(hote, port), timeout=delai_s)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True
