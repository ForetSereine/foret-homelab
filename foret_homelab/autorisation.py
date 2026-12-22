"""Validation humaine sur le PC de l'utilisateur avant toute commande d'administration.

La fenêtre s'ouvre sur l'écran du PC qui fait tourner le MCP (mode stdio) : c'est l'utilisateur qui clique,
pas Claude. Bouton par défaut « Non », refus automatique au bout du délai, refus si aucune fenêtre
ne peut s'afficher.
"""

from __future__ import annotations

import asyncio
import shutil
import sys

DELAI_S = 180
_verrou = asyncio.Lock()  # une seule fenêtre à la fois


def _windows(titre: str, texte: str, delai_s: int) -> bool:
    import ctypes

    MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2 = 0x4, 0x30, 0x100
    MB_SYSTEMMODAL, MB_SETFOREGROUND, MB_TOPMOST = 0x1000, 0x10000, 0x40000
    IDYES = 6
    style = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST
    user32 = ctypes.windll.user32
    try:
        # MessageBoxTimeoutW : non documentée mais présente dans user32 depuis XP ; renvoie 32000 au délai.
        f = user32.MessageBoxTimeoutW
        f.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_ushort, ctypes.c_uint]
        rep = f(None, texte, titre, style, 0, delai_s * 1000)
    except AttributeError:
        rep = user32.MessageBoxW(None, texte, titre, style)
    return rep == IDYES


async def _linux(titre: str, texte: str, delai_s: int) -> bool:
    if shutil.which("zenity"):
        argv = ["zenity", "--question", "--no-markup", "--default-cancel", "--width=700",
                f"--timeout={delai_s}", f"--title={titre}", f"--text={texte}"]
    elif shutil.which("kdialog"):
        argv = ["kdialog", "--title", titre, "--warningyesno", texte]
    else:
        return False
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        return await asyncio.wait_for(proc.wait(), timeout=delai_s + 5) == 0
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False


async def demander(titre: str, texte: str, delai_s: int = DELAI_S) -> bool:
    """True seulement si l'utilisateur a cliqué « Oui »."""
    async with _verrou:
        if sys.platform == "win32":
            return await asyncio.to_thread(_windows, titre, texte, delai_s)
        if sys.platform.startswith("linux"):
            return await _linux(titre, texte, delai_s)
        return False
