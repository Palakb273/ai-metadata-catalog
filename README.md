# AI Metadata Catalog Assistant

Upload a CSV or SQL schema, or connect a live Postgres or MySQL database, and get a governed data catalog: every column profiled, classified for sensitivity (PII, Financial, Health), described in business terms and checked by a reviewer step. Then ask questions about the dataset in a chat that retrieves the relevant columns and cites them.

**Live demo:** [ai-metadata-catalog frontend](https://ai-metadata-catalog.vercel.app) · API on Render  
**Case study:** [problem, design decisions, evaluation and limits](docs/CASE_STUDY.md)

---

## What it does

| | |
|---|---|
| **Ingest** | CSV files (pandas) and SQL DDL (sqlglot): any number of `CREATE TABLE` statements, Postgres / MySQL / Snowflake / BigQuery dialects, column comments and foreign keys. Files that mix dialects are parsed statement by statement. |
| **Profile** | Null rate, distinct count, uniqueness, min/max, string lengths, and pattern detection for email, phone, Aadhaar, PAN, IPv4, URLs and card numbers (Luhn-validated). |
| **Generate** | A multi-step LLM chain (below) produces data-type tag, sensitivity tag and level, the reasoning behind them, and a description. |
| **Verify** | A reviewer step checks every description against the evidence; rejected ones are rewritten with the reviewer's feedback. Columns that still fail are flagged "needs human review", never silently defaulted. |
| **Chat (RAG)** | Column metadata is embedded and searched by meaning; answers cite the retrieved columns. Follow-up questions are rewritten into standalone queries using the conversation. |
| **Samples** | "Open a sample catalog" on the upload page loads one of two synthetic multi-table datasets (retail and payments; clinic and staff), catalogued in advance by the same pipeline (`scripts/build_samples.py`). It opens instantly, costs no LLM quota, and is copied into the visitor's own history so review, the privacy report, exports and chat all work on it. |
| **Connect** | Point it at a live PostgreSQL or MySQL/MariaDB database: it reads structure, foreign keys and column comments from the system catalog and samples up to 200 rows per table, inside a read-only transaction with a statement timeout. The connection string is used once and never stored; private and internal hosts are refused (SSRF protection) and passwords are redacted from errors. |
| **Ask the database** | A tool-calling agent answers questions about a connected Postgres or MySQL database by writing SQL in that dialect. Every query passes a guard before it runs: one read-only `SELECT`, catalog tables only (no other schema or database prefix), no server functions (`pg_*`, `SLEEP`, `LOAD_FILE`, ...), a capped `LIMIT`, and High-sensitivity columns can only be counted (not selected, filtered or joined on). Rejections go back to the model with the reason so it rewrites the query; the UI shows each step. |
| **Privacy report** | A DPDP Act 2023 / GDPR exposure report: which columns hold government IDs, special-category, financial or contact data, the evidence for each, what each law says, recommended controls, and flags for identifier + sensitive data in one table, possible children's data, and unreviewed High columns. Rule-based, so it is repeatable and free; downloadable as Markdown. |
| **Export** | One click to a dbt `schema.yml` (descriptions, sensitivity in `meta`/`tags`, `not_null`/`unique` tests suggested only for ID columns the sample supports; checked with `dbt build` on dbt 1.12) or OpenMetadata column descriptions with `PII.Sensitive`/`PII.NonSensitive` tag labels. Human-reviewed columns are exported as confirmed; model guesses as suggestions. |
| **MCP server** | `mcp_server/` lets Claude Desktop, Cursor or any MCP client list catalogs, look up column meaning and sensitivity, get the privacy report and the dbt export, so an assistant checks the catalog before writing SQL. A thin client of the API, so ownership checks still apply. See [mcp_server/README.md](mcp_server/README.md). |
| **Review** | Saved catalogs get a review queue ordered by likely errors (failed, rejected by the reviewer step, escalated, detector-overridden, High). Stewards approve or correct columns; the model's original answer is kept for audit, and corrections are retrieved as examples when similar columns are classified later, per user. |
| **Remember** | Chat sessions persist in MongoDB (7-day TTL), scoped per user, with older turns summarised to keep prompts small. |

---

## Architecture

```mermaid
graph LR
    U[React UI] -->|CSV / SQL| P[Parser<br/>pandas · sqlglot]
    P --> PR[Profiler<br/>stats · PII patterns]
    PR --> C1[Classify]
    subgraph Chain [Metadata chain · one call per step per table]
        C1 --> C2[Describe]
        C2 --> C3[Verify]
        C3 -->|rejected only| C4[Repair]
    end
    C3 --> DB[(MongoDB Atlas<br/>catalogs · chat sessions)]
    C3 --> V[Embeddings<br/>bge-small · fastembed]
    V --> VS[(Atlas Vector Search<br/>or in-process index)]
    U -->|question| Q[Rewrite follow-up] --> R[Retrieve columns] --> A[Answer with citations]
    VS --> R
    DB --> A
```

### The metadata chain

Each step's output is the next step's input, and every step returns a typed Pydantic object through tool calling, so there is no free-text JSON parsing.

1. **Classify**: sees each column's profile and pattern evidence; returns type tag, sensitivity tag and level, and one sentence of reasoning.
2. **Describe**: sees the classifications and the whole table; writes 1–2 sentence business descriptions.
3. **Verify**: a reviewer prompt checks each description for contradictions, invented facts and missed sensitivity.
4. **Repair**: rewrites only the rejected descriptions, with the reviewer's feedback.

### RAG chat

Retrieving a handful of columns can't answer aggregate questions ("how many High-sensitivity columns?"), so the prompt carries two kinds of context:

- a **catalog summary**: counts by tag and level, the High-sensitivity list, all column names;
- the **top-k retrieved columns** for the question, by cosine similarity of `bge-small-en-v1.5` embeddings.

Retrieval runs on MongoDB Atlas Vector Search for saved catalogs when enabled, and on an in-process index otherwise.

---

## Evaluation

Measured on a labelled benchmark of 66 columns across 8 tables, with a separate held-out set ([details](eval/README.md)):

| | High-sensitivity recall | Sensitivity tag accuracy | Level accuracy |
|---|---|---|---|
| Shipped configuration, golden set (66 columns) | **1.000** | 0.985 | 0.924 |
| Same, held-out set (29 unseen columns, two runs) | **0.91-1.00** | 1.000 | 0.90-0.93 |
| Model routing, golden set (13.6% escalated, ~93% fewer large-model tokens) | **1.000** | 0.955 | 0.924 |

- Stating the sensitivity policy in the prompt removed the dangerous misses (health data marked Medium) found in the first evaluation run.
- Masking sample values before LLM calls kept every metric within run-to-run noise of sending raw values.
- On unseen tables, one borderline column (`cibil_score`) flips between High and Medium across identical runs: a case for human review, not another prompt tweak.
- Evaluating review corrections found a retrieval bug: unrelated corrections were injected into every prompt and changed answers. The similarity threshold was recalibrated (0.6 to 0.82) on same-kind vs different-kind column pairs.
- A CI gate re-runs the pipeline on three labelled tables whenever prompts or rules change and fails the build if any High column is missed ([eval gate](.github/workflows/eval.yml)).
- Every LLM call records tokens and latency; each catalog response includes its usage.

---

## Design decisions

**Batching the chain per table, not per column.** The first version ran the chain once per column: 3–4 LLM calls each. A live test against Groq's free tier (10 requests/minute) took 83 seconds for a 10-column CSV and still lost columns to rate-limit errors. Running each step over a whole table brought it to about 4 calls per table: the same CSV now takes about 29 seconds with no failures, and the model sees the full table as context. Retries wait for the provider's `retry-after` hint.

**Rules before the model.** Regex and checksum detectors run first and are passed to the model as evidence, so "this column is 100% valid card numbers" is a measured fact, not a guess from five samples.

**No raw personal data to the LLM provider.** Sample values are reduced to their shape before any LLM call ("Riya Sharma" → "Aaaa Aaaaaa", card numbers → "9999 9999 9999 9999", emails keep only the domain). Amounts and low-cardinality categories are sent as-is because they carry meaning but not identity. A live comparison showed no loss in classification or description quality.

**Rules set a floor the model can't go below.** When 80%+ of a column's values match a detector (email, phone, Aadhaar, PAN, Luhn-valid card), the column is at least that detector's sensitivity, and the catalog records who decided: `model`, `rule:<detector>`, or `model+rule:<detector>` when both agree. Rules that override a model must be precise: a live run caught a phone pattern that also matched ISO dates, fixed by counting digits instead of characters.

**Fail loudly per column.** One bad batch or an omitted column produces a flagged fallback for those columns only; the rest of the catalog still completes.

**Runs without external services.** With no `MONGODB_URI` the app keeps history in memory, so local development and tests never touch a shared database.

---

## Security

- CORS limited to the production frontend, its Vercel previews and localhost; no credentials mode
- MongoDB TLS certificates verified (certifi CA bundle); disabling it is an explicit, logged opt-out
- Server errors return a reference id; details stay in the server log
- Limits: 10 MB CSV, 500k-character DDL, 300 columns, 2,000-character chat messages
- Per-user rate limits on LLM routes (5 catalogs and 20 chat messages per minute)
- Chat sessions are scoped per user: one user cannot read or clear another's
- Optional "Sign in with Google" (Google Identity Services): the backend verifies the Google ID token against Google's public keys (signature, expiry, issued for this app's client ID, issued by Google) and keeps all data in MongoDB; no passwords are stored. Accounts get IDs (`google:<id>`) that the guest header can never carry, so knowing someone's user ID gives no access. On first sign-in the browser's guest catalogs move into the account. Guests still work unless `ALLOW_GUESTS=false`.

