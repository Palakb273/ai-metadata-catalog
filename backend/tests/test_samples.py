"""Bundled sample catalogs: well-formed, listable, and loaded per user without LLM calls."""
import json
from pathlib import Path

import mongomock
import pytest
from fastapi.testclient import TestClient

import main
import mongo_client
import security

H = {"X-User-Id": "alice-0000-0001"}
FIELDS = {"column_name", "table", "data_type_tag", "sensitivity_tag", "sensitivity_level", "description"}


@pytest.mark.parametrize("path", sorted((Path(main.__file__).parent / "samples").glob("*.json")))
def test_sample_files_are_complete(path):
    s = json.loads(path.read_text(encoding="utf-8"))
    assert s["metadata"] and all(FIELDS <= set(c) for c in s["metadata"])
    assert not any(c.get("generation_error") for c in s["metadata"])
    tables = {c["table"] for c in s["metadata"]}
    for r in s["relationships"]:
        assert r["from_table"] in tables and r["to_table"] in tables


def test_list_samples():
    r = TestClient(main.app).get("/samples")
    names = {s["name"] for s in r.json()["samples"]}
    assert {"retail", "clinic"} <= names


@pytest.fixture
def db(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setenv("MONGODB_URI", "mongodb://mock")
    monkeypatch.setattr(mongo_client, "get_db", lambda: client["metadata_catalog"])
    monkeypatch.setattr(main, "index_catalog", lambda *a: 0)
    security._hits.clear()


def test_load_saves_a_private_copy(db):
    c = TestClient(main.app)
    r = c.post("/samples/retail/load", headers=H).json()
    assert r["catalog_id"] and len(r["metadata"]) == len(main.SAMPLES["retail"]["metadata"])
    assert c.get(f"/catalogs/{r['catalog_id']}", headers=H).status_code == 200
    assert c.get(f"/catalogs/{r['catalog_id']}", headers={"X-User-Id": "mallory-0000-02"}).status_code == 404
    # Reviewing the copy must not change the bundled sample.
    c.post(f"/catalogs/{r['catalog_id']}/review", headers=H, json={
        "column_name": "payments.ifsc_code", "action": "edit", "sensitivity_tag": "Financial", "sensitivity_level": "Medium"})
    orig = next(x for x in main.SAMPLES["retail"]["metadata"] if x["column_name"] == "payments.ifsc_code")
    assert "review" not in orig


def test_unknown_sample_and_no_database():
    c = TestClient(main.app)
    security._hits.clear()
    assert c.post("/samples/../../etc/load", headers=H).status_code == 404
    assert c.post("/samples/nope/load", headers=H).status_code == 404
    r = c.post("/samples/clinic/load", headers=H).json()
    assert r["catalog_id"] is None and r["metadata"]  # still usable without MongoDB
