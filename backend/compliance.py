"""
Privacy exposure report (DPDP Act 2023 and GDPR) built from a finished catalog.

This step is rule-based on purpose and makes no LLM calls:
- the same catalog always gives the same report, which an auditor can re-check;
- every finding names the column and the evidence (name, tag or detector) behind it;
- it costs nothing, so it can run on every catalog.

It is a triage aid for a data protection officer, not legal advice.
"""
import re
from collections import defaultdict

# Each category: how to spot it, and what the two laws say about it.
# keywords match whole words inside the column name (snake_case split).
CATEGORIES = {
    "government_id": {
        "label": "Government identifiers",
        "keywords": {"aadhaar", "aadhar", "pan", "passport", "ssn", "voter", "license", "licence", "uid"},
        "detectors": {"aadhaar", "pan"},
        "gdpr": "Personal data (Art. 4). National ID numbers may need extra conditions under member-state law (Art. 87).",
        "dpdp": "Personal data. Aadhaar numbers also fall under the Aadhaar Act: store masked or tokenised.",
        "controls": ["Mask or tokenise at rest", "Restrict to a named role", "Never use in analytics extracts"],
        "weight": 3,
    },
    "special_category": {
        "label": "Special-category data (health, beliefs, biometrics)",
        "keywords": {"health", "diagnosis", "medical", "medication", "blood", "disability", "allergy",
                     "religion", "caste", "ethnicity", "race", "biometric", "fingerprint", "genetic",
                     "orientation", "political", "union"},
        "tags": {"Health"},
        "gdpr": "Special category (Art. 9): processing is forbidden unless an Art. 9(2) condition applies, "
                "usually explicit consent. A DPIA (Art. 35) is likely required.",
        "dpdp": "Personal data needing clear, specific consent (s.6). The Act has no separate sensitive class, "
                "but a breach here carries the highest harm.",
        "controls": ["Confirm the Art. 9(2) condition or explicit consent", "Encrypt the column",
                     "Run a DPIA", "Exclude from model training sets"],
        "weight": 4,
    },
    "financial": {
        "label": "Financial data",
        "keywords": {"card", "account", "iban", "ifsc", "upi", "salary", "income", "balance", "cibil", "credit", "cvv"},
        "detectors": {"credit_card"},
        "tags": {"Financial"},
        "gdpr": "Personal data. Card numbers also fall under PCI DSS.",
        "dpdp": "Personal data. RBI card-on-file rules (2022) bar merchants from storing full card numbers; use network tokens.",
        "controls": ["Tokenise card numbers", "Show only the last 4 digits", "Log every read"],
        "weight": 3,
    },
    "contact": {
        "label": "Names and contact details",
        "keywords": {"email", "phone", "mobile", "msisdn", "address", "pincode", "zip", "postcode", "name"},
        "detectors": {"email", "phone"},
        "gdpr": "Personal data (Art. 4). Subject to access and erasure requests (Arts. 15, 17).",
        "dpdp": "Personal data. Subject to correction and erasure requests (s.12).",
        "controls": ["Include in the erasure workflow", "Mask in non-production copies"],
        "weight": 2,
    },
    "online_id": {
        "label": "Online and device identifiers",
        "keywords": {"ip", "imei", "device", "cookie", "mac", "session", "fingerprint_id"},
        "detectors": {"ipv4"},
        "gdpr": "Personal data when linkable to a person (Recital 30).",
        "dpdp": "Personal data when it identifies a person.",
        "controls": ["Truncate or hash IPs after a set period", "Set a retention limit"],
        "weight": 1,
    },
    "location": {
        "label": "Precise location",
        "keywords": {"latitude", "longitude", "lat", "lng", "lon", "geo", "gps"},
        "gdpr": "Personal data; precise location over time can reveal special-category facts.",
        "dpdp": "Personal data.",
        "controls": ["Round coordinates", "Set a retention limit"],
        "weight": 2,
    },
    "other_personal": {
        "label": "Other personal data",
        "keywords": {"dob", "birth", "birthdate", "age", "gender", "sex", "nationality"},
        "gdpr": "Personal data (Art. 4).",
        "dpdp": "Personal data.",
        "controls": ["Keep only if the purpose needs it", "Generalise (e.g. birth year or age band)"],
        "weight": 1,
    },
}

AGE_WORDS = {"dob", "birth", "age", "birthdate"}
CHILD_WORDS = {"student", "students", "child", "children", "minor", "minors", "kid", "kids", "pupil", "school"}
DIRECT_IDS = {"government_id", "contact"}
NON_PERSON_NAMES = {"product", "company", "file", "bank", "branch", "city", "category", "brand",
                    "merchant", "table", "column", "plan", "course", "item", "store", "school", "org"}
LEVEL_POINTS = {"High": 3, "Medium": 2, "Low": 1}


def _words(name: str) -> set[str]:
    return set(w for w in re.split(r"[^a-z0-9]+", name.lower()) if w)


def _short(col: dict) -> str:
    return col["column_name"].split(".")[-1]


