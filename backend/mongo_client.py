"""
MongoDB Atlas client and helper functions for catalog operations.

The database is optional: with no MONGODB_URI the app still runs (catalogs
aren't saved, chat memory is kept in-process), which keeps local dev and
tests free of external services.
"""

import logging
import os
from datetime import datetime, timezone
from uuid import uuid4

from dotenv import load_dotenv
from pymongo import DESCENDING, MongoClient

try:
    import certifi
    ca = certifi.where()
except ImportError:
    ca = None

load_dotenv()

_client: MongoClient | None = None


def mongo_enabled() -> bool:
    return bool(os.getenv("MONGODB_URI"))


def get_db():
    """Returns the database, lazily connecting on first call; None if not configured."""
    global _client
    if not mongo_enabled():
        return None
    if _client is None:
        # Certificates are verified against certifi's CA bundle, which is what
        # fixes the usual "SSL handshake failed" on slim containers. Skipping
        # verification exposes the connection to interception, so it is only
        # possible as an explicit, logged opt-out.
        # MONGO_TLS=false only for a local, unencrypted Mongo (docker-compose).
        kwargs = {"tls": os.getenv("MONGO_TLS", "true").lower() != "false"}
        if ca and kwargs["tls"]:
            kwargs["tlsCAFile"] = ca
        if os.getenv("MONGO_TLS_INSECURE", "").lower() == "true":
            logging.getLogger("api").warning("MongoDB TLS certificate verification is DISABLED")
            kwargs["tlsAllowInvalidCertificates"] = True
        _client = MongoClient(os.getenv("MONGODB_URI"), **kwargs)
    return _client["metadata_catalog"]


def get_collection(name: str):
    db = get_db()
    return db[name] if db is not None else None


def save_catalog_entry(user_id: str, schema_name: str, raw_schema: list, metadata: list,
                       relationships: list | None = None) -> dict | None:
    """Save a catalog entry. Returns the saved document, or None if no database."""
    collection = get_collection("catalog_entries")
    if collection is None:
        return None
    doc = {
        "id": str(uuid4()),
        "user_id": user_id,
        "schema_name": schema_name,
        "raw_schema": raw_schema,
        "metadata": metadata,
        "relationships": relationships or [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    collection.insert_one(doc)
    doc.pop("_id", None)
    return doc


def get_user_history(user_id: str) -> list:
    collection = get_collection("catalog_entries")
    if collection is None:
        return []
    cursor = collection.find({"user_id": user_id}, {"_id": 0}).sort("created_at", DESCENDING)
    return list(cursor)


# ── Review loop ────────────────────────────────────────────────────────────────

MAX_EXAMPLES = 500  # most recent decisions used for few-shot retrieval


def get_catalog(user_id: str, catalog_id: str) -> dict | None:
    """A user's own catalog; another user's id returns None, same as a missing one."""
    collection = get_collection("catalog_entries")
    if collection is None:
        return None
    return collection.find_one({"id": catalog_id, "user_id": user_id}, {"_id": 0})


def replace_catalog_column(user_id: str, catalog_id: str, column: dict) -> bool:
    collection = get_collection("catalog_entries")
    result = collection.update_one(
        {"id": catalog_id, "user_id": user_id, "metadata.column_name": column["column_name"]},
        {"$set": {"metadata.$": column}},
    )
    return result.modified_count == 1


def add_review_example(example: dict) -> None:
    collection = get_collection("review_examples")
    # One example per (user, column text): a newer decision replaces an older one.
    collection.replace_one({"user_id": example["user_id"], "text": example["text"]}, example, upsert=True)


def get_review_examples(user_id: str) -> list[dict]:
    collection = get_collection("review_examples")
    if collection is None:
        return []
    return list(collection.find({"user_id": user_id}, {"_id": 0})
                .sort("created_at", DESCENDING).limit(MAX_EXAMPLES))


# ── Accounts ───────────────────────────────────────────────────────────────────

USER_SCOPED = ("catalog_entries", "chat_sessions", "column_vectors", "review_examples")


def reassign_user(old_user_id: str, new_user_id: str) -> dict[str, int]:
    """Move everything a guest workspace owns to a signed-in account. Returns counts per collection."""
    moved = {}
    for name in USER_SCOPED:
        collection = get_collection(name)
        if collection is None:
            continue
        moved[name] = collection.update_many({"user_id": old_user_id},
                                             {"$set": {"user_id": new_user_id}}).modified_count
    return moved
