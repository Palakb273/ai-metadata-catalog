"""Privacy exposure report: category rules, false-positive guards, flags, score, API."""

import mongomock
import pytest
from fastapi.testclient import TestClient

import compliance
import main
import mongo_client
import security


def col(name, table="t", tag="Internal", level="Low", patterns=None, review=None):
    c = {"column_name": name, "table": table, "sensitivity_tag": tag, "sensitivity_level": level,
         "profile": {"pattern_matches": patterns or {}}}
    if review:
        c["review"] = {"status": review}
    return c


def cats(c):
    return [k for k, _ in compliance.classify_column(c)]


@pytest.mark.parametrize("name,expected", [
    ("aadhaar_number", ["government_id"]),
    ("diagnosis", ["special_category"]),
    ("card_number", ["financial"]),
    ("customer_email", ["contact"]),
    ("full_name", ["contact"]),
    ("latitude", ["location"]),
    ("ip_address", ["online_id"]),        # not a postal address
    ("product_name", []),                 # "name" of a thing, not a person
    ("bank_name", []),
    ("order_status", []),
])
def test_name_rules(name, expected):
    assert cats(col(name)) == expected


def test_detector_used_when_name_is_silent():
    found = compliance.classify_column(col("ref", patterns={"credit_card": 0.9}))
    assert found == [("financial", "values match the credit_card pattern")]


def test_name_beats_lookalike_detector():
    # A 12-digit account number also matches the Aadhaar shape; the name decides.
    assert cats(col("bank_account_no", patterns={"aadhaar": 1.0})) == ["financial"]


def test_tag_fallbacks():
    assert cats(col("notes", tag="Health", level="High")) == ["special_category"]
    assert cats(col("handle", tag="PII", level="Medium")) == ["other_personal"]
    assert cats(col("dob", tag="PII", level="Medium")) == ["other_personal"]


def test_reviewed_public_column_is_left_out():
    assert cats(col("city_name", tag="Public", level="Low")) == []


def test_linkage_children_and_unreviewed_flags():
    md = [col("student_name", "students", "PII", "High"), col("dob", "students", "PII", "Medium"),
          col("disability_status", "students", "Health", "High", review="approved")]
    r = compliance.build_report(md)
    types = {f["type"] for f in r["flags"]}
    assert types == {"linkage", "children", "unreviewed"}
    assert next(f for f in r["flags"] if f["type"] == "unreviewed")["columns"] == ["student_name"]
    assert r["summary"]["special_category_columns"] == 1
    assert r["summary"]["risk_rating"] == "High"


def test_empty_catalog_is_low_risk():
    r = compliance.build_report([col("status"), col("sku")])
    assert r["summary"]["risk_score"] == 0 and r["findings"] == [] and r["flags"] == []


def test_markdown_lists_every_finding():
    md = compliance.to_markdown(compliance.build_report([col("email", tag="PII", level="High")]))
    assert "## Names and contact details" in md and "`email`" in md and "Not legal advice" in md


# ── API ──
H = {"X-User-Id": "alice-0000-0001"}


@pytest.fixture
def api(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setenv("MONGODB_URI", "mongodb://mock")
    monkeypatch.setattr(mongo_client, "get_db", lambda: client["metadata_catalog"])
    security._hits.clear()
    saved = mongo_client.save_catalog_entry("alice-0000-0001", "clinic", [],
                                            [col("patient_name", "visits", "PII", "High"),
                                             col("diagnosis", "visits", "Health", "High")])
    c = TestClient(main.app)
    c.catalog_id = saved["id"]
    return c


def test_saved_catalog_report_json_and_markdown(api):
    r = api.get(f"/catalogs/{api.catalog_id}/compliance", headers=H)
    assert r.status_code == 200 and r.json()["summary"]["special_category_columns"] == 1
    md = api.get(f"/catalogs/{api.catalog_id}/compliance?format=md", headers=H)
    assert md.headers["content-type"].startswith("text/markdown") and "clinic" in md.text


def test_other_user_cannot_read_report(api):
    r = api.get(f"/catalogs/{api.catalog_id}/compliance", headers={"X-User-Id": "mallory-0000-02"})
    assert r.status_code == 404


def test_unsaved_catalog_report():
    r = TestClient(main.app).post("/compliance", headers=H, json={"metadata": [col("pan", tag="PII", level="High")]})
    assert r.status_code == 200 and r.json()["findings"][0]["category"] == "government_id"
