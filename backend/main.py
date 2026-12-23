"""
FastAPI application — AI Metadata Catalog Assistant backend.
All routes for upload, metadata generation, chat, and history.
Uses MongoDB Atlas for storage and a simple UUID-based user identification.
"""
import copy
import json
import logging
import os
import uuid
from pathlib import Path

import usage
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from fastapi.responses import PlainTextResponse
from dotenv import load_dotenv

load_dotenv()

from parser import parse_csv, parse_sql
from agent import generate_column_metadata, chat_with_metadata, clear_chat_memory, index_catalog
from agent import llm as agent_llm
import review
import sql_agent
import auth
import compliance
import exports
from connectors import postgres, mysql
from fastapi.concurrency import run_in_threadpool
from mongo_client import (add_review_example, get_catalog, get_user_history, mongo_enabled, reassign_user,
                          replace_catalog_column, save_catalog_entry)
from security import (MAX_CHAT_CHARS, MAX_COLUMNS, MAX_CSV_BYTES, MAX_SQL_CHARS,
                      origin_regex, rate_limit, server_error, validate_user_id)

# ── App Setup ──────────────────────────────────────────────────────────────────

app = FastAPI(
    title="AI Metadata Catalog Assistant",
    description="Analyze datasets and generate AI-powered metadata catalogs",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=origin_regex(),
    allow_credentials=False,  # auth is a header, not cookies
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "X-User-Id", "Authorization"],
)


# ── User ID Extraction ────────────────────────────────────────────────────────

get_user_id = auth.get_user_id  # signed-in (Google ID token) or guest workspace ID


# ── Request / Response Models ──────────────────────────────────────────────────

class SQLSchemaRequest(BaseModel):
    sql_text: str
    schema_name: Optional[str] = None
    dialect: Optional[str] = None  # postgres, mysql, snowflake, ... ; auto-detected if omitted


class PostgresConnectRequest(BaseModel):
    dsn: str                      # used for this request only; never stored or logged
    db_schema: str = "public"
    tables: Optional[list[str]] = None
    sample_rows: int = 200


class AgentQueryRequest(BaseModel):
    question: str
    dsn: str                      # used for this request only; never stored or logged
    db_schema: str = "public"
    catalog_id: Optional[str] = None
    metadata: list = []
    relationships: list = []


class GenerateMetadataRequest(BaseModel):
    schema_name: str
    columns: list
    relationships: list = []


class ChatRequest(BaseModel):
    message: str
    metadata: list
    session_id: Optional[str] = None
    catalog_id: Optional[str] = None  # enables Atlas Vector Search for saved catalogs


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    return {"message": "AI Metadata Catalog Assistant API", "status": "running"}


@app.post("/upload/csv")
async def upload_csv(
    request: Request,
    file: UploadFile = File(...),
    schema_name: Optional[str] = Form(None),
):
    """
    Upload a CSV file and parse column information.
    Returns structured JSON with column names, inferred types, and sample values.
    """
    get_user_id(request)  # Validate user_id is present

    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only CSV files are supported")

    content = await file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise HTTPException(status_code=413, detail="CSV is larger than 10 MB")
    try:
        result = parse_csv(content, file.filename)

        if schema_name:
            result["schema_name"] = schema_name

        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("CSV processing", e)


@app.post("/upload/sql")
async def upload_sql(
    request: Request,
    body: SQLSchemaRequest,
):
    """
    Parse a raw SQL CREATE TABLE statement.
    Returns structured JSON with column names and declared types.
    """
    get_user_id(request)  # Validate user_id is present
    if len(body.sql_text) > MAX_SQL_CHARS:
        raise HTTPException(status_code=413, detail="SQL text is too long")

    try:
        result = parse_sql(body.sql_text, body.dialect)

        if body.schema_name:
            result["schema_name"] = body.schema_name

        return result
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("SQL parsing", e)


@app.post("/connect/postgres")
async def connect_postgres(request: Request, body: PostgresConnectRequest):
    """
    Read a live Postgres schema (read-only) and return columns in the same
    shape as the CSV/SQL upload routes, ready for /generate-metadata.
    """
    user_id = get_user_id(request)
    rate_limit(user_id, "connect")
    try:
        # psycopg is blocking; keep it off the event loop.
        return await run_in_threadpool(postgres.introspect, body.dsn, body.db_schema, body.tables, body.sample_rows)
    except postgres.ConnectorError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("Database connection", e)


