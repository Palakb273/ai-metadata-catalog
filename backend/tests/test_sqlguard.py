import pytest

from sqlguard import Catalog, GuardError, catalog_from_metadata, check

CAT = Catalog({
    "customers": {"id": "Low", "full_name": "High", "email": "High", "city": "Medium"},
    "accounts": {"id": "Low", "customer_id": "Low", "balance": "Medium", "account_no": "High"},
})

ALLOWED = [
    "SELECT city, COUNT(*) FROM customers GROUP BY city",
    "SELECT COUNT(DISTINCT email) FROM customers",
    "SELECT c.city, SUM(a.balance) FROM customers c JOIN accounts a ON a.customer_id = c.id GROUP BY 1",
    "WITH x AS (SELECT city FROM customers) SELECT * FROM x",
    "SELECT * FROM (SELECT city FROM customers) t",
    "SELECT city FROM customers UNION SELECT 'none'",
]

DENIED = [
    ("SELECT email FROM customers", "High sensitivity"),
    ("SELECT upper(full_name) FROM customers", "High sensitivity"),
    ("SELECT c.full_name FROM customers AS c", "High sensitivity"),
    ("SELECT id FROM customers WHERE email = 'a@b.in'", "High sensitivity"),
    ("SELECT COUNT(CASE WHEN email LIKE 'a%' THEN 1 END) FROM customers", "High sensitivity"),
    ("SELECT COUNT(*) FILTER (WHERE email = 'x') FROM customers", "High sensitivity"),
    ("SELECT c.city FROM customers c WHERE c.id IN (SELECT customer_id FROM accounts WHERE account_no = '1')",
     "High sensitivity"),
    ("SELECT * FROM customers", "SELECT *"),
    ("SELECT a.* FROM accounts a", "SELECT *"),
    ("WITH x AS (SELECT * FROM customers) SELECT city FROM x", "SELECT *"),
    ("SELECT * FROM pg_catalog.pg_user", "outside this catalog's schema"),
    ("SELECT table_name FROM information_schema.tables", "outside this catalog's schema"),
    ("SELECT id FROM pg_user", "not in the catalog"),
    ("SELECT pg_sleep(10)", "pg_sleep"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("DELETE FROM customers WHERE id = 1", "Only read queries"),
    ("UPDATE accounts SET balance = 0 WHERE id = 1", "Only read queries"),
    ("DROP TABLE customers", "Only read queries"),
    ("SELECT 1; SELECT 2", "exactly one"),
    ("SELECT city INTO newtab FROM customers", "not allowed"),
    ("SELECT id FROM accounts FOR UPDATE", "not allowed"),
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed_queries_get_a_limit(sql):
    assert check(sql, CAT).endswith("LIMIT 100")


@pytest.mark.parametrize("sql,why", DENIED)
def test_denied_queries_explain_why(sql, why):
    with pytest.raises(GuardError, match=why):
        check(sql, CAT)


def test_limit_is_capped_not_raised():
    assert check("SELECT city FROM customers LIMIT 5000", CAT).endswith("LIMIT 100")
    assert check("SELECT city FROM customers LIMIT 7", CAT).endswith("LIMIT 7")


def test_catalog_from_metadata_uses_table_and_short_names():
    cat = catalog_from_metadata([
        {"column_name": "customers.email", "table": "customers", "sensitivity_level": "High"},
        {"column_name": "city", "table": "customers", "sensitivity_level": "Medium"},
        {"column_name": "loose_csv_column", "sensitivity_level": "Low"},  # no table: not queryable
    ])
    assert cat.tables == {"customers": {"email": "High", "city": "Medium"}}


# ── Schema qualifiers (both dialects) ──

def test_other_schema_with_a_catalogued_table_name_is_refused():
    # Same table name, different schema: its columns were never classified.
    with pytest.raises(GuardError, match="outside this catalog's schema"):
        check("SELECT city FROM staging.customers", CAT, schema="public")


def test_own_schema_qualifier_is_allowed():
    assert check("SELECT city FROM public.customers", CAT, schema="public").endswith("LIMIT 100")
    with pytest.raises(GuardError, match="outside"):
        check("SELECT city FROM public.customers", CAT)  # schema unknown: only unqualified names


# ── MySQL ──

MYSQL_ALLOWED = [
    "SELECT city, COUNT(*) FROM customers GROUP BY city",
    "SELECT `city` FROM `customers` LIMIT 5",
    "SELECT city FROM shop.customers",
]

MYSQL_DENIED = [
    ("SELECT email FROM customers", "High sensitivity"),
    ("SELECT * FROM mysql.user", "outside this catalog's schema"),
    ("SELECT table_name FROM information_schema.tables", "outside this catalog's schema"),
    ("SELECT city FROM other_db.customers", "outside this catalog's schema"),
    ("SELECT SLEEP(5)", "sleep"),
    ("SELECT BENCHMARK(100000000, MD5('a'))", "benchmark"),
    ("SELECT LOAD_FILE('/etc/passwd')", "load_file"),
    ("SELECT GET_LOCK('x', 10)", "get_lock"),
    ("SELECT city FROM customers INTO OUTFILE '/tmp/x'", "parse|not allowed"),
    ("DELETE FROM customers WHERE id = 1", "Only read queries"),
]


@pytest.mark.parametrize("sql", MYSQL_ALLOWED)
def test_mysql_allowed_keep_mysql_syntax(sql):
    out = check(sql, CAT, dialect="mysql", schema="shop")
    assert out.endswith("LIMIT 100") or out.endswith("LIMIT 5")


@pytest.mark.parametrize("sql,why", MYSQL_DENIED)
def test_mysql_denied(sql, why):
    with pytest.raises(GuardError, match=why):
        check(sql, CAT, dialect="mysql", schema="shop")


def test_mysql_output_uses_backticks():
    assert check("SELECT `city` FROM `customers`", CAT, dialect="mysql", schema="shop") == \
        "SELECT `city` FROM `customers` LIMIT 100"


def test_unknown_dialect():
    with pytest.raises(GuardError, match="Unsupported"):
        check("SELECT 1", CAT, dialect="oracle")
