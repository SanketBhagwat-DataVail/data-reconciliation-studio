"""PB0 Power BI connector spike: what the service principal can reach from serverless.

Each step records pass/fail with the HTTP status and the service's message, never a secret.
Credentials come from the `recon-studio` secret scope (pbi-tenant-id, pbi-client-id,
pbi-client-secret). Optional: --workspace-id and --dataset-id run a grid query.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

FABRIC_API = "https://api.fabric.microsoft.com/v1"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--src-path", required=True)
    p.add_argument("--scope", default="recon-studio")
    p.add_argument("--workspace-id", default="")
    p.add_argument("--dataset-id", default="")
    p.add_argument("--dims", default="", help="Table|Column|alias;...")
    p.add_argument("--measures", default="", help="Measure name|alias;...")
    args = p.parse_args()
    sys.path.insert(0, args.src_path)

    from databricks.sdk.runtime import dbutils

    from recon_engine.connectors.powerbi import (
        Dimension,
        Measure,
        OAuthTransport,
        PowerBIClient,
        PowerBIError,
        build_grid_query,
        parse_grid_response,
    )

    def secret(key: str) -> str:
        # Values pasted through a Windows shell can carry a BOM or a line ending.
        return dbutils.secrets.get(args.scope, key).strip().lstrip("﻿").strip()

    report: list[dict] = []

    def step(name: str, fn):
        try:
            detail = fn()
            report.append({"step": name, "ok": True, "detail": detail})
            return detail
        except (PowerBIError, urllib.error.URLError, OSError, KeyError, ValueError) as e:
            report.append({"step": name, "ok": False, "error": str(e)[:800]})
            return None

    transport = OAuthTransport(
        secret("pbi-tenant-id"), secret("pbi-client-id"), secret("pbi-client-secret")
    )
    client = PowerBIClient(transport)

    step("egress_and_token", lambda: {"token_length": len(transport._get_token())})

    groups = step(
        "powerbi_list_workspaces",
        lambda: [
            {"id": g["id"], "name": g["name"], "on_capacity": g.get("isOnDedicatedCapacity")}
            for g in client.list_workspaces()
        ],
    )

    def fabric_workspaces():
        req = urllib.request.Request(f"{FABRIC_API}/workspaces")
        req.add_header("Authorization", f"Bearer {transport._get_token()}")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return [w.get("displayName") for w in json.load(resp).get("value", [])]
        except urllib.error.HTTPError as e:
            raise PowerBIError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}") from e

    # The Fabric API accepts the same Entra app; the token audience differs, so this
    # step reports whether the Power BI token is accepted there too (informational).
    step("fabric_list_workspaces", fabric_workspaces)

    for g in groups or []:
        step(
            f"datasets[{g['name']}]",
            lambda g=g: [
                {"id": d["id"], "name": d["name"], "rls": d.get("isEffectiveIdentityRequired")}
                for d in client.list_datasets(g["id"])
            ],
        )

    if args.workspace_id and args.dataset_id and args.measures:
        dims = [Dimension(*d.split("|")) for d in args.dims.split(";") if d]
        meas = [Measure(*m.split("|")) for m in args.measures.split(";") if m]
        dax = build_grid_query(dims, meas)

        def grid():
            payload = client.execute_query(args.workspace_id, args.dataset_id, dax)
            rows = parse_grid_response(payload, dims, meas)
            return {"rows": len(rows), "sample": rows[:5]}

        step("execute_queries_grid", grid)
        step(
            "refresh_history",
            lambda: client.refresh_history(args.workspace_id, args.dataset_id),
        )

    print("PB0_REPORT " + json.dumps(report, default=str))


if __name__ == "__main__":
    main()
