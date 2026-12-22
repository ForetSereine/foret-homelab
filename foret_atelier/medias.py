"""Bibliothèque de clips et lecture des médias par ffmpeg. Rien n'est jamais supprimé ni écrasé."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np

from .config import Atelier

VIDEOS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
SONS = {".mp3", ".wav", ".flac", ".m4a", ".opus", ".ogg", ".aac"}
FICHIERS_MAX = 20_000
SANS_FENETRE = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW


class ErreurAtelier(RuntimeError):
    """Problème à expliquer à l'utilisateur."""


def simplifier(texte: str) -> str:
    """Minuscules, sans accents ni caractères invisibles, séparateurs ramenés à une espace."""
    texte = unicodedata.normalize("NFKD", texte)
    texte = "".join(c for c in texte if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")
    return re.sub(r"[\W_]+", " ", texte.lower()).strip()


def nom_suspect(nom: str) -> bool:
    """Caractère invisible ou de contrôle dans le nom : FilmCraft répond « fichier introuvable » à l'import."""
    return any(unicodedata.category(c) in {"Cf", "Cc", "Co", "Cn"} for c in nom)


def resoudre(cfg: Atelier, demande: str) -> Path:
    """Chemin réel, dans un dossier déclaré seulement. Un chemin relatif est cherché dans clips, musique, puis projets."""
    demande = demande.strip().strip('"')
    if not demande:
        raise ErreurAtelier("fichier manquant.")
    p = Path(demande).expanduser()
    candidats = [p] if p.is_absolute() else [r / demande for r in cfg.lisibles]
    permis = [c.resolve() for c in candidats if any(c.resolve().is_relative_to(r.resolve()) for r in cfg.lisibles)]
    if not permis:
        raise ErreurAtelier(f"refusé : {demande} est hors des dossiers de l'atelier ({', '.join(map(str, cfg.lisibles))}).")
    for c in permis:
        if c.exists():
            return c
    raise ErreurAtelier(f"introuvable : {demande}. Vérifier avec `chercher_clips` ou `etat_atelier`.")


def affichable(cfg: Atelier, p: Path) -> str:
    """Chemin avec la racine telle que déclarée (X:/…) : FilmCraft ne lit pas les chemins \\\\serveur au rendu."""
    for r in cfg.lisibles:
        if p.is_relative_to(r):
            return str(p)
        reel = r.resolve()  # sous Windows, X:/ devient \\\\serveur\\partage
        if p.is_relative_to(reel):
            return str(r / p.relative_to(reel))
    return str(p)


def lister(racine: Path, extensions: set[str]) -> list[tuple[Path, int]]:
    if not racine.is_dir():
        raise ErreurAtelier(f"{racine} n'est pas accessible (lecteur réseau déconnecté ou serveur éteint).")
    trouves, pile = [], [racine]
    while pile:
        with os.scandir(pile.pop()) as entrees:
            for e in entrees:
                if e.name.startswith("."):
                    continue
                if e.is_dir(follow_symlinks=False):
                    pile.append(Path(e.path))
                elif Path(e.name).suffix.lower() in extensions:
                    trouves.append((Path(e.path), e.stat().st_size))
        if len(trouves) > FICHIERS_MAX:
            raise ErreurAtelier(f"plus de {FICHIERS_MAX} fichiers dans {racine} : viser un sous-dossier.")
    return sorted(trouves, key=lambda f: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(f[0]))])


def taille(octets: float) -> str:
    return f"{octets / 1e9:.1f} Go" if octets >= 1e9 else f"{octets / 1e6:.0f} Mo"


# ---------------------------------------------------------------------- ffmpeg

