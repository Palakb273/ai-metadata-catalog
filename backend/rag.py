"""
Retrieval over catalog metadata.

Each column becomes one "document" (name, table, tags, description). Documents
are embedded with a small local model (BAAI/bge-small-en-v1.5 via fastembed,
ONNX, no GPU or torch needed).

Two retrieval backends:
  * MongoDB Atlas Vector Search ($vectorSearch) when ATLAS_VECTOR_SEARCH=true
    and the catalog was saved — vectors live in the `column_vectors` collection.
  * An in-process cosine-similarity index otherwise (local dev, tests, or an
    unsaved catalog). Indexes are cached by a hash of the metadata.

Retrieval alone can't answer aggregate questions ("how many High columns?"),
so the chat prompt also always gets a compact catalog summary — see
catalog_summary().
"""

import hashlib
import json
import os
from collections import Counter, OrderedDict
from typing import Callable

import numpy as np

EMBED_MODEL = "BAAI/bge-small-en-v1.5"
TOP_K = 6
VECTOR_INDEX_NAME = "column_vector_index"

Embedder = Callable[[list[str]], np.ndarray]


# ── Embeddings ─────────────────────────────────────────────────────────────────

_model = None


def default_embedder(texts: list[str]) -> np.ndarray:
    """Embed texts with fastembed; the model downloads once (~130 MB) and is cached."""
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(EMBED_MODEL)
    return np.array(list(_model.embed(texts)), dtype=np.float32)


def _normalise(v: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(norms == 0, 1, norms)


# ── Documents ──────────────────────────────────────────────────────────────────

def column_label(col: dict) -> str:
    name = col["column_name"]
    table = col.get("table")
    return name if not table or name.startswith(f"{table}.") else f"{table}.{name}"


def column_document(col: dict) -> str:
    return (
        f"Column {column_label(col)} ({col.get('inferred_type')}, {col.get('data_type_tag')}). "
        f"Sensitivity: {col.get('sensitivity_tag')} / {col.get('sensitivity_level')}. "
        f"{col.get('description', '')}"
    )


def catalog_summary(metadata: list[dict]) -> str:
    """Whole-catalog facts that retrieval of a few columns would miss."""
    tags = Counter(c.get("sensitivity_tag") for c in metadata)
    levels = Counter(c.get("sensitivity_level") for c in metadata)
    tables = sorted({c.get("table") for c in metadata if c.get("table")})
    high = [column_label(c) for c in metadata if c.get("sensitivity_level") == "High"]
    return (
        f"Total columns: {len(metadata)}. Tables: {', '.join(tables) or 'one'}.\n"
        f"By sensitivity tag: {dict(tags)}. By level: {dict(levels)}.\n"
        f"High-sensitivity columns: {', '.join(high) or 'none'}.\n"
        f"All column names: {', '.join(column_label(c) for c in metadata)}"
    )


# ── In-process index ───────────────────────────────────────────────────────────

class LocalIndex:
    def __init__(self, metadata: list[dict], embed: Embedder):
        self.metadata = metadata
        self.embed = embed
        self.vectors = _normalise(embed([column_document(c) for c in metadata])) if metadata else None

    def search(self, query: str, k: int = TOP_K) -> list[dict]:
        if self.vectors is None:
            return []
        q = _normalise(self.embed([query]))[0]
        scores = self.vectors @ q
        best = np.argsort(-scores)[:k]
        return [{"column": self.metadata[i], "score": round(float(scores[i]), 3)} for i in best]


_cache: "OrderedDict[str, LocalIndex]" = OrderedDict()
_CACHE_SIZE = 32


def _fingerprint(metadata: list[dict]) -> str:
    keys = [(c.get("column_name"), c.get("table"), c.get("description"), c.get("sensitivity_tag")) for c in metadata]
    return hashlib.sha1(json.dumps(keys, default=str).encode()).hexdigest()


def local_index(metadata: list[dict], embed: Embedder = default_embedder) -> LocalIndex:
    key = _fingerprint(metadata)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    idx = LocalIndex(metadata, embed)
    _cache[key] = idx
    if len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)
    return idx


# ── Atlas Vector Search ────────────────────────────────────────────────────────

def atlas_enabled() -> bool:
    return os.getenv("ATLAS_VECTOR_SEARCH", "").lower() in ("1", "true", "yes")


def store_vectors(collection, catalog_id: str, user_id: str, metadata: list[dict],
                  embed: Embedder = default_embedder) -> int:
    """Write one vector document per column for Atlas $vectorSearch."""
    if not metadata:
        return 0
    vectors = _normalise(embed([column_document(c) for c in metadata]))
    collection.delete_many({"catalog_id": catalog_id})
    collection.insert_many([
        {"catalog_id": catalog_id, "user_id": user_id, "column_name": c["column_name"],
         "text": column_document(c), "embedding": v.tolist()}
        for c, v in zip(metadata, vectors)
    ])
    return len(metadata)


def atlas_search(collection, catalog_id: str, user_id: str, query: str, metadata: list[dict],
                 k: int = TOP_K, embed: Embedder = default_embedder) -> list[dict]:
    q = _normalise(embed([query]))[0].tolist()
    rows = collection.aggregate([
        {"$vectorSearch": {
            "index": VECTOR_INDEX_NAME, "path": "embedding", "queryVector": q,
            "numCandidates": max(50, k * 10), "limit": k,
            "filter": {"catalog_id": catalog_id, "user_id": user_id},
        }},
        {"$project": {"_id": 0, "column_name": 1, "score": {"$meta": "vectorSearchScore"}}},
    ])
    by_name = {c["column_name"]: c for c in metadata}
    return [{"column": by_name[r["column_name"]], "score": round(r["score"], 3)}
            for r in rows if r["column_name"] in by_name]


VECTOR_INDEX_DEFINITION = {
    "fields": [
        {"type": "vector", "path": "embedding", "numDimensions": 384, "similarity": "cosine"},
        {"type": "filter", "path": "catalog_id"},
        {"type": "filter", "path": "user_id"},
    ]
}
