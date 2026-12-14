"""Run now, run monitoring and schedules (M5): the Jobs side.

Every run is a run of the bundle's `recon-runner` job, which runs as that job's own
identity (the runner). The app's service principal can start and cancel its runs
(CAN_MANAGE_RUN through the app resource); the app first checks, as the signed-in user,
that the user can read both tables, so nobody uses the runner's access to read more than
they could themselves.

Schedules are one small job per definition, owned by the app's service principal. Its
only task is a Run Job task that starts `recon-runner` with that definition's latest
config, so scheduled runs use the same runner identity. It fails when the runner fails,
and the runner fails on a breached threshold for scheduled runs, so the schedule job's
failure email reports both errors and breaches.

The functions here build request bodies and read responses; they do no I/O.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from datetime import UTC, datetime

from recon_engine.verdicts import legacy_run_status

# Lifecycle states of a job run (Jobs API RunLifeCycleState).
WAITING = {"QUEUED", "PENDING", "BLOCKED", "WAITING_FOR_RETRY"}
ACTIVE = WAITING | {"RUNNING", "TERMINATING"}

# The Jobs API rejects job parameters whose JSON form is over 10,000 characters in
# total (found in the M5 live test; not documented). The config travels compact and
# zlib-compressed, which fits configs of roughly 30 kB of JSON; the rest of the
# parameters need well under 1,000 characters.
MAX_JOB_PARAMS_CHARS = 10_000
MAX_CONFIG_B64 = 9_000

_CRON_FIELD = re.compile(r"^[0-9A-Za-z*?,/#\-]+$")
_CRON_RANGES = [
    ("seconds", 0, 59),
    ("minutes", 0, 59),
    ("hours", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("day of week", 1, 7),
    ("year", 1970, 2199),
]
_TZ = re.compile(r"^(UTC|[A-Za-z]+(?:/[A-Za-z0-9_+\-]+){1,2})$")
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
MAX_RECIPIENTS = 10


class ScheduleError(ValueError):
    pass


def encode_config(config_text: str) -> str:
    """Config JSON -> compact, zlib-compressed, base64url (the runner's --config-b64)."""
    compact = json.dumps(json.loads(config_text), separators=(",", ":"), ensure_ascii=False)
    packed = zlib.compress(compact.encode("utf-8"), level=9)
    return base64.urlsafe_b64encode(packed).decode("ascii")


def run_parameters(
    *,
    config_text: str,
    config_version_id: str,
    definition_id: str,
    requested_by: str,
    fail_on_breach: bool,
) -> dict[str, str]:
    """Job parameters for one runner run of a saved config version."""
    b64 = encode_config(config_text)
    if len(b64) > MAX_CONFIG_B64:
        raise ValueError(
            f"This configuration is too large to run from the app ({len(b64)} characters"
            f" compressed; the limit is {MAX_CONFIG_B64}). Split it into smaller"
            " reconciliations, or run it from a config file with the runner job."
        )
    return {
        "config_path": "",
        "config_b64": b64,
        "config_version_id": config_version_id,
        "definition_id": definition_id,
        "requested_by": requested_by,
        "fail_on_breach": "true" if fail_on_breach else "false",
    }


# ---------- schedules ----------


def check_schedule(cron: str, timezone: str, notify: list[str]) -> tuple[str, str, list[str]]:
    """Normalize and sanity-check a schedule; the Jobs API does the full cron check."""
    cron = " ".join(cron.split())
    fields = cron.split(" ")
    if len(fields) not in (6, 7) or not all(_CRON_FIELD.match(f) for f in fields):
        raise ScheduleError(
            "The schedule must be a Quartz cron expression with 6 or 7 fields,"
            " for example '0 0 6 * * ?' (every day at 06:00)."
        )
    # The Jobs API accepts out-of-range numbers (minute 99) and then never fires.
    for field, (name, lo, hi) in zip(fields, _CRON_RANGES, strict=False):
        for part in field.split(","):
            base, _, step = part.partition("/")
            nums = [n for n in re.split(r"[-#]", base) if n.isdigit()]
            if any(not lo <= int(n) <= hi for n in nums) or (step and not step.isdigit()):
                raise ScheduleError(f"The {name} field {field!r} is out of range ({lo}-{hi}).")
    if not _TZ.match(timezone):
        raise ScheduleError(f"Unknown time zone {timezone!r}; use a name like Europe/London.")
    emails = []
    for e in notify:
        e = e.strip()
        if not e:
            continue
        if not _EMAIL.match(e):
            raise ScheduleError(f"{e!r} is not an email address.")
        if e.lower() not in (x.lower() for x in emails):
            emails.append(e)
    if not emails:
        raise ScheduleError("Add at least one email address to notify when a run fails.")
    if len(emails) > MAX_RECIPIENTS:
        raise ScheduleError(f"At most {MAX_RECIPIENTS} email addresses.")
    return cron, timezone, emails


def schedule_job_settings(
    *,
    definition_name: str,
    definition_id: str,
    runner_job_id: int,
    params: dict[str, str],
    cron: str,
    timezone: str,
    paused: bool,
    notify: list[str],
) -> dict:
    """Jobs API settings for a definition's schedule job."""
    return {
        "name": f"[recon-studio] schedule: {definition_name}",
        "description": (
            "Created by Data Reconciliation Studio. Change or remove the schedule in the app;"
            " edits made here are overwritten."
        ),
        "tags": {"recon_studio": "schedule", "definition_id": definition_id},
        "schedule": {
            "quartz_cron_expression": cron,
            "timezone_id": timezone,
            "pause_status": "PAUSED" if paused else "UNPAUSED",
        },
        "max_concurrent_runs": 1,
        "queue": {"enabled": True},
        "email_notifications": {"on_failure": notify},
        "notification_settings": {
            "no_alert_for_skipped_runs": True,
            "no_alert_for_canceled_runs": True,
        },
        "tasks": [
            {
                "task_key": "run_reconciliation",
                "run_job_task": {"job_id": runner_job_id, "job_parameters": params},
            }
        ],
    }


# ---------- monitoring ----------


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    # Same shape as the warehouse's timestamps, so the two sort together as strings.
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def job_run_out(run: dict) -> dict:
    """A runner job run (Jobs API JSON) as the fields the app shows."""
    params = {
        p["name"]: p.get("value", p.get("default", "")) for p in run.get("job_parameters") or []
    }
    state = run.get("state") or {}
    life = state.get("life_cycle_state")
    trigger = run.get("trigger")
    return {
        "run_id": str(run["run_id"]),
        "definition_id": params.get("definition_id") or None,
        "config_version_id": params.get("config_version_id") or None,
        "requested_by": params.get("requested_by") or None,
        "trigger": "schedule" if trigger == "RUN_JOB_TASK" else "manual",
        "life_cycle_state": life,
        "result_state": state.get("result_state"),
        "state_message": state.get("state_message") or None,
        "active": life in ACTIVE,
        "start_time": _iso(run.get("start_time")),
        "end_time": _iso(run.get("end_time")),
    }


def display_status(summary_status: str | None, job: dict | None) -> tuple[str, str | None]:
    """Status to show for a run, from its results row (if any) and its job run (if known).

    The runner writes RUNNING first and the final status last, so a job that ended while
    the row still says RUNNING was cancelled or died; a job with no row yet is starting.
    """
    if summary_status and summary_status != "RUNNING":
        return summary_status, None
    if job is None:
        return summary_status or "UNKNOWN", None
    if job["active"]:
        if summary_status == "RUNNING" or job["life_cycle_state"] in ("RUNNING", "TERMINATING"):
            return ("RUNNING" if summary_status else "STARTING"), None
        return "QUEUED", None
    if job["result_state"] == "CANCELED":
        return "CANCELED", job["state_message"]
    return "ERROR", job["state_message"] or "The job ended before the run finished."


def merge_runs(
    summaries: list[dict], job_runs: list[dict], version_of: dict[str, int]
) -> list[dict]:
    """One definition's run history: results rows plus job runs without results yet.

    `summaries` are attached results rows; `job_runs` this definition's job_run_out rows;
    `version_of` maps the app's config_version_id to its version number.
    """
    by_id = {j["run_id"]: j for j in job_runs}
    out = []
    seen = set()
    for s in summaries:
        job = by_id.get(str(s["run_id"]))
        status, message = display_status(
            legacy_run_status(s.get("status"), s.get("engine"), s.get("detail_complete")), job
        )
        out.append(
            {
                **s,
                "status": status,
                "error_message": s.get("error_message") or message,
                "has_results": True,
                "active": bool(job and job["active"]),
                "requested_by": job["requested_by"] if job else None,
                "trigger": job["trigger"] if job else None,
            }
        )
        seen.add(str(s["run_id"]))
    for j in job_runs:
        if j["run_id"] in seen:
            continue
        status, message = display_status(None, j)
        out.append(
            {
                "run_id": j["run_id"],
                "status": status,
                "error_message": message,
                "started_at": j["start_time"],
                "ended_at": j["end_time"] if not j["active"] else None,
                "version": version_of.get(j["config_version_id"] or ""),
                "engine": None,
                "source_rows": None,
                "target_rows": None,
                "checks_total": None,
                "checks_failed": None,
                "has_results": False,
                "active": j["active"],
                "requested_by": j["requested_by"],
                "trigger": j["trigger"],
            }
        )
    out.sort(key=lambda r: r.get("started_at") or "", reverse=True)
    return out
