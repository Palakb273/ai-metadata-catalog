import pandas as pd
import pytest

from parser import parse_csv, parse_sql
from profiler import detect_patterns, profile_series

MULTI_TABLE_SQL = """
CREATE TABLE customers (
  id SERIAL PRIMARY KEY,
  email VARCHAR(255) NOT NULL UNIQUE,
  pan_number CHAR(10),
  created_at TIMESTAMP DEFAULT NOW()
);
CREATE TABLE orders (
  id BIGINT PRIMARY KEY,
  customer_id INT REFERENCES customers(id),
  amount DECIMAL(10,2),
  status TEXT
);
"""

MYSQL_SQL = """
CREATE TABLE `payments` (
  `id` int NOT NULL,
  `order_id` int NOT NULL,
  `card_last4` varchar(4) COMMENT 'last four digits of the card',
  PRIMARY KEY (`id`),
  CONSTRAINT `fk_order` FOREIGN KEY (`order_id`) REFERENCES `orders` (`id`)
) ENGINE=InnoDB;
"""


def test_multi_table_sql_extracts_tables_columns_and_fk():
    r = parse_sql(MULTI_TABLE_SQL)
    assert r["tables"] == ["customers", "orders"]
    names = [c["column_name"] for c in r["columns"]]
    assert "customers.email" in names and "orders.amount" in names
    types = {c["column_name"]: c["inferred_type"] for c in r["columns"]}
    assert types["customers.id"] == "Integer"
    assert types["orders.amount"] == "Float"
    assert types["customers.created_at"] == "DateTime"
    assert r["relationships"] == [
        {"from_table": "orders", "from_column": "customer_id", "to_table": "customers", "to_column": "id"}
    ]


def test_mysql_dialect_with_comments_and_table_level_fk():
    r = parse_sql(MYSQL_SQL)
    assert r["schema_name"] == "payments"
    card = next(c for c in r["columns"] if c["column_name"] == "card_last4")
    assert card["profile"]["comment"] == "last four digits of the card"
    assert {"from_table": "payments", "from_column": "order_id",
            "to_table": "orders", "to_column": "id"} in r["relationships"]


def test_sql_without_create_table_is_rejected():
    with pytest.raises(ValueError):
        parse_sql("SELECT 1;")


def test_csv_columns_get_profiles():
    csv = b"user_id,email,salary\n1,a@x.com,50000\n2,b@y.org,62000\n3,,58000\n"
    r = parse_csv(csv, "employees.csv")
    by_name = {c["column_name"]: c for c in r["columns"]}
    assert r["schema_name"] == "employees"
    assert by_name["email"]["profile"]["pattern_matches"] == {"email": 1.0}
    assert by_name["salary"]["profile"]["min"] == 50000.0
    assert by_name["email"]["profile"]["null_pct"] == pytest.approx(33.3)


@pytest.mark.parametrize("values,expected", [
    (["ABCDE1234F", "PQRST9876Z"], "pan"),
    (["2345 6789 0123", "9876 5432 1098"], "aadhaar"),
    (["4111 1111 1111 1111", "5500-0000-0000-0004"], "credit_card"),
])
def test_indian_and_financial_patterns(values, expected):
    assert expected in detect_patterns(values)


def test_random_16_digit_numbers_fail_luhn():
    assert "credit_card" not in detect_patterns(["1234567812345678", "1111222233334445"])


def test_profile_handles_all_null_column():
    p = profile_series(pd.Series([None, None], dtype=object))
    assert p["null_pct"] == 100.0 and p["distinct_count"] == 0


def test_mixed_dialect_file_parses_statement_by_statement():
    r = parse_sql(MULTI_TABLE_SQL + MYSQL_SQL)
    assert r["tables"] == ["customers", "orders", "payments"]
    assert len(r["relationships"]) == 2


def test_split_ignores_semicolons_in_strings_and_comments():
    from parser import split_statements
    sql = "CREATE TABLE a (x INT COMMENT 'a;b'); -- note; here\nCREATE TABLE b (y INT);"
    assert len(split_statements(sql)) == 2


def test_dates_and_short_numbers_are_not_phones():
    assert "phone" not in detect_patterns(["2025-01-14", "2025-02-03", "2025-03-21"])
    assert "phone" not in detect_patterns(["123-456", "98-76-54"])
    assert "phone" in detect_patterns(["+91 98100 11223", "(415) 555-0132"])
