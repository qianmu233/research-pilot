"""Export the existing UCI ERP data through SELECTs in a read-only transaction."""
import argparse
from decimal import Decimal
from pathlib import Path
import os
import sqlite3
import tempfile

DATASET = "uci-v1-full-572e36277c2390fb"
SHA = "572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb"
# One thousandth of a GBP is not sufficient for arbitrary ERP prices.
SCALE = 10000


def export(connection, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise ValueError("Snapshot already exists. Choose a new output filename.")
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temporary = Path(folder)/"retail.sqlite3"
        with sqlite3.connect(temporary) as target, connection.cursor() as cursor:
            cursor.execute("START TRANSACTION READ ONLY")
            cursor.execute("SELECT source_sha256,raw_rows,line_rows FROM retail_dataset WHERE id=%s", (DATASET,))
            metadata = next(iter(cursor.fetchall()),None)
            if not metadata or metadata[0] != SHA:
                raise ValueError("UCI snapshot mismatch")
            target.execute("CREATE TABLE provenance (dataset TEXT,sha TEXT,original_rows INTEGER,rows INTEGER)")
            target.execute("INSERT INTO provenance VALUES(?,?,?,?)", (DATASET,*metadata))
            target.execute("""CREATE TABLE lines (row_id INTEGER PRIMARY KEY, day TEXT, invoice INTEGER,
                           sku TEXT, country TEXT, customer TEXT, qty INTEGER, amount INTEGER,
                           cancelled INTEGER, positive_price INTEGER)""")
            cursor.execute("""SELECT l.source_row, DATE(o.order_date), l.order_id, l.sku, o.country,
                       o.customer_code,l.quantity,l.quantity*l.unit_price,o.cancelled,l.unit_price>0
                FROM retail_line l JOIN retail_order o
                  ON o.dataset_id=l.dataset_id AND o.id=l.order_id WHERE l.dataset_id=%s""",(DATASET,))
            while batch := cursor.fetchmany(10000):
                rows = []
                for row in batch:
                    amount = Decimal(row[7])*SCALE
                    if amount != int(amount):
                        raise ValueError("Unexpected decimal precision")
                    rows.append((row[0],row[1].isoformat(),*row[2:7],int(amount),*row[8:]))
                target.executemany("INSERT INTO lines VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
            target.execute("CREATE INDEX lines_day ON lines(day)")
            actual = target.execute("SELECT COUNT(*),MIN(day),MAX(day) FROM lines").fetchone()
            if actual[0] != metadata[-1]:
                raise ValueError("Cleaned row count mismatch")
        target.close()
        connection.rollback()
        # Exclusive creation via hard link keeps a concurrent export from replacing a snapshot.
        os.link(temporary,path)
        return actual


def main():
    import pymysql
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=Path("data/retail-uci.sqlite3"))
    args = parser.parse_args()
    with pymysql.connect(host="127.0.0.1",port=int(os.environ["RETAIL_SNAPSHOT_MYSQL_PORT"]),
                         user=os.environ["RETAIL_SNAPSHOT_MYSQL_USER"],
                         password=os.environ["RETAIL_SNAPSHOT_MYSQL_PASSWORD"],database="erp",
                         read_timeout=120,cursorclass=pymysql.cursors.SSCursor) as connection:
        print(export(connection,args.out))


if __name__=="__main__":
    main()
