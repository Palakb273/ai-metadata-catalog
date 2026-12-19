"""Review loop: queue order, decisions, audit trail, per-user isolation, few-shot retrieval."""

import mongomock
import pytest
from fastapi.testclient import TestClient

import agent
import main
import mongo_client
import review
import security
from tests.fakes import fake_embed

ALICE = {"X-User-Id": "alice-0000-0001"}
MALLORY = {"X-User-Id": "mallory-0000-02"}

METADATA = [
    {"column_name": "status", "table": "orders", "inferred_type": "String", "sample_values": ["paid"],
     "profile": {"distinct_count": 3, "unique_ratio": 0.1}, "sensitivity_tag": "Internal",
     "sensitivity_level": "Low", "data_type_tag": "Categorical", "description": "Order status.",
     "verified": True, "chain": ["classify", "describe", "verify"], "classified_by": "model"},
    {"column_name": "ifsc_code", "table": "payments", "inferred_type": "String", "sample_values": ["HDFC0432043"],
     "profile": {}, "sensitivity_tag": "Public", "sensitivity_level": "Low", "data_type_tag": "Text",
     "description": "Bank branch code.", "verified": True, "chain": ["classify", "describe", "verify"],
     "classified_by": "model", "escalation_reason": "medium confidence"},
    {"column_name": "email", "table": "customers", "inferred_type": "String", "sample_values": ["a@x.com"],
     "profile": {}, "sensitivity_tag": "PII", "sensitivity_level": "High", "data_type_tag": "Text",
     "description": "Email.", "verified": False, "chain": ["classify", "describe", "verify"], "classified_by": "model"},
]


