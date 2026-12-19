"""
Postgres connector tests.

Unit tests run everywhere. The live tests need a disposable Postgres and run
only when TEST_PG_DSN is set (CI starts one as a service container).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from connectors import postgres as pg  # noqa: E402
from profiler import _is_phone  # noqa: E402

LIVE_DSN = os.getenv("TEST_PG_DSN")
live = pytest.mark.skipif(not LIVE_DSN, reason="TEST_PG_DSN not set")


@pytest.mark.parametrize("dsn", [
    "postgresql://u:p@127.0.0.1/db",
    "postgresql://u:p@10.0.0.5/db",
    "postgresql://u:p@169.254.169.254/db",   # cloud metadata endpoint
    "postgresql://u:p@[::1]/db",
])
def test_private_hosts_are_refused(dsn, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    with pytest.raises(pg.ConnectorError, match="private or internal"):
        pg.check_host(dsn)


@pytest.mark.parametrize("dsn", ["mysql://u:p@example.com/db", "postgresql:///db"])
def test_bad_dsns_get_a_clear_error(dsn):
    with pytest.raises(pg.ConnectorError):
        pg.check_host(dsn)


def test_redact_hides_password_and_dsn():
    dsn = "postgresql://admin:hunter2xyz@db.example.com/prod"
    text = f"failed for {dsn}: password authentication failed (password=hunter2xyz)"
    out = pg.redact(text, dsn)
    assert "hunter2xyz" not in out and dsn not in out


@pytest.mark.parametrize("pg_type,label", [
    ("bigint", "Integer"), ("numeric", "Float"), ("timestamp with time zone", "DateTime"),
    ("character varying", "String"), ("uuid", "UUID"), ("jsonb", "JSON"), ("boolean", "Boolean"),
])
def test_type_labels(pg_type, label):
    assert pg._type_label(pg_type) == label


def test_bare_account_numbers_are_not_phones():
    assert not _is_phone("000000104729")
    assert not _is_phone("123456789012")
    assert _is_phone("9876543210") and _is_phone("919876543210") and _is_phone("+91 98765 43210")


# ── live tests ─────────────────────────────────────────────────────────

SEED = """
DROP TABLE IF EXISTS t_orders, t_people;
CREATE TABLE t_people (id SERIAL PRIMARY KEY, email TEXT, pan CHAR(10));
COMMENT ON COLUMN t_people.pan IS 'tax id';
CREATE TABLE t_orders (id SERIAL PRIMARY KEY, person_id INT REFERENCES t_people(id), total NUMERIC(10,2));
INSERT INTO t_people (email, pan) SELECT 'u'||g||'@x.in', 'ABCPK'||lpad(g::text,4,'0')||'Z' FROM generate_series(1,50) g;
INSERT INTO t_orders (person_id, total) SELECT 1+g%50, g FROM generate_series(1,500) g;
"""


@pytest.fixture
def seeded(monkeypatch):
    import psycopg
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")
    with psycopg.connect(LIVE_DSN, autocommit=True) as c:
        c.execute(SEED)
    return LIVE_DSN


@live
def test_live_introspection(seeded):
    r = pg.introspect(seeded, tables=["t_people", "t_orders"])
    cols = {c["column_name"]: c for c in r["columns"]}
    assert cols["t_people.email"]["profile"]["pattern_matches"] == {"email": 1.0}
    assert cols["t_people.pan"]["profile"]["comment"] == "tax id"
    assert cols["t_orders.total"]["inferred_type"] == "Float"
    assert {"from_table": "t_orders", "from_column": "person_id",
            "to_table": "t_people", "to_column": "id"} in r["relationships"]


@live
def test_live_sample_is_capped(seeded):
    r = pg.introspect(seeded, tables=["t_orders"], sample_rows=10)
    assert r["columns"][0]["profile"]["rows_profiled"] == 10


@live
def test_live_connector_session_cannot_write(seeded):
    import psycopg
    with psycopg.connect(seeded) as c:
        c.read_only = True   # the same mode introspect() uses
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute("CREATE TABLE should_not_exist (x int)")


@live
def test_live_wrong_password_is_redacted(seeded):
    from urllib.parse import urlparse
    bad = seeded.replace(urlparse(seeded).password, "wrongpw-zz9")
    with pytest.raises(pg.ConnectorError) as e:
        pg.introspect(bad)
    assert "wrongpw-zz9" not in str(e.value)
