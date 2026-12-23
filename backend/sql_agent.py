"""
Tool-calling agent that answers questions about a connected database.

The model gets the catalog (tables, columns, types, sensitivity, foreign keys)
and one tool, run_sql. Every query it proposes goes through sqlguard before it
touches the database; a rejection or a database error is returned to the model
as the tool result, so it can rewrite the query. The loop is capped.

What reaches the LLM provider: the catalog, and result rows (at most 20 per
query). High-sensitivity columns can only come back as counts, so raw values
of those columns never reach the model or the browser.
"""

import json
import time
from typing import Awaitable, Callable

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

import sqlguard
import usage

MAX_STEPS = 6
ROWS_TO_MODEL = 20
ENGINES = {"postgres": "PostgreSQL", "mysql": "MySQL"}

SYSTEM = """You answer questions about a {engine} database by running read-only SQL in {engine} syntax.

Use the run_sql tool. Rules the query guard enforces (a query that breaks them is rejected and you'll see why):
- One SELECT statement. Only the tables listed below.
- Columns marked High can only be counted: COUNT(col) or COUNT(DISTINCT col). Never select, filter, group or join on them.
- Don't use SELECT * on tables with High columns; list columns.
- Results are capped at 100 rows; aggregate when you can.

Work step by step: query, look at the result, fix the query if it was rejected or failed, then answer.
When you have the answer, reply in plain text (no tool call): 1-3 sentences, with the key numbers.
Don't invent numbers that no query returned. If the data can't answer the question, say so.

If the question asks for values of High columns (names, emails, account numbers, ...), don't just refuse:
answer as much as you can without them (identify rows by a non-sensitive key such as id, or give counts),
and say in one short sentence which values are protected and why.
Don't assume a currency or unit that the catalog doesn't state; give plain numbers.

Database catalog:
{catalog}"""

RUN_SQL_TOOL = {
    "type": "function",
    "function": {
        "name": "run_sql",
        "description": "Run one read-only SELECT query and get the rows back.",
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "A single SELECT statement."},
                "purpose": {"type": "string", "description": "What this query is meant to find out."},
            },
            "required": ["sql"],
        },
    },
}


def describe_catalog(metadata: list[dict], relationships: list[dict]) -> str:
    lines, by_table = [], {}
    for col in metadata:
        if col.get("table"):
            by_table.setdefault(col["table"], []).append(col)
    for table, cols in by_table.items():
        lines.append(f"table {table}:")
        for c in cols:
            name = c["column_name"].split(".")[-1]
            lines.append(f"  - {name} ({c.get('inferred_type') or c.get('data_type_tag')}, "
                         f"{c.get('sensitivity_tag')}/{c.get('sensitivity_level')}): {c.get('description', '')[:120]}")
    for r in relationships or []:
        lines.append(f"foreign key: {r['from_table']}.{r['from_column']} -> {r['to_table']}.{r['to_column']}")
    return "\n".join(lines)


async def answer(question: str, metadata: list[dict], relationships: list[dict],
                 execute: Callable[[str], Awaitable[dict]], llm, dialect: str = "postgres",
                 schema: str | None = None) -> dict:
    """
    execute(sql) runs a guarded query and returns {"columns", "rows"} or raises
    ConnectorError. llm is a LangChain chat model.
    """
    catalog = sqlguard.catalog_from_metadata(metadata)
    if not catalog.tables:
        raise ValueError("This catalog has no database tables. Connect a database first.")
    model = llm.bind_tools([RUN_SQL_TOOL])
    messages = [SystemMessage(content=SYSTEM.format(engine=ENGINES[dialect],
                                                  catalog=describe_catalog(metadata, relationships))),
                HumanMessage(content=question)]
    steps, last_result = [], None

    for _ in range(MAX_STEPS):
        start = time.perf_counter()
        msg = await model.ainvoke(messages)
        meta = getattr(msg, "usage_metadata", None) or {}
        usage.record("SqlAgent", meta.get("input_tokens", 0), meta.get("output_tokens", 0),
                     time.perf_counter() - start)
        messages.append(msg)
        calls = [c for c in msg.tool_calls if c["name"].lower() == "run_sql"]
        if not calls:
            return {"answer": (msg.content or "").strip() or "I couldn't find an answer.",
                    "steps": steps, "result": last_result}
        for call in calls:
            proposed = call["args"].get("sql", "")
            step = {"sql": proposed, "purpose": call["args"].get("purpose", "")}
            try:
                safe_sql = sqlguard.check(proposed, catalog, dialect=dialect, schema=schema)
                step["sql"] = safe_sql
                result = await execute(safe_sql)
                step.update(status="ran", row_count=len(result["rows"]))
                last_result = {"sql": safe_sql, **result}
                content = json.dumps({"columns": result["columns"], "rows": result["rows"][:ROWS_TO_MODEL],
                                      "total_rows": len(result["rows"])}, default=str)
            except sqlguard.GuardError as e:
                step.update(status="rejected", reason=str(e))
                content = f"REJECTED by the query guard: {e}"
            except Exception as e:  # ConnectorError: bad column, timeout, ...
                step.update(status="error", reason=str(e)[:300])
                content = f"DATABASE ERROR: {str(e)[:300]}"
            steps.append(step)
            messages.append(ToolMessage(content=content, tool_call_id=call["id"]))

    return {"answer": "I stopped after too many steps without a confident answer. Try a narrower question.",
            "steps": steps, "result": last_result}