@pytest.fixture
def db(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setenv("MONGODB_URI", "mongodb://mock")
    monkeypatch.setattr(mongo_client, "get_db", lambda: client["metadata_catalog"])
    return client["metadata_catalog"]


@pytest.fixture
def api(db, monkeypatch):
    monkeypatch.setattr(main, "index_catalog", lambda *a: 0)
    security._hits.clear()
    saved = mongo_client.save_catalog_entry("alice-0000-0001", "shop", [], METADATA)
    c = TestClient(main.app)
    c.catalog_id = saved["id"]
    return c


def test_queue_puts_likely_errors_first(api):
    items = api.get(f"/catalogs/{api.catalog_id}/review-queue", headers=ALICE).json()["items"]
    assert [i["column_name"] for i in items] == ["email", "ifsc_code", "status"]
    assert items[0]["reason"] == "reviewer step rejected the description"
    assert items[1]["reason"].startswith("model was unsure")


def test_edit_updates_catalog_keeps_original_and_stores_example(api, db):
    r = api.post(f"/catalogs/{api.catalog_id}/review", headers=ALICE, json={
        "column_name": "ifsc_code", "action": "edit", "sensitivity_tag": "Financial", "sensitivity_level": "Medium"})
    col = r.json()["column"]
    assert (col["sensitivity_tag"], col["sensitivity_level"]) == ("Financial", "Medium")
    assert col["review"]["status"] == "edited" and col["review"]["changed"] == ["sensitivity_tag", "sensitivity_level"]
    assert col["review"]["original"]["sensitivity_tag"] == "Public"

    stored = mongo_client.get_catalog("alice-0000-0001", api.catalog_id)
    assert next(c for c in stored["metadata"] if c["column_name"] == "ifsc_code")["sensitivity_tag"] == "Financial"
    ex = db["review_examples"].find_one({"user_id": "alice-0000-0001"})
    assert ex["decision"]["sensitivity_level"] == "Medium" and "HDFC" not in ex["text"]  # masked shape only

    queue = api.get(f"/catalogs/{api.catalog_id}/review-queue", headers=ALICE).json()["items"]
    assert queue[-1] == {**queue[-1], "column_name": "ifsc_code", "reason": "already reviewed"}


def test_approve_records_decision_without_changes(api):
    col = api.post(f"/catalogs/{api.catalog_id}/review", headers=ALICE,
                   json={"column_name": "status", "action": "approve"}).json()["column"]
    assert col["review"]["status"] == "approved" and col["sensitivity_level"] == "Low"


def test_second_edit_keeps_the_models_original_answer(api):
    url = f"/catalogs/{api.catalog_id}/review"
    api.post(url, headers=ALICE, json={"column_name": "ifsc_code", "action": "edit", "sensitivity_level": "High"})
    col = api.post(url, headers=ALICE, json={"column_name": "ifsc_code", "action": "edit",
                                             "sensitivity_level": "Medium"}).json()["column"]
    assert col["review"]["original"]["sensitivity_level"] == "Low"


def test_other_users_cannot_see_or_review_a_catalog(api):
    assert api.get(f"/catalogs/{api.catalog_id}/review-queue", headers=MALLORY).status_code == 404
    r = api.post(f"/catalogs/{api.catalog_id}/review", headers=MALLORY,
                 json={"column_name": "status", "action": "approve"})
    assert r.status_code == 404


def test_invalid_labels_and_unknown_columns_are_rejected(api):
    url = f"/catalogs/{api.catalog_id}/review"
    assert api.post(url, headers=ALICE, json={"column_name": "status", "action": "edit",
                                              "sensitivity_tag": "Secret"}).status_code == 422
    assert api.post(url, headers=ALICE, json={"column_name": "nope", "action": "approve"}).status_code == 404


def test_reviews_need_a_database(monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "")
    r = TestClient(main.app).get("/catalogs/x/review-queue", headers=ALICE)
    assert r.status_code == 503


def test_similar_past_decisions_are_retrieved_and_unrelated_ones_are_not():
    examples = [review.make_example("u", {**METADATA[1], "sensitivity_tag": "Financial", "sensitivity_level": "Medium"}),
                review.make_example("u", METADATA[0])]
    new_batch = [{"column_name": "ifsc_code", "table": "payments", "inferred_type": "String",
                  "sample_values": ["ICIC0001234"], "profile": {}}]
    found = review.similar_examples(examples, new_batch, embed=fake_embed)
    assert [e["column"] for e in found] == ["ifsc_code"] and found[0]["sensitivity_level"] == "Medium"
    block = review.few_shot_block(found)
    assert "ifsc_code: Financial / Medium" in block


def test_generation_uses_only_this_users_examples(db, monkeypatch):
    monkeypatch.setattr(review.rag, "default_embedder", fake_embed)
    mongo_client.add_review_example(review.make_example(
        "alice-0000-0001", {**METADATA[1], "sensitivity_tag": "Financial", "sensitivity_level": "Medium"}))
    prompts = []

    async def capture(cols, call, few_shot_for=None):
        prompts.append(few_shot_for(cols) if few_shot_for else "")
        return []

    monkeypatch.setattr(agent, "generate_catalog", capture)
    import asyncio
    batch = [{"column_name": "ifsc_code", "table": "payments", "inferred_type": "String",
              "sample_values": ["SBIN0005678"], "profile": {}}]
    asyncio.run(agent.generate_column_metadata(batch, "alice-0000-0001"))
    asyncio.run(agent.generate_column_metadata(batch, "mallory-0000-02"))
    assert "Financial / Medium" in prompts[0] and prompts[1] == ""


def test_columns_record_how_many_reviews_guided_them():
    import asyncio
    from pipeline import generate_catalog
    from tests.fakes import FakeChain
    cols = [{"column_name": "ifsc_code", "inferred_type": "String", "sample_values": [], "profile": {}}]
    block = review.few_shot_block([{"column": "ifsc_code", "sensitivity_tag": "Financial",
                                    "sensitivity_level": "Medium", "data_type_tag": "Text"}])
    guided = asyncio.run(generate_catalog(cols, FakeChain(), lambda batch: block))
    plain = asyncio.run(generate_catalog(cols, FakeChain()))
    assert guided[0]["guided_by_reviews"] == 1 and plain[0]["guided_by_reviews"] == 0
