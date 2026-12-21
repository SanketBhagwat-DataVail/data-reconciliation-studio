"""Demo data: a small retail migration (Databricks' TPC-H sample tables -> a target schema).

The source is `samples.tpch` (read only). The target is a copy with planted errors, so a
check has something real to find. Every step is plain SQL on the target schema only.

    python scripts/demo_data.py seed            # (re)create the target, with all errors
    python scripts/demo_data.py fix-customers   # correct the phone numbers
    python scripts/demo_data.py fix-orders      # load the missing day of orders
    python scripts/demo_data.py break-orders    # remove it again, to repeat the demo
    python scripts/demo_data.py fix-parts       # correct the prices

Uses the Databricks CLI profile in --profile and runs as you.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time

SOURCE = "samples.tpch"
MISSING_DAY = "DATE'1995-03-15'"  # 3,103 orders

TABLES = ("region", "nation", "supplier", "partsupp", "customer", "part", "orders", "lineitem")


def steps(target: str) -> dict[str, list[str]]:
    s, t = SOURCE, target
    copy = [f"CREATE OR REPLACE TABLE {t}.{n} AS SELECT * FROM {s}.{n}" for n in TABLES]
    return {
        "seed": [
            f"CREATE SCHEMA IF NOT EXISTS {t} COMMENT 'Data Reconciliation Studio: demo target"
            " (TPC-H sample data with planted errors)'",
            *copy,
            # The country code was cut off for 1 customer in 500.
            f"UPDATE {t}.customer SET c_phone = substr(c_phone, 4) WHERE c_custkey % 500 = 0",
            # Prices lost their cents for 1 part in 250.
            f"UPDATE {t}.part SET p_retailprice = floor(p_retailprice) WHERE p_partkey % 250 = 0",
            # One daily load of orders never arrived.
            f"DELETE FROM {t}.orders WHERE o_orderdate = {MISSING_DAY}",
            # Rounding on 0.02% of order lines: inside the 0.1% the check allows.
            f"UPDATE {t}.lineitem SET l_extendedprice = round(l_extendedprice, 0)"
            " WHERE l_orderkey % 5000 = 0",
        ],
        "fix-customers": [
            f"MERGE INTO {t}.customer t USING {s}.customer s ON t.c_custkey = s.c_custkey"
            " WHEN MATCHED AND t.c_phone <> s.c_phone THEN UPDATE SET c_phone = s.c_phone"
        ],
        "fix-orders": [
            f"INSERT INTO {t}.orders SELECT * FROM {s}.orders s WHERE o_orderdate = {MISSING_DAY}"
            f" AND NOT EXISTS (SELECT 1 FROM {t}.orders t WHERE t.o_orderkey = s.o_orderkey)"
        ],
        "break-orders": [f"DELETE FROM {t}.orders WHERE o_orderdate = {MISSING_DAY}"],
        "fix-parts": [
            f"MERGE INTO {t}.part t USING {s}.part s ON t.p_partkey = s.p_partkey"
            " WHEN MATCHED AND t.p_retailprice <> s.p_retailprice"
            " THEN UPDATE SET p_retailprice = s.p_retailprice"
        ],
    }


def cli(profile: str, method: str, path: str, body: dict | None = None) -> dict:
    exe = shutil.which("databricks")
    if not exe:
        sys.exit("databricks CLI not found")
    cmd = [exe, "api", method, path, "--profile", profile]
    if body is not None:
        cmd += ["--json", json.dumps(body)]
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        sys.exit(out.stderr.strip() or out.stdout.strip())
    return json.loads(out.stdout)


def run(profile: str, warehouse: str, statement: str) -> None:
    r = cli(
        profile,
        "post",
        "/api/2.0/sql/statements",
        {"warehouse_id": warehouse, "statement": statement, "wait_timeout": "50s"},
    )
    while r["status"]["state"] in ("PENDING", "RUNNING"):
        time.sleep(2)
        r = cli(profile, "get", f"/api/2.0/sql/statements/{r['statement_id']}")
    if r["status"]["state"] != "SUCCEEDED":
        sys.exit(f"{r['status']}\n{statement}")
    print("ok:", statement[:90], *(r.get("result") or {}).get("data_array") or [])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("step", choices=list(steps("x")))
    p.add_argument("--target", default="sandbox.recon_demo")
    p.add_argument("--warehouse", default="5c7c72ebf856f7c4")
    p.add_argument("--profile", default="target")
    a = p.parse_args()
    for s in steps(a.target)[a.step]:
        run(a.profile, a.warehouse, s)


if __name__ == "__main__":
    main()
