"""`foret-atelier stdio` (lancé par Claude Desktop) et `foret-atelier verifier`."""

from __future__ import annotations

import argparse
import asyncio
import sys

from foret_homelab.config import ErreurConfig, dossier_par_defaut

from .config import charger


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="foret-atelier", description="Serveur MCP de l'atelier de montage")
    p.add_argument("commande", choices=("stdio", "verifier"))
    p.add_argument("--config", default=str(dossier_par_defaut() / "atelier.toml"))
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure") and args.commande == "verifier":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = charger(args.config)
    except ErreurConfig as e:
        print(e, file=sys.stderr)
        return 1
    from .serveur import creer_serveur

    mcp = creer_serveur(cfg)
    if args.commande == "stdio":
        mcp.run("stdio")
        return 0
    res = asyncio.run(mcp.call_tool("etat_atelier", {}))
    print("\n".join(getattr(b, "text", "") for b in res.content))
    return 0


if __name__ == "__main__":
    sys.exit(main())
