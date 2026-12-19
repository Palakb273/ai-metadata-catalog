"""
LLM wiring: Groq (gpt-oss-120b by default; set GROQ_MODEL to change) for the metadata chain and the RAG chat.

The chain logic lives in pipeline.py, retrieval in rag.py and memory in
memory.py; this module connects them to the real model and the database.
"""

import asyncio
import json
import os
import re
import time
from typing import Type, TypeVar

import groq
from dotenv import load_dotenv
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import BaseModel

import memory
import usage
import rag
import review
from mongo_client import get_collection, get_review_examples
from pipeline import generate_catalog

load_dotenv()

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
SMALL_MODEL = os.getenv("GROQ_SMALL_MODEL", "openai/gpt-oss-20b")

def _chat(model: str) -> ChatGroq:
    # 8192: batches + reasoning tokens need room; 1024 truncated tool-call JSON
    return ChatGroq(model=model, api_key=os.getenv("GROQ_API_KEY"), temperature=0.1, max_tokens=8192)


llm = _chat(MODEL)               # classification escalations, chat answers
small_llm = _chat(SMALL_MODEL)   # first-pass classification, descriptions, review

T = TypeVar("T", bound=BaseModel)


MAX_ATTEMPTS = 5


def _retry_after(error: Exception) -> float:
    """Seconds Groq asks us to wait ("try again in 1m2.5s"), defaulting to 5s."""
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(error))
    return (int(m.group(1) or 0) * 60 + float(m.group(2))) if m else 5.0


async def _with_backoff(make_call):
    """Retry rate limits (waiting as long as the provider says) and malformed tool output."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return await make_call()
        except groq.RateLimitError as e:
            # A per-day quota won't recover within any sensible retry window.
            if attempt == MAX_ATTEMPTS or "per day" in str(e):
                raise
            usage.record_retry()
            await asyncio.sleep(min(_retry_after(e) + 0.5, 60))
        except (groq.BadRequestError, ValueError):  # e.g. tool call failed schema validation
            if attempt >= 2:
                raise
            usage.record_retry()


async def structured_call(schema: Type[T], system: str, user: str, tier: str = "large") -> T:
    """
    One LLM call whose output is validated into `schema`, via a forced tool call.

    The tool is registered under a lowercase name: gpt-oss-20b lowercases tool
    names on its own, and Groq rejects a call whose name doesn't match exactly.
    """
    model = llm if tier == "large" else small_llm
    tool = convert_to_openai_tool(schema)
    name = schema.__name__.lower()
    tool["function"]["name"] = name
    bound = model.bind_tools([tool], tool_choice={"type": "function", "function": {"name": name}})
    messages = [SystemMessage(content=system), HumanMessage(content=user)]

    async def attempt():
        start = time.perf_counter()
        msg = await bound.ainvoke(messages)
        meta = getattr(msg, "usage_metadata", None) or {}
        usage.record(f"{schema.__name__}:{tier}", meta.get("input_tokens", 0), meta.get("output_tokens", 0),
                     time.perf_counter() - start)
        calls = [c for c in msg.tool_calls if c["name"].lower() == name]
        if not calls:
            raise ValueError(f"no {name} tool call in response")
        return schema.model_validate(calls[0]["args"])  # pydantic.ValidationError is a ValueError

    return await _with_backoff(attempt)


async def generate_column_metadata(columns: list, user_id: str | None = None) -> list:
    """Run the chain; with a user id, classify prompts include that user's similar past review decisions."""
    few_shot_for = None
    if user_id:
        examples = get_review_examples(user_id)
        if examples:
            few_shot_for = lambda batch: review.few_shot_block(review.similar_examples(examples, batch))
    return await generate_catalog(columns, structured_call, few_shot_for)


# ── Chat ───────────────────────────────────────────────────────────────────────

