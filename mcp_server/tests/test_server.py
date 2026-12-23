"""MCP server over the real MCP protocol (in-memory transport), with the catalog API mocked."""
import json

import anyio
import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

import server

CATALOG = {
    "id": "cat-1", "schema_name": "shop", "created_at": "2026-12-01T00:00:00Z",
    "relationships": [{"from": "orders.customer_id", "to": "customers.id"}],
    "metadata": [
        {"column_name": "customers.email", "table": "customers", "data_type_tag": "Text",
         "sensitivity_tag": "PII", "sensitivity_level": "High", "description": "Customer email.",
         "review": {"status": "approved"}},
        {"column_name": "orders.status", "table": "orders", "data_type_tag": "Categorical",
         "sensitivity_tag": "Internal", "sensitivity_level": "Low", "description": "Order state."},
        {"column_name": "orders.amount", "table": "orders", "data_type_tag": "Numeric",
         "sensitivity_tag": "Financial", "sensitivity_level": "Medium", "description": "Order value."},
    ],
}
seen = []


def handler(req: httpx.Request) -> httpx.Response:
    seen.append(req)
    path = req.url.path
    if path == "/history":
        return httpx.Response(200, json={"entries": [CATALOG]})
    if path == "/catalogs/cat-1":
        return httpx.Response(200, json=CATALOG)
    if path == "/catalogs/cat-1/compliance":
        return httpx.Response(200, text="# Privacy exposure report: shop", headers={"content-type": "text/markdown"})
    if path == "/catalogs/cat-1/export/dbt":
        return httpx.Response(200, text="version: 2\n", headers={"content-type": "application/yaml"})
    return httpx.Response(404, json={"error": "Catalog not found"})


@pytest.fixture(autouse=True)
def mock_api(monkeypatch):
    seen.clear()
    monkeypatch.setenv("CATALOG_USER_ID", "alice-0000-0001")
    real = server._client

    def fake():
        c = real()
        return httpx.Client(base_url=c.base_url, headers=c.headers, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(server, "_client", fake)


def call(tool, **args):
    async def go():
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as s:
            return await s.call_tool(tool, args)
    res = anyio.run(go)
    text = res.content[0].text if res.content else ""
    return res, text


def test_lists_all_tools():
    async def go():
        async with create_connected_server_and_client_session(server.mcp._mcp_server) as s:
            return [t.name for t in (await s.list_tools()).tools]
    assert sorted(anyio.run(go)) == ["describe_columns", "export_dbt_schema", "list_catalogs",
                                     "privacy_report", "sensitive_columns"]


def test_list_catalogs_sends_workspace_id():
    res, _ = call("list_catalogs")
    out = res.structuredContent["result"]
    assert out == [{"catalog_id": "cat-1", "name": "shop", "created_at": "2026-12-01T00:00:00Z",
                    "columns": 3, "tables": ["customers", "orders"]}]
    assert seen[0].headers["X-User-Id"] == "alice-0000-0001"


def test_describe_columns_filters():
    res, text = call("describe_columns", catalog_id="cat-1", table="orders", search="value")
    out = json.loads(text)
    assert [c["column"] for c in out["columns"]] == ["orders.amount"]
    assert out["columns"][0]["sensitivity"] == "Financial/Medium" and out["relationships"]


def test_sensitive_columns_threshold():
    res, _ = call("sensitive_columns", catalog_id="cat-1", min_level="Medium")
    assert [c["column"] for c in res.structuredContent["result"]] == ["customers.email", "orders.amount"]
    res, _ = call("sensitive_columns", catalog_id="cat-1")
    assert [c["column"] for c in res.structuredContent["result"]] == ["customers.email"]
    assert res.structuredContent["result"][0]["reviewed"] is True


def test_bad_level_and_unknown_catalog_are_tool_errors():
    res, text = call("sensitive_columns", catalog_id="cat-1", min_level="Critical")
    assert res.isError and "High, Medium or Low" in text
    res, text = call("describe_columns", catalog_id="nope")
    assert res.isError and "list_catalogs" in text


def test_report_and_dbt_pass_through():
    assert call("privacy_report", catalog_id="cat-1")[1].startswith("# Privacy exposure report")
    assert call("export_dbt_schema", catalog_id="cat-1")[1] == "version: 2\n"
    assert seen[0].url.params["format"] == "md"


def test_missing_workspace_id(monkeypatch):
    monkeypatch.setenv("CATALOG_USER_ID", "")
    res, text = call("list_catalogs")
    assert res.isError and "CATALOG_USER_ID" in text
