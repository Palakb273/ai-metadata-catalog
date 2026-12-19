"""
FastAPI application — AI Metadata Catalog Assistant backend.
All routes for upload, metadata generation, chat, and history.
Uses MongoDB Atlas for storage and a simple UUID-based user identification.
"""

import logging
import os
import uuid

import usage
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

from parser import parse_csv, parse_sql
from agent import generate_column_metadata, chat_with_metadata, clear_chat_memory, index_catalog
from mongo_client import save_catalog_entry, get_user_history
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
    allow_headers=["Content-Type", "X-User-Id"],
)


# ── User ID Extraction ────────────────────────────────────────────────────────

def get_user_id(request: Request) -> str:
    """
    Extract the user_id from the X-User-Id header.
    The frontend generates a random UUID on first visit and stores it in localStorage.
    """
    return validate_user_id(request.headers.get("X-User-Id"))


# ── Request / Response Models ──────────────────────────────────────────────────

class SQLSchemaRequest(BaseModel):
    sql_text: str
    schema_name: Optional[str] = None
    dialect: Optional[str] = None  # postgres, mysql, snowflake, ... ; auto-detected if omitted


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
            metadata = await generate_column_metadata(body.columns)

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


# ── Error Handlers ─────────────────────────────────────────────────────────────

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.detail},
    )
