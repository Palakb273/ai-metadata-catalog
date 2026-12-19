import asyncio

from pipeline import generate_catalog, make_batches
from tests.fakes import FakeChain

COLUMNS = [
    {"column_name": "email", "table": "users", "inferred_type": "String",
     "sample_values": ["a@x.com"], "profile": {"pattern_matches": {"email": 1.0}}},
    {"column_name": "age", "table": "users", "inferred_type": "Integer",
     "sample_values": [31], "profile": {"min": 18, "max": 70}},
]


def run(coro):
    return asyncio.run(coro)


def test_chain_makes_three_calls_per_batch_not_per_column():
    fake = FakeChain()
    out = run(generate_catalog(COLUMNS, fake))
    assert [c[0] for c in fake.calls] == ["Classifications", "Descriptions", "Verdicts"]
    assert all(c["chain"] == ["classify", "describe", "verify"] for c in out)
    assert out[0]["sensitivity_tag"] == "PII" and out[0]["verified"] is True


def test_each_step_receives_previous_step_output():
    fake = FakeChain()
    run(generate_catalog(COLUMNS, fake))
    classify_in, describe_in, verify_in = (c[1] for c in fake.calls)
    assert "pattern_matches" in classify_in             # profile evidence reaches step 1
    assert '"sensitivity_tag": "PII"' in describe_in    # step 1 output feeds step 2
    assert "Draft email." in verify_in                  # step 2 output feeds step 3


def test_only_rejected_columns_are_repaired():
    fake = FakeChain(reject={"email"})
    out = run(generate_catalog(COLUMNS, fake))
    assert len(fake.calls) == 4 and "too vague" in fake.calls[-1][1]
    assert out[0]["chain"][-1] == "repair" and out[0]["description"] == "Corrected description."
    assert out[1]["chain"] == ["classify", "describe", "verify"] and out[1]["description"] == "Draft age."


def test_column_the_model_omits_gets_flagged_fallback():
    out = run(generate_catalog(COLUMNS, FakeChain(drop={"age"})))
    assert out[0]["chain"] == ["classify", "describe", "verify"]
    assert out[1]["chain"] == ["failed"] and "omitted" in out[1]["generation_error"]


def test_failing_batch_does_not_fail_other_tables_and_order_is_kept():
    cols = [COLUMNS[0], {**COLUMNS[1], "table": "orders", "column_name": "total"}, COLUMNS[1]]
    out = run(generate_catalog(cols, FakeChain(fail_tables={"orders"})))
    assert [c["column_name"] for c in out] == ["email", "total", "age"]
    assert out[1]["chain"] == ["failed"] and out[2]["chain"][0] == "classify"


def test_batches_group_by_table_and_chunk():
    cols = [{"column_name": f"c{i}", "table": "t1" if i < 20 else "t2"} for i in range(25)]
    assert [len(b) for b in make_batches(cols, size=15)] == [15, 5, 5]


# ── Model routing ──────────────────────────────────────────────────────────────

def test_confident_small_model_needs_no_large_model_call():
    fake = FakeChain()
    out = run(generate_catalog(COLUMNS, fake))
    assert all(t == "small" for _, t in fake.tiers)
    assert {c["classified_with"] for c in out} == {"small"}


def test_uncertain_columns_escalate_alone_to_large_model():
    fake = FakeChain(unsure={"age"})
    out = run(generate_catalog(COLUMNS, fake))
    classify_calls = [(c, t) for c, t in fake.tiers if c == "Classifications"]
    assert classify_calls == [("Classifications", "small"), ("Classifications", "large")]
    escalation_prompt = [u for (n, u), (_, t) in zip(fake.calls, fake.tiers) if t == "large"][0]
    assert '"column_name": "age"' in escalation_prompt and '"column_name": "email"' not in escalation_prompt
    by = {c["column_name"]: c for c in out}
    assert by["age"]["classified_with"] == "large" and by["age"]["escalation_reason"] == "low confidence"
    assert by["email"]["classified_with"] == "small"


def test_small_model_below_pii_detector_is_escalated_and_corrected():
    fake = FakeChain(small_says_low={"email"})
    out = run(generate_catalog(COLUMNS, fake))
    email = out[0]
    assert email["escalation_reason"] == "below email detector"
    assert email["classified_with"] == "large"
    assert (email["sensitivity_tag"], email["sensitivity_level"]) == ("PII", "High")


def test_routing_off_uses_large_model_everywhere(monkeypatch):
    monkeypatch.setenv("ROUTING", "off")
    fake = FakeChain(unsure={"age"})
    out = run(generate_catalog(COLUMNS, fake))
    assert all(t == "large" for _, t in fake.tiers) and len(fake.calls) == 3
    assert out[1]["escalation_reason"] is None


def test_failed_batch_is_split_until_it_succeeds():
    """A call that breaks on big batches (malformed JSON) still yields every column."""
    big = FakeChain()
    calls = []

    async def flaky(schema, system, user, tier="large"):
        n = user.count('"column_name"') or user.count("column_name")
        calls.append(n)
        if n > 2:
            raise ValueError("Failed to parse tool call arguments as JSON")
        return await big(schema, system, user, tier)

    cols = [{"column_name": f"c{i}", "table": "t", "inferred_type": "String", "sample_values": [], "profile": {}}
            for i in range(7)]
    out = asyncio.run(generate_catalog(cols, flaky))
    assert [c["column_name"] for c in out] == [f"c{i}" for i in range(7)]
    assert not any(c.get("generation_error") for c in out)
    assert max(calls) > 2  # the first attempt was the whole table


def test_daily_quota_errors_are_not_split():
    calls = []

    async def quota(schema, system, user, tier="large"):
        calls.append(1)
        raise RuntimeError("Rate limit reached ... tokens per day (TPD)")

    cols = [{"column_name": f"c{i}", "table": "t", "inferred_type": "String", "sample_values": [], "profile": {}}
            for i in range(6)]
    out = asyncio.run(generate_catalog(cols, quota))
    assert len(calls) == 1 and all(c.get("generation_error") for c in out)