CHAT_SYSTEM = """You are a data catalog assistant answering questions about one dataset.

Catalog summary (always accurate for counts and lists):
{summary}

Columns most relevant to the question (retrieved):
{context}

Earlier conversation summary: {history_summary}

Rules:
- Answer only from the summary and retrieved columns. If they don't contain the answer, say so.
- When you mention a column, write its name in square brackets, e.g. [customers.email].
- For "is it safe to share" questions, name the High-sensitivity columns and suggest masking or dropping them.
- Be concise; use bullet lists for several columns."""

REWRITE_SYSTEM = """Rewrite the user's latest question as a standalone search query about dataset columns,
resolving references like "it", "those" or "that column" from the conversation. Return only the query."""

SUMMARY_SYSTEM = """Update the running summary of a conversation about a dataset catalog.
Keep facts the user asked about and answers given. Max 120 words. Return only the summary."""


def _store():
    col = get_collection("chat_sessions")
    if col is None:
        global _fallback_store
        return _fallback_store
    return memory.MongoStore(col)


_fallback_store = memory.InMemoryStore()


async def _text(system: str, user: str) -> str:
    out = await _with_backoff(lambda: llm.ainvoke([SystemMessage(content=system), HumanMessage(content=user)]))
    return str(out.content).strip()


async def _summarise(old_summary: str, messages: list[dict]) -> str:
    convo = "\n".join(f"{m['role']}: {m['content']}" for m in messages)
    return await _text(SUMMARY_SYSTEM, f"Current summary: {old_summary or 'none'}\n\nNew messages:\n{convo}")


def _retrieve(query: str, metadata: list, user_id: str, catalog_id: str | None) -> list[dict]:
    if catalog_id and rag.atlas_enabled():
        col = get_collection("column_vectors")
        if col is not None:
            hits = rag.atlas_search(col, catalog_id, user_id, query, metadata)
            if hits:
                return hits
    return rag.local_index(metadata).search(query)


async def chat_with_metadata(message: str, metadata: list, session_id: str,
                             user_id: str, catalog_id: str | None = None) -> dict:
    """
    RAG chat turn:
      1. load memory, 2. rewrite follow-up into a standalone query,
      3. retrieve relevant columns, 4. answer grounded in them, 5. save memory.
    Returns the answer plus the retrieved columns as sources.
    """
    store = _store()
    doc = store.load(session_id, user_id)
    recent = doc["messages"][-memory.WINDOW:]

    query = message
    if recent:
        convo = "\n".join(f"{m['role']}: {m['content']}" for m in recent[-4:])
        query = await _text(REWRITE_SYSTEM, f"Conversation:\n{convo}\n\nLatest question: {message}") or message

    hits = _retrieve(query, metadata, user_id, catalog_id)
    context = "\n".join(f"- {rag.column_document(h['column'])}" for h in hits) or "none"

    system = CHAT_SYSTEM.format(
        summary=rag.catalog_summary(metadata), context=context,
        history_summary=doc.get("summary") or "none",
    )
    history = [HumanMessage(content=m["content"]) if m["role"] == "user" else AIMessage(content=m["content"])
               for m in recent]
    response = await _with_backoff(
        lambda: llm.ainvoke([SystemMessage(content=system), *history, HumanMessage(content=message)]))
    answer = str(response.content)

    await memory.append_turn(store, doc, message, answer, _summarise)
    return {
        "response": answer,
        "search_query": query,
        "sources": [{"column": rag.column_label(h["column"]), "score": h["score"],
                     "sensitivity_level": h["column"].get("sensitivity_level")} for h in hits],
    }


def clear_chat_memory(session_id: str, user_id: str) -> None:
    _store().delete(session_id, user_id)


def index_catalog(catalog_id: str, user_id: str, metadata: list) -> int:
    """Store column vectors for Atlas Vector Search (no-op unless enabled)."""
    if not rag.atlas_enabled():
        return 0
    col = get_collection("column_vectors")
    return rag.store_vectors(col, catalog_id, user_id, metadata) if col is not None else 0
