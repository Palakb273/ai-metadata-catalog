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
    ("SELECT * FROM pg_catalog.pg_user", "not in the catalog"),
    ("SELECT table_name FROM information_schema.tables", "not in the catalog"),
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
