"""
MCP server for the metadata catalog.

Lets an AI assistant (Claude Desktop, Cursor, any MCP client) look up what a column means
and how sensitive it is before it writes SQL or shares data, using catalogs that were
already generated and reviewed in the app.

It is a thin client of the catalog's HTTP API, so it adds no new access path: it sees
exactly what the configured workspace sees, and the API's ownership checks still apply.

Configuration (environment variables):
  CATALOG_API_URL   default https://ai-metadata-catalog.onrender.com
  CATALOG_USER_ID   the workspace ID shown on the app's History page (required)
"""
import os

import httpx
from mcp.server.fastmcp import FastMCP

API_URL = os.environ.get("CATALOG_API_URL", "https://ai-metadata-catalog.onrender.com").rstrip("/")
LEVELS = {"Low": 1, "Medium": 2, "High": 3}
MAX_COLUMNS = 200  # keep tool output small enough for a model's context

mcp = FastMCP("metadata-catalog")


def _client() -> httpx.Client:
    user_id = os.environ.get("CATALOG_USER_ID", "").strip()
    if not user_id:
        raise ValueError("Set CATALOG_USER_ID to the workspace ID from the app's History page.")
    # Render's free tier sleeps; the first request after idle can take ~50s.
    return httpx.Client(base_url=API_URL, headers={"X-User-Id": user_id}, timeout=90)


def _get(path: str, **params):
    with _client() as c:
        r = c.get(path, params=params or None)
    if r.status_code == 404:
        raise ValueError("Catalog not found in this workspace. Call list_catalogs for valid IDs.")
    if r.status_code >= 400:
        detail = r.json().get("error", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise ValueError(f"Catalog API error {r.status_code}: {detail}")
    return r


def _compact(col: dict) -> dict:
    review = (col.get("review") or {}).get("status")
    return {
        "column": col["column_name"],
        "type": col.get("data_type_tag"),
        "sensitivity": f"{col.get('sensitivity_tag')}/{col.get('sensitivity_level')}",
        "description": col.get("description", ""),
        "reviewed": review in ("approved", "edited"),
    }


@mcp.tool()
def list_catalogs() -> list[dict]:
    """List the saved catalogs in this workspace, newest first."""
    entries = _get("/history").json()["entries"]
    return [{
        "catalog_id": e["id"],
        "name": e.get("schema_name") or "(unnamed)",
        "created_at": e.get("created_at"),
        "columns": len(e.get("metadata", [])),
        "tables": sorted({c.get("table") for c in e.get("metadata", []) if c.get("table")}),
    } for e in entries]


@mcp.tool()
def describe_columns(catalog_id: str, table: str = "", search: str = "") -> dict:
    """Columns of a catalog with type, sensitivity and business description.

    Filter with `table` (exact table name) and/or `search` (substring of the column name
    or description). Check this before writing SQL against an unfamiliar table.
    """
    cat = _get(f"/catalogs/{catalog_id}").json()
    cols = cat["metadata"]
    if table:
        cols = [c for c in cols if c.get("table") == table]
    if search:
        s = search.lower()
        cols = [c for c in cols if s in c["column_name"].lower() or s in c.get("description", "").lower()]
    return {
        "catalog": cat.get("schema_name"),
        "relationships": cat.get("relationships", []),
        "columns": [_compact(c) for c in cols[:MAX_COLUMNS]],
        "truncated": len(cols) > MAX_COLUMNS,
    }


@mcp.tool()
def sensitive_columns(catalog_id: str, min_level: str = "High") -> list[dict]:
    """Columns at or above a sensitivity level (High, Medium or Low).

    Use before sharing query results or building an extract: these columns should be
    masked, aggregated or left out.
    """
    if min_level not in LEVELS:
        raise ValueError("min_level must be High, Medium or Low")
    cols = _get(f"/catalogs/{catalog_id}").json()["metadata"]
    return [_compact(c) for c in cols
            if LEVELS.get(c.get("sensitivity_level"), 0) >= LEVELS[min_level]][:MAX_COLUMNS]


@mcp.tool()
def privacy_report(catalog_id: str) -> str:
    """DPDP Act / GDPR exposure report for a catalog, as Markdown."""
    return _get(f"/catalogs/{catalog_id}/compliance", format="md").text


@mcp.tool()
def export_dbt_schema(catalog_id: str) -> str:
    """The catalog as a dbt schema.yml (descriptions, sensitivity meta/tags, suggested tests)."""
    return _get(f"/catalogs/{catalog_id}/export/dbt").text


if __name__ == "__main__":
    mcp.run()
