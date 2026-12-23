"""
Sign-in with Google, while all data stays in MongoDB.

The browser uses Google Identity Services ("Sign in with Google") and receives a
Google ID token: a JWT signed by Google that says which Google account this is.
The backend verifies it against Google's public keys (signature, expiry, that it
was issued for this app's client ID, and that it came from Google). No passwords
are stored and no other service is involved.

Identity:
  * Signed in: "google:<Google account id>". The colon cannot pass the guest-ID
    check, so nobody can claim an account by sending its id in X-User-Id.
  * Guest: the random workspace ID from X-User-Id, as before, unless
    ALLOW_GUESTS=false.

Configuration:
  GOOGLE_CLIENT_ID   <id>.apps.googleusercontent.com   (unset: sign-in disabled, guests only)
  ALLOW_GUESTS       true (default) / false
"""
import os
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request

from security import validate_user_id

AUTH_PREFIX = "google:"
GOOGLE_JWKS = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


def client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def guests_allowed() -> bool:
    return os.getenv("ALLOW_GUESTS", "true").lower() != "false"


@lru_cache(maxsize=1)
def _jwks_client() -> jwt.PyJWKClient:
    # Caches Google's keys and refetches on an unknown key id, so key rotation just works.
    return jwt.PyJWKClient(GOOGLE_JWKS, cache_keys=True, lifespan=3600)


def verify_token(token: str) -> dict:
    """Return the token's claims, or raise 401."""
    audience = client_id()
    if not audience:
        raise HTTPException(status_code=401, detail="Sign-in is not configured on this server")
    try:
        key = _jwks_client().get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=audience,
                            options={"require": ["exp", "iat", "sub", "aud", "iss"]})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Session expired; sign in again")
    except (jwt.PyJWTError, jwt.PyJWKClientError):
        raise HTTPException(status_code=401, detail="Invalid sign-in token")
    # Google uses two spellings of its issuer; PyJWT checks one value, so check here.
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise HTTPException(status_code=401, detail="Invalid sign-in token")
    return claims


def get_user_id(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return AUTH_PREFIX + verify_token(header[7:].strip())["sub"]
    if not guests_allowed():
        raise HTTPException(status_code=401, detail="Sign in to use this server")
    return validate_user_id(request.headers.get("X-User-Id"))


def is_signed_in(user_id: str) -> bool:
    return user_id.startswith(AUTH_PREFIX)
