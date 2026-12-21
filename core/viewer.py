"""Require the signed-in viewer before any ledger page or write.

Verifies the Cursor identity JWT in Python so the hosted Python runtime does
not need a Node binary. Claim checks follow the generated cursor/identity.js
helper; that file is left untouched.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

import jwt
from jwt import PyJWKClient

DEFAULT_ISSUER = "https://api.cursor.com/apps/identity"
IDENTITY_HEADER = "x-cursor-identity-v2"
PERSON_HEADER = "x-cursor-identity"
IDENTITY_VERSION = 2
CLOCK_TOLERANCE_SECONDS = 60
JWKS_REFETCH_COOLDOWN_MS = 60_000
DEV_VIEWER_TTL_MS = 300_000

_lock = threading.Lock()
_jwks_clients: dict[str, PyJWKClient] = {}
_failed_at: dict[str, float] = {}


def _trimmed(value: str | None) -> str:
    return value.strip() if isinstance(value, str) else ""


def _header(headers: dict[str, str], name: str) -> str | None:
    lowered = {str(key).lower(): value for key, value in headers.items()}
    value = lowered.get(name.lower())
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(item) for item in value)
    return value if isinstance(value, str) else None


def verified_viewer(headers: dict[str, str]) -> dict:
    """Return the helper's decision. Never logs headers or tokens. Never raises."""
    try:
        token = _header(headers, IDENTITY_HEADER)
        if token:
            return _verify_token(token, "v2")
        person = _header(headers, PERSON_HEADER)
        if person:
            return _verify_token(person, "person")
        return _dev_viewer()
    except Exception:
        return {"verified": False, "reason": "identity_check_failed"}


def _dev_viewer() -> dict:
    if _trimmed(os.environ.get("CURSOR_APP_ID")) or _trimmed(os.environ.get("VERCEL")):
        return {"verified": False, "reason": "missing_header"}
    value = _load_dev_viewer()
    if value is None:
        return {"verified": False, "reason": "missing_header"}
    sub = value.get("sub")
    email = value.get("email")
    name = value.get("name", "")
    team_id = value.get("teamId")
    team_role = value.get("teamRole")
    if not isinstance(sub, str) or not sub or not isinstance(email, str):
        return {"verified": False, "reason": "dev_viewer_invalid"}
    if name is not None and not isinstance(name, str):
        return {"verified": False, "reason": "dev_viewer_invalid"}
    now = time.time()
    idp_sub = sub[5:] if sub.startswith("user:") else sub
    user_match = re.fullmatch(r"user:(\d+)", sub)
    user_id = int(user_match.group(1)) if user_match else 0
    base = {
        "verified": True,
        "simulated": True,
        "token": "",
        "sub": sub,
        "kind": "person",
        "userId": user_id,
        "email": email,
        "emailVerified": email != "",
        "name": name or "",
        "idp": {"provider": "cursor", "sub": idp_sub},
        "stage": "production",
        "expiresAt": now + (DEV_VIEWER_TTL_MS / 1000),
    }
    if team_id is None and team_role is None:
        return {**base, "appVisibility": "private"}
    if isinstance(team_id, int) and team_role in {"admin", "member"}:
        return {**base, "appVisibility": "team", "teamId": team_id, "teamRole": team_role}
    return {"verified": False, "reason": "dev_viewer_invalid"}


def _load_dev_viewer() -> dict[str, Any] | None:
    """Read the seeded local viewer from cursor/identity.dev.js without running Node."""
    path = os.path.join(os.path.dirname(__file__), "..", "cursor", "identity.dev.js")
    fallback = {
        "sub": "user:dev",
        "email": "dev@example.com",
        "name": "Dev Viewer",
        "teamId": 1,
        "teamRole": "admin",
    }
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return fallback
    if re.search(r"export\s+const\s+DEV_VIEWER\s*=\s*null\s*;", text):
        return None
    match = re.search(r"export\s+const\s+DEV_VIEWER\s*=\s*(\{.*?\});", text, re.S)
    if not match:
        return fallback
    raw = re.sub(r"([{\s,])(\w+)\s*:", r'\1"\2":', match.group(1))
    raw = raw.replace("'", '"')
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return fallback
    return value if isinstance(value, dict) else fallback


def _verify_token(token: str, source: str) -> dict:
    app_id = _trimmed(os.environ.get("CURSOR_APP_ID"))
    if not app_id:
        return {"verified": False, "reason": "app_id_unset"}
    if not isinstance(token, str) or not token:
        return {"verified": False, "reason": "malformed_token"}
    issuer = (_trimmed(os.environ.get("CURSOR_APP_IDENTITY_ISSUER")) or DEFAULT_ISSUER).rstrip("/")
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return {"verified": False, "reason": "malformed_token"}
    if header.get("alg") != "RS256":
        return {"verified": False, "reason": "malformed_token"}
    kid = header.get("kid")
    if kid is not None and not isinstance(kid, str):
        return {"verified": False, "reason": "malformed_token"}

    signing_key = _signing_key(issuer, token)
    if signing_key is None:
        if issuer in _failed_at and (time.time() * 1000) - _failed_at[issuer] < JWKS_REFETCH_COOLDOWN_MS:
            return {"verified": False, "reason": "issuer_unreachable"}
        return {"verified": False, "reason": "unknown_key"}

    try:
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=app_id,
            issuer=issuer,
            leeway=CLOCK_TOLERANCE_SECONDS,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        return {"verified": False, "reason": "expired"}
    except jwt.InvalidAudienceError:
        return {"verified": False, "reason": "wrong_audience"}
    except jwt.InvalidIssuerError:
        return {"verified": False, "reason": "wrong_issuer"}
    except jwt.InvalidSignatureError:
        return {"verified": False, "reason": "bad_signature"}
    except jwt.PyJWTError:
        return {"verified": False, "reason": "invalid_claims"}
    return _identity_from_claims(token, claims, source)