---

## Tech stack

**Backend:** Python 3.11, FastAPI, LangChain + Groq (`openai/gpt-oss-120b` by default), Pydantic, pandas, sqlglot, fastembed, NumPy, PyMongo
**Data:** MongoDB Atlas (catalogs, chat sessions, Vector Search)
**Frontend:** React 19, Vite, Tailwind CSS 4, React Router 7, Axios
**Testing:** pytest with a deterministic fake LLM and embedder

---

## Running locally

### Backend

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements-dev.txt
```

Create `backend/.env`:

```env
GROQ_API_KEY=your_groq_key
# Optional. Leave empty to run without a database.
MONGODB_URI=
ATLAS_VECTOR_SEARCH=false
# Optional. Defaults to openai/gpt-oss-120b
GROQ_MODEL=
```

```bash
uvicorn main:app --reload --port 8000
```

The embedding model (~130 MB) downloads on the first chat request and is cached after that.

### Frontend

```bash
cd frontend
npm install
echo VITE_API_URL=http://localhost:8000 > .env.local
npm run dev
```

### Tests

```bash
cd backend
python -m pytest
```

The suite covers parsing (multi-table, dialects, foreign keys, comments), PII pattern detection, the chain's step ordering and data flow, repair of rejected descriptions, partial-failure handling, retrieval ranking, memory summarisation and per-user isolation, and the API routes. The LLM and the embedder are replaced with deterministic fakes, so tests are fast, free and offline.

### Sign-in (optional)

1. In Google Cloud Console, create an OAuth client ID (APIs & Services → Credentials, type "Web application").
2. Under **Authorized JavaScript origins**, add every site that shows the button, e.g. `http://localhost:5173` and `https://ai-metadata-catalog.vercel.app`. No redirect URI or client secret is needed.
3. Set the same client ID in the backend (`GOOGLE_CLIENT_ID`) and the frontend (`VITE_GOOGLE_CLIENT_ID`, e.g. in `frontend/.env.local`). A client ID is public by design.

