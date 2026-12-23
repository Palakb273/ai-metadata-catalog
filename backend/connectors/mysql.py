"""
Live MySQL / MariaDB connector.

Same contract and safety rules as the Postgres connector: read-only transaction,
per-statement time limit, capped samples and tables, DSN never stored, passwords
redacted from errors, private hosts refused.

In MySQL a "schema" is a database, so the schema defaults to the database named
at the end of the connection string (mysql://<user>@<host>:3306/<database>).
"""
from urllib.parse import unquote, urlparse

import pandas as pd

from connectors.common import ConnectorError, redact, sample_column
from connectors.common import check_host as check_host_for

MAX_TABLES = 30
DEFAULT_SAMPLE_ROWS = 200
MAX_SAMPLE_ROWS = 1000
STATEMENT_TIMEOUT_MS = 5000
CONNECT_TIMEOUT_S = 8

_MYSQL_TYPES = [
    ("Boolean", ("tinyint(1)", "bool")),
    ("Integer", ("int",)),  # tinyint, smallint, mediumint, int, bigint
    ("Float", ("decimal", "numeric", "float", "double", "real")),
    ("DateTime", ("date", "time", "year")),
    ("JSON", ("json",)),
    ("String", ("char", "text", "enum", "set", "binary", "blob")),
]

INTROSPECT_SQL = """
SELECT c.TABLE_NAME, c.COLUMN_NAME, c.COLUMN_TYPE, c.COLUMN_COMMENT
FROM information_schema.COLUMNS c
JOIN information_schema.TABLES t
  ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME AND t.TABLE_TYPE = 'BASE TABLE'
WHERE c.TABLE_SCHEMA = %s
ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION
"""

FK_SQL = """
SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
FROM information_schema.KEY_COLUMN_USAGE
WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
"""


def _type_label(column_type: str) -> str:
    t = column_type.lower()
    for label, words in _MYSQL_TYPES:
        if any(w in t for w in words):
            return label
    return column_type


def _quote(name: str) -> str:
    """Quote an identifier read from information_schema (backticks doubled)."""
    return "`" + name.replace("`", "``") + "`"


def check_host(dsn: str) -> None:
    check_host_for(dsn, ("mysql", "mariadb"), 3306, "mysql://")


def _connect(dsn: str):
    import pymysql

    check_host(dsn)
    p = urlparse(dsn)
    try:
        return pymysql.connect(
            host=p.hostname, port=p.port or 3306,
            user=unquote(p.username or ""), password=unquote(p.password or ""),
            database=(p.path or "/").lstrip("/") or None,
            connect_timeout=CONNECT_TIMEOUT_S, read_timeout=30, charset="utf8mb4", autocommit=False,
        )
    except (pymysql.Error, RuntimeError) as e:
        # RuntimeError: PyMySQL raises it for auth plugins it can't run (e.g. no cryptography package).
        raise ConnectorError(f"Could not connect: {redact(str(e), dsn)}")


def _read_only(cur) -> None:
    cur.execute("SET SESSION TRANSACTION READ ONLY")
    cur.execute("START TRANSACTION READ ONLY")
    try:
        cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {STATEMENT_TIMEOUT_MS}")  # MySQL 5.7.8+
    except Exception:
        cur.execute(f"SET SESSION max_statement_time = {STATEMENT_TIMEOUT_MS / 1000}")  # MariaDB


def introspect(dsn: str, schema: str = "", tables: list[str] | None = None,
               sample_rows: int = DEFAULT_SAMPLE_ROWS) -> dict:
    """Read structure + samples from a live MySQL database. Never writes."""
    import pymysql

    schema = schema or (urlparse(dsn).path or "/").lstrip("/")
    if not schema:
        raise ConnectorError("Name the database at the end of the connection string (.../dbname)")
    sample_rows = max(1, min(sample_rows, MAX_SAMPLE_ROWS))
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            _read_only(cur)
            cur.execute(INTROSPECT_SQL, (schema,))
            rows = cur.fetchall()
            cur.execute(FK_SQL, (schema,))
            fks = [dict(zip(("from_table", "from_column", "to_table", "to_column"), r)) for r in cur.fetchall()]

            by_table: dict[str, list] = {}
            for table, column, column_type, comment in rows:
                by_table.setdefault(table, []).append((column, column_type, comment or None))
            if not by_table:
                raise ConnectorError(f"No tables found in database '{schema}'")
            if tables:
                unknown = set(tables) - set(by_table)
                if unknown:
                    raise ConnectorError(f"Unknown tables: {', '.join(sorted(unknown))}")
                by_table = {t: by_table[t] for t in tables}
            if len(by_table) > MAX_TABLES:
                raise ConnectorError(f"Database has {len(by_table)} tables; pick at most {MAX_TABLES}")

            columns = []
            multi = len(by_table) > 1
            for table, cols in by_table.items():
                names = [c[0] for c in cols]
                # Names come from information_schema and are quoted; the limit is an int.
                cur.execute(f"SELECT {', '.join(_quote(n) for n in names)} FROM {_quote(schema)}.{_quote(table)} "
                            f"LIMIT {int(sample_rows)}")
                df = pd.DataFrame(cur.fetchall(), columns=names)
                for name, column_type, comment in cols:
                    columns.append(sample_column(table, name, df[name], column_type, comment,
                                                 _type_label(column_type), multi, "mysql"))
            conn.rollback()
    except ConnectorError:
        raise
    except pymysql.Error as e:
        raise ConnectorError(f"Database error: {redact(str(e), dsn)}")
    finally:
        conn.close()

    names = list(by_table)
    return {
        "schema_name": names[0] if not multi else f"{schema} ({len(names)} tables)",
        "columns": columns,
        "tables": names,
        "relationships": [r for r in fks if r["from_table"] in by_table],
        "source": "mysql",
    }


def database_name(dsn: str, schema: str = "") -> str:
    """The database queries run in: an explicit schema, else the one in the URL."""
    return schema or (urlparse(dsn).path or "/").lstrip("/")


def run_query(dsn: str, query: str, schema: str = "", max_rows: int = 100) -> dict:
    """
    Run one already-guarded SELECT with the same protections as introspect():
    host check, read-only transaction, statement time limit, row cap. The default
    database is pinned so unqualified names resolve inside the catalogued database.
    """
    import pymysql

    database = database_name(dsn, schema)
    if not database:
        raise ConnectorError("Name the database at the end of the connection string (.../dbname)")
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            _read_only(cur)
            conn.select_db(database)
            cur.execute(query)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(max_rows)
            conn.rollback()
    except pymysql.Error as e:
        # Shown to the model so it can fix the query (e.g. a misspelled column).
        raise ConnectorError(f"Database error: {redact(str(e), dsn)}")
    finally:
        conn.close()
    safe = [[v if isinstance(v, (int, float, bool)) or v is None else str(v) for v in r] for r in rows]
    return {"columns": columns, "rows": safe}
