"""
CSV and SQL schema parsing logic.

CSV: pandas reads the file; every column gets an inferred type, sample
values and a statistical profile (see profiler.py).

SQL: sqlglot parses real DDL — any number of CREATE TABLE statements, in
Postgres, MySQL, Snowflake, BigQuery, etc. — and extracts columns, types,
column comments and foreign-key relationships.
"""

import io
import pandas as pd
import sqlglot
from sqlglot import exp

from profiler import profile_series


# ── CSV ────────────────────────────────────────────────────────────────────────

def infer_dtype_label(series: pd.Series) -> str:
    """Map pandas dtype to a human-readable type label."""
    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return "Boolean"
    if pd.api.types.is_integer_dtype(dtype):
        return "Integer"
    if pd.api.types.is_float_dtype(dtype):
        return "Float"
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return "DateTime"
    if dtype == object:
        sample = series.dropna().head(5)
        try:
            pd.to_datetime(sample)
            return "DateTime"
        except (ValueError, TypeError):
            pass
        unique_vals = set(sample.astype(str).str.lower())
        if unique_vals.issubset({"true", "false", "yes", "no", "0", "1", "t", "f"}):
            return "Boolean"
    return "String"


def parse_csv(file_content: bytes, filename: str = "uploaded.csv") -> dict:
    try:
        df = pd.read_csv(io.BytesIO(file_content))
    except Exception as e:
        raise ValueError(f"Failed to parse CSV: {str(e)}")

    if df.empty:
        raise ValueError("CSV file is empty")

    columns = []
    for col in df.columns:
        sample_values = df[col].dropna().head(5).tolist()
        sample_values = [
            str(v) if not isinstance(v, (int, float, bool)) else v
            for v in sample_values
        ]
        columns.append({
            "column_name": str(col).strip(),
            "inferred_type": infer_dtype_label(df[col]),
            "sample_values": sample_values,
            "profile": profile_series(df[col]),
        })

    schema_name = filename.rsplit(".", 1)[0] if "." in filename else filename
    return {"schema_name": schema_name, "columns": columns, "tables": [schema_name], "relationships": []}


# ── SQL ────────────────────────────────────────────────────────────────────────

DIALECTS = [None, "postgres", "mysql", "snowflake", "bigquery", "tsql"]

_TYPE_GROUPS = [
    ("Integer", exp.DataType.INTEGER_TYPES | {
        exp.DataType.Type.SERIAL, exp.DataType.Type.BIGSERIAL, exp.DataType.Type.SMALLSERIAL}),
    ("Float", exp.DataType.REAL_TYPES),
    ("DateTime", exp.DataType.TEMPORAL_TYPES),
    ("String", exp.DataType.TEXT_TYPES),
]


def _type_label(dtype: exp.DataType | None) -> str:
    if dtype is None:
        return "Unknown"
    t = dtype.this
    if t == exp.DataType.Type.BOOLEAN:
        return "Boolean"
    if t == exp.DataType.Type.UUID:
        return "UUID"
    if t in (exp.DataType.Type.JSON, exp.DataType.Type.JSONB):
        return "JSON"
    for label, group in _TYPE_GROUPS:
        if t in group:
            return label
    if t == exp.DataType.Type.USERDEFINED:
        # Vendor types a dialect doesn't know (e.g. SERIAL under generic SQL).
        name = str(dtype.args.get("kind") or "").upper()
        for label, words in _KEYWORD_FALLBACK:
            if any(w in name for w in words):
                return label
        return name or "Unknown"
    return dtype.sql()


_KEYWORD_FALLBACK = [
    ("Integer", ("SERIAL", "INT")),
    ("Float", ("NUMBER", "MONEY", "DEC")),
    ("DateTime", ("DATE", "TIME")),
    ("String", ("CHAR", "TEXT", "STRING")),
]