@app.post("/connect/mysql")
async def connect_mysql(request: Request, body: PostgresConnectRequest):
    """Same as /connect/postgres for MySQL/MariaDB. db_schema defaults to the DSN's database."""
    user_id = get_user_id(request)
    rate_limit(user_id, "connect")
    schema = "" if body.db_schema == "public" else body.db_schema
    try:
        return await run_in_threadpool(mysql.introspect, body.dsn, schema, body.tables, body.sample_rows)
    except mysql.ConnectorError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("Database connection", e)


@app.post("/generate-metadata")
async def generate_metadata(
    request: Request,
    body: GenerateMetadataRequest,
):
    """
    Generate AI-powered metadata for parsed schema columns.
    Saves the result to MongoDB under the user's UUID.
    """
    user_id = get_user_id(request)

    if len(body.columns) > MAX_COLUMNS:
        raise HTTPException(status_code=413, detail=f"At most {MAX_COLUMNS} columns per catalog")
    rate_limit(user_id, "generate")
    if not body.columns:
        raise HTTPException(status_code=400, detail="No columns provided")

    try:
        # Generate metadata using the LLM agent
        with usage.track() as llm_usage:
            metadata = await generate_column_metadata(body.columns, user_id)

        # Save to MongoDB
        try:
            saved = save_catalog_entry(
                user_id=user_id,
                schema_name=body.schema_name,
                raw_schema=body.columns,
                metadata=metadata,
                relationships=body.relationships,
            )
            if saved:
                index_catalog(saved["id"], user_id, metadata)
        except Exception as db_error:
            # Log but don't fail — metadata was still generated
            logging.getLogger("api").warning("Failed to save catalog: %s", db_error)
            saved = None

        return {
            "schema_name": body.schema_name,
            "metadata": metadata,
            "relationships": body.relationships,
            "catalog_id": saved["id"] if saved else None,
            "usage": llm_usage.as_dict(),
            "saved": saved is not None,
        }
    except Exception as e:
        raise server_error("Metadata generation", e)


@app.post("/chat")
async def chat(
    request: Request,
    body: ChatRequest,
):
    """
    Chat with the AI about the dataset metadata.
    Uses conversation memory for multi-turn interactions.
    """
    user_id = get_user_id(request)

    if len(body.message) > MAX_CHAT_CHARS:
        raise HTTPException(status_code=413, detail="Message is too long")
    rate_limit(user_id, "chat")
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    session_id = body.session_id or str(uuid.uuid4())

    try:
        result = await chat_with_metadata(
            message=body.message,
            metadata=body.metadata,
            session_id=session_id,
            user_id=user_id,
            catalog_id=body.catalog_id,
        )
        return {**result, "session_id": session_id}
    except Exception as e:
        raise server_error("Chat", e)


@app.delete("/chat/{session_id}")
async def clear_chat(
    session_id: str,
    request: Request,
):
    """Clear chat memory for a specific session."""
    clear_chat_memory(session_id, get_user_id(request))
    return {"message": "Chat memory cleared"}


@app.get("/history")
async def history(request: Request):
    """
    Retrieve all previously analyzed schemas for the user identified by X-User-Id.
    """
    user_id = get_user_id(request)

    try:
        entries = get_user_history(user_id)
        return {"entries": entries}
    except Exception as e:
        raise server_error("History", e)


# ── Review loop ────────────────────────────────────────────────────────────────

def _own_catalog(user_id: str, catalog_id: str) -> dict:
    if not mongo_enabled():
        raise HTTPException(status_code=503, detail="Reviews need a database (set MONGODB_URI)")
    catalog = get_catalog(user_id, catalog_id)
    if catalog is None:
        raise HTTPException(status_code=404, detail="Catalog not found")
    return catalog


