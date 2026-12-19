"""
Live PostgreSQL connector.

Reads table structure from the system catalog and a bounded sample of rows
from each table, then returns the same column format as the CSV and SQL
parsers, so the rest of the pipeline is unchanged.

Safety, because this connects to a customer's database:
  * every query runs in a READ ONLY transaction with a statement timeout;
  * row samples are capped (LIMIT) and tables are capped per request;
  * the connection string is used once and never stored or logged, and
    passwords are redacted from any error text;
  * hosts that resolve to private, loopback or link-local addresses are
    refused (SSRF protection) unless ALLOW_PRIVATE_DB_HOSTS=true for local dev.
"""

import ipaddress
import os
import re
import socket
from urllib.parse import urlparse

import pandas as pd

from profiler import profile_series

MAX_TABLES = 30
DEFAULT_SAMPLE_ROWS = 200
MAX_SAMPLE_ROWS = 1000
STATEMENT_TIMEOUT_MS = 5000
CONNECT_TIMEOUT_S = 8

_PG_TYPES = [
    ("Integer", ("int", "serial")),
    ("Float", ("numeric", "decimal", "real", "double", "money")),
    ("Boolean", ("bool",)),
    ("DateTime", ("date", "time")),
    ("UUID", ("uuid",)),
    ("JSON", ("json",)),
    ("String", ("char", "text", "citext", "inet", "cidr")),
]


class ConnectorError(ValueError):
    """A problem the user can fix (bad DSN, blocked host, unknown schema). Message is safe to show."""


def redact(text: str, dsn: str) -> str:
    """Remove the password (and the whole DSN) from error text."""
    parsed = urlparse(dsn)
    for secret in filter(None, [dsn, parsed.password]):
        text = text.replace(secret, "***")
    return re.sub(r"password=\S+", "password=***", text)


def _type_label(pg_type: str) -> str:
    t = pg_type.lower()
    for label, words in _PG_TYPES:
        if any(w in t for w in words):
            return label
    return pg_type


def check_host(dsn: str) -> None:
    """Refuse DSNs that point at private/internal addresses (SSRF protection)."""
    parsed = urlparse(dsn)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise ConnectorError("Use a postgresql:// connection string")
    if not parsed.hostname:
        raise ConnectorError("The connection string has no host")
    if os.getenv("ALLOW_PRIVATE_DB_HOSTS", "").lower() == "true":
        return
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 5432)
    except socket.gaierror:
        raise ConnectorError(f"Could not resolve host {parsed.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ConnectorError("Connections to private or internal network addresses are not allowed")


INTROSPECT_SQL = """
SELECT c.table_name, c.column_name, c.data_type, c.udt_name,
       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) AS comment
FROM information_schema.columns c
JOIN information_schema.tables t
  ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
WHERE c.table_schema = %(schema)s
ORDER BY c.table_name, c.ordinal_position
"""

FK_SQL = """
SELECT tc.table_name AS from_table, kcu.column_name AS from_column,
       ccu.table_name AS to_table, ccu.column_name AS to_column
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
JOIN information_schema.constraint_column_usage ccu
  ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema
WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %(schema)s
"""


def introspect(dsn: str, schema: str = "public", tables: list[str] | None = None,
               sample_rows: int = DEFAULT_SAMPLE_ROWS) -> dict:
    """Read structure + samples from a live Postgres database. Never writes."""
    import psycopg
    from psycopg import sql

    check_host(dsn)
    sample_rows = max(1, min(sample_rows, MAX_SAMPLE_ROWS))
    try:
        conn = psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S, autocommit=False)
    except psycopg.Error as e:
        raise ConnectorError(f"Could not connect: {redact(str(e).strip(), dsn)}")

    try:
        with conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                cur.execute(INTROSPECT_SQL, {"schema": schema})
                rows = cur.fetchall()
                cur.execute(FK_SQL, {"schema": schema})
                fks = [dict(zip(("from_table", "from_column", "to_table", "to_column"), r)) for r in cur.fetchall()]

                by_table: dict[str, list] = {}
                for table, column, data_type, udt, comment in rows:
                    by_table.setdefault(table, []).append((column, data_type if data_type != "USER-DEFINED" else udt, comment))
                if not by_table:
                    raise ConnectorError(f"No tables found in schema '{schema}'")
                if tables:
                    unknown = set(tables) - set(by_table)
                    if unknown:
                        raise ConnectorError(f"Unknown tables: {', '.join(sorted(unknown))}")
                    by_table = {t: by_table[t] for t in tables}
                if len(by_table) > MAX_TABLES:
                    raise ConnectorError(f"Schema has {len(by_table)} tables; pick at most {MAX_TABLES}")

                columns = []
                multi = len(by_table) > 1
                for table, cols in by_table.items():
                    names = [c[0] for c in cols]
                    query = sql.SQL("SELECT {} FROM {}.{} LIMIT {}").format(
                        sql.SQL(", ").join(sql.Identifier(n) for n in names),
                        sql.Identifier(schema), sql.Identifier(table), sql.Literal(sample_rows))
                    cur.execute(query)
                    df = pd.DataFrame(cur.fetchall(), columns=names)
                    for name, pg_type, comment in cols:
                        series = df[name]
                        samples = [v if isinstance(v, (int, float, bool)) else str(v)
                                   for v in series.dropna().head(5).tolist()]
                        profile = profile_series(series.astype(object) if series.dtype == object else series)
                        profile["declared_type"] = pg_type
                        if comment:
                            profile["comment"] = comment
                        columns.append({
                            "column_name": f"{table}.{name}" if multi else name,
                            "table": table,
                            "inferred_type": _type_label(pg_type),
                            "sample_values": samples,
                            "profile": profile,
                        })
    except ConnectorError:
        raise
    except psycopg.Error as e:
        raise ConnectorError(f"Database error: {redact(str(e).strip(), dsn)}")
    finally:
        conn.close()

    names = list(by_table)
    return {
        "schema_name": names[0] if not multi else f"{schema} ({len(names)} tables)",
        "columns": columns,
        "tables": names,
        "relationships": [r for r in fks if r["from_table"] in by_table],
        "source": "postgres",
    }


def run_query(dsn: str, query: str, schema: str = "public", max_rows: int = 100) -> dict:
    """
    Run one already-guarded SELECT. Same protections as introspect(): host check,
    read-only transaction, statement timeout, row cap. search_path is pinned to
    the catalog's schema so unqualified names can't resolve somewhere else.
    """
    import psycopg
    from psycopg import sql

    check_host(dsn)
    try:
        conn = psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S, autocommit=False)
    except psycopg.Error as e:
        raise ConnectorError(f"Could not connect: {redact(str(e).strip(), dsn)}")
    try:
        with conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
                cur.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
                cur.execute(query)
                columns = [d.name for d in cur.description or []]
                rows = cur.fetchmany(max_rows)
    except psycopg.Error as e:
        # Shown to the model so it can fix the query (e.g. a misspelled column).
        raise ConnectorError(f"Database error: {redact(str(e).strip().splitlines()[0], dsn)}")
    finally:
        conn.close()
    safe = [[v if isinstance(v, (int, float, bool)) or v is None else str(v) for v in r] for r in rows]
    return {"columns": columns, "rows": safe}
