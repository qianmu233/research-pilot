"""Independently reproduce the frozen decimal table answers in SQLite SQL."""
import argparse
import sqlite3
from decimal import Decimal
from pathlib import Path

from scripts.evaluate_retail_business import read, save

MICRO = Decimal(1_000_000)


def sql_answers(conn, case, contract):
    conn.execute("DELETE FROM sample")
    conn.executemany("INSERT INTO sample VALUES(?,?,?,?)",
                     ((line, day, sku, int(Decimal(str(net)) * MICRO)) for line, day, sku, _, _, net in case["rows"]))
    count, net = conn.execute("SELECT COUNT(*), SUM(net_micro) FROM sample").fetchone()
    result = {"rows": count, "sales_total": net / MICRO, "sales_mean": Decimal(net) / count / MICRO}
    if case["type"] == "grouped":
        rows = conn.execute("SELECT sku,SUM(net_micro) FROM sample GROUP BY sku ORDER BY sku COLLATE BINARY LIMIT 2")
        result.update({f"group_{n}_total": value / MICRO for n, (_, value) in enumerate(rows, 1)})
    if case["type"] == "ranking":
        rows = conn.execute("SELECT sku,SUM(net_micro) FROM sample GROUP BY sku ORDER BY 2 DESC,sku COLLATE BINARY LIMIT 2")
        for index, (sku, value) in enumerate(rows, 1):
            result.update({f"rank_{index}_sku": sku, f"rank_{index}_sales": value / MICRO})
    if case["type"] in {"chart", "growth"}:
        rows = conn.execute("SELECT day,SUM(net_micro) FROM sample GROUP BY day ORDER BY day LIMIT 2").fetchall()
        assert [day for day, _ in rows] == contract["days"]
        before, after = (value / MICRO for _, value in rows)
        result.update(day_1_sales=before, day_2_sales=after)
        if case["type"] == "growth":
            diff = after - before
            result.update(delta=diff, growth_percent=diff / before * 100 if before > 0 else None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args()
    tables = read(args.folder / "frozen-cases.json")["tables"]
    contracts = read(args.folder / "table-references.json")
    checks = []
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE sample (line INTEGER PRIMARY KEY,day TEXT,sku TEXT,net_micro INTEGER)")
        for case in tables:
            reference = contracts[case["id"]]
            actual = sql_answers(conn, case, reference)
            expected = reference["expected"]
            assert actual.keys() == expected.keys()
            fields = {key: (abs(value - Decimal(str(expected[key]))) <= Decimal("0.00000001")
                            if isinstance(value, Decimal) else value == expected[key])
                      for key, value in actual.items()}
            checks.append({"id": case["id"], "fields_match": fields})
    save(args.folder / "table-sql-verification.json", {"sqlite": sqlite3.sqlite_version, "checked": checks})
    assert all(all(row["fields_match"].values()) for row in checks)
    print(len(checks), "table references match SQLite", flush=True)


if __name__ == "__main__":
    main()