Without these variables the app runs in guest mode only. Google ID tokens last about an hour; after that the app returns to guest mode until the user signs in again.

### Atlas Vector Search (optional)

```bash
cd backend
python scripts/create_vector_index.py   # one time, needs MONGODB_URI
```

Then set `ATLAS_VECTOR_SEARCH=true`.

### Docker (full stack)

```bash
docker compose up --build
```

Starts the API, a local MongoDB (so test data never touches the production database) and the frontend on http://localhost:5173. Needs `backend/.env` with `GROQ_API_KEY`.

### CI

GitHub Actions runs the backend test suite and the frontend lint and build on every push and pull request.

---

## API

All endpoints except `/` require an `X-User-Id` header.

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Health check |
| `/upload/csv` | POST | Parse and profile a CSV file |
| `/upload/sql` | POST | Parse DDL: tables, columns, comments, foreign keys. Optional `dialect`. |
| `/generate-metadata` | POST | Run the chain; save the catalog; index it for search. Returns `catalog_id`. |
| `/chat` | POST | RAG answer with `sources` (retrieved columns and scores) and the rewritten `search_query` |
| `/chat/{session_id}` | DELETE | Clear a chat session |
| `/agent/sql` | POST | Ask the SQL agent a question about a connected database |
| `/catalogs/{id}/compliance` | GET | Privacy exposure report for a saved catalog (`?format=md` for Markdown) |
| `/catalogs/{id}` | GET | One saved catalog with columns and relationships |
| `/samples` | GET | List the bundled sample catalogs |
| `/samples/{name}/load` | POST | Copy a sample into the user's history and return it |
| `/compliance` | POST | Same report for an unsaved catalog |
| `/catalogs/{id}/export/{dbt\|openmetadata}` | GET | Export a saved catalog (`?service=&database=&schema=` set the OpenMetadata names) |
| `/export/{dbt\|openmetadata}` | POST | Same export for an unsaved catalog |
| `/connect/postgres` | POST | Read a live Postgres schema (read-only) into columns for `/generate-metadata` |
| `/connect/mysql` | POST | Same for MySQL/MariaDB; the schema defaults to the database in the URL |
| `/history` | GET | The user's saved catalogs |
| `/catalogs/{id}/review-queue` | GET | Columns ordered by review priority, with reasons |
| `/catalogs/{id}/review` | POST | Approve or correct a column; stored as a few-shot example |

