"""
Guard for model-written SQL.

The model proposes a query; this module decides whether it may run. It does
not trust the model, the prompt, or the database user's grants on their own:
the query is parsed with sqlglot and checked structurally.

Policy
  * exactly one statement, and it must be a read (SELECT / set operation);
  * no SELECT ... INTO, no row locks, no server-side functions that touch
    files, sessions, other databases or timing (pg_*, dblink, lo_*, ...);
  * only tables that are in the catalog (so no pg_catalog/information_schema);
  * High-sensitivity columns may only be counted: COUNT(col) or
    COUNT(DISTINCT col). They can't be selected, filtered or joined on, which
    also blocks "does this person exist?" probing through WHERE;
  * SELECT * is refused when any table in scope has a High column;
  * a LIMIT is always present and capped.

A rejection raises GuardError with a message written for the model, so it can
rewrite the query.
"""

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

MAX_ROWS = 100

_FORBIDDEN_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter,
                    exp.Merge, exp.Command, exp.Into, exp.Lock, exp.Set, exp.Transaction,
                    exp.Commit, exp.Rollback, exp.Copy) if hasattr(exp, "Copy") else ()
_FORBIDDEN_FUNC_PREFIXES = (
    # PostgreSQL: server internals, large objects, remote queries, settings, sequences
    "pg_", "lo_", "dblink", "set_config", "current_setting", "query_to_xml", "txid_", "nextval", "setval",
    # MySQL: delays and CPU burn, server file reads, locks, replication waits, UDF shells
    "sleep", "benchmark", "load_file", "get_lock", "release_lock", "is_free_lock", "is_used_lock",
    "master_pos_wait", "source_pos_wait", "sys_",
)
DIALECTS = ("postgres", "mysql")


class GuardError(ValueError):
    pass


@dataclass
class Catalog:
    """What the guard knows: table -> {column -> sensitivity level}."""
    tables: dict[str, dict[str, str]]

    def high(self, table: str) -> set[str]:
        return {c for c, lvl in self.tables.get(table, {}).items() if lvl == "High"}


def catalog_from_metadata(metadata: list[dict]) -> Catalog:
    tables: dict[str, dict[str, str]] = {}
    for col in metadata:
        table = col.get("table")
        if not table:
            continue
        name = col["column_name"].split(".")[-1]
        tables.setdefault(table, {})[name.lower()] = col.get("sensitivity_level", "Medium")
    return Catalog(tables)


def _counted_directly(col: exp.Column) -> bool:
    """COUNT(col) or COUNT(DISTINCT col) only. Anything wrapped (CASE, LIKE, ||) could
    turn a count into a lookup, e.g. COUNT(CASE WHEN email = 'x' THEN 1 END)."""
    parent = col.parent
    if isinstance(parent, exp.Distinct):
        parent = parent.parent
    return isinstance(parent, exp.Count)


def _direct_tables(select: exp.Expression) -> list[exp.Table]:
    """Tables read by this SELECT's own FROM/JOINs, not those inside CTEs or subqueries."""
    sources = []
    if select.args.get("from"):
        sources.append(select.args["from"].this)
    sources += [j.this for j in select.args.get("joins") or []]
    return [s for s in sources if isinstance(s, exp.Table)]


def check(sql: str, catalog: Catalog, max_rows: int = MAX_ROWS, dialect: str = "postgres",
          schema: str | None = None) -> str:
    """Return the query to run (normalised, LIMIT capped) or raise GuardError.

    schema: the catalog's schema (Postgres) or database (MySQL). Tables may be unqualified or
    qualified with exactly this name; any other qualifier could reach a same-named table the
    catalog never classified (or a system schema), so it is refused.
    """
    if dialect not in DIALECTS:
        raise GuardError(f"Unsupported SQL dialect: {dialect}")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardError(f"Could not parse the SQL: {str(e).splitlines()[0]}")
    if len(statements) != 1:
        raise GuardError("Send exactly one SQL statement.")
    root = statements[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise GuardError("Only read queries (SELECT) are allowed.")

    for node in root.walk():
        if _FORBIDDEN_NODES and isinstance(node, _FORBIDDEN_NODES):
            raise GuardError(f"{type(node).__name__} is not allowed; only plain SELECT queries can run.")
        if isinstance(node, exp.Func):
            name = (node.sql_name() if not isinstance(node, exp.Anonymous) else node.name).lower()
            if name.startswith(_FORBIDDEN_FUNC_PREFIXES):
                raise GuardError(f"The function {name}() is not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in root.find_all(exp.CTE)}
    alias_to_table: dict[str, str] = {}
    for table in root.find_all(exp.Table):
        name = table.name.lower()
        if table.catalog or (table.db and (not schema or table.db.lower() != schema.lower())):
            raise GuardError(f"Table '{table.sql()}' is outside this catalog's schema. "
                             "Use the table names listed, without another schema or database prefix.")
        if name in cte_names:
            continue
        if name not in catalog.tables:
            known = ", ".join(sorted(catalog.tables))
            raise GuardError(f"Table '{table.sql()}' is not in the catalog. Available tables: {known}.")
        alias_to_table[(table.alias or table.name).lower()] = name
        alias_to_table[name] = name
    in_scope = set(alias_to_table.values())

    for star in root.find_all(exp.Star):
        if isinstance(star.parent, exp.Count):
            continue  # COUNT(*) is fine
        select = star.find_ancestor(exp.Select)
        star_tables = {alias_to_table.get(t.name.lower()) for t in _direct_tables(select)} if select else in_scope
        star_tables.discard(None)  # CTEs and subqueries: their own columns are checked separately
        if any(catalog.high(t) for t in star_tables):
            cols = sorted({f"{t}.{c}" for t in star_tables for c in catalog.high(t)})
            raise GuardError("SELECT * would expose high-sensitivity columns "
                             f"({', '.join(cols)}). List the columns you need explicitly.")

    for col in root.find_all(exp.Column):
        name = col.name.lower()
        if col.table:
            tables = [alias_to_table.get(col.table.lower())]
        else:
            tables = [t for t in in_scope if name in catalog.tables[t]]
        for t in filter(None, tables):
            if name in catalog.high(t) and not _counted_directly(col):
                raise GuardError(f"{t}.{name} is High sensitivity: it can only be counted, e.g. "
                                 f"COUNT(DISTINCT {name}). It can't be selected, filtered on or joined on.")

    limit = root.args.get("limit")
    if limit is not None:
        try:
            current = int(limit.expression.this)
        except (AttributeError, TypeError, ValueError):
            raise GuardError("Use a plain number for LIMIT.")
        if current > max_rows:
            root = root.limit(max_rows)
    else:
        root = root.limit(max_rows)
    return root.sql(dialect=dialect)