def _parse_statements(sql_text: str, dialect: str | None):
    """
    Try the requested dialect, else each known dialect in turn.

    sqlglot doesn't always raise on syntax it doesn't know: it may fall back
    to an opaque exp.Command. So a dialect only "wins" if it yields at least
    one CREATE statement and no Command fallbacks.
    """
    candidates = [dialect] if dialect else DIALECTS
    last_error = "no dialect produced CREATE TABLE statements"
    for d in candidates:
        try:
            statements = [s for s in sqlglot.parse(sql_text, read=d) if s is not None]
        except sqlglot.errors.ParseError as e:
            last_error = e
            continue
        if any(isinstance(s, exp.Create) for s in statements) and not any(
            isinstance(s, exp.Command) for s in statements
        ):
            return statements
    raise ValueError(f"Could not parse SQL: {last_error}")


def split_statements(sql_text: str) -> list[str]:
    """Split on ';' outside quotes/comments, so each statement can use its own dialect."""
    out, buf, quote, i = [], [], None, 0
    while i < len(sql_text):
        ch = sql_text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
            buf.append(ch)
        elif sql_text.startswith("--", i):
            end = sql_text.find("\n", i)
            i = len(sql_text) if end == -1 else end
            continue
        elif ch == ";":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


def parse_sql(sql_text: str, dialect: str | None = None) -> dict:
    """
    Parse one or more CREATE TABLE statements.

    Returns schema_name, a flat column list (prefixed "table.column" when
    there is more than one table), the table names, and FK relationships.
    """
    if not sql_text or not sql_text.strip():
        raise ValueError("SQL schema text is empty")

    statements = []
    for stmt in split_statements(sql_text):
        statements.extend(_parse_statements(stmt, dialect))
    creates = [s for s in statements if isinstance(s, exp.Create) and s.kind == "TABLE"]
    if not creates:
        raise ValueError("No CREATE TABLE statements found in the SQL schema")

    tables, raw_columns, relationships = [], [], []

    for create in creates:
        schema = create.this  # exp.Schema: table + column defs + constraints
        table = schema.this.name
        tables.append(table)

        # Named constraints ("CONSTRAINT fk FOREIGN KEY ...") wrap the real node.
        items = []
        for e in schema.expressions:
            items.extend(e.expressions if isinstance(e, exp.Constraint) else [e])

        for col in items:
            if isinstance(col, exp.ColumnDef):
                comment, flags = None, []
                for c in col.constraints:
                    kind = c.kind
                    if isinstance(kind, exp.CommentColumnConstraint):
                        comment = kind.this.name
                    elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
                        flags.append("primary_key")
                    elif isinstance(kind, exp.NotNullColumnConstraint):
                        flags.append("not_null")
                    elif isinstance(kind, exp.UniqueColumnConstraint):
                        flags.append("unique")
                    elif isinstance(kind, exp.Reference):
                        ref_schema = kind.this
                        to_cols = [e.name for e in ref_schema.expressions] or ["id"]
                        relationships.append({
                            "from_table": table, "from_column": col.name,
                            "to_table": ref_schema.this.name, "to_column": to_cols[0],
                        })
                raw_columns.append({
                    "table": table,
                    "name": col.name,
                    "inferred_type": _type_label(col.args.get("kind")),
                    "declared_type": col.args["kind"].sql() if col.args.get("kind") else None,
                    "comment": comment,
                    "constraints": flags,
                })
            elif isinstance(col, exp.ForeignKey):
                ref = col.args.get("reference")
                if ref is None:
                    continue
                ref_schema = ref.this
                to_cols = [e.name for e in ref_schema.expressions]
                for i, from_col in enumerate(e.name for e in col.expressions):
                    relationships.append({
                        "from_table": table, "from_column": from_col,
                        "to_table": ref_schema.this.name,
                        "to_column": to_cols[i] if i < len(to_cols) else (to_cols[0] if to_cols else "id"),
                    })

    multi = len(tables) > 1
    columns = []
    for c in raw_columns:
        profile = {"declared_type": c["declared_type"], "constraints": c["constraints"]}
        if c["comment"]:
            profile["comment"] = c["comment"]
        columns.append({
            "column_name": f'{c["table"]}.{c["name"]}' if multi else c["name"],
            "table": c["table"],
            "inferred_type": c["inferred_type"],
            "sample_values": [],
            "profile": profile,
        })

    if not columns:
        raise ValueError("No columns could be extracted from the SQL schema")

    return {
        "schema_name": tables[0] if not multi else f"{tables[0]} + {len(tables) - 1} more",
        "columns": columns,
        "tables": tables,
        "relationships": relationships,
    }
