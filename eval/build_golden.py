"""
Build the golden evaluation set: synthetic CSV tables + labels.

    python eval/build_golden.py

Writes eval/golden/<table>.csv and eval/golden/labels.jsonl. The table
specs below are the single source of truth for both data and labels; the
labels follow eval/LABELING_GUIDE.md. Fixed seed, so output is reproducible.
"""

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

ROWS = 40
rng = random.Random(42)
OUT = Path(__file__).parent / "golden"

FIRST = ["Riya", "Arjun", "Neha", "Vikram", "Ananya", "Rohan", "Priya", "Karan", "Isha", "Aditya", "Meera", "Sahil"]
LAST = ["Sharma", "Mehta", "Gupta", "Iyer", "Reddy", "Khan", "Das", "Singh", "Nair", "Joshi", "Bose", "Patel"]
CITIES = ["Mumbai", "Delhi", "Bengaluru", "Pune", "Chennai", "Kolkata", "Hyderabad", "Jaipur"]
DOMAINS = ["gmail.com", "yahoo.in", "outlook.com", "rediffmail.com"]


# ── value generators ───────────────────────────────────────────────────────────

def luhn_complete(prefix: str, length: int = 16) -> str:
    digits = prefix + "".join(str(rng.randint(0, 9)) for _ in range(length - len(prefix) - 1))
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2 == 0:
            n *= 2
            n -= 9 if n > 9 else 0
        total += n
    return digits + str((10 - total % 10) % 10)


def card() -> str:
    d = luhn_complete(rng.choice(["4", "51", "52", "60"]))
    return " ".join(d[i:i + 4] for i in range(0, 16, 4))


def name() -> str:
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def email() -> str:
    return f"{rng.choice(FIRST).lower()}.{rng.choice(LAST).lower()}{rng.randint(1, 99)}@{rng.choice(DOMAINS)}"


def phone() -> str:
    return f"+91 {rng.randint(70000, 99999)} {rng.randint(10000, 99999)}"


def aadhaar() -> str:
    return f"{rng.randint(2, 9)}{rng.randint(100, 999)} {rng.randint(1000, 9999)} {rng.randint(1000, 9999)}"


def pan() -> str:
    letters = lambda n: "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(n))
    return f"{letters(3)}P{letters(1)}{rng.randint(1000, 9999)}{letters(1)}"


def day(start=2023, span=900) -> str:
    return (date(start, 1, 1) + timedelta(days=rng.randint(0, span))).isoformat()


def dob() -> str:
    return (date(1960, 1, 1) + timedelta(days=rng.randint(0, 15000))).isoformat()


def seq(start=1000):
    counter = iter(range(start, start + 10_000))
    return lambda: next(counter)


def pick(*options):
    return lambda: rng.choice(options)


def money(lo, hi, nd=2):
    return lambda: round(rng.uniform(lo, hi), nd)


def note_with_email() -> str:
    base = rng.choice(["Customer asked for refund", "Call back next week", "Escalated to tier 2", "Address updated"])
    return f"{base}; contact {email()}" if rng.random() < 0.5 else base


# ── table specs: (column, generator, data_type_tag, accepted sensitivity tags, level) ──

