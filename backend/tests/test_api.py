"""API tests: real FastAPI app and real chat flow, with the LLM and embedder faked."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agent
import main
import rag
import security
from tests.fakes import FakeChain, fake_embed
from tests.test_rag_memory import CATALOG

H = {"X-User-Id": "3f2a9c1e-user-0001"}


class FakeLLM:
    def __init__(self):
        self.prompts = []

    async def ainvoke(self, messages):
        self.prompts.append(messages)
        system = messages[0].content
        if system.startswith("Rewrite"):
            return SimpleNamespace(content="customer email column")
        return SimpleNamespace(content="[customers.email] is PII.")


@pytest.fixture
def client(monkeypatch):
    fake_llm = FakeLLM()
    monkeypatch.setattr(agent, "llm", fake_llm)
    monkeypatch.setattr(agent, "structured_call", FakeChain())
    monkeypatch.setattr(rag, "default_embedder", fake_embed)
    monkeypatch.setattr(agent.rag, "local_index", lambda md: rag.LocalIndex(md, fake_embed))
    agent._fallback_store = agent.memory.InMemoryStore()
    security._hits.clear()
    c = TestClient(main.app)
    c.fake_llm = fake_llm
    return c


def test_sql_upload_returns_relationships(client):
    r = client.post("/upload/sql", headers=H, json={
        "sql_text": "CREATE TABLE a (id INT PRIMARY KEY); CREATE TABLE b (id INT, a_id INT REFERENCES a(id));"})
    assert r.status_code == 200
    assert r.json()["relationships"][0]["to_table"] == "a"


def test_generate_metadata_runs_chain_without_database(client, monkeypatch):
    monkeypatch.setattr(main, "generate_column_metadata", lambda cols, user_id=None: agent.generate_catalog(cols, FakeChain()))
    r = client.post("/generate-metadata", headers=H, json={
        "schema_name": "users",
        "columns": [{"column_name": "email", "inferred_type": "String", "sample_values": ["a@x.com"]}]})
    body = r.json()
    assert r.status_code == 200
    assert body["metadata"][0]["chain"] == ["classify", "describe", "verify"]
    assert body["saved"] is False and body["catalog_id"] is None


def test_chat_is_grounded_cites_sources_and_remembers(client):
    first = client.post("/chat", headers=H, json={"message": "Which column has the customer email address?", "metadata": CATALOG}).json()
    assert first["sources"][0]["column"] == "customers.email"
    system_prompt = client.fake_llm.prompts[-1][0].content
    assert "Customer email address" in system_prompt and "Total columns: 3" in system_prompt

    second = client.post("/chat", headers=H, json={
        "message": "is it safe to share?", "metadata": CATALOG, "session_id": first["session_id"]}).json()
    assert second["search_query"] == "customer email column"  # follow-up rewritten using memory
    answer_call = client.fake_llm.prompts[-1]
    assert [m.content for m in answer_call[1:3]] == ["Which column has the customer email address?", "[customers.email] is PII."]


def test_missing_user_header_is_rejected(client):
    assert client.post("/chat", json={"message": "hi", "metadata": []}).status_code == 400


def test_invalid_user_id_is_rejected(client):
    r = client.post("/chat", headers={"X-User-Id": "x; drop"}, json={"message": "hi", "metadata": []})
    assert r.status_code == 400


def test_cors_allows_only_known_origins(client):
    ok = client.options("/chat", headers={"Origin": "https://ai-metadata-catalog.vercel.app",
                                          "Access-Control-Request-Method": "POST"})
    bad = client.options("/chat", headers={"Origin": "https://evil.example.com",
                                           "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "https://ai-metadata-catalog.vercel.app"
    assert "access-control-allow-origin" not in bad.headers


def test_chat_is_rate_limited_per_user(client):
    codes = [client.post("/chat", headers=H, json={"message": "q", "metadata": CATALOG}).status_code
             for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429


def test_server_errors_do_not_leak_internals(client, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("mongodb+srv://admin:secret@cluster")
    monkeypatch.setattr(main, "chat_with_metadata", boom)
    r = client.post("/chat", headers=H, json={"message": "q", "metadata": CATALOG})
    assert r.status_code == 500 and "secret" not in r.text and "Reference:" in r.text


def test_oversized_inputs_are_rejected(client):
    big = client.post("/upload/sql", headers=H, json={"sql_text": "x" * 500_001})
    many = client.post("/generate-metadata", headers=H, json={
        "schema_name": "t", "columns": [{"column_name": f"c{i}"} for i in range(301)]})
    assert big.status_code == 413 and many.status_code == 413


def test_connect_postgres_returns_columns(client, monkeypatch):
    from connectors import postgres
    monkeypatch.setattr(postgres, "introspect", lambda dsn, schema, tables, rows: {
        "schema_name": "customers", "columns": [{"column_name": "email"}], "relationships": []})
    r = client.post("/connect/postgres", headers=H, json={"dsn": "postgresql://u:p@db.example.com/x"})
    assert r.status_code == 200 and r.json()["columns"][0]["column_name"] == "email"


def test_connect_postgres_user_errors_are_400(client, monkeypatch):
    from connectors import postgres

    def boom(*a):
        raise postgres.ConnectorError("Connections to private or internal network addresses are not allowed")
    monkeypatch.setattr(postgres, "introspect", boom)
    r = client.post("/connect/postgres", headers=H, json={"dsn": "postgresql://u:p@10.0.0.1/x"})
    assert r.status_code == 400 and "private" in r.json()["error"]


def test_connect_mysql_maps_default_schema_to_dsn_database(client, monkeypatch):
    from connectors import mysql
    seen = {}

    def fake(dsn, schema, tables, rows):
        seen["schema"] = schema
        return {"schema_name": "shop", "columns": [], "relationships": [], "source": "mysql"}
    monkeypatch.setattr(mysql, "introspect", fake)
    r = client.post("/connect/mysql", headers=H, json={"dsn": "mysql://u@db.example.com/shop"})
    assert r.status_code == 200 and seen["schema"] == ""  # "" = use the database in the URL
    client.post("/connect/mysql", headers=H, json={"dsn": "mysql://u@db.example.com/shop", "db_schema": "crm"})
    assert seen["schema"] == "crm"


def test_connect_mysql_user_errors_are_400(client, monkeypatch):
    from connectors import mysql

    def boom(*a):
        raise mysql.ConnectorError("Use a mysql:// connection string")
    monkeypatch.setattr(mysql, "introspect", boom)
    r = client.post("/connect/mysql", headers=H, json={"dsn": "postgresql://u@db.example.com/x"})
    assert r.status_code == 400 and "mysql://" in r.json()["error"]


def test_agent_sql_endpoint(client, monkeypatch):
    import sql_agent

    async def fake_answer(question, metadata, relationships, execute, llm, **kw):
        return {"answer": "5 customers", "steps": [], "result": None}
    monkeypatch.setattr(sql_agent, "answer", fake_answer)
    from connectors import postgres
    monkeypatch.setattr(postgres, "check_host", lambda dsn: None)  # no DNS in tests
    r = client.post("/agent/sql", headers=H, json={"question": "how many?", "dsn": "postgresql://u:p@db.example.com/x",
                                                   "metadata": [{"column_name": "id", "table": "t"}]})
    assert r.status_code == 200 and r.json()["answer"] == "5 customers" and "usage" in r.json()


@pytest.mark.parametrize("dsn,schema_field,dialect,schema", [
    ("postgresql://u@db.example.com/x", "public", "postgres", "public"),
    ("mysql://u@db.example.com/shop", "public", "mysql", "shop"),     # default: database in the URL
    ("mysql://u@db.example.com/shop", "crm", "mysql", "crm"),
])
def test_agent_sql_picks_engine_from_dsn(client, monkeypatch, dsn, schema_field, dialect, schema):
    import sql_agent
    from connectors import mysql, postgres
    seen = {}

    async def fake_answer(question, metadata, relationships, execute, llm, **kw):
        seen.update(kw)
        return {"answer": "ok", "steps": [], "result": None}
    monkeypatch.setattr(sql_agent, "answer", fake_answer)
    monkeypatch.setattr(postgres, "check_host", lambda dsn: None)
    monkeypatch.setattr(mysql, "check_host", lambda dsn: None)
    r = client.post("/agent/sql", headers=H, json={"question": "q", "dsn": dsn, "db_schema": schema_field,
                                                   "metadata": [{"column_name": "id", "table": "t"}]})
    assert r.status_code == 200 and seen == {"dialect": dialect, "schema": schema}


def test_agent_sql_refuses_private_hosts(client, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    r = client.post("/agent/sql", headers=H, json={"question": "q", "dsn": "postgresql://u:p@127.0.0.1/x"})
    assert r.status_code == 400 and "private" in r.json()["error"]
