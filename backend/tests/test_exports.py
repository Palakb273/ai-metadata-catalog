"""dbt and OpenMetadata exports: structure, test suggestions, review state, API."""

import mongomock
import pytest
import yaml
from fastapi.testclient import TestClient

import exports
import main
import mongo_client
import security

ID_COL = {"column_name": "orders.id", "table": "orders", "data_type_tag": "ID", "sensitivity_tag": "Internal",
          "sensitivity_level": "Low", "description": "Order key.",
          "profile": {"rows_profiled": 200, "null_pct": 0, "unique_ratio": 1}}
EMAIL = {"column_name": "orders.email", "table": "orders", "data_type_tag": "Text", "sensitivity_tag": "PII",
         "sensitivity_level": "High", "description": 'Buyer email: "quoted" # not a comment',
         "profile": {"rows_profiled": 200, "null_pct": 0, "unique_ratio": 1}, "review": {"status": "approved"}}
PHONE = {"column_name": "users.phone", "table": "users", "data_type_tag": "Text", "sensitivity_tag": "PII",
         "sensitivity_level": "Low", "description": "Phone.", "profile": {}}


def test_dbt_yaml_round_trips_and_keeps_tricky_text():
    doc = yaml.safe_load(exports.to_dbt([ID_COL, EMAIL, PHONE], "shop"))
    assert doc["version"] == 2 and [m["name"] for m in doc["models"]] == ["orders", "users"]
    email = doc["models"][0]["columns"][1]
    assert email["description"] == EMAIL["description"]
    assert email["meta"] == {"sensitivity_tag": "PII", "sensitivity_level": "High",
                             "data_type_tag": "Text", "reviewed": True}
    assert email["tags"] == ["pii", "sensitive"]


def test_dbt_tests_only_for_complete_unique_ids():
    cols = yaml.safe_load(exports.to_dbt([ID_COL, EMAIL]))["models"][0]["columns"]
    assert cols[0]["data_tests"] == ["not_null", "unique"]
    assert "data_tests" not in cols[1]  # unique in the sample, but not an ID column
    small = {**ID_COL, "profile": {"rows_profiled": 5, "null_pct": 0, "unique_ratio": 1}}
    assert "data_tests" not in yaml.safe_load(exports.to_dbt([small]))["models"][0]["columns"][0]


def test_openmetadata_tags_follow_level_and_review():
    out = exports.to_openmetadata([ID_COL, EMAIL, PHONE], "pg", "shopdb", "public")
    assert [t["fullyQualifiedName"] for t in out["tables"]] == ["pg.shopdb.public.orders", "pg.shopdb.public.users"]
    id_col, email = out["tables"][0]["columns"]
    assert id_col["tags"] == []
    assert email["tags"] == [{"tagFQN": "PII.Sensitive", "source": "Classification",
                              "labelType": "Manual", "state": "Confirmed"}]
    phone = out["tables"][1]["columns"][0]["tags"][0]
    assert (phone["tagFQN"], phone["labelType"], phone["state"]) == ("PII.NonSensitive", "Automated", "Suggested")


H = {"X-User-Id": "alice-0000-0001"}


@pytest.fixture
def api(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setenv("MONGODB_URI", "mongodb://mock")
    monkeypatch.setattr(mongo_client, "get_db", lambda: client["metadata_catalog"])
    security._hits.clear()
    saved = mongo_client.save_catalog_entry("alice-0000-0001", "shop", [], [ID_COL, EMAIL])
    c = TestClient(main.app)
    c.catalog_id = saved["id"]
    return c


def test_export_saved_catalog(api):
    r = api.get(f"/catalogs/{api.catalog_id}/export/dbt", headers=H)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/yaml")
    assert yaml.safe_load(r.text)["models"][0]["name"] == "orders"
    om = api.get(f"/catalogs/{api.catalog_id}/export/openmetadata?service=pg&database=db", headers=H).json()
    assert om["tables"][0]["fullyQualifiedName"] == "pg.db.shop.orders"


def test_export_rejects_unknown_format_and_other_users(api):
    assert api.get(f"/catalogs/{api.catalog_id}/export/xml", headers=H).status_code == 400
    assert api.get(f"/catalogs/{api.catalog_id}/export/dbt",
                   headers={"X-User-Id": "mallory-0000-02"}).status_code == 404


def test_export_unsaved_catalog():
    r = TestClient(main.app).post("/export/dbt", headers=H, json={"metadata": [PHONE]})
    assert r.status_code == 200 and "phone" in r.text


def test_read_saved_catalog(api):
    r = api.get(f"/catalogs/{api.catalog_id}", headers=H)
    assert r.status_code == 200 and r.json()["schema_name"] == "shop" and len(r.json()["metadata"]) == 2
    assert api.get(f"/catalogs/{api.catalog_id}", headers={"X-User-Id": "mallory-0000-02"}).status_code == 404