---

## Project structure

```text
backend/
  main.py              FastAPI routes
  parser.py            CSV + SQL (sqlglot) parsing, foreign keys, dialect detection
  profiler.py          Column statistics and PII pattern detection
  pipeline.py          Classify → describe → verify → repair chain
  agent.py             Groq wiring, retries, RAG chat flow
  rag.py               Embeddings, vector search, catalog summary
  memory.py            Persistent, summarised chat memory
  privacy.py           Sample masking and rule-based sensitivity floor
  security.py          CORS origins, input limits, rate limits, safe errors
  mongo_client.py      Optional MongoDB access
  scripts/             Atlas vector index setup
  usage.py             Per-request token and latency tracking
  review.py            Review queue, steward decisions, few-shot retrieval of past decisions
  connectors/common.py    Shared connector safety: SSRF host check, password redaction
  connectors/postgres.py  Read-only live Postgres introspection, sampling and guarded query execution
  connectors/mysql.py     Read-only live MySQL/MariaDB introspection and sampling
  sqlguard.py          Structural checks on model-written SQL (sqlglot)
  exports.py           dbt schema.yml and OpenMetadata exports
  samples/             Precomputed sample catalogs (synthetic data)
  scripts/build_samples.py  Rebuild them with the eval key
  compliance.py        DPDP/GDPR exposure report (rules, no LLM)
  sql_agent.py         Tool-calling loop: run_sql, guard feedback, step trace
  tests/               pytest suite with fake LLM and embedder
eval/                  Labelled benchmark, labelling guide, harness, results
frontend/src/
  pages/               Upload, Catalog (with relationships panel), History
  components/          ChatPanel (source chips), ColumnCard (verification status), Table
  lib/api.js           API client (VITE_API_URL)
mcp_server/
  server.py            MCP tools over the catalog API
```

---

## Roadmap

- **Engineering:** MCP access for signed-in accounts (today the MCP server uses a guest workspace ID)
- **Evaluation:** repeated runs with mean and spread, a held-out table that shares column kinds with stored corrections
