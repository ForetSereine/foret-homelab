"""Ligne de commande.

Mode local (PC fixe, Claude Desktop) : `foret-homelab stdio --config …`
Mode HTTP public (facultatif) : `foret-homelab init` puis `foret-homelab serve`.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .config import dossier_par_defaut

CONFIG_DEFAUT = str(dossier_par_defaut() / "config.toml") if sys.platform == "win32" else "/etc/foret-homelab/config.toml"


def cmd_init(args) -> int:
    import pyotp
    from .auth import hacher_mot_de_passe

    print("Choisis le mot de passe de connexion au MCP homelab (12 caractères minimum).")
    mdp = getpass.getpass("Mot de passe : ")
    if len(mdp) < 12:
        print("Trop court.", file=sys.stderr)
        return 1
    if getpass.getpass("Confirmation : ") != mdp:
        print("Les deux saisies diffèrent.", file=sys.stderr)
        return 1

    fichier_totp = Path(args.totp)
    if fichier_totp.exists() and not args.force:
        print(f"{fichier_totp} existe déjà (ajoute --force pour le remplacer).", file=sys.stderr)
        return 1
    fichier_totp.parent.mkdir(parents=True, exist_ok=True)
    secret = pyotp.random_base32()
    fd = os.open(fichier_totp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret + "\n")

    uri = pyotp.TOTP(secret).provisioning_uri(name="owen", issuer_name="foret-homelab")
    print("\n1. Ajoute ce compte dans ton application d'authentification :")
    try:
        import qrcode  # facultatif
        qr = qrcode.QRCode(border=1)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
    except ImportError:
        print("   (installe le paquet python `qrcode` pour afficher un QR code ici)")
    print(f"   Saisie manuelle de la clé : {secret}")
    print("   Ne copie cette clé nulle part ailleurs (ni note, ni dépôt).")
    print(f"\n2. Colle cette ligne dans la section [auth] de {args.config} :\n")
    print(f'mot_de_passe_hash = "{hacher_mot_de_passe(mdp)}"')
    print(f'fichier_totp = "{fichier_totp}"')
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    from .config import charger
    from .serveur import creer_app

    cfg = charger(args.config)
    app, _ = creer_app(cfg)  # vérifie aussi url_publique et le mot de passe
    print(f"foret-homelab : {cfg.url_mcp} (écoute {cfg.ecoute}:{cfg.port})", flush=True)
    uvicorn.run(app, host=cfg.ecoute, port=cfg.port, proxy_headers=True, forwarded_allow_ips="127.0.0.1",
                log_level="info")
    return 0


def cmd_stdio(args) -> int:
    from .config import charger
    from .serveur import creer_serveur

    cfg = charger(args.config)
    creer_serveur(cfg).run("stdio")
    return 0


def verifier_ia(ia) -> None:
    from . import ia_locale

    print("IA locale (demander_qwen) :")
    for d in ia.dossiers:
        print(f"  dossier {d} : {'OK' if Path(d).expanduser().is_dir() else 'introuvable'}")
    if ia.vault:
        vault = ia_locale.chemin_vault(ia)
        print(f"  vault : {vault if vault and vault.is_dir() else 'introuvable'}")
    try:
        print(f"  modèle : {ia_locale.choisir_modele(ia)}")
    except (ia_locale.ErreurIA, ia_locale.ContexteDepasse) as e:
        print(f"  {e}")


def cmd_verifier(args) -> int:
    import asyncio
    from . import executeur
    from .config import charger

    cfg = charger(args.config)
    print(f"Configuration valide ({args.config}). Machine de services : {cfg.machine_services}.")
    for m in cfg.machines.values():
        print(f"- {m.nom} : accès {m.acces}, MAC {'oui' if m.mac else 'non'}, {len(m.disques)} disque(s), RAID {'oui' if m.raid else 'non'}")
    print(f"Actions : {', '.join(cfg.actions) or 'aucune'}")
    if cfg.ia_locale.actif:
        verifier_ia(cfg.ia_locale)
    if not args.ssh:
        return 0

    async def tester():
        echec = 0
        for m in cfg.machines.values():
            if m.acces != "ssh":
                continue
            if not await executeur.port_ouvert(m.hote, m.port_test):
                print(f"  {m.nom} : ne répond pas sur le port {m.port_test} (éteint ?)")
                continue
            r = await executeur.executer(m, ["true"], 15)
            if r.ok:
                print(f"  {m.nom} : SSH par clé OK")
            else:
                echec += 1
                print(f"  {m.nom} : SSH en échec -> {r.texte()}")
        return echec

    print("Test SSH (sans mot de passe, BatchMode) :")
    return 1 if asyncio.run(tester()) else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="foret-homelab", description="Serveur MCP du homelab ForetSereine")
    sous = p.add_subparsers(dest="commande", required=True)

    i = sous.add_parser("init", help="crée le hash du mot de passe et le secret TOTP")
    i.add_argument("--config", default=CONFIG_DEFAUT)
    i.add_argument("--totp", default="/etc/foret-homelab/totp.secret")
    i.add_argument("--force", action="store_true")
    i.set_defaults(f=cmd_init)

    st = sous.add_parser("stdio", help="mode local pour Claude Desktop (recommandé)")
    st.add_argument("--config", default=CONFIG_DEFAUT)
    st.set_defaults(f=cmd_stdio)

    s = sous.add_parser("serve", help="mode HTTP public avec OAuth (facultatif)")
    s.add_argument("--config", default=CONFIG_DEFAUT)
    s.set_defaults(f=cmd_serve)

    v = sous.add_parser("verifier", help="valide la configuration sans rien lancer")
    v.add_argument("--config", default=CONFIG_DEFAUT)
    v.add_argument("--ssh", action="store_true", help="teste aussi la connexion SSH vers chaque machine")
    v.set_defaults(f=cmd_verifier)

    args = p.parse_args(argv)
    return args.f(args)


if __name__ == "__main__":
    sys.exit(main())
