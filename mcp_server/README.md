# Metadata catalog MCP server

Gives an AI assistant (Claude Desktop, Cursor, or any MCP client) read access to your saved
catalogs, so it can check what a column means and how sensitive it is before it writes SQL
or shares data.

| Tool | What it returns |
|---|---|
| `list_catalogs` | Saved catalogs in the workspace, with their tables |
| `describe_columns` | Columns with type, sensitivity, description and review status; filter by table or text |
| `sensitive_columns` | Columns at or above a level (High by default), to mask or leave out |
| `privacy_report` | The DPDP/GDPR exposure report as Markdown |
| `export_dbt_schema` | The catalog as a dbt `schema.yml` |

It calls the catalog's HTTP API and holds no data of its own, so it sees exactly what the
workspace sees. There is deliberately no chat tool: the assistant using the server is
already a language model, so it reads the catalog directly instead of paying for a second
model call.

## Setup

```bash
cd mcp_server
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # macOS/Linux: .venv/bin/pip
```

Copy your **workspace ID** from the app's History page. Treat it like a password: anyone
with it can read that workspace's catalogs.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "metadata-catalog": {
      "command": "C:/path/to/mcp_server/.venv/Scripts/python.exe",
      "args": ["C:/path/to/mcp_server/server.py"],
      "env": {
        "CATALOG_USER_ID": "<your workspace ID>",
        "CATALOG_API_URL": "https://ai-metadata-catalog.onrender.com"
      }
    }
  }
}
```

Use `CATALOG_API_URL=http://localhost:8000` for a local backend (`docker compose up`).
The hosted backend sleeps when idle, so the first call can take up to a minute.

## Tests

```bash
.venv/Scripts/python -m pytest -q
```

The tests run every tool through the real MCP protocol (in-memory transport) with the
catalog API mocked.