def classify_column(col: dict) -> list[tuple[str, str]]:
    """Return [(category, evidence)] for one catalog column."""
    words = _words(_short(col))
    detectors = set((col.get("profile") or {}).get("pattern_matches") or {})
    tag = col.get("sensitivity_tag")
    # "name" alone is personal only when it names a person, not a product or a bank.
    if "name" in words and words & NON_PERSON_NAMES:
        words = words - {"name"}
    # A column the model or a reviewer called Public/Low with no detector hit is left out.
    if tag == "Public" and col.get("sensitivity_level") == "Low" and not detectors:
        return []
    # "ip_address" / "mac_address" are device identifiers, not postal addresses.
    if "address" in words and words & {"ip", "mac"}:
        words = words - {"address"}
    named = {key for key, cat in CATEGORIES.items() if words & cat["keywords"]}
    found = []
    for key, cat in CATEGORIES.items():
        hit = words & cat["keywords"]
        if hit:
            found.append((key, f"name contains '{sorted(hit)[0]}'"))
            continue
        # A value pattern only counts when the name doesn't already say what the column is:
        # a 12-digit bank account number also looks like an Aadhaar number.
        det = set() if named else detectors & cat.get("detectors", set())
        if det:
            found.append((key, f"values match the {sorted(det)[0]} pattern"))
            continue
        if tag in cat.get("tags", set()):
            found.append((key, f"tagged {tag}"))
    # A generic PII tag the rules above couldn't place still counts as personal data.
    if not found and tag == "PII":
        found.append(("other_personal", "tagged PII"))
    return found


def build_report(metadata: list[dict], schema_name: str = "") -> dict:
    by_cat: dict[str, list[dict]] = defaultdict(list)
    table_cats: dict[str, set[str]] = defaultdict(set)
    unreviewed_high = []
    age_tables = set()

    for col in metadata:
        table = col.get("table") or schema_name or "dataset"
        reviewed = (col.get("review") or {}).get("status") in ("approved", "edited")
        if col.get("sensitivity_level") == "High" and not reviewed:
            unreviewed_high.append(col["column_name"])
        if _words(_short(col)) & AGE_WORDS:
            age_tables.add(table)
        for key, evidence in classify_column(col):
            by_cat[key].append({
                "column": col["column_name"],
                "table": table,
                "level": col.get("sensitivity_level", "Low"),
                "evidence": evidence,
                "reviewed": reviewed,
            })
            table_cats[table].add(key)

    findings = []
    for key, cat in CATEGORIES.items():
        cols = by_cat.get(key)
        if not cols:
            continue
        findings.append({
            "category": key, "label": cat["label"], "columns": cols,
            "gdpr": cat["gdpr"], "dpdp": cat["dpdp"], "controls": cat["controls"],
        })

    flags = []
    # Linkage: a table that holds a direct identifier next to special-category or financial data
    # lets anyone with that table tie the sensitive fact to a named person.
    for table, cats in sorted(table_cats.items()):
        if cats & DIRECT_IDS and cats & {"special_category", "financial"}:
            flags.append({
                "type": "linkage", "table": table,
                "message": f"'{table}' holds direct identifiers alongside "
                           f"{' and '.join(sorted(c.replace('_', '-') for c in cats & {'special_category', 'financial'}))} data. "
                           "Consider splitting it or pseudonymising the identifiers.",
            })
    for table in sorted(age_tables):
        if _words(table) & CHILD_WORDS:
            flags.append({
                "type": "children", "table": table,
                "message": f"'{table}' records ages or birth dates and looks like it may cover children. "
                           "DPDP s.9 requires verifiable parental consent for under-18s and bans tracking "
                           "and targeted ads; GDPR Art. 8 sets parental consent for online services.",
            })
    if unreviewed_high:
        flags.append({
            "type": "unreviewed", "table": None,
            "message": f"{len(unreviewed_high)} High-sensitivity column(s) have not been reviewed by a person yet.",
            "columns": unreviewed_high,
        })

    # Score: weighted points per exposed column, plus each flag, capped to 0-100.
    points = sum(CATEGORIES[f["category"]]["weight"] * LEVEL_POINTS.get(c["level"], 1)
                 for f in findings for c in f["columns"])
    points += 10 * sum(1 for f in flags if f["type"] in ("linkage", "children"))
    score = min(100, points)
    rating = "High" if score >= 40 else "Medium" if score >= 15 else "Low"

    personal = {c["column"] for f in findings for c in f["columns"]}
    return {
        "summary": {
            "columns_total": len(metadata),
            "personal_data_columns": len(personal),
            "special_category_columns": len(by_cat.get("special_category", [])),
            "unreviewed_high": len(unreviewed_high),
            "risk_score": score,
            "risk_rating": rating,
        },
        "findings": findings,
        "flags": flags,
        "disclaimer": "Automated triage from column names, tags and value patterns. Not legal advice; "
                      "confirm each finding with your data protection officer.",
    }


def to_markdown(report: dict, title: str = "Privacy exposure report") -> str:
    s = report["summary"]
    lines = [
        f"# {title}", "",
        f"**Risk:** {s['risk_rating']} ({s['risk_score']}/100)  ",
        f"**Personal-data columns:** {s['personal_data_columns']} of {s['columns_total']}  ",
        f"**Special-category columns:** {s['special_category_columns']}  ",
        f"**High columns not yet reviewed:** {s['unreviewed_high']}", "",
    ]
    if report["flags"]:
        lines += ["## Flags", ""] + [f"- {f['message']}" for f in report["flags"]] + [""]
    for f in report["findings"]:
        lines += [f"## {f['label']}", "",
                  "| Column | Level | Evidence | Reviewed |", "|---|---|---|---|"]
        lines += [f"| `{c['column']}` | {c['level']} | {c['evidence']} | {'yes' if c['reviewed'] else 'no'} |"
                  for c in f["columns"]]
        lines += ["", f"**GDPR:** {f['gdpr']}  ", f"**DPDP Act 2023:** {f['dpdp']}", "",
                  "**Recommended controls:**"] + [f"- {c}" for c in f["controls"]] + [""]
    lines += [f"_{report['disclaimer']}_", ""]
    return "\n".join(lines)
