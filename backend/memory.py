"""
Conversation memory for the chat agent.

Stored in MongoDB (`chat_sessions`, expires after 7 days idle) so it survives
restarts and works across several server workers. Falls back to an in-process
dict when no database is configured.

To keep prompts small, only the last WINDOW messages are sent verbatim; when
history grows past SUMMARISE_AT, the older messages are folded into a running
summary by the LLM.
"""

from datetime import datetime, timezone
from typing import Awaitable, Callable

WINDOW = 8
SUMMARISE_AT = 16
TTL_SECONDS = 7 * 24 * 3600

Summariser = Callable[[str, list[dict]], Awaitable[str]]  # (old summary, messages) -> new summary


class InMemoryStore:
    def __init__(self):
        self._data: dict[str, dict] = {}

    def load(self, session_id: str, user_id: str) -> dict:
        doc = self._data.get(session_id)
        if doc and doc["user_id"] == user_id:
            return doc
        return {"session_id": session_id, "user_id": user_id, "summary": "", "messages": []}

    def save(self, doc: dict) -> None:
        self._data[doc["session_id"]] = doc

    def delete(self, session_id: str, user_id: str) -> None:
        if self._data.get(session_id, {}).get("user_id") == user_id:
            del self._data[session_id]


class MongoStore:
    def __init__(self, collection):
        self.col = collection
        self.col.create_index("updated_at", expireAfterSeconds=TTL_SECONDS)
        self.col.create_index([("session_id", 1), ("user_id", 1)], unique=True)

    def load(self, session_id: str, user_id: str) -> dict:
        doc = self.col.find_one({"session_id": session_id, "user_id": user_id}, {"_id": 0})
        return doc or {"session_id": session_id, "user_id": user_id, "summary": "", "messages": []}

    def save(self, doc: dict) -> None:
        doc["updated_at"] = datetime.now(timezone.utc)
        self.col.replace_one({"session_id": doc["session_id"], "user_id": doc["user_id"]}, doc, upsert=True)

    def delete(self, session_id: str, user_id: str) -> None:
        self.col.delete_one({"session_id": session_id, "user_id": user_id})


async def append_turn(store, doc: dict, user_msg: str, ai_msg: str, summarise: Summariser) -> dict:
    """Add a user/assistant turn; compress old messages into the summary when needed."""
    doc["messages"] = doc["messages"] + [
        {"role": "user", "content": user_msg},
        {"role": "assistant", "content": ai_msg},
    ]
    if len(doc["messages"]) > SUMMARISE_AT:
        old, recent = doc["messages"][:-WINDOW], doc["messages"][-WINDOW:]
        doc["summary"] = await summarise(doc.get("summary", ""), old)
        doc["messages"] = recent
    store.save(doc)
    return doc