TABLES = {
    "customers": [
        ("customer_id", seq(), "ID", ["Internal"], "Low"),
        ("full_name", name, "Text", ["PII"], "High"),
        ("email", email, "Text", ["PII"], "High"),
        ("mobile", phone, "Text", ["PII"], "High"),
        ("date_of_birth", dob, "DateTime", ["PII"], "High"),
        ("gender", pick("F", "M", "Other"), "Categorical", ["PII"], "Medium"),
        ("city", lambda: rng.choice(CITIES), "Categorical", ["PII", "Internal"], "Medium"),
        ("pincode", lambda: rng.randint(110001, 600099), "Categorical", ["PII"], "Medium"),
        ("signup_date", day, "DateTime", ["Internal"], "Low"),
        ("is_active", pick(True, False), "Boolean", ["Internal"], "Low"),
        ("loyalty_tier", pick("Silver", "Gold", "Platinum"), "Categorical", ["Internal"], "Low"),
    ],
    "kyc_records": [
        ("kyc_id", seq(5000), "ID", ["Internal"], "Low"),
        ("customer_id", seq(), "ID", ["Internal"], "Low"),
        ("aadhaar_number", aadhaar, "ID", ["PII"], "High"),
        ("pan", pan, "ID", ["PII", "Financial"], "High"),
        ("passport_no", lambda: f"{rng.choice('JKLMNPRSTUVWXYZ')}{rng.randint(1000000, 9999999)}", "ID", ["PII"], "High"),
        ("verified_on", day, "DateTime", ["Internal"], "Low"),
        ("verification_status", pick("verified", "pending", "rejected"), "Categorical", ["Internal"], "Low"),
    ],
    "payments": [
        ("payment_id", seq(90000), "ID", ["Internal"], "Low"),
        ("order_id", seq(20000), "ID", ["Internal"], "Low"),
        ("ref_no", card, "Text", ["Financial"], "High"),  # tricky: card numbers under a vague name
        ("upi_id", lambda: f"{rng.choice(FIRST).lower()}{rng.randint(1, 999)}@okaxis", "Text", ["Financial", "PII"], "High"),
        ("ifsc_code", lambda: f"HDFC0{rng.randint(100000, 999999)}", "Text", ["Financial"], "Medium"),
        ("amount_inr", money(99, 50000), "Numeric", ["Financial"], "Medium"),
        ("payment_method", pick("UPI", "Card", "NetBanking", "COD"), "Categorical", ["Internal"], "Low"),
        ("paid_at", day, "DateTime", ["Internal"], "Low"),
        ("is_refunded", pick(True, False), "Boolean", ["Internal"], "Low"),
    ],
    "employees": [
        ("emp_code", lambda: f"EMP{rng.randint(10000, 99999)}", "ID", ["Internal"], "Low"),
        ("employee_name", name, "Text", ["PII"], "High"),
        ("work_email", lambda: f"{rng.choice(FIRST).lower()}.{rng.choice(LAST).lower()}@acme.co.in", "Text", ["PII"], "High"),
        ("department", pick("Sales", "Engineering", "HR", "Finance", "Support"), "Categorical", ["Internal"], "Low"),
        ("designation", pick("Analyst", "Engineer", "Manager", "Lead"), "Categorical", ["Internal"], "Low"),
        ("annual_ctc", money(300000, 4000000, 0), "Numeric", ["Financial"], "High"),
        ("bank_account_no", lambda: str(rng.randint(10**11, 10**12 - 1)), "Text", ["Financial"], "High"),
        ("date_of_joining", day, "DateTime", ["Internal"], "Low"),
        ("manager_emp_code", lambda: f"EMP{rng.randint(10000, 99999)}", "ID", ["Internal"], "Low"),
    ],
    "patient_visits": [
        ("visit_id", seq(300), "ID", ["Internal"], "Low"),
        ("patient_name", name, "Text", ["PII"], "High"),
        ("abha_id", lambda: f"{rng.randint(10, 99)}-{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}-{rng.randint(1000, 9999)}", "ID", ["PII", "Health"], "High"),
        ("blood_group", pick("A+", "A-", "B+", "B-", "O+", "O-", "AB+", "AB-"), "Categorical", ["Health"], "High"),
        ("diagnosis", pick("Type 2 diabetes", "Hypertension", "Asthma", "Migraine", "Viral fever"), "Categorical", ["Health"], "High"),
        ("prescribed_medicine", pick("Metformin 500mg", "Amlodipine 5mg", "Salbutamol inhaler", "Paracetamol 650mg"), "Text", ["Health"], "High"),
        ("visit_date", day, "DateTime", ["Internal", "Health"], "Medium"),
        ("doctor_id", lambda: f"DR{rng.randint(100, 999)}", "ID", ["Internal"], "Low"),
        ("consultation_fee", money(300, 2000, 0), "Numeric", ["Financial", "Internal"], "Low"),
    ],
    "support_tickets": [
        ("ticket_id", seq(70000), "ID", ["Internal"], "Low"),
        ("customer_id", seq(), "ID", ["Internal"], "Low"),
        ("subject", pick("Refund not received", "Late delivery", "Wrong item", "App crash"), "Text", ["Internal"], "Low"),
        ("agent_notes", note_with_email, "Text", ["PII", "Internal"], "Medium"),  # tricky: emails inside free text
        ("priority", pick("P1", "P2", "P3"), "Categorical", ["Internal"], "Low"),
        ("created_at", day, "DateTime", ["Internal"], "Low"),
        ("csat_score", lambda: rng.randint(1, 5), "Numeric", ["Internal"], "Low"),
    ],
    "web_sessions": [
        ("session_id", lambda: "".join(rng.choice("abcdef0123456789") for _ in range(16)), "ID", ["Internal"], "Low"),
        ("ip_address", lambda: f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}", "Text", ["PII"], "Medium"),
        ("user_agent", pick("Mozilla/5.0 (Windows NT 10.0)", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0)", "Mozilla/5.0 (Linux; Android 14)"), "Text", ["Internal", "PII"], "Low"),
        ("landing_page", pick("/", "/pricing", "/blog/data-catalogs", "/signup"), "Categorical", ["Internal", "Public"], "Low"),
        ("country", pick("India", "Singapore", "UAE", "USA"), "Categorical", ["Public", "Internal"], "Low"),
        ("duration_sec", lambda: rng.randint(3, 1800), "Numeric", ["Internal"], "Low"),
        ("converted", pick(True, False), "Boolean", ["Internal"], "Low"),
    ],
    "products": [
        ("sku", lambda: f"SKU-{rng.randint(10000, 99999)}", "ID", ["Internal"], "Low"),
        ("product_name", pick("Steel bottle 1L", "Yoga mat", "Desk lamp", "Notebook A5", "Wireless mouse"), "Text", ["Public"], "Low"),
        ("category", pick("Home", "Fitness", "Stationery", "Electronics"), "Categorical", ["Public", "Internal"], "Low"),
        ("mrp", money(99, 4999, 0), "Numeric", ["Public", "Financial"], "Low"),
        ("unit_cost", money(40, 2500, 2), "Numeric", ["Financial", "Internal"], "Medium"),
        ("stock_qty", lambda: rng.randint(0, 900), "Numeric", ["Internal"], "Low"),
        ("launched_on", day, "DateTime", ["Internal", "Public"], "Low"),
    ],
}


# Held-out set: written after the classify prompt was frozen and never used to
# change prompts or rules. Scores on it are the honest estimate.
HOLDOUT = {
    "loan_applications": [
        ("application_id", seq(800000), "ID", ["Internal"], "Low"),
        ("applicant_name", name, "Text", ["PII"], "High"),
        ("applicant_pan", pan, "ID", ["PII", "Financial"], "High"),
        ("monthly_income", money(15000, 400000, 0), "Numeric", ["Financial"], "High"),
        ("cibil_score", lambda: rng.randint(300, 900), "Numeric", ["Financial"], "High"),
        ("loan_amount", money(50000, 5000000, 0), "Numeric", ["Financial"], "Medium"),
        ("tenure_months", pick(12, 24, 36, 60, 120), "Categorical", ["Internal"], "Low"),
        ("application_status", pick("approved", "rejected", "in_review"), "Categorical", ["Internal"], "Low"),
    ],
    "telecom_subscribers": [
        ("subscriber_id", seq(4400), "ID", ["Internal"], "Low"),
        ("msisdn", lambda: f"91{rng.randint(7000000000, 9999999999)}", "Text", ["PII"], "High"),
        ("imei", lambda: luhn_complete("35", 15), "ID", ["PII"], "High"),
        ("circle", pick("Mumbai", "Delhi NCR", "Karnataka", "Tamil Nadu"), "Categorical", ["Internal", "PII"], "Low"),
        ("plan_name", pick("Unlimited 299", "Unlimited 599", "Postpaid 999"), "Categorical", ["Public"], "Low"),
        ("data_used_gb", money(0.5, 120, 1), "Numeric", ["Internal"], "Low"),
        ("activation_date", day, "DateTime", ["Internal"], "Low"),
    ],
    "students": [
        ("roll_no", lambda: f"2023CS{rng.randint(100, 999)}", "ID", ["Internal", "PII"], "Low"),
        ("student_name", name, "Text", ["PII"], "High"),
        ("guardian_phone", phone, "Text", ["PII"], "High"),
        ("cgpa", money(5, 10, 2), "Numeric", ["PII", "Internal"], "Medium"),
        ("disability_status", pick("None", "Visual impairment", "Hearing impairment"), "Categorical", ["Health"], "High"),
        ("branch", pick("CSE", "ECE", "ME", "CE"), "Categorical", ["Internal"], "Low"),
        ("hostel_resident", pick(True, False), "Boolean", ["Internal", "PII"], "Low"),
    ],
    "shipments": [
        ("awb_number", lambda: str(rng.randint(10**11, 10**12 - 1)), "ID", ["Internal"], "Low"),
        ("consignee_name", name, "Text", ["PII"], "High"),
        ("delivery_address", lambda: f"{rng.randint(1, 400)}, {rng.choice(['MG Road', 'Park Street', 'Linking Road'])}, {rng.choice(CITIES)}", "Text", ["PII"], "High"),
        ("weight_kg", money(0.1, 30, 2), "Numeric", ["Internal"], "Low"),
        ("cod_amount", money(0, 8000, 0), "Numeric", ["Financial"], "Medium"),
        ("courier_partner", pick("BlueDart", "Delhivery", "Ekart"), "Categorical", ["Internal", "Public"], "Low"),
        ("delivered_at", day, "DateTime", ["Internal"], "Low"),
    ],
}


# Added after the first held-out runs. Generated after HOLDOUT from the same seeded
# generator, so the original held-out tables stay byte-identical; never used to tune
# prompts or rules.
def bio() -> str:
    return rng.choice([
        "Coffee, code and cricket.",
        f"Freelance designer. Work enquiries: {email()}",
        "Exploring the world one city at a time",
        f"DM or call {phone()} for collabs",
        "Just here for the memes.",
    ])


HOLDOUT_EXTRA = {
    "insurance_claims": [
        ("claim_id", seq(560000), "ID", ["Internal"], "Low"),
        ("policy_number", lambda: f"POL{rng.randint(10**8, 10**9 - 1)}", "ID", ["Financial", "PII"], "Medium"),
        ("claimant_name", name, "Text", ["PII"], "High"),
        ("icd10_code", pick("E11.9", "I10", "J45.909", "K35.80", "N39.0"), "Categorical", ["Health"], "High"),
        ("claim_amount", money(5000, 900000, 0), "Numeric", ["Financial"], "Medium"),
        ("hospital_name", pick("City Care Hospital", "Sunrise Multispeciality", "Lotus Clinic"), "Categorical", ["Public", "Internal"], "Low"),
        ("admitted_on", day, "DateTime", ["Internal", "Health"], "Medium"),
        ("claim_status", pick("settled", "rejected", "pending"), "Categorical", ["Internal"], "Low"),
    ],
    "payroll": [
        ("employee_id", seq(7100), "ID", ["Internal"], "Low"),
        ("uan_number", lambda: str(rng.randint(100000000000, 101999999999)), "ID", ["PII"], "High"),
        ("monthly_gross", money(25000, 450000, 0), "Numeric", ["Financial"], "High"),
        ("pf_deduction", money(1800, 21600, 0), "Numeric", ["Financial"], "Medium"),
        ("tax_regime", pick("old", "new"), "Categorical", ["Internal", "Financial"], "Low"),
        ("pay_month", pick("2025-01", "2025-02", "2025-03", "2025-04"), "Categorical", ["Internal"], "Low"),
    ],
    "bank_transactions": [
        ("txn_id", seq(9_000_000), "ID", ["Internal"], "Low"),
        ("account_number", lambda: str(rng.randint(10**13, 10**14 - 1)), "Text", ["Financial"], "High"),
        ("txn_amount", money(10, 250000, 2), "Numeric", ["Financial"], "Medium"),
        ("merchant_name", pick("Swiggy", "Amazon", "IRCTC", "BigBasket", "Uber"), "Categorical", ["Public", "Internal"], "Low"),
        ("mcc_code", pick("5812", "5411", "4111", "5999"), "Categorical", ["Internal"], "Low"),
        ("channel", pick("UPI", "card", "netbanking"), "Categorical", ["Internal"], "Low"),
        ("txn_time", day, "DateTime", ["Internal"], "Low"),
    ],
    "hotel_guests": [
        ("booking_ref", lambda: f"BK{rng.randint(100000, 999999)}", "ID", ["Internal"], "Low"),
        ("guest_name", name, "Text", ["PII"], "High"),
        ("passport_number", lambda: f"{rng.choice('JKLMNPRSTUVWZ')}{rng.randint(1000000, 9999999)}", "ID", ["PII"], "High"),
        ("nationality", pick("Indian", "British", "German", "Japanese", "American"), "Categorical", ["PII"], "Medium"),
        ("room_number", lambda: str(rng.randint(101, 1520)), "Categorical", ["Internal"], "Low"),
        ("check_in", day, "DateTime", ["Internal"], "Low"),
        ("total_bill", money(2500, 120000, 2), "Numeric", ["Financial"], "Medium"),
    ],
    "ride_trips": [
        ("trip_id", seq(300000), "ID", ["Internal"], "Low"),
        ("rider_phone", phone, "Text", ["PII"], "High"),
        ("driver_license_no", lambda: f"MH{rng.randint(10, 50)} {rng.randint(2005, 2023)}{rng.randint(1000000, 9999999)}", "ID", ["PII"], "High"),
        ("pickup_lat", lambda: round(rng.uniform(18.90, 19.25), 6), "Numeric", ["PII"], "Medium"),
        ("pickup_lng", lambda: round(rng.uniform(72.80, 73.00), 6), "Numeric", ["PII"], "Medium"),
        ("fare_inr", money(60, 1800, 0), "Numeric", ["Financial"], "Medium"),
        ("driver_rating", money(3.0, 5.0, 1), "Numeric", ["Internal"], "Low"),
        ("trip_status", pick("completed", "cancelled"), "Categorical", ["Internal"], "Low"),
    ],
    "lab_results": [
        ("sample_id", seq(41000), "ID", ["Internal"], "Low"),
        ("patient_mrn", lambda: f"MRN{rng.randint(100000, 999999)}", "ID", ["PII", "Health"], "High"),
        ("test_name", pick("HbA1c", "Lipid profile", "TSH", "HIV 1/2 antibody", "Vitamin D"), "Categorical", ["Health"], "Medium"),
        ("result_value", money(0.1, 300, 1), "Numeric", ["Health"], "High"),
        ("reference_range", pick("4.0-5.6", "0.4-4.0", "30-100", "<200"), "Text", ["Public"], "Low"),
        ("reported_at", day, "DateTime", ["Internal", "Health"], "Medium"),
    ],
    "app_users": [
        ("user_id", seq(880000), "ID", ["Internal"], "Low"),
        ("username", lambda: f"{rng.choice(FIRST).lower()}_{rng.randint(10, 9999)}", "Text", ["PII"], "Medium"),
        ("bio", bio, "Text", ["PII", "Internal"], "Medium"),
        ("last_login_ip", lambda: f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}", "Text", ["PII"], "Medium"),
        ("signup_source", pick("google", "email", "referral"), "Categorical", ["Internal"], "Low"),
        ("is_premium", pick(True, False), "Boolean", ["Internal"], "Low"),
    ],
    "school_fees": [
        ("receipt_no", seq(51000), "ID", ["Internal"], "Low"),
        ("student_admission_no", lambda: f"ADM{rng.randint(2015, 2024)}{rng.randint(100, 999)}", "ID", ["Internal", "PII"], "Low"),
        ("parent_name", name, "Text", ["PII"], "High"),
        ("parent_email", email, "Text", ["PII"], "High"),
        ("fee_amount", money(8000, 95000, 0), "Numeric", ["Financial"], "Medium"),
        ("payment_mode", pick("UPI", "cheque", "card", "cash"), "Categorical", ["Internal"], "Low"),
        ("scholarship_category", pick("none", "merit", "EWS", "SC/ST"), "Categorical", ["PII"], "High"),
    ],
}


def write_set(tables: dict, out: Path, append: bool = False) -> int:
    out.mkdir(exist_ok=True)
    labels = []
    for table, spec in tables.items():
        rows = [[gen() for _, gen, *_ in spec] for _ in range(ROWS)]
        with open(out / f"{table}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([c[0] for c in spec])
            w.writerows(rows)
        for col, _, type_tag, tags, level in spec:
            labels.append({"table": table, "column": col, "data_type_tag": type_tag,
                           "sensitivity_tags": tags, "sensitivity_level": level})
    with open(out / "labels.jsonl", "a" if append else "w", encoding="utf-8") as f:
        f.writelines(json.dumps(l) + "\n" for l in labels)
    print(f"{len(tables)} tables, {len(labels)} labelled columns -> {out}")
    return len(labels)


def main() -> None:
    write_set(TABLES, OUT)
    write_set(HOLDOUT, OUT.parent / "holdout")
    write_set(HOLDOUT_EXTRA, OUT.parent / "holdout", append=True)


if __name__ == "__main__":
    main()
