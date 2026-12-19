import asyncio

from pipeline import Classification, Description, generate_catalog
from tests.fakes import FakeChain

COLUMNS = [
    {"column_name": "email", "table": "users", "inferred_type": "String",
     "sample_values": ["a@x.com"], "profile": {"pattern_matches": {"email": 1.0}}},
    {"column_name": "age", "table": "users", "inferred_type": "Integer",
     "sample_values": [31], "profile": {"min": 18, "max": 70}},
]


def run(coro):
    return asyncio.run(coro)


def test_chain_runs_classify_describe_verify_in_order():
    fake = FakeChain()
    out = run(generate_catalog(COLUMNS[:1], fake))
    assert [c[0] for c in fake.calls] == ["Classification", "Description", "Verdict"]
    assert out[0]["chain"] == ["classify", "describe", "verify"]
    assert out[0]["sensitivity_tag"] == "PII" and out[0]["verified"] is True


def test_each_step_receives_previous_step_output():
    fake = FakeChain()
    run(generate_catalog(COLUMNS, fake))
    email_calls = [c for c in fake.calls if '"column_name": "email"' in c[1]]
    classify_in, describe_in, verify_in = (c[1] for c in email_calls)
    assert "pattern_matches" in classify_in          # profile evidence reaches step 1
    assert '"sensitivity_tag":"PII"' in describe_in  # step 1 output feeds step 2
    assert "age" in describe_in                       # table context feeds step 2
    assert "Draft description." in verify_in          # step 2 output feeds step 3


def test_rejected_description_is_repaired_with_feedback():
    fake = FakeChain(reject_first=True)
    out = run(generate_catalog(COLUMNS[:1], fake))
    assert out[0]["chain"] == ["classify", "describe", "verify", "repair"]
    assert out[0]["description"] == "Corrected description."
    assert "too vague" in fake.calls[-1][1]


def test_one_failing_column_does_not_fail_the_catalog():
    fake = FakeChain(fail_on='"column_name": "email"')
    out = run(generate_catalog(COLUMNS, fake))
    assert [c["column_name"] for c in out] == ["email", "age"]  # order preserved
    assert out[0]["chain"] == ["failed"] and out[0]["verified"] is False
    assert out[1]["chain"] == ["classify", "describe", "verify"]


def test_concurrency_is_bounded():
    active = peak = 0

    async def slow(schema, system, user):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return await FakeChain()(schema, system, user)

    cols = [{**COLUMNS[1], "column_name": f"c{i}"} for i in range(12)]
    run(generate_catalog(cols, slow))
    assert 1 < peak <= 4
