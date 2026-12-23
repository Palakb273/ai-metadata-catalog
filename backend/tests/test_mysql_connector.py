"""MySQL connector: DSN and host checks, type mapping, quoting; live tests need TEST_MYSQL_DSN."""
import os

import pytest

from connectors import mysql

LIVE = os.getenv("TEST_MYSQL_DSN")
live = pytest.mark.skipif(not LIVE, reason="set TEST_MYSQL_DSN to a disposable MySQL database")


@pytest.mark.parametrize("dsn,msg", [
    ("postgresql://u@db.example.com/x", "mysql://"),
    ("mysql:///shop", "no host"),
    ("mysql://u@127.0.0.1/shop", "private or internal"),
    ("mysql://u@169.254.169.254/shop", "private or internal"),
])
def test_rejected_dsns(dsn, msg, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    with pytest.raises(mysql.ConnectorError, match=msg):
        mysql.check_host(dsn)


@pytest.mark.parametrize("declared,label", [
    ("tinyint(1)", "Boolean"), ("bigint unsigned", "Integer"), ("decimal(12,2)", "Float"),
    ("datetime", "DateTime"), ("json", "JSON"), ("varchar(80)", "String"), ("enum('a','b')", "String"),
])
def test_type_labels(declared, label):
    assert mysql._type_label(declared) == label


def test_identifier_quoting_escapes_backticks():
    assert mysql._quote("we`ird") == "`we``ird`"


def test_database_name_required(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")
    with pytest.raises(mysql.ConnectorError, match="Name the database"):
        mysql.introspect("mysql://u@127.0.0.1:1/")


# ── Live ──
@pytest.fixture
def live_db(monkeypatch):
    import pymysql
    from urllib.parse import urlparse, unquote
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")
    p = urlparse(LIVE)
    conn = pymysql.connect(host=p.hostname, port=p.port or 3306, user=unquote(p.username),
                           password=unquote(p.password or ""), database=p.path.lstrip("/"), autocommit=True)
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS ct_orders")
        cur.execute("DROP TABLE IF EXISTS ct_customers")
        cur.execute("CREATE TABLE ct_customers (id INT PRIMARY KEY, email VARCHAR(100) COMMENT 'login email', "
                    "is_active TINYINT(1))")
        cur.execute("CREATE TABLE ct_orders (id INT PRIMARY KEY, customer_id INT, total DECIMAL(10,2), "
                    "FOREIGN KEY (customer_id) REFERENCES ct_customers(id))")
        cur.executemany("INSERT INTO ct_customers VALUES (%s, %s, %s)",
                        [(i, f"user{i}@example.com", i % 2) for i in range(1, 51)])
    yield conn
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS ct_orders")
        cur.execute("DROP TABLE IF EXISTS ct_customers")
    conn.close()


@live
def test_live_introspection(live_db):
    r = mysql.introspect(LIVE, tables=["ct_customers", "ct_orders"], sample_rows=10)
    cols = {c["column_name"]: c for c in r["columns"]}
    assert cols["ct_customers.email"]["profile"]["comment"] == "login email"
    assert cols["ct_customers.email"]["profile"]["pattern_matches"] == {"email": 1.0}
    assert cols["ct_customers.email"]["profile"]["rows_profiled"] == 10
    assert cols["ct_customers.is_active"]["inferred_type"] == "Boolean"
    assert cols["ct_orders.total"]["profile"]["db_engine"] == "mysql"
    assert {"from_table": "ct_orders", "from_column": "customer_id",
            "to_table": "ct_customers", "to_column": "id"} in r["relationships"]


@live
def test_live_session_is_read_only(live_db):
    import pymysql
    conn = mysql._connect(LIVE)
    try:
        with conn.cursor() as cur:
            mysql._read_only(cur)
            with pytest.raises(pymysql.Error):
                cur.execute("INSERT INTO ct_customers VALUES (999, 'x@y.z', 1)")
    finally:
        conn.close()


@live
def test_live_wrong_password_is_redacted(live_db):
    from urllib.parse import urlparse
    bad = LIVE.replace(f":{urlparse(LIVE).password}@", ":not-the-pw-123@")
    with pytest.raises(mysql.ConnectorError) as e:
        mysql.introspect(bad)
    assert "not-the-pw-123" not in str(e.value)


@live
def test_live_run_query_is_read_only_and_pinned(live_db):
    import pymysql
    r = mysql.run_query(LIVE, "SELECT COUNT(*) AS n FROM ct_customers")
    assert r == {"columns": ["n"], "rows": [[50]]}
    with pytest.raises(mysql.ConnectorError):
        mysql.run_query(LIVE, "INSERT INTO ct_customers VALUES (999, 'x@y.z', 1)")
    with pytest.raises(mysql.ConnectorError, match="Database error"):
        mysql.run_query(LIVE, "SELECT nope FROM ct_customers")
    assert len(mysql.run_query(LIVE, "SELECT id FROM ct_customers", max_rows=7)["rows"]) == 7