async def lancer(argv: list[str], delai_s: float) -> tuple[int, bytes, str]:
    if not argv[0]:
        raise ErreurAtelier("ffmpeg introuvable : `winget install Gyan.FFmpeg` (PowerShell), ou son chemin dans atelier.toml.")

    def go():
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=delai_s, creationflags=SANS_FENETRE)
    try:
        r = await asyncio.to_thread(go)
    except FileNotFoundError as e:
        raise ErreurAtelier(f"programme introuvable : {argv[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise ErreurAtelier(f"trop long (plus de {delai_s:.0f} s) : viser un extrait plus court avec debut et fin.") from e
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")


def _fraction(v: str) -> float:
    try:
        a, _, b = v.partition("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


async def sonder(cfg: Atelier, p: Path) -> dict:
    code, out, err = await lancer([cfg.ffprobe, "-v", "error", "-show_entries",
                                   "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,pix_fmt,duration",
                                   "-of", "json", str(p)], 30)
    if code:
        raise ErreurAtelier(f"{p.name} illisible : {(err.strip().splitlines() or ['erreur inconnue'])[-1][:200]}")
    j = json.loads(out)
    video = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    infos = {"duree": float((j.get("format") or {}).get("duration") or 0), "son": any(s.get("codec_type") == "audio" for s in j.get("streams", []))}
    if video:
        infos |= {"l": video.get("width"), "h": video.get("height"), "ips": _fraction(video.get("avg_frame_rate", "0")),
                  "codec": video.get("codec_name"), "pixels": video.get("pix_fmt")}
    return infos


def conseil_vitesse(ips: float, sequence: float) -> str:
    """Vitesse qui garde une image source par image de séquence (règle vérifiée le 18 décembre 2026 : 240 i/s → 25 %)."""
    if ips < sequence * 1.5:
        return "100 %"
    return f"{sequence / ips * 100:.4g} % (ralenti fluide, une image source par image)"


async def audio(cfg: Atelier, p: Path, debut: float, fin: float) -> np.ndarray:
    from .musique import TAUX
    argv = [cfg.ffmpeg, "-v", "error", "-nostdin"]
    if debut > 0:
        argv += ["-ss", f"{debut:.3f}"]
    if fin > debut:
        argv += ["-t", f"{fin - debut:.3f}"]
    argv += ["-i", str(p), "-vn", "-ac", "1", "-ar", str(TAUX), "-f", "f32le", "-"]
    code, out, err = await lancer(argv, 120)
    if code or not out:
        raise ErreurAtelier(f"son illisible dans {p.name} : {(err.strip().splitlines() or ['pas de piste audio'])[-1][:200]}")
    return np.frombuffer(out[:len(out) // 4 * 4], dtype="<f4")


async def planche(cfg: Atelier, p: Path, instants: list[float], colonnes: int, largeur: int) -> bytes:
    """Une image JPEG : les vignettes demandées, dans l'ordre de lecture."""
    argv = [cfg.ffmpeg, "-v", "error", "-nostdin"]
    for t in instants:  # un accès direct par vignette : rapide même dans un long pack
        argv += ["-ss", f"{t:.3f}", "-i", str(p)]
    h = largeur * 9 // 16
    n = len(instants)
    filtres = [f"[{i}:v]trim=end_frame=1,scale={largeur}:{h}:force_original_aspect_ratio=decrease,"
               f"pad={largeur}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]" for i in range(n)]
    if n > 1:
        cases = "|".join(f"{(i % colonnes) * (largeur + 4)}_{(i // colonnes) * (h + 4)}" for i in range(n))
        filtres.append("".join(f"[v{i}]" for i in range(n)) + f"xstack=inputs={n}:layout={cases}:fill=white[s]")
    argv += ["-filter_complex", ";".join(filtres), "-map", "[s]" if n > 1 else "[v0]",
             "-frames:v", "1", "-q:v", "5", "-f", "mjpeg", "-"]
    code, out, err = await lancer(argv, 90)
    if code or not out:
        raise ErreurAtelier(f"images illisibles dans {p.name} : {(err.strip().splitlines() or ['erreur inconnue'])[-1][:200]}")
    return out


async def coupes(cfg: Atelier, p: Path, debut: float, fin: float, seuil: float) -> list[float]:
    argv = [cfg.ffmpeg, "-v", "info", "-nostdin", "-nostats"]
    if debut > 0:
        argv += ["-ss", f"{debut:.3f}"]
    if fin > debut:
        argv += ["-t", f"{fin - debut:.3f}"]
    argv += ["-i", str(p), "-an", "-vf", f"scale=320:-2,select='gt(scene,{seuil})',showinfo", "-f", "null", "-"]
    code, _, err = await lancer(argv, 170)
    if code:
        raise ErreurAtelier(f"analyse impossible : {(err.strip().splitlines() or ['erreur inconnue'])[-1][:200]}")
    return [debut + float(x) for x in re.findall(r"showinfo.*?pts_time:\s*([\d.]+)", err)]


# ---------------------------------------------------------------------- rangement

def preparer_deplacements(cfg: Atelier, fichiers: list[str], dossier: str) -> tuple[Path, list[tuple[Path, Path]], list[str]]:
    """Déplacements possibles vers clips/<dossier>, et refus expliqués."""
    racine = cfg.clips.resolve()
    if not racine.is_dir():
        raise ErreurAtelier(f"{cfg.clips} n'est pas accessible (lecteur réseau déconnecté ou serveur éteint).")
    propre = dossier.strip().replace("\\", "/").strip("/")
    morceaux = propre.split("/")
    if not propre or any(m in {"", ".", ".."} or m != m.strip(" .") or re.search(r'[<>:"|?*\x00-\x1f]', m) for m in morceaux):
        raise ErreurAtelier("dossier de destination invalide (ex. « Oshi no Ko/Ruby »).")
    cible = (racine / propre).resolve()
    if not cible.is_relative_to(racine):
        raise ErreurAtelier("la destination doit rester dans la bibliothèque de clips.")
    a_faire, refus, prises = [], [], set()
    for f in fichiers:
        brut = Path(f.strip().strip('"'))
        source = (brut if brut.is_absolute() else racine / brut).resolve()
        dest = cible / source.name
        if not source.is_relative_to(racine):
            refus.append(f"{f} : hors de la bibliothèque")
        elif not source.is_file():
            refus.append(f"{f} : introuvable")
        elif source.suffix.lower() not in VIDEOS:
            refus.append(f"{f} : pas une vidéo")
        elif source.parent == cible:
            refus.append(f"{source.name} : déjà rangé là")
        elif dest.exists() or dest.name.lower() in prises:
            refus.append(f"{source.name} : un fichier du même nom existe déjà dans {propre}")
        else:
            prises.add(dest.name.lower())
            a_faire.append((source, dest))
    return cible, a_faire, refus


def deplacer(cible: Path, a_faire: list[tuple[Path, Path]]) -> tuple[int, list[str]]:
    cible.mkdir(parents=True, exist_ok=True)
    faits, echecs = 0, []
    for source, dest in a_faire:
        try:
            if dest.exists():
                raise FileExistsError("apparu entre-temps")
            # Même volume : renommage. Sous Windows, os.rename refuse d'écraser ; ailleurs le test ci-dessus protège.
            os.rename(source, dest)
            faits += 1
        except OSError as e:
            echecs.append(f"{source.name} : {e.strerror or e}")
    return faits, echecs


# ---------------------------------------------------------------------- état du poste

async def port_ouvert(port: int) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    return True


def fin_de_fichier(p: Path, lignes: int) -> list[str]:
    with p.open("rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 16_384))
        brut = f.read()
    texte = brut.decode("utf-16-le" if brut[1:2] == b"\x00" else "utf-8", "replace")
    return [l.strip("\ufeff\r ") for l in texte.splitlines() if l.strip("\ufeff\r ")][-lignes:]


def age(p: Path) -> str:
    h = (time.time() - p.stat().st_mtime) / 3600
    return f"{h * 60:.0f} min" if h < 1 else f"{h:.0f} h" if h < 48 else f"{h / 24:.0f} j"
