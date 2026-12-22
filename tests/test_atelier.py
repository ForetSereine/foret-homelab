"""foret-atelier : analyse de musique, bibliothèque de clips, et serveur lancé en stdio comme par Claude Desktop."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from foret_atelier import medias, musique
from foret_atelier.config import depuis_dict
from foret_atelier.serveur import creer_serveur
from foret_homelab.config import ErreurConfig

sans_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg absent")


def morceau(bpm: float, duree: float, drop: float, phase: float = 0.31, silence=None) -> np.ndarray:
    """Charleston sur chaque temps, grosse caisse à partir du drop."""
    rng = np.random.default_rng(1)
    n = int(duree * musique.TAUX)
    x = 0.02 * rng.standard_normal(n) + 0.05 * np.sin(2 * np.pi * 440 * np.arange(n) / musique.TAUX)
    t, h = np.arange(int(.18 * musique.TAUX)) / musique.TAUX, np.arange(int(.05 * musique.TAUX)) / musique.TAUX
    caisse = np.sin(2 * np.pi * (55 * t + 20 * np.exp(-t * 30))) * np.exp(-t * 14)
    for T in np.arange(phase, duree - .3, 60 / bpm):
        i = int(T * musique.TAUX)
        x[i:i + len(h)] += .25 * rng.standard_normal(len(h)) * np.exp(-h * 90)
        if T >= drop - 1e-6:
            x[i:i + len(caisse)] += .9 * caisse
    if silence:
        x[int(silence[0] * musique.TAUX):int(silence[1] * musique.TAUX)] = 0
    return x.astype(np.float32)


@pytest.mark.parametrize("bpm,duree,temps_drop", [(92.3, 62, 20), (100, 40, 30), (133.3, 25, 16), (130, 83.5, 32), (75, 60, 20)])
def test_tempo_et_drop(bpm, duree, temps_drop):
    drop = 0.31 + temps_drop * 60 / bpm
    a = musique.analyser(morceau(bpm, duree, drop))
    assert abs(a.bpm - bpm) < 0.05
    assert abs(a.premier_temps - 0.31) < 0.03
    assert len(a.drops) == 1 and abs(a.drops[0][0] - drop) < 0.05
    reel = 0.31 + (len(a.temps()) - 1) * 60 / bpm
    assert abs(a.temps()[-1] - reel) < 0.05, "la grille dérive à la fin du morceau"


def test_silences_et_cas_limites():
    a = musique.analyser(morceau(130, 60, 15, silence=(20, 20.3)))
    assert len(a.silences) == 1 and abs(a.silences[0][0] - 20) < 0.05 and abs(a.silences[0][1] - 20.3) < 0.05
    assert musique.analyser(np.zeros(musique.TAUX * 5)).bpm == 0
    assert musique.analyser(np.zeros(10)).bpm == 0
    assert "pas de pulsation" in musique.resumer(musique.analyser(np.zeros(musique.TAUX * 5)))


def test_resume_decale_dans_le_fichier_d_origine():
    t = musique.resumer(musique.analyser(morceau(100, 40, 18.31)), decalage=18)
    assert "de 18.00 à 58.00" in t and "Premier temps : 18.3" in t and "36.3" in t


@pytest.fixture
def atelier(tmp_path):
    for d in ("clips/Oshi no Ko/Ruby", "clips/_a trier", "musique", "projets"):
        (tmp_path / d).mkdir(parents=True)
    for f in ("clips/_a trier/1-10x-RIFE.mp4", "clips/_a trier/2-10x-RIFE.mp4", "clips/Oshi no Ko/Ruby/2-10x-RIFE.mp4",
              "clips/Oshi no Ko/Ruby/Épisode 8 Ruby.mp4", "clips/_a trier/invisible\u200b.mp4", "clips/_a trier/note.txt"):
        (tmp_path / f).write_bytes(b"x" * 10)
    (tmp_path / "secret.mp4").write_bytes(b"x")
    (tmp_path / "ranger.log").write_text("vieux\nDemarrage : IA locale desactivee\n", encoding="utf-8")
    return tmp_path, depuis_dict({"clips": str(tmp_path / "clips"), "musique": str(tmp_path / "musique"), "projets": [str(tmp_path / "projets")],
                                  "journal_tri": str(tmp_path / "ranger.log"), "dossier_donnees": str(tmp_path / "donnees"),
                                  "ports": {"FilmCraft": 1}})


def appel(cfg, outil, **args):
    return asyncio.run(creer_serveur(cfg).call_tool(outil, args)).content


def texte(cfg, outil, **args) -> str:
    return "\n".join(c.text for c in appel(cfg, outil, **args) if hasattr(c, "text"))


def test_chercher(atelier):
    _, cfg = atelier
    t = texte(cfg, "chercher_clips")
    assert "5 clips" in t and "Oshi no Ko/Ruby : 2" in t
    assert "Épisode 8" in texte(cfg, "chercher_clips", recherche="episode RUBY")
    assert "1 trouvé" in texte(cfg, "chercher_clips", recherche="2 rife", dossier="_a trier")
    assert "caractère invisible" in texte(cfg, "chercher_clips", recherche="invisible")
    assert "Rien trouvé" in texte(cfg, "chercher_clips", recherche="akane")
    assert "Échec" in texte(cfg, "chercher_clips", dossier="../musique")


def test_hors_des_dossiers_refuse(atelier):
    base, cfg = atelier
    for f in (str(base / "secret.mp4"), "../secret.mp4", "/etc/passwd"):
        assert "refusé" in texte(cfg, "infos_medias", fichiers=[f])


def test_ranger_simulation_puis_vrai(atelier):
    base, cfg = atelier
    lot = ["_a trier/1-10x-RIFE.mp4", "_a trier/2-10x-RIFE.mp4", "_a trier/note.txt", "../secret.mp4", "_a trier/absent.mp4"]
    t = texte(cfg, "ranger_clips", fichiers=lot, dossier="Oshi no Ko/Ruby")
    assert "Simulation : 1 clip" in t and "existe déjà" in t and "pas une vidéo" in t and "hors de la bibliothèque" in t and "introuvable" in t
    assert (base / "clips/_a trier/1-10x-RIFE.mp4").exists()
    assert "1 clip(s) déplacé" in texte(cfg, "ranger_clips", fichiers=lot, dossier="Oshi no Ko/Ruby", simulation=False)
    assert (base / "clips/Oshi no Ko/Ruby/1-10x-RIFE.mp4").exists() and (base / "clips/_a trier/2-10x-RIFE.mp4").exists()
    assert (base / "secret.mp4").exists()
    assert "ranger_clips" in (base / "donnees/atelier.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("dossier", ["", "..", "../x", "a/../../x", "C:/x", "a//b", "a?"])
def test_ranger_destination_invalide(atelier, dossier):
    base, cfg = atelier
    avant = sorted(base.rglob("*"))
    assert "Échec" in texte(cfg, "ranger_clips", fichiers=["_a trier/1-10x-RIFE.mp4"], dossier=dossier, simulation=False)
    assert [p for p in sorted(base.rglob("*")) if p.name not in ("donnees", "atelier.log")] == avant


def test_etat(atelier):
    base, cfg = atelier
    t = texte(cfg, "etat_atelier")
    assert "Clips" in t and "✓" in t and "FilmCraft ✗ port fermé" in t and "IA locale desactivee" in t
    shutil.rmtree(base / "clips")
    assert "✗" in texte(cfg, "etat_atelier").splitlines()[0]
    assert "n'est pas accessible" in texte(cfg, "chercher_clips")


def test_config():
    with pytest.raises(ErreurConfig):
        depuis_dict({"clips": "X:/"})
    exemple = Path(__file__).parent.parent / "atelier.example.toml"
    from foret_atelier.config import charger
    assert charger(exemple).ports == (("FilmCraft", 9876), ("EffectCraft", 9877))


def test_vitesse_conseillee():
    assert medias.conseil_vitesse(240, 60).startswith("25 %")
    assert medias.conseil_vitesse(239.76, 60).startswith("25.03 %")
    assert medias.conseil_vitesse(60, 60) == "100 %"
    assert medias.conseil_vitesse(23.976, 60) == "100 %"


@sans_ffmpeg
def test_vrais_medias(atelier):
    base, cfg = atelier
    clip, wav = base / "clips/Oshi no Ko/Ruby/pack été.mp4", base / "musique/son.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:s=320x180:r=240:d=1", "-f", "lavfi", "-i", "color=blue:s=320x180:r=240:d=1.5",
                    "-filter_complex", "[0][1]concat=n=2", "-c:v", "libx264", "-preset", "ultrafast", str(clip)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(musique.TAUX), "-ac", "1", "-i", "-", str(wav)],
                   input=morceau(100, 40, 18.31).tobytes(), check=True)
    t = texte(cfg, "infos_medias", fichiers=[str(clip), "son.wav", "_a trier/1-10x-RIFE.mp4"])
    assert "320×180, 240 i/s" in t and "vitesse 25 %" in t and "son seul" in t and "illisible" in t
    t = texte(cfg, "plans", fichier=str(clip))
    assert "2 plan(s)" in t and "0.00–1.00" in t
    for n in (1, 6):
        blocs = appel(cfg, "planche", fichier=str(clip), images=n)
        image = next(b for b in blocs if b.type == "image")
        assert image.mime_type == "image/jpeg" and len(image.data) > 500
    assert "hors du clip" in texte(cfg, "planche", fichier=str(clip), debut=10)
    t = texte(cfg, "analyser_musique", fichier="son.wav", debut=5, liste_temps=True)
    assert "100.00 BPM" in t and "18.3" in t and "Temps :" in t


def test_lance_en_stdio(atelier):
    base, _ = atelier
    toml = base / "atelier.toml"
    toml.write_text(f'clips = "{(base / "clips").as_posix()}"\nmusique = "{(base / "musique").as_posix()}"\ndossier_donnees = "{(base / "d").as_posix()}"\n', encoding="utf-8")

    async def go():
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client
        async with stdio_client(StdioServerParameters(command=sys.executable, args=["-m", "foret_atelier", "stdio", "--config", str(toml)])) as (l, e):
            async with ClientSession(l, e) as s:
                await s.initialize()
                noms = {o.name for o in (await s.list_tools()).tools}
                assert noms == {"etat_atelier", "chercher_clips", "infos_medias", "planche", "plans", "analyser_musique", "ranger_clips"}
                r = await s.call_tool("chercher_clips", {"recherche": "ruby"})
                assert "trouvé" in r.content[0].text
    asyncio.run(go())
