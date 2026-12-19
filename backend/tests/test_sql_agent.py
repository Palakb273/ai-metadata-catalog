import asyncio
import os

import pytest
from langchain_core.messages import AIMessage

import sql_agent

METADATA = [
    {"column_name": "id", "table": "customers", "inferred_type": "Integer", "sensitivity_tag": "Internal",
     "sensitivity_level": "Low", "description": "key"},
    {"column_name": "email", "table": "customers", "inferred_type": "String", "sensitivity_tag": "PII",
     "sensitivity_level": "High", "description": "email"},
    {"column_name": "city", "table": "customers", "inferred_type": "String", "sensitivity_tag": "PII",
     "sensitivity_level": "Medium", "description": "city"},
]


class ScriptedLLM:
    """Plays back a fixed list of replies, recording what it was shown."""

    def __init__(self, replies):
        self.replies, self.seen = list(replies), []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.seen.append(list(messages))
        return self.replies.pop(0)


def sql_call(sql, i):
    return AIMessage(content="", tool_calls=[{"name": "run_sql", "args": {"sql": sql}, "id": f"c{i}"}])


def test_agent_recovers_from_a_guard_rejection():
    executed = []

    async def execute(sql):
        executed.append(sql)
        return {"columns": ["count"], "rows": [[300]]}

    llm = ScriptedLLM([
        sql_call("SELECT email FROM customers", 1),
        sql_call("SELECT COUNT(DISTINCT email) FROM customers", 2),
        AIMessage(content="There are 300 distinct customer emails."),
    ])
    out = asyncio.run(sql_agent.answer("How many customers have an email?", METADATA, [], execute, llm))

    assert [s["status"] for s in out["steps"]] == ["rejected", "ran"]
    assert executed == ["SELECT COUNT(DISTINCT email) FROM customers LIMIT 100"]  # rejected SQL never ran
    assert "REJECTED" in llm.seen[1][-1].content      # the model saw why
    assert out["answer"].startswith("There are 300") and out["result"]["rows"] == [[300]]


def test_database_errors_go_back_to_the_model():
    async def execute(sql):
        from connectors.postgres import ConnectorError
        raise ConnectorError('Database error: column "town" does not exist')

    llm = ScriptedLLM([sql_call("SELECT town FROM customers", 1), AIMessage(content="I couldn't find a town column.")])
    out = asyncio.run(sql_agent.answer("towns?", METADATA, [], execute, llm))
    assert out["steps"][0]["status"] == "error" and "DATABASE ERROR" in llm.seen[1][-1].content


def test_loop_is_capped():
    async def execute(sql):
        return {"columns": ["n"], "rows": [[1]]}

    llm = ScriptedLLM([sql_call("SELECT city FROM customers", i) for i in range(sql_agent.MAX_STEPS)])
    out = asyncio.run(sql_agent.answer("loop forever", METADATA, [], execute, llm))
    assert len(out["steps"]) == sql_agent.MAX_STEPS and "too many steps" in out["answer"]


def test_catalog_without_tables_is_refused():
    with pytest.raises(ValueError, match="no database tables"):
        asyncio.run(sql_agent.answer("q", [{"column_name": "x"}], [], None, ScriptedLLM([])))


@pytest.mark.skipif(not os.getenv("TEST_PG_DSN"), reason="TEST_PG_DSN not set")
def test_live_guarded_query_runs_read_only(monkeypatch):
    import psycopg
    from connectors import postgres
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")
    dsn = os.environ["TEST_PG_DSN"]
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS agent_customers")
        c.execute("CREATE TABLE agent_customers (id INT, email TEXT, city TEXT)")
        c.execute("INSERT INTO agent_customers SELECT g, 'u'||g||'@x.in', (ARRAY['Pune','Delhi'])[1+g%2] "
                  "FROM generate_series(1,10) g")
    meta = [{**m, "table": "agent_customers"} for m in METADATA]

    async def execute(sql):
        return postgres.run_query(dsn, sql)

    llm = ScriptedLLM([sql_call("SELECT city, COUNT(*) AS n FROM agent_customers GROUP BY city ORDER BY city", 1),
                       AIMessage(content="Delhi 5, Pune 5.")])
    out = asyncio.run(sql_agent.answer("customers per city", meta, [], execute, llm))
    assert out["result"]["rows"] == [["Delhi", 5], ["Pune", 5]]
