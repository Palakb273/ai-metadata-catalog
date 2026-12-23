"""
Build the bundled sample catalogs shown by "Try a sample" on the upload page.

Runs the real pipeline once on synthetic tables (eval/golden, no real people) and
saves the result, so visitors see a full catalog instantly without spending LLM
quota. Re-run after changing prompts or models:

    cd backend && python scripts/build_samples.py

Uses EVAL_GROQ_API_KEY from backend/.env, never the live demo's key.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
GOLDEN = BACKEND.parent / "eval" / "golden"
OUT = BACKEND / "samples"

SAMPLES = {
    "retail": {
        "title": "Retail and payments",
        "summary": "Customers, KYC documents, payments and support tickets: PII, government IDs and card numbers hidden in a ref_no column.",
        "tables": ["customers", "kyc_records", "payments", "support_tickets"],
        "relationships": [
            {"from_table": "kyc_records", "from_column": "customer_id", "to_table": "customers", "to_column": "customer_id"},
            {"from_table": "support_tickets", "from_column": "customer_id", "to_table": "customers", "to_column": "customer_id"},
        ],
    },
    "clinic": {
        "title": "Clinic and staff",
        "summary": "Patient visits with diagnoses and health IDs, linked to staff records with salaries and bank accounts.",
        "tables": ["patient_visits", "employees"],
        "relationships": [
            {"from_table": "patient_visits", "from_column": "doctor_id", "to_table": "employees", "to_column": "emp_code"},
        ],
    },
}


async def main():
    sys.path.insert(0, str(BACKEND))
    os.environ["MONGODB_URI"] = ""
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")
    key = os.getenv("EVAL_GROQ_API_KEY")
    if not key:
        sys.exit("Set EVAL_GROQ_API_KEY in backend/.env")
    os.environ["GROQ_API_KEY"] = key

    import agent
    from parser import parse_csv

    OUT.mkdir(exist_ok=True)
    for name, spec in SAMPLES.items():
        columns = []
        for table in spec["tables"]:
            for col in parse_csv((GOLDEN / f"{table}.csv").read_bytes(), f"{table}.csv")["columns"]:
                columns.append({**col, "column_name": f"{table}.{col['column_name']}", "table": table})
        metadata = await agent.generate_column_metadata(columns)
        failed = [m["column_name"] for m in metadata if m.get("generation_error")]
        if failed:
            sys.exit(f"{name}: generation failed for {failed}; nothing written")
        doc = {"name": name, "title": spec["title"], "summary": spec["summary"], "schema_name": f"Sample: {spec['title']}",
               "model": agent.MODEL, "metadata": metadata, "relationships": spec["relationships"]}
        (OUT / f"{name}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{name}: {len(metadata)} columns")


if __name__ == "__main__":
    asyncio.run(main())
