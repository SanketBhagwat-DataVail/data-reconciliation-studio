"""PB0 checks (RLS excluded): executeQueries limits and throttling, model metadata, and a
Unity Catalog HTTP connection holding the service principal's credentials.

Runs as a job. Power BI calls use the service principal (secret scope); the UC connection
is created by the job's identity, used once through http_request, then dropped. Every
step reports its outcome; no secret or token is printed.

Limit queries need no data: they use GENERATESERIES on the sample model, so any model
in the workspace will do.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

PBI = "https://api.powerbi.com/v1.0/myorg"
FABRIC = "https://api.fabric.microsoft.com/v1"


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--src-path", required=True)
    p.add_argument("--scope", default="recon-studio")
    p.add_argument("--workspace-id", required=True)
    p.add_argument("--dataset-id", required=True)
    p.add_argument("--connection", default="recon_pbi_pb0_test")
    p.add_argument("--skip-throttle", default="false")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.src_path)
    from databricks.sdk.runtime import dbutils
    from pyspark.sql import SparkSession

    def secret(key: str) -> str:
        return dbutils.secrets.get(args.scope, key).strip().lstrip("﻿").strip()

    tenant, client_id, client_secret = (
        secret("pbi-tenant-id"),
        secret("pbi-client-id"),
        secret("pbi-client-secret"),
    )
    report: list[dict] = []

    def log(step, ok, detail):
        report.append({"step": step, "ok": ok, "detail": detail})
        print(f"STEP {step} ok={ok} {json.dumps(detail, default=str)[:2500]}", flush=True)

    def token(scope: str) -> str:
        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": scope,
            }
        ).encode()
        req = urllib.request.Request(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=body
        )
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)["access_token"]

    pbi_tok = token("https://analysis.windows.net/powerbi/api/.default")
    fab_tok = token("https://api.fabric.microsoft.com/.default")

    def http(method, url, tok, body=None, timeout=300):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {tok}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, dict(r.headers), raw, time.monotonic() - t0
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read(), time.monotonic() - t0

    exec_url = f"{PBI}/groups/{args.workspace_id}/datasets/{args.dataset_id}/executeQueries"

    def query(dax: str):
        """Raw executeQueries call: status, bytes, rows, error text (no client-side limits)."""
        s, h, raw, secs = http(
            "POST",
            exec_url,
            pbi_tok,
            {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}},
        )
        out = {"http": s, "bytes": len(raw), "seconds": round(secs, 2)}
        try:
            payload = json.loads(raw)
        except ValueError:
            out["body"] = raw[:300].decode(errors="replace")
            return out
        err = payload.get("error")
        res = (payload.get("results") or [{}])[0]
        err = err or res.get("error")
        tables = res.get("tables") or []
        if tables:
            err = err or tables[0].get("error")
            out["rows"] = len(tables[0].get("rows") or [])
        if err:
            out["error"] = json.dumps(err)[:600]
        if s == 429:
            out["retry_after"] = h.get("Retry-After")
        return out

    # ---- 1. limits: rows, values, response size
    def series(n, cols=1, pad=0):
        if cols == 1 and not pad:
            return f"EVALUATE GENERATESERIES ( 1, {n} )"
        extra = [f'"c{i}", [Value]' for i in range(1, cols)]
        if pad:
            extra.append(f'"pad", REPT ( "x", {pad} )')
        cols_dax = ", ".join(extra)
        return f'EVALUATE SELECTCOLUMNS ( GENERATESERIES ( 1, {n} ), "v", [Value], {cols_dax} )'

    for label, dax, expect in [
        ("rows_99999", series(99_999), "all rows"),
        ("rows_100000", series(100_000), "all rows (at the limit)"),
        ("rows_100001", series(100_001), "over the row limit"),
        ("rows_150000", series(150_000), "over the row limit"),
        ("values_950k", series(95_000, cols=10), "950,000 values"),
        ("values_1045k", series(95_000, cols=11), "1,045,000 values: over the value limit"),
        ("bytes_about_18MB", series(60_000, cols=1, pad=300), "about 18 MB: over 15 MB"),
    ]:
        r = query(dax)
        r["expect"] = expect
        log(f"limit_{label}", r.get("http") == 200 and "error" not in r, r)

    # ---- 2. throttling: 130 tiny queries, 10 at a time
    if args.skip_throttle.lower() != "true":
        t0 = time.monotonic()
        with ThreadPoolExecutor(10) as pool:
            results = list(pool.map(lambda _: query('EVALUATE ROW ( "x", 1 )'), range(130)))
        elapsed = round(time.monotonic() - t0, 1)
        codes: dict[str, int] = {}
        for r in results:
            codes[str(r["http"])] = codes.get(str(r["http"]), 0) + 1
        first_429 = next((r for r in results if r["http"] == 429), None)
        log(
            "throttle_130_queries",
            True,
            {"seconds": elapsed, "status_counts": codes, "first_429": first_429},
        )

    # ---- 3. metadata
    r = query("EVALUATE INFO.VIEW.MEASURES ( )")
    log("metadata_info_function_via_executeQueries", r.get("http") == 200 and "error" not in r, r)

    def get_definition(fmt: str | None):
        model = f"{FABRIC}/workspaces/{args.workspace_id}/semanticModels/{args.dataset_id}"
        url = f"{model}/getDefinition"
        if fmt:
            url += f"?format={fmt}"
        s, h, raw, _ = http("POST", url, fab_tok, {})
        if s == 202:
            loc = h.get("Location")
            op = h.get("x-ms-operation-id")
            for _ in range(60):
                time.sleep(int(h.get("Retry-After", 3) or 3))
                s2, _, raw2, _ = http("GET", loc, fab_tok)
                st = json.loads(raw2 or b"{}").get("status")
                if st == "Succeeded":
                    s, _, raw, _ = http("GET", f"{FABRIC}/operations/{op}/result", fab_tok)
                    break
                if st in ("Failed", "Undefined"):
                    raise RuntimeError(raw2[:500])
        if s != 200:
            raise RuntimeError(f"HTTP {s}: {raw[:500]!r}")
        parts = json.loads(raw)["definition"]["parts"]
        return {p["path"]: base64.b64decode(p["payload"]).decode("utf-8") for p in parts}

    try:
        tmdl = get_definition("TMDL")
        measures = []
        for path, text in tmdl.items():
            if path.endswith(".tmdl"):
                measures += re.findall(r"^\s*measure\s+'?([^'=\n]+?)'?\s*=", text, re.M)
        log(
            "metadata_fabric_getDefinition_tmdl",
            bool(measures),
            {"parts": sorted(tmdl), "measures": measures},
        )
    except Exception as e:  # noqa: BLE001 - report and continue
        log("metadata_fabric_getDefinition_tmdl", False, str(e)[:800])
    try:
        bim = json.loads(get_definition("TMSL")["model.bim"])
        tables = {
            t["name"]: {
                "columns": [c["name"] for c in t.get("columns", [])],
                "measures": [m["name"] for m in t.get("measures", [])],
            }
            for t in bim["model"]["tables"]
        }
        log("metadata_fabric_getDefinition_bim", True, tables)
    except Exception as e:  # noqa: BLE001
        log("metadata_fabric_getDefinition_bim", False, str(e)[:800])

    # ---- 4. UC HTTP connection with the service principal's credentials
    spark = SparkSession.builder.getOrCreate()
    conn = args.connection
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", conn):
        raise SystemExit("bad connection name")

    def sql_str(v: str) -> str:
        return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"

    created = False
    try:
        spark.sql(f"DROP CONNECTION IF EXISTS {conn}")
        spark.sql(
            f"""CREATE CONNECTION {conn} TYPE HTTP OPTIONS (
                host 'https://api.powerbi.com', port '443', base_path '/v1.0/myorg',
                client_id {sql_str(client_id)},
                client_secret secret({sql_str(args.scope)}, 'pbi-client-secret'),
                oauth_scope 'https://analysis.windows.net/powerbi/api/.default',
                token_endpoint {sql_str(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token")}
            )"""
        )
        created = True
        log("uc_connection_create", True, {"name": conn, "client_secret": "secret() reference"})
    except Exception as e:  # noqa: BLE001
        log("uc_connection_create", False, str(e)[:800])

    if created:
        for label, stmt in [
            (
                "uc_http_request_list_groups",
                f"SELECT http_request(conn => '{conn}', method => 'GET', path => '/groups') AS r",
            ),
            (
                "uc_http_request_execute_queries",
                f"""SELECT http_request(conn => '{conn}', method => 'POST',
                    path => '/groups/{args.workspace_id}/datasets/{args.dataset_id}/executeQueries',
                    json => to_json(named_struct('queries', array(named_struct(
                        'query', 'EVALUATE ROW("n", [Order Count])'))))) AS r""",
            ),
        ]:
            try:
                row = spark.sql(stmt).collect()[0]["r"]
                log(
                    label,
                    row["status_code"] == 200,
                    {"status_code": row["status_code"], "text": (row["text"] or "")[:400]},
                )
            except Exception as e:  # noqa: BLE001
                log(label, False, str(e)[:800])
        spark.sql(f"DROP CONNECTION IF EXISTS {conn}")
        log("uc_connection_dropped", True, conn)

    print("PB0_CHECKS_REPORT " + json.dumps(report, default=str))


if __name__ == "__main__":
    main()
