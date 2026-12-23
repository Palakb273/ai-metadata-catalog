"""
Sign-in with Supabase Auth, while all data stays in MongoDB.

Supabase signs users in (Google or email) and issues a JWT. The backend only
verifies that token: signature against the project's public keys (JWKS),
expiry, audience and issuer. Nothing else talks to Supabase.

Identity:
  * Signed in: "auth:<supabase user id>". The colon cannot pass the guest-ID
    check, so nobody can claim an account by sending its id in X-User-Id.
  * Guest: the random workspace ID from X-User-Id, as before, unless
    ALLOW_GUESTS=false.

Configuration:
  SUPABASE_URL   https://<project>.supabase.co   (unset: sign-in disabled, guests only)
  ALLOW_GUESTS   true (default) / false
"""
import os
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request

from security import validate_user_id

AUTH_PREFIX = "auth:"
ALGORITHMS = ["ES256", "RS256"]  # Supabase's asymmetric signing keys


def supabase_url() -> str:
    return os.getenv("SUPABASE_URL", "").rstrip("/")


def guests_allowed() -> bool:
    return os.getenv("ALLOW_GUESTS", "true").lower() != "false"


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    # Caches keys and refetches on an unknown key id, so key rotation just works.
    return jwt.PyJWKClient(f"{url}/auth/v1/.well-known/jwks.json", cache_keys=True, lifespan=3600)


def verify_token(token: str) -> dict:
    """Return the token's claims, or raise 401."""
    url = supabase_url()
    if not url:
        raise HTTPException(status_code=401, detail="Sign-in is not configured on this server")
    try:
        key = _jwks_client(url).get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=ALGORITHMS, audience="authenticated",
                          issuer=f"{url}/auth/v1", options={"require": ["exp", "sub", "aud", "iss"]})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired; sign in again")
    except (jwt.PyJWTError, jwt.PyJWKClientError):
        raise HTTPException(status_code=401, detail="Invalid sign-in token")


def get_user_id(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return AUTH_PREFIX + verify_token(header[7:].strip())["sub"]
    if not guests_allowed():
        raise HTTPException(status_code=401, detail="Sign in to use this server")
    return validate_user_id(request.headers.get("X-User-Id"))


def is_signed_in(user_id: str) -> bool:
    return user_id.startswith(AUTH_PREFIX)