def _signing_key(issuer: str, token: str):
    with _lock:
        client = _jwks_clients.get(issuer)
        if client is None:
            last_failure = _failed_at.get(issuer)
            if last_failure is not None and (time.time() * 1000) - last_failure < JWKS_REFETCH_COOLDOWN_MS:
                return None
            try:
                _ping_jwks(issuer)
                client = PyJWKClient(
                    f"{issuer}/keys",
                    cache_keys=True,
                    lifespan=JWKS_REFETCH_COOLDOWN_MS / 1000,
                )
                _jwks_clients[issuer] = client
            except Exception:
                _failed_at[issuer] = time.time() * 1000
                return None
        try:
            return client.get_signing_key_from_jwt(token)
        except Exception:
            # Unknown kid: drop the cache so the next attempt can refetch after cooldown.
            _jwks_clients.pop(issuer, None)
            _failed_at[issuer] = time.time() * 1000
            return None


def _ping_jwks(issuer: str) -> None:
    request = Request(f"{issuer}/keys", headers={"accept": "application/json"})
    with urlopen(request, timeout=5) as response:  # noqa: S310 - fixed issuer host
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
        raise URLError("identity issuer JWKS has no keys")


def _identity_from_claims(token: str, claims: dict[str, Any], source: str) -> dict:
    sub = claims.get("sub")
    exp = claims.get("exp")
    email = claims.get("email")
    email_verified = claims.get("email_verified")
    name = claims.get("name")
    idp = claims.get("idp")
    app_visibility = claims.get("app_visibility")
    stage = "preview" if claims.get("stage") == "preview" else "production"
    if (
        not isinstance(sub, str)
        or not isinstance(exp, (int, float))
        or not isinstance(email, str)
        or not isinstance(email_verified, bool)
        or not isinstance(name, str)
        or not isinstance(idp, dict)
        or idp.get("provider") != "cursor"
        or not isinstance(idp.get("sub"), str)
    ):
        return {"verified": False, "reason": "invalid_claims"}
    base = {
        "verified": True,
        "simulated": False,
        "token": token,
        "sub": sub,
        "email": email,
        "emailVerified": email_verified,
        "name": name,
        "idp": {"provider": "cursor", "sub": idp["sub"]},
        "stage": stage,
        "expiresAt": float(exp),
        "claims": claims,
    }
    person_format = source == "person" or (
        source == "forwarded" and claims.get("ver") is None and claims.get("kind") is None
    )
    if person_format:
        if claims.get("kind") is not None and claims.get("kind") != "person":
            return {"verified": False, "reason": "invalid_claims"}
    elif claims.get("ver") != IDENTITY_VERSION:
        return {"verified": False, "reason": "invalid_claims"}
    elif claims.get("kind") == "key":
        return _key_identity_from_claims(base, claims)
    elif claims.get("kind") != "person":
        return {"verified": False, "reason": "invalid_claims"}
    user_match = re.fullmatch(r"user:(\d+)", sub)
    if user_match is None:
        return {"verified": False, "reason": "invalid_claims"}
    person = {**base, "kind": "person", "userId": int(user_match.group(1))}
    if app_visibility == "private":
        return {**person, "appVisibility": app_visibility}
    team_id = claims.get("team_id")
    team_role = claims.get("team_role")
    if app_visibility == "team" and isinstance(team_id, int) and team_role in {"admin", "member"}:
        return {**person, "appVisibility": app_visibility, "teamId": team_id, "teamRole": team_role}
    return {"verified": False, "reason": "invalid_claims"}


def _key_identity_from_claims(base: dict, claims: dict[str, Any]) -> dict:
    owner_user_id = claims.get("owner_user_id")
    owner_team_id = claims.get("owner_team_id")
    app_visibility = claims.get("app_visibility")
    team_id = claims.get("team_id")
    team_role = claims.get("team_role")
    requested_by = claims.get("requested_by")
    if isinstance(owner_user_id, int) and owner_team_id is None:
        owner = {"ownerUserId": owner_user_id}
    elif isinstance(owner_team_id, int) and owner_user_id is None:
        owner = {"ownerTeamId": owner_team_id}
    else:
        return {"verified": False, "reason": "invalid_claims"}
    if base["email"] != "" or base["emailVerified"] is not False:
        return {"verified": False, "reason": "invalid_claims"}
    asked = {}
    if (
        isinstance(requested_by, dict)
        and isinstance(requested_by.get("sub"), str)
        and isinstance(requested_by.get("name"), str)
    ):
        asked = {"requestedBy": {"sub": requested_by["sub"], "name": requested_by["name"]}}
    key = {**base, "email": "", "emailVerified": False, "kind": "key", **owner, **asked}
    if app_visibility == "team" and isinstance(team_id, int) and team_role == "service":
        return {**key, "appVisibility": app_visibility, "teamId": team_id, "teamRole": team_role}
    if app_visibility in {"private", "public"} and team_id is None and team_role is None:
        return {**key, "appVisibility": app_visibility}
    return {"verified": False, "reason": "invalid_claims"}
