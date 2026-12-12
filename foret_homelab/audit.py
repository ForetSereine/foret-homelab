"""Journal d'audit des actions (ajout seulement, une ligne JSON par action)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


class Audit:
    def __init__(self, chemin: Path):
        self.chemin = chemin
        self.chemin.parent.mkdir(parents=True, exist_ok=True)

    def ecrire(self, outil: str, details: dict, resultat: str, client: str | None = None) -> None:
        ligne = {
            "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "client": client or "inconnu",
            "outil": outil,
            "details": details,
            "resultat": resultat[:500],
        }
        fd = os.open(self.chemin, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(ligne, ensure_ascii=False) + "\n")

    def dernieres(self, n: int = 20) -> list[dict]:
        if not self.chemin.exists():
            return []
        lignes = self.chemin.read_text(encoding="utf-8").splitlines()[-n:]
        sortie = []
        for l in lignes:
            try:
                sortie.append(json.loads(l))
            except json.JSONDecodeError:
                continue
        return sortie
