"""App settings, read once from the environment (app.yaml sets them on Databricks)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    warehouse_id: str
    results_catalog: str
    results_schema: str
    lakebase_endpoint: str
    seed_dir: Path
    static_dir: Path
    access_ttl_s: int
    runner_job_id: int | None  # recon-runner job; None disables Run now and schedules
    users_group: str = "recon-studio-users"
    investigators_group: str = "recon-studio-investigators"
    # Who sees the Connections screen (besides workspace admins).
    connection_admins_group: str = "admins"

    def results_table(self, name: str) -> str:
        return f"`{self.results_catalog}`.`{self.results_schema}`.`{name}`"


def load() -> Settings:
    return Settings(
        warehouse_id=os.environ["DATABRICKS_WAREHOUSE_ID"],
        results_catalog=os.environ.get("RESULTS_CATALOG", "sandbox"),
        results_schema=os.environ.get("RESULTS_SCHEMA", "recon_results"),
        # Injected by the postgres app resource; the explicit value is the fallback.
        lakebase_endpoint=os.environ.get("LAKEBASE_ENDPOINT")
        or os.environ["RECON_LAKEBASE_ENDPOINT"],
        seed_dir=Path(os.environ.get("RECON_SEED_DIR", APP_ROOT / "seed_configs")),
        static_dir=APP_ROOT / "static",
        access_ttl_s=int(os.environ.get("RECON_ACCESS_TTL_S", "60")),
        runner_job_id=int(os.environ["RECON_RUNNER_JOB_ID"])
        if os.environ.get("RECON_RUNNER_JOB_ID")
        else None,
        users_group=os.environ.get("RECON_USERS_GROUP", "recon-studio-users"),
        investigators_group=os.environ.get(
            "RECON_INVESTIGATORS_GROUP", "recon-studio-investigators"
        ),
        connection_admins_group=os.environ.get("RECON_CONNECTION_ADMINS_GROUP", "admins"),
    )
