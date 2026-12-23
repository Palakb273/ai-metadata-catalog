import asyncio

from pipeline import generate_catalog
from privacy import apply_rules, safe_samples, shape
from tests.fakes import FakeChain


def test_shape_keeps_format_and_email_domain_only():
    assert shape("Riya Sharma") == "Aaaa Aaaaaa"
    assert shape("4111 1111 1111 1111") == "9999 9999 9999 9999"
    assert shape("riya.s@gmail.com") == "aaaa.a@gmail.com"
    assert shape("ABCPS1234K") == "AAAAA9999A"


def test_names_masked_but_amounts_and_categories_kept():
    name = {"sample_values": ["Riya Sharma"], "profile": {"distinct_count": 3, "unique_ratio": 1.0}}
    amount = {"sample_values": [2499.0, 780.5], "profile": {"min": 1}}
    blood = {"sample_values": ["B+", "O-"], "profile": {"distinct_count": 8, "unique_ratio": 0.01}}
    phone_int = {"sample_values": [919810011223], "profile": {}}
    assert safe_samples(name) == ["Aaaa Aaaaaa"]
    assert safe_samples(amount) == [2499.0, 780.5]
    assert safe_samples(blood) == ["B+", "O-"]
    assert safe_samples(phone_int) == ["999999999999"]


def test_low_cardinality_column_with_pii_pattern_is_still_masked():
    col = {"sample_values": ["riya@corp.in"], "profile": {"distinct_count": 1, "unique_ratio": 0.1,
                                                          "pattern_matches": {"email": 1.0}}}
    assert safe_samples(col) == ["aaaa@corp.in"]


def test_raw_policy_opt_out(monkeypatch):
    monkeypatch.setenv("LLM_SAMPLE_POLICY", "raw")
    assert safe_samples({"sample_values": ["Riya"], "profile": {}}) == ["Riya"]


def test_no_raw_pii_reaches_the_llm():
    fake = FakeChain()
    cols = [{"column_name": "full_name", "inferred_type": "String", "sample_values": ["Riya Sharma"], "profile": {}},
            {"column_name": "card", "inferred_type": "String", "sample_values": ["4111 1111 1111 1111"], "profile": {}}]
    asyncio.run(generate_catalog(cols, fake))
    sent = " ".join(u for _, u in fake.calls)
    assert "Riya" not in sent and "4111" not in sent


def test_rule_raises_model_classification_and_records_source():
    meta = {"sensitivity_tag": "Internal", "sensitivity_level": "Low"}
    out = apply_rules({"pattern_matches": {"credit_card": 0.95}}, meta)
    assert (out["sensitivity_tag"], out["sensitivity_level"], out["classified_by"]) == ("Financial", "High", "rule:credit_card")


def test_rule_agrees_with_model_and_weak_matches_are_ignored():
    agreed = apply_rules({"pattern_matches": {"email": 1.0}}, {"sensitivity_tag": "PII", "sensitivity_level": "High"})
    assert agreed["classified_by"] == "model+rule:email"
    weak = apply_rules({"pattern_matches": {"email": 0.6}}, {"sensitivity_tag": "Internal", "sensitivity_level": "Low"})
    assert weak["classified_by"] == "model" and weak["sensitivity_level"] == "Low"


def test_digit_counts_ignore_separators():
    from privacy import digit_counts
    assert digit_counts({"sample_values": ["8606 7547 4997", "9151-5082-2988"]}) == [12]
    assert digit_counts({"sample_values": ["+91 98765 43210", "9876543210"]}) == [10, 12]
    assert digit_counts({"sample_values": ["abc", "12", True, None]}) == []


def test_evidence_carries_digit_count_but_not_values():
    import json
    from pipeline import _evidence
    col = {"column_name": "aadhaar", "inferred_type": "String", "profile": {}, "sample_values": ["8606 7547 4997"]}
    ev = json.loads(_evidence([col]))[0]
    assert ev["digits_per_value"] == [12] and "8606" not in json.dumps(ev)
