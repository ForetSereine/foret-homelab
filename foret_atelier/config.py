"""Configuration de l'atelier (atelier.toml, à côté de config.toml)."""

from __future__ import annotations

import os
import shutil
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from foret_homelab.config import ErreurConfig, dossier_par_defaut


@dataclass(frozen=True)
class Atelier:
    clips: Path                     # racine de la bibliothèque : seul endroit où `ranger_clips` déplace
    musique: Path
    projets: tuple[Path, ...] = ()  # dossiers de montage, en lecture seule
    journal_tri: Path | None = None # ranger.log du tri automatique des téléchargements
    dossier_donnees: Path = Path(".")
    ffmpeg: str = ""
    ffprobe: str = ""
    ports: tuple[tuple[str, int], ...] = (("FilmCraft", 9876), ("EffectCraft", 9877))

    @property
    def lisibles(self) -> tuple[Path, ...]:
        return (self.clips, self.musique, *self.projets)


def chemin(texte: str) -> Path:
    return Path(os.path.expandvars(texte)).expanduser()


def trouver_programme(nom: str, demande: str = "") -> str:
    """Chemin de ffmpeg ou ffprobe : config, PATH, puis les liens de winget (absents du PATH de l'app Store)."""
    if demande:
        return demande
    if trouve := shutil.which(nom):
        return trouve
    if sys.platform == "win32":
        lien = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / f"{nom}.exe"
        if lien.exists():
            return str(lien)
    return ""


def depuis_dict(brut: dict) -> Atelier:
    for cle in ("clips", "musique"):
        if not isinstance(brut.get(cle), str) or not brut[cle].strip():
            raise ErreurConfig(f"atelier.toml : {cle} manquant (ex. {cle} = \"X:/\")")
    projets = brut.get("projets", [])
    if not isinstance(projets, list):
        raise ErreurConfig("atelier.toml : projets doit être une liste de dossiers")
    ports = brut.get("ports", {"FilmCraft": 9876, "EffectCraft": 9877})
    donnees = brut.get("dossier_donnees")
    return Atelier(
        clips=chemin(brut["clips"]),
        musique=chemin(brut["musique"]),
        projets=tuple(chemin(p) for p in projets),
        journal_tri=chemin(brut["journal_tri"]) if brut.get("journal_tri") else None,
        dossier_donnees=chemin(donnees) if donnees else dossier_par_defaut(),
        ffmpeg=trouver_programme("ffmpeg", brut.get("ffmpeg", "")),
        ffprobe=trouver_programme("ffprobe", brut.get("ffprobe", "")),
        ports=tuple((str(n), int(p)) for n, p in ports.items()),
    )


def charger(fichier: str | Path) -> Atelier:
    try:
        return depuis_dict(tomllib.loads(Path(fichier).read_text(encoding="utf-8-sig")))
    except FileNotFoundError as e:
        raise ErreurConfig(f"fichier de configuration introuvable : {fichier}") from e
