"""
Request-level protections: allowed origins, input limits, per-user rate
limits, and error responses that don't leak internals.
"""

import logging
import os
import re
import time
import uuid
from collections import defaultdict, deque

from fastapi import HTTPException

log = logging.getLogger("api")

# ── CORS ───────────────────────────────────────────────────────────────────────
# Production frontend, its Vercel preview deployments, and local dev.
DEFAULT_ORIGIN_REGEX = (
    r"https://ai-metadata-catalog(-[a-z0-9-]+)?\.vercel\.app"
    r"|http://(localhost|127\.0\.0\.1)(:\d+)?"
)


def origin_regex() -> str:
    return os.getenv("ALLOWED_ORIGIN_REGEX", DEFAULT_ORIGIN_REGEX)


# ── Input limits ───────────────────────────────────────────────────────────────
MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_SQL_CHARS = 500_000
MAX_COLUMNS = 300
MAX_CHAT_CHARS = 2_000

_USER_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")


def validate_user_id(value: str | None) -> str:
    if not value or not _USER_ID.match(value):
        raise HTTPException(status_code=400, detail="Missing or invalid X-User-Id header")
    return value


# ── Rate limiting ──────────────────────────────────────────────────────────────
# Sliding window per (user, route). In-process: fine for one instance; a
# multi-instance deployment would move this to Redis.

LIMITS = {"generate": (5, 60), "chat": (20, 60), "connect": (10, 60), "agent": (10, 60),
          "sample": (10, 60)}  # (requests, seconds)
_hits: dict[tuple[str, str], deque] = defaultdict(deque)


def rate_limit(user_id: str, bucket: str) -> None:
    limit, window = LIMITS[bucket]
    now = time.monotonic()
    q = _hits[(user_id, bucket)]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        retry = int(window - (now - q[0])) + 1
        raise HTTPException(status_code=429, detail=f"Too many requests. Try again in {retry}s.")
    q.append(now)


# ── Errors ─────────────────────────────────────────────────────────────────────

def server_error(action: str, exc: Exception) -> HTTPException:
    """Log the real error with an id; return only the id to the client."""
    error_id = uuid.uuid4().hex[:8]
    log.exception("%s failed [%s]: %s", action, error_id, exc)
    return HTTPException(status_code=500, detail=f"{action} failed. Reference: {error_id}")