@app.post("/agent/sql")
async def agent_sql(request: Request, body: AgentQueryRequest):
    """
    Answer a question about a connected database. The model writes SQL, the
    guard checks it against the catalog's sensitivity tags, and it runs read-only.
    """
    user_id = get_user_id(request)
    rate_limit(user_id, "agent")
    question = body.question.strip()
    if not question or len(question) > MAX_CHAT_CHARS:
        raise HTTPException(status_code=400, detail="Ask a question (up to %d characters)" % MAX_CHAT_CHARS)
    metadata, relationships = body.metadata, body.relationships
    # A saved catalog is the source of truth for sensitivity tags, including reviewer corrections.
    if body.catalog_id and mongo_enabled():
        saved = get_catalog(user_id, body.catalog_id)
        if saved is None:
            raise HTTPException(status_code=404, detail="Catalog not found")
        metadata, relationships = saved["metadata"], saved.get("relationships", [])
    # The connection string decides the engine: SQL dialect, connector and schema pinning.
    if body.dsn.startswith(("mysql://", "mariadb://")):
        connector, dialect = mysql, "mysql"
        schema = mysql.database_name(body.dsn, "" if body.db_schema == "public" else body.db_schema)
    else:
        connector, dialect, schema = postgres, "postgres", body.db_schema
    try:
        connector.check_host(body.dsn)
    except connector.ConnectorError as e:
        raise HTTPException(status_code=400, detail=str(e))

    async def execute(sql: str) -> dict:
        # Database drivers block; keep them off the event loop.
        return await run_in_threadpool(connector.run_query, body.dsn, sql, schema)

    try:
        with usage.track() as u:
            result = await sql_agent.answer(question, metadata, relationships, execute, agent_llm,
                                            dialect=dialect, schema=schema)
        return {**result, "usage": u.as_dict()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise server_error("SQL agent", e)


@app.get("/catalogs/{catalog_id}")
async def read_catalog(catalog_id: str, request: Request):
    """One saved catalog with its columns and relationships."""
    return _own_catalog(get_user_id(request), catalog_id)


@app.get("/catalogs/{catalog_id}/review-queue")
async def get_review_queue(catalog_id: str, request: Request):
    """Columns ordered by how likely they are to need a human decision."""
    catalog = _own_catalog(get_user_id(request), catalog_id)
    return {"catalog_id": catalog_id, "items": review.review_queue(catalog["metadata"])}


@app.post("/catalogs/{catalog_id}/review")
async def review_column(catalog_id: str, body: review.ReviewRequest, request: Request):
    """Approve or correct one column; the decision also becomes a few-shot example."""
    user_id = get_user_id(request)
    catalog = _own_catalog(user_id, catalog_id)
    col = next((c for c in catalog["metadata"] if c["column_name"] == body.column_name), None)
    if col is None:
        raise HTTPException(status_code=404, detail="Column not found in this catalog")
    try:
        updated = review.apply_review(col, body)
        replace_catalog_column(user_id, catalog_id, updated)
        add_review_example(review.make_example(user_id, updated))
        metadata = [updated if c["column_name"] == body.column_name else c for c in catalog["metadata"]]
        index_catalog(catalog_id, user_id, metadata)  # keep chat retrieval in step with the edit
    except Exception as e:
        raise server_error("Review", e)
    return {"column": updated}


class ComplianceRequest(BaseModel):
    metadata: list[dict] = Field(..., max_length=2000)
    schema_name: str = ""


def _compliance_response(metadata: list[dict], schema_name: str, fmt: str):
    report = compliance.build_report(metadata, schema_name)
    if fmt == "md":
        title = f"Privacy exposure report: {schema_name}" if schema_name else "Privacy exposure report"
        return PlainTextResponse(compliance.to_markdown(report, title), media_type="text/markdown")
    return report


@app.get("/catalogs/{catalog_id}/compliance")
async def catalog_compliance(catalog_id: str, request: Request, format: str = "json"):
    """DPDP/GDPR exposure report for a saved catalog. format=md returns Markdown."""
    catalog = _own_catalog(get_user_id(request), catalog_id)
    return _compliance_response(catalog["metadata"], catalog.get("schema_name", ""), format)


@app.post("/compliance")
async def compliance_report(body: ComplianceRequest, request: Request, format: str = "json"):
    """Same report for a catalog that was never saved (no database configured)."""
    get_user_id(request)
    return _compliance_response(body.metadata, body.schema_name, format)


EXPORT_FORMATS = ("dbt", "openmetadata")


class ExportRequest(BaseModel):
    metadata: list[dict] = Field(..., max_length=2000)
    schema_name: str = ""


def _export_response(fmt: str, metadata: list[dict], schema_name: str, request: Request):
    if fmt == "dbt":
        return PlainTextResponse(exports.to_dbt(metadata, schema_name), media_type="application/yaml")
    if fmt == "openmetadata":
        q = request.query_params
        return exports.to_openmetadata(metadata, q.get("service", "my_service"),
                                       q.get("database", "my_database"), q.get("schema", schema_name or "public"))
    raise HTTPException(status_code=400, detail=f"Unknown format; use one of {', '.join(EXPORT_FORMATS)}")


@app.get("/catalogs/{catalog_id}/export/{fmt}")
async def export_catalog(catalog_id: str, fmt: str, request: Request):
    """Export a saved catalog as dbt schema.yml or OpenMetadata table patches."""
    catalog = _own_catalog(get_user_id(request), catalog_id)
    return _export_response(fmt, catalog["metadata"], catalog.get("schema_name", ""), request)


@app.post("/export/{fmt}")
async def export_unsaved(fmt: str, body: ExportRequest, request: Request):
    get_user_id(request)
    return _export_response(fmt, body.metadata, body.schema_name, request)


# ── Accounts ───────────────────────────────────────────────────────────────────

class ClaimRequest(BaseModel):
    guest_id: str


@app.get("/me")
async def me(request: Request):
    user_id = get_user_id(request)
    return {"user_id": user_id, "signed_in": auth.is_signed_in(user_id)}


@app.post("/auth/claim")
async def claim_guest_workspace(body: ClaimRequest, request: Request):
    """
    After signing in, move the browser's guest catalogs, chats and reviews into the account.
    Knowing a guest ID already gives full access to that workspace, so claiming it grants nothing new.
    """
    user_id = get_user_id(request)
    if not auth.is_signed_in(user_id):
        raise HTTPException(status_code=401, detail="Sign in first")
    guest_id = validate_user_id(body.guest_id)
    try:
        moved = reassign_user(guest_id, user_id)
    except Exception as e:
        raise server_error("Claim", e)
    return {"moved": moved}


# ── Sample catalogs ────────────────────────────────────────────────────────────
# Precomputed by scripts/build_samples.py on synthetic data, so "Try a sample"
# costs no LLM quota and works even when the provider is rate-limited.

SAMPLES_DIR = Path(__file__).parent / "samples"
SAMPLES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(SAMPLES_DIR.glob("*.json"))}


