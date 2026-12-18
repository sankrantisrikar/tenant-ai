"""JWT bearer authentication and role checks.

Local tokens are HS256 and minted by scripts/mint_token.py. A real deployment
would not mint its own tokens. It would verify tokens from an SSO provider
(OIDC, RS256, keys fetched from the provider JWKS endpoint).
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import Settings

ROLES = ("admin", "member", "viewer")
ALGORITHMS = ["HS256"]  # fixed list: tokens with alg "none" or other algorithms fail
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    user_id: str
    role: str


def mint_token(settings: Settings, tenant_id: str, user_id: str, role: str,
               ttl_seconds: int = 3600, kid: str | None = None) -> str:
    kid = kid or settings.active_kid
    now = int(time.time())
    claims = {"sub": user_id, "tenant_id": tenant_id, "role": role, "iat": now,
              "exp": now + ttl_seconds, "iss": settings.jwt_issuer, "aud": settings.jwt_audience}
    return jwt.encode(claims, settings.signing_keys[kid], algorithm="HS256", headers={"kid": kid})


def verify_token(settings: Settings, token: str) -> Principal:
    """Return the caller identity or raise jwt.PyJWTError / ValueError."""
    kid = jwt.get_unverified_header(token).get("kid")
    secret = settings.signing_keys.get(kid or "")
    if secret is None:
        raise ValueError("unknown signing key id")
    claims = jwt.decode(
        token, secret, algorithms=ALGORITHMS, issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        options={"require": ["exp", "iat", "sub", "tenant_id", "role"]},
    )
    tenant_id, user_id, role = claims["tenant_id"], claims["sub"], claims["role"]
    if not (isinstance(tenant_id, str) and tenant_id.strip() and isinstance(user_id, str)):
        raise ValueError("bad identity claims")
    if role not in ROLES:
        raise ValueError("unknown role")
    return Principal(tenant_id=tenant_id, user_id=user_id, role=role)


def get_principal(request: Request,
                  creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    """Verify the token on every request, then apply the tenant rate limit."""
    if creds is None:
        raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    try:
        principal = verify_token(request.app.state.settings, creds.credentials)
    except (jwt.PyJWTError, ValueError):
        # One generic message. Do not tell the caller which check failed.
        raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"}) from None
    request.state.principal = principal
    retry_after = request.app.state.limiter.check(principal.tenant_id)
    if retry_after is not None:
        raise HTTPException(429, "tenant rate limit exceeded",
                            headers={"Retry-After": str(max(1, int(retry_after + 0.999)))})
    return principal


def require_role(*allowed: str):
    def checker(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.role not in allowed:
            raise HTTPException(403, f"role '{principal.role}' may not perform this action")
        return principal
    return checker
