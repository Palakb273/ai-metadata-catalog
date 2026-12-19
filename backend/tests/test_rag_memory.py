import asyncio

import memory
import rag
from tests.fakes import fake_embed

CATALOG = [
    {"column_name": "email", "table": "customers", "inferred_type": "String", "data_type_tag": "Text",
     "sensitivity_tag": "PII", "sensitivity_level": "High", "description": "Customer email address used for login."},
    {"column_name": "amount", "table": "orders", "inferred_type": "Float", "data_type_tag": "Numeric",
     "sensitivity_tag": "Financial", "sensitivity_level": "Medium", "description": "Order total in rupees."},
    {"column_name": "status", "table": "orders", "inferred_type": "String", "data_type_tag": "Categorical",
     "sensitivity_tag": "Internal", "sensitivity_level": "Low", "description": "Shipping status of the order."},
]


def test_retrieval_ranks_the_relevant_column_first():
    idx = rag.LocalIndex(CATALOG, fake_embed)
    assert idx.search("which column has the customer email address", k=1)[0]["column"]["column_name"] == "email"
    assert idx.search("order total rupees", k=1)[0]["column"]["column_name"] == "amount"


def test_index_cache_reuses_embeddings():
    calls = []

    def counting(texts):
        calls.append(len(texts))
        return fake_embed(texts)

    rag._cache.clear()
    a = rag.local_index(CATALOG, counting)
    b = rag.local_index(CATALOG, counting)
    assert a is b and calls == [3]


def test_summary_answers_aggregate_questions_retrieval_cannot():
    s = rag.catalog_summary(CATALOG)
    assert "Total columns: 3" in s
    assert "High-sensitivity columns: customers.email" in s
    assert "'Low': 1" in s


def test_memory_summarises_old_messages_and_keeps_window():
    store = memory.InMemoryStore()
    seen = []

    async def summarise(old, msgs):
        seen.append(len(msgs))
        return f"summary of {len(msgs)}"

    doc = store.load("s1", "u1")
    for i in range(9):  # 18 messages > SUMMARISE_AT
        doc = asyncio.run(memory.append_turn(store, doc, f"q{i}", f"a{i}", summarise))
    assert len(doc["messages"]) <= memory.SUMMARISE_AT
    assert doc["summary"].startswith("summary of")
    assert doc["messages"][-1]["content"] == "a8"


def test_memory_is_scoped_to_user():
    store = memory.InMemoryStore()
    doc = store.load("s1", "alice")
    asyncio.run(memory.append_turn(store, doc, "q", "a", None))
    assert store.load("s1", "mallory")["messages"] == []
    store.delete("s1", "mallory")  # someone else's delete is ignored
    assert store.load("s1", "alice")["messages"]
