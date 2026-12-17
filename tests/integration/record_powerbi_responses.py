"""Record Power BI REST answers for the contract test (PB6).

Calls the API through a Unity Catalog HTTP connection with `http_request`, on a SQL
warehouse, as you (you need USE CONNECTION). Writes tests/fixtures/powerbi/*.json, with
people's names and e-mail addresses replaced. Re-record when the service changes:

    python tests/integration/record_powerbi_responses.py --profile target \
        --warehouse <id> --connection recon_pbi --workspace <guid> --dataset <guid>

Needs only the Databricks CLI (for the token and host) and the standard library.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "fixtures" / "powerbi"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PERSONAL_KEYS = {"configuredBy", "displayName", "emailAddress", "identifier", "upn"}

GRID = (
    "EVALUATE\nSUMMARIZECOLUMNS(\n    'Orders'[Month],\n    'Orders'[Region],\n"
    '    "sales", [Sales Amount],\n    "orders", [Order Count]\n)'
)
_GRID_TABLE = GRID.removeprefix("EVALUATE\n")
COUNT = f'EVALUATE\nROW("__rows", COUNTROWS({_GRID_TABLE}))'
BAD_MEASURE = "EVALUATE\nSUMMARIZECOLUMNS(\n    'Orders'[Region],\n    \"x\", [No Such Measure]\n)"


def cli(*args: str) -> str:
    return subprocess.run(["databricks", *args], check=True, capture_output=True, text=True).stdout


def scrub(value):
    if isinstance(value, dict):
        return {
            k: ("redacted" if k in PERSONAL_KEYS and isinstance(v, str) else scrub(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        return EMAIL.sub("someone@example.com", value)
    return value


class Recorder:
    def __init__(self, profile: str, warehouse: str, connection: str):
        env = json.loads(cli("auth", "env", "--profile", profile))["env"]
        self.host = env["DATABRICKS_HOST"].rstrip("/")
        self.token = json.loads(cli("auth", "token", "--profile", profile))["access_token"]
        self.warehouse = warehouse
        self.connection = connection

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        path, _, query = path.partition("?")
        sql = f"SELECT http_request(conn => '{self.connection}', method => :method, path => :path"
        params = [{"name": "method", "value": method}, {"name": "path", "value": path}]
        if query:
            sql += ", params => from_json(:params, 'map<string,string>')"
            params.append(
                {"name": "params", "value": json.dumps(dict(urllib.parse.parse_qsl(query)))}
            )
        if body is not None:
            sql += ", json => :body"
            params.append({"name": "body", "value": json.dumps(body)})
        req = urllib.request.Request(
            f"{self.host}/api/2.0/sql/statements",
            data=json.dumps(
                {
                    "warehouse_id": self.warehouse,
                    "statement": sql + ") AS r",
                    "parameters": params,
                    "wait_timeout": "50s",
                }
            ).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            answer = json.load(resp)
        status = answer["status"]
        if status["state"] != "SUCCEEDED":
            return failed(status.get("error", {}).get("message", ""))
        r = json.loads(answer["result"]["data_array"][0][0])
        if (r["text"] or "").startswith("[REMOTE_FUNCTION_HTTP_FAILED_ERROR]"):
            # On a warehouse a non-2xx answer is a row holding the failure message.
            return failed(r["text"])
        return int(r["status_code"]), json.loads(r["text"] or "null")


def failed(message: str) -> tuple[int, dict]:
    m = re.search(r"failed with code (\d{3})", message)
    start, end = message.find("{"), message.rfind("}")
    if not m or start < 0:
        raise RuntimeError(message[:500])
    return int(m.group(1)), json.loads(message[start : end + 1].replace("\\'", "'"))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--profile", required=True)
    p.add_argument("--warehouse", required=True)
    p.add_argument("--connection", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--dataset", required=True)
    a = p.parse_args()
    rec = Recorder(a.profile, a.warehouse, a.connection)
    ds = f"/groups/{a.workspace}/datasets/{a.dataset}"

    def query(dax: str) -> tuple[int, dict]:
        body = {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}}
        return rec.call("POST", f"{ds}/executeQueries", body)

    calls = {
        "groups": lambda: rec.call("GET", "/groups"),
        "datasets": lambda: rec.call("GET", f"/groups/{a.workspace}/datasets"),
        "refreshes": lambda: rec.call("GET", f"{ds}/refreshes?$top=5"),
        "grid": lambda: query(GRID),
        "count": lambda: query(COUNT),
        "info_tables": lambda: query("EVALUATE INFO.VIEW.TABLES()"),
        "info_columns": lambda: query("EVALUATE INFO.VIEW.COLUMNS()"),
        "info_measures": lambda: query("EVALUATE INFO.VIEW.MEASURES()"),
        "error_unknown_measure": lambda: query(BAD_MEASURE),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    for name, call in calls.items():
        status, body = call()
        (OUT / f"{name}.json").write_text(
            json.dumps({"status": status, "body": scrub(body)}, indent=1, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        print(f"{name}: HTTP {status}")


if __name__ == "__main__":
    main()