@app.get("/samples")
async def list_samples():
    return {"samples": [{
        "name": name, "title": s["title"], "summary": s["summary"], "columns": len(s["metadata"]),
        "tables": sorted({c["table"] for c in s["metadata"]}),
    } for name, s in sorted(SAMPLES.items(), key=lambda kv: -len(kv[1]["metadata"]))]}  # richest first


@app.post("/samples/{name}/load")
async def load_sample(name: str, request: Request):
    """Copy a sample into the user's own history, so review, reports and chat work on it."""
    user_id = get_user_id(request)
    rate_limit(user_id, "sample")
    sample = SAMPLES.get(name)
    if sample is None:
        raise HTTPException(status_code=404, detail="Unknown sample")
    metadata = copy.deepcopy(sample["metadata"])
    catalog_id = None
    try:
        saved = save_catalog_entry(user_id=user_id, schema_name=sample["schema_name"], raw_schema=[],
                                   metadata=metadata, relationships=sample["relationships"])
        if saved:
            catalog_id = saved["id"]
            index_catalog(catalog_id, user_id, metadata)
    except Exception as e:
        logging.getLogger("api").warning("Failed to save sample catalog: %s", e)
    return {"catalog_id": catalog_id, "schema_name": sample["schema_name"], "metadata": metadata,
            "relationships": sample["relationships"]}


# ── Error Handlers ─────────────────────────────────────────────────────────────

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.detail},
    )
