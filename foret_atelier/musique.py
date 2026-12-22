"""Analyse de rythme : tempo, temps, chutes d'énergie, silences et drops. numpy seulement."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

TAUX = 22_050
FENETRE = 1024
PAS = 256
TRAMES_S = TAUX / PAS
BPM_MIN, BPM_MAX = 60.0, 200.0


@dataclass
class Analyse:
    duree: float
    bpm: float = 0.0
    premier_temps: float = 0.0
    nettete: float = 0.0                                              # 0 à 1 : part de l'énergie des attaques qui tombe sur la grille
    silences: list[tuple[float, float]] = field(default_factory=list)
    sans_basse: list[tuple[float, float]] = field(default_factory=list)
    drops: list[tuple[float, float]] = field(default_factory=list)    # (instant, hausse des basses en dB)
    sections: list[tuple[float, float, float]] = field(default_factory=list)  # (début, fin, niveau 0-100)

    def temps(self) -> list[float]:
        if not self.bpm:
            return []
        pas = 60 / self.bpm
        return [round(t, 3) for t in np.arange(self.premier_temps, self.duree, pas).tolist()]


def _spectre(x: np.ndarray) -> np.ndarray:
    """Module du spectre, trame par trame (par blocs : un morceau de 5 min ne remplit pas la mémoire)."""
    x = np.pad(x, FENETRE // 2)
    n = 1 + (len(x) - FENETRE) // PAS
    trames = np.lib.stride_tricks.sliding_window_view(x, FENETRE)[::PAS][:n]
    f = np.hanning(FENETRE).astype(np.float32)
    return np.concatenate([np.abs(np.fft.rfft(trames[i:i + 2048] * f)).astype(np.float32) for i in range(0, n, 2048)])


def _attaques(s: np.ndarray) -> np.ndarray:
    """Force des attaques : hausses du spectre en échelle log, regroupé en 32 bandes."""
    bords = np.unique(np.geomspace(1, s.shape[1], 33).astype(int))
    bandes = np.stack([s[:, a:b].mean(axis=1) for a, b in zip(bords[:-1], bords[1:])], axis=1)
    hausse = np.maximum(0, np.diff(np.log1p(20 * bandes / (bandes.max() + 1e-9) * 50), axis=0, prepend=0)).mean(axis=1)
    hausse[0] = 0
    moyenne = np.convolve(hausse, np.ones(43) / 43, mode="same")  # environ 0,5 s
    return np.maximum(0, hausse - moyenne)


def _grille(att: np.ndarray, bpm: float) -> tuple[float, float]:
    """Meilleure phase pour ce tempo, et énergie moyenne des attaques sur cette grille."""
    pas = 60 / bpm * TRAMES_S
    n = int((len(att) - 1) // pas)
    if n < 4:
        return 0.0, 0.0
    phases = np.arange(0, pas, 0.5)
    pos = phases[:, None] + np.arange(n)[None, :] * pas
    valeurs = np.interp(pos.ravel(), np.arange(len(att)), att).reshape(pos.shape).mean(axis=1)
    i = int(valeurs.argmax())
    return float(phases[i]), float(valeurs[i])


def _tempo(att: np.ndarray) -> tuple[float, float, float]:
    """(bpm, premier temps en secondes, netteté)."""
    if len(att) < 8 * TRAMES_S or att.max() <= 0:
        return 0.0, 0.0, 0.0
    lisse = np.convolve(att, [0.25, 0.5, 0.25], mode="same")
    n = 2 ** int(np.ceil(np.log2(2 * len(lisse))))
    auto = np.fft.irfft(np.abs(np.fft.rfft(lisse - lisse.mean(), n)) ** 2)[:len(lisse)]
    auto /= auto[0] + 1e-9
    candidats = np.arange(BPM_MIN, BPM_MAX, 0.25)
    axe = np.arange(len(auto))
    score = np.zeros_like(candidats)
    for k, poids in ((1, 1.0), (2, 0.6), (4, 0.4)):
        score += poids * np.interp(60 / candidats * TRAMES_S * k, axe, auto)
    score *= np.exp(-0.5 * (np.log2(candidats / 115) / 0.7) ** 2)  # entre un tempo et son double, préférer le plus courant
    bpm = float(candidats[score.argmax()])
    # Affinage sur la durée entière : 0,1 BPM d'écart décale déjà de plusieurs images au bout d'une minute.
    for largeur, finesse in ((1.5, 0.05), (0.08, 0.005)):
        essais = np.arange(bpm - largeur, bpm + largeur, finesse)
        bpm = float(essais[int(np.argmax([_grille(lisse, b)[1] for b in essais]))])
    if abs(bpm - round(bpm)) < 0.04:
        bpm = float(round(bpm))
    phase, force = _grille(lisse, bpm)
    pics = np.sort(lisse)[-max(1, int(len(lisse) / (60 / bpm * TRAMES_S))):].mean()
    return bpm, phase / TRAMES_S, float(min(1.0, force / (pics + 1e-9)))


def _plages(masque: np.ndarray, duree_min_s: float) -> list[tuple[float, float]]:
    bords = np.flatnonzero(np.diff(np.concatenate([[0], masque.astype(np.int8), [0]])))
    return [(float(a / TRAMES_S), float(b / TRAMES_S)) for a, b in zip(bords[::2], bords[1::2]) if (b - a) / TRAMES_S >= duree_min_s]


def _moyenne_mobile(v: np.ndarray, secondes: float) -> np.ndarray:
    n = max(1, int(secondes * TRAMES_S))
    return np.convolve(np.pad(v, (n // 2, n - 1 - n // 2), mode="edge"), np.ones(n) / n, mode="valid")


def analyser(x: np.ndarray) -> Analyse:
    x = np.asarray(x, dtype=np.float32)
    a = Analyse(duree=len(x) / TAUX)
    if len(x) < TAUX or not np.any(x):
        return a
    s = _spectre(x)
    att = _attaques(s)
    a.bpm, a.premier_temps, a.nettete = _tempo(att)

    puissance = (s ** 2).sum(axis=1)
    k = int(150 / (TAUX / FENETRE)) + 1
    basse = (s[:, 1:k + 1] ** 2).sum(axis=1)
    ref, ref_basse = np.percentile(puissance, 90) + 1e-12, np.percentile(basse, 90) + 1e-12
    a.silences = _plages(puissance < ref * 1e-4, 0.08)               # 40 dB sous le niveau fort
    a.sans_basse = _plages(_moyenne_mobile(basse, 0.4) < ref_basse * 0.02, 1.0)

    # Drop : les basses d'après dépassent nettement celles d'avant (fenêtres d'environ 4 temps).
    n = int((240 / a.bpm if a.bpm else 2.0) * TRAMES_S)
    if len(basse) > 2 * n:
        cumul = np.concatenate([[0], np.cumsum(basse)])
        i = np.arange(n, len(basse) - n)
        avant, apres = (cumul[i] - cumul[i - n]) / n, (cumul[i + n] - cumul[i]) / n
        hausse = 10 * np.log10((apres + ref_basse * 1e-3) / (avant + ref_basse * 1e-3))
        hausse[apres < ref_basse * 0.25] = 0
        entree = np.diff(np.log(_moyenne_mobile(basse, 0.05) + ref_basse * 1e-3), prepend=0)
        entree[0] = 0
        while len(a.drops) < 4 and hausse.max() >= 5:
            j = int(hausse.argmax())
            # Recaler sur l'entrée des basses la plus franche, à un temps près.
            ecart = n // 4
            d = max(0, int(i[j]) - ecart)
            zone = entree[d:int(i[j]) + ecart]
            premiere = int(np.argmax(zone >= 0.6 * zone.max()))  # la première entrée franche, pas le coup suivant
            a.drops.append(((d + premiere) / TRAMES_S, float(hausse[j])))
            hausse[max(0, j - n):j + n] = 0
        a.drops.sort()

    # Sections : niveau moyen par pas de 4 temps, regroupé tant qu'il varie peu.
    niveau = 10 * np.log10(_moyenne_mobile(puissance, 1.0) / ref + 1e-6)
    note = np.clip((niveau + 30) / 30 * 100, 0, 100)
    pas = max(1, n)
    for d in range(0, len(note), pas):
        v = float(note[d:d + pas].mean())
        f = min(len(note), d + pas) / TRAMES_S
        if a.sections and abs(a.sections[-1][2] - v) < 12:
            deb, fin, w = a.sections[-1]
            poids = (fin - deb) / (f - deb)
            a.sections[-1] = (deb, float(f), w * poids + v * (1 - poids))
        else:
            a.sections.append((float(d / TRAMES_S), float(f), v))
    return a


def resumer(a: Analyse, decalage: float = 0.0, ips: float = 60.0) -> str:
    """Texte court ; tous les instants sont donnés dans le fichier d'origine (decalage = début de l'extrait)."""
    t = lambda v: f"{v + decalage:.2f}"
    lignes = [f"Durée analysée : {a.duree:.1f} s (de {t(0)} à {t(a.duree)} s)"]
    if a.bpm:
        pas = 60 / a.bpm
        surete = "net" if a.nettete >= 0.5 else "moyen" if a.nettete >= 0.3 else "incertain, à vérifier à l'oreille"
        lignes.append(f"Tempo : {a.bpm:.2f} BPM ({surete} ; peut se compter en {a.bpm / 2:.1f} ou {a.bpm * 2:.1f}), un temps = {pas:.3f} s = {pas * ips:.2f} images à {ips:g} i/s")
        lignes.append(f"Premier temps : {a.premier_temps + decalage:.3f} s ; temps n = {a.premier_temps + decalage:.3f} + n × {pas:.4f}")
    else:
        lignes.append("Tempo : pas de pulsation détectée (extrait trop court ou sans attaques).")
    lignes.append("Drops : " + (", ".join(f"{t(d)} s (+{h:.0f} dB de basses)" for d, h in a.drops) or "aucun net"))
    if a.silences:
        lignes.append("Silences : " + ", ".join(f"{t(d)}–{t(f)}" for d, f in a.silences[:15]) + (" …" if len(a.silences) > 15 else ""))
    if a.sans_basse:
        lignes.append("Sans basses : " + ", ".join(f"{t(d)}–{t(f)}" for d, f in a.sans_basse[:10]))
    lignes.append("Énergie (0-100) : " + ", ".join(f"{t(d)}–{t(f)} : {n:.0f}" for d, f, n in a.sections[:20]))
    return "\n".join(lignes)
