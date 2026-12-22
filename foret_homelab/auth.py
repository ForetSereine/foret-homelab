"""Serveur d'autorisation OAuth 2.1 minimal : un seul utilisateur, mot de passe + TOTP.

Les jetons ne sont jamais stockés en clair : seul leur SHA-256 est écrit sur disque.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pyotp
from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

PORTEE = "homelab"
DUREE_CODE_S = 300
DUREE_DEMANDE_S = 600
ECHECS_MAX = 5
FENETRE_ECHECS_S = 900


# ---------- mot de passe ----------

def hacher_mot_de_passe(mdp: str, n: int = 2**15, r: int = 8, p: int = 1) -> str:
    sel = os.urandom(16)
    h = hashlib.scrypt(mdp.encode(), salt=sel, n=n, r=r, p=p, maxmem=64 * 1024 * 1024)
    return "scrypt${}${}${}${}${}".format(
        n, r, p, base64.b64encode(sel).decode(), base64.b64encode(h).decode()
    )


def verifier_mot_de_passe(mdp: str, stocke: str) -> bool:
    try:
        _, n, r, p, sel, h = stocke.split("$")
        attendu = base64.b64decode(h)
        calcule = hashlib.scrypt(
            mdp.encode(), salt=base64.b64decode(sel), n=int(n), r=int(r), p=int(p),
            maxmem=64 * 1024 * 1024, dklen=len(attendu),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calcule, attendu)


def _empreinte(jeton: str) -> str:
    return hashlib.sha256(jeton.encode()).hexdigest()


# ---------- stockage ----------

class Stockage:
    """Petit stockage JSON, écrit de façon atomique."""

    def __init__(self, chemin: Path):
        self.chemin = chemin
        self._verrou = threading.Lock()
        chemin.parent.mkdir(parents=True, exist_ok=True)
        if chemin.exists():
            self.donnees = json.loads(chemin.read_text(encoding="utf-8"))
        else:
            self.donnees = {}
        for cle in ("clients", "acces", "refresh"):
            self.donnees.setdefault(cle, {})

    def sauver(self) -> None:
        with self._verrou:
            tmp = self.chemin.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.donnees, f)
            os.replace(tmp, self.chemin)

    def purger(self) -> None:
        maintenant = time.time()
        for cle in ("acces", "refresh"):
            perimes = [k for k, v in self.donnees[cle].items() if v.get("expires_at") and v["expires_at"] < maintenant]
            for k in perimes:
                del self.donnees[cle][k]


# ---------- fournisseur ----------

class FournisseurOAuth:
    def __init__(self, *, issuer: str, ressource: str, mot_de_passe_hash: str, secret_totp: str,
                 dossier: Path, duree_acces_s: int, duree_refresh_s: int):
        self.issuer = issuer.rstrip("/")
        self.ressource = ressource
        self.mot_de_passe_hash = mot_de_passe_hash
        self.totp = pyotp.TOTP(secret_totp)
        self.stockage = Stockage(dossier / "oauth.json")
        self.duree_acces_s = duree_acces_s
        self.duree_refresh_s = duree_refresh_s
        self.demandes: dict[str, dict] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.echecs: list[float] = []
        self.dernier_totp: str | None = None

    # -- clients (enregistrement dynamique) --
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        brut = self.stockage.donnees["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(brut) if brut else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if len(self.stockage.donnees["clients"]) >= 50:
            from mcp.server.auth.provider import RegistrationError
            raise RegistrationError("invalid_client_metadata", "trop de clients enregistrés")
        self.stockage.donnees["clients"][client_info.client_id] = client_info.model_dump(mode="json")
        self.stockage.sauver()

    # -- autorisation : on renvoie vers notre page de connexion --
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        self._nettoyer_demandes()
        demande = secrets.token_urlsafe(24)
        self.demandes[demande] = {
            "client_id": client.client_id,
            "client_name": client.client_name or client.client_id,
            "destination": urlparse(str(params.redirect_uri)).netloc or str(params.redirect_uri),
            "params": params.model_dump(mode="json"),
            "cree": time.time(),
        }
        return f"{self.issuer}/connexion?demande={demande}"

    def _nettoyer_demandes(self) -> None:
        limite = time.time() - DUREE_DEMANDE_S
        for k in [k for k, v in self.demandes.items() if v["cree"] < limite]:
            del self.demandes[k]

    def _bloque(self) -> bool:
        limite = time.time() - FENETRE_ECHECS_S
        self.echecs = [t for t in self.echecs if t > limite]
        return len(self.echecs) >= ECHECS_MAX

    def verifier_identifiants(self, mdp: str, code: str) -> bool:
        if self._bloque():
            return False
        code = code.strip().replace(" ", "")
        ok_mdp = verifier_mot_de_passe(mdp, self.mot_de_passe_hash)
        ok_totp = self.totp.verify(code, valid_window=1) and code != self.dernier_totp
        if ok_mdp and ok_totp:
            self.dernier_totp = code  # un code TOTP ne sert qu'une fois
            self.echecs.clear()
            return True
        self.echecs.append(time.time())
        return False

    def emettre_code(self, demande_id: str) -> str:
        demande = self.demandes.pop(demande_id)
        p = AuthorizationParams.model_validate(demande["params"])
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=p.scopes or [PORTEE],
            expires_at=time.time() + DUREE_CODE_S,
            client_id=demande["client_id"],
            code_challenge=p.code_challenge,
            redirect_uri=p.redirect_uri,
            redirect_uri_provided_explicitly=p.redirect_uri_provided_explicitly,
            resource=p.resource or self.ressource,
            subject="proprietaire",
        )
        return construct_redirect_uri(str(p.redirect_uri), code=code, state=p.state, iss=self.issuer)

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        code = self.codes.get(authorization_code)
        if not code or code.client_id != client.client_id:
            return None
        if code.expires_at < time.time():
            self.codes.pop(authorization_code, None)
            return None
        return code

    def _emettre_jetons(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        maintenant = int(time.time())
        acces = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        self.stockage.purger()
        self.stockage.donnees["acces"][_empreinte(acces)] = {
            "client_id": client_id, "scopes": scopes, "resource": resource,
            "expires_at": maintenant + self.duree_acces_s, "refresh": _empreinte(refresh),
        }
        self.stockage.donnees["refresh"][_empreinte(refresh)] = {
            "client_id": client_id, "scopes": scopes, "resource": resource,
            "expires_at": maintenant + self.duree_refresh_s, "acces": _empreinte(acces),
        }
        self.stockage.sauver()
        return OAuthToken(access_token=acces, expires_in=self.duree_acces_s,
                          scope=" ".join(scopes), refresh_token=refresh)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "code déjà utilisé")
        return self._emettre_jetons(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        brut = self.stockage.donnees["refresh"].get(_empreinte(refresh_token))
        if not brut or brut["client_id"] != client.client_id or brut["expires_at"] < time.time():
            return None
        return RefreshToken(token=refresh_token, client_id=brut["client_id"], scopes=brut["scopes"],
                            expires_at=brut["expires_at"], resource=brut.get("resource"), subject="proprietaire")

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        ancien = self.stockage.donnees["refresh"].pop(_empreinte(refresh_token.token), None)
        if ancien is None:
            raise TokenError("invalid_grant", "jeton de rafraîchissement inconnu")
        self.stockage.donnees["acces"].pop(ancien.get("acces", ""), None)
        if scopes and not set(scopes) <= set(refresh_token.scopes):
            raise TokenError("invalid_scope", "portée plus large que l'originale")
        return self._emettre_jetons(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        brut = self.stockage.donnees["acces"].get(_empreinte(token))
        if not brut or brut["expires_at"] < time.time():
            return None
        return AccessToken(token=token, client_id=brut["client_id"], scopes=brut["scopes"],
                           expires_at=brut["expires_at"], resource=brut.get("resource") or self.ressource,
                           subject="proprietaire")

    async def revoke_token(self, token) -> None:
        e = _empreinte(token.token)
        a = self.stockage.donnees["acces"].pop(e, None)
        r = self.stockage.donnees["refresh"].pop(e, None)
        if a:
            self.stockage.donnees["refresh"].pop(a.get("refresh", ""), None)
        if r:
            self.stockage.donnees["acces"].pop(r.get("acces", ""), None)
        self.stockage.sauver()

    async def exchange_identity_assertion(self, client, params) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "non pris en charge")

    # ---------- page de connexion ----------

    def page(self, demande: str, message: str = "", statut: int = 200) -> HTMLResponse:
        d = self.demandes.get(demande)
        client = html.escape(d["client_name"]) if d else "?"
        destination = html.escape(d.get("destination", "?")) if d else "?"
        msg = f'<p class="err">{html.escape(message)}</p>' if message else ""
        corps = f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>foret-homelab</title>
<style>body{{font-family:system-ui,sans-serif;background:#0f1a14;color:#e6efe9;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#18271f;padding:2rem;border-radius:12px;width:min(340px,90vw)}}h1{{font-size:1.2rem;margin-top:0}}
label{{display:block;margin:.8rem 0 .3rem}}input{{width:100%;box-sizing:border-box;padding:.6rem;border-radius:6px;border:1px solid #3c5a48;background:#0f1a14;color:inherit;font-size:1rem}}
button{{margin-top:1.2rem;width:100%;padding:.7rem;border:0;border-radius:6px;background:#3f8f5f;color:#fff;font-size:1rem}}.err{{color:#ff8a80}}.dest{{background:#0f1a14;padding:.6rem;border-radius:6px;font-size:.9rem}}small{{color:#9bb5a6}}</style></head>
<body><form method="post" action="{html.escape(self.issuer)}/connexion">
<h1>foret-homelab</h1><small>Autoriser « {client} » à piloter le homelab.</small>
<p class="dest">Le jeton sera envoyé à : <b>{destination}</b><br><small>Si ce n'est pas claude.ai (ou ton propre outil), ferme cette page.</small></p>{msg}
<input type="hidden" name="demande" value="{html.escape(demande)}">
<label for="mdp">Mot de passe</label><input id="mdp" name="mdp" type="password" autocomplete="current-password" required>
<label for="totp">Code à 6 chiffres</label><input id="totp" name="totp" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{{6,7}}" required>
<button type="submit">Autoriser</button></form></body></html>"""
        return HTMLResponse(corps, status_code=statut, headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https:",
        })

    async def route_connexion(self, request: Request) -> Response:
        self._nettoyer_demandes()
        if request.method == "GET":
            demande = request.query_params.get("demande", "")
            if demande not in self.demandes:
                return HTMLResponse("Demande expirée : relance la connexion depuis Claude.", status_code=400)
            return self.page(demande)
        form = await request.form()
        demande = str(form.get("demande", ""))
        if demande not in self.demandes:
            return HTMLResponse("Demande expirée : relance la connexion depuis Claude.", status_code=400)
        if self._bloque():
            return self.page(demande, "Trop d'échecs : réessaie dans 15 minutes.", 429)
        if not self.verifier_identifiants(str(form.get("mdp", "")), str(form.get("totp", ""))):
            return self.page(demande, "Mot de passe ou code incorrect.", 401)
        return RedirectResponse(self.emettre_code(demande), status_code=302)


def lire_secret_totp(chemin: Path) -> str:
    secret = chemin.read_text(encoding="utf-8").strip()
    pyotp.TOTP(secret).now()  # lève une erreur si le secret est invalide
    return secret
