"""Run now, monitoring and schedules: request bodies and status logic (no Jobs API)."""

import base64
import json
import os
import sys
import zlib

import pytest

from backend import runner_jobs as rj


def test_run_parameters_carry_the_config_inline():
    text = json.dumps({"name": "orders", "description": "é"})
    p = rj.run_parameters(
        config_text=text,
        config_version_id="cv1",
        definition_id="d1",
        requested_by="a@x.com",
        fail_on_breach=True,
    )
    assert p["config_path"] == "" and p["fail_on_breach"] == "true"
    packed = base64.urlsafe_b64decode(p["config_b64"])
    assert json.loads(zlib.decompress(packed)) == json.loads(text)
    assert set(p["config_b64"]) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_="
    )
    with pytest.raises(ValueError, match="too large"):
        rj.run_parameters(
            config_text=json.dumps({"n": base64.b64encode(os.urandom(9000)).decode()}),
            config_version_id="cv1",
            definition_id="d1",
            requested_by="a",
            fail_on_breach=False,
        )


def test_a_large_config_fits_the_jobs_parameter_limit():
    """A 60-column config with transforms stays far below the 10,000-character limit."""
    from recon_engine.models import ReconConfig

    cols = [f"column_number_{i}" for i in range(60)]
    config = {
        "name": "wide",
        "source": {"catalog": "c", "schema": "s", "table": "src"},
        "target": {"catalog": "c", "schema": "s", "table": "tgt"},
        "join_keys": ["column_number_0"],
        "column_mapping": [
            {"source": c, "target": c, "source_transform": f"trim({c})"} for c in cols
        ],
        "tolerances": [{"column": c, "abs_tol": 0.01} for c in cols[1:30]],
    }
    text = ReconConfig.model_validate(config).to_json()
    params = rj.run_parameters(
        config_text=text,
        config_version_id="0" * 36,
        definition_id="0" * 36,
        requested_by="schedule (set by someone.with.a.long.name@example.com)",
        fail_on_breach=True,
    )
    assert len(text) > 10_000
    assert len(json.dumps(params)) < rj.MAX_JOB_PARAMS_CHARS / 2


def test_runner_reads_the_inline_config(monkeypatch):
    from jobs import recon_runner

    text = '{"name": "x", "description": "é"}'
    b64 = rj.encode_config(text)
    monkeypatch.setattr(sys, "argv", ["r", "--config-b64", b64, "--run-id", "1", "--src-path", "."])
    args = recon_runner.parse_args()
    assert json.loads(recon_runner.read_config_text(args)) == json.loads(text)
    monkeypatch.setattr(sys, "argv", ["r", "--run-id", "1", "--src-path", "."])
    with pytest.raises(SystemExit):
        recon_runner.parse_args()


def test_check_schedule():
    cron, tz, emails = rj.check_schedule(
        "  0 30 6 * *  ?", "Europe/London", ["a@x.com", "A@x.com", " b@y.org ", ""]
    )
    assert cron == "0 30 6 * * ?" and tz == "Europe/London"
    assert emails == ["a@x.com", "b@y.org"]
    for ok in ["0 0 6 ? * MON", "0 0/15 8-17 ? * MON-FRI", "0 0 6 L * ?", "0 0 6 ? * 6#3"]:
        assert rj.check_schedule(ok, "UTC", ["a@x.com"])[0] == ok
    for bad in [
        ("0 6 * * *", "UTC", ["a@x.com"]),  # unix cron, 5 fields
        ("0 0 6 * * ?; rm", "UTC", ["a@x.com"]),
        ("0 0 6 * * ?", "UTC", ["nope"]),
        ("0 99 6 * * ?", "UTC", ["a@x.com"]),
        ("0 0 24 * * ?", "UTC", ["a@x.com"]),
        ("0 0 6 ? * 0", "UTC", ["a@x.com"]),
        ("0 0/x 6 * * ?", "UTC", ["a@x.com"]),
        ("0 0 6 * * ?", "UTC", []),
        ("0 0 6 * * ?", "not a zone!", ["a@x.com"]),
    ]:
        with pytest.raises(rj.ScheduleError):
            rj.check_schedule(*bad)


def test_schedule_job_runs_the_runner_and_mails_on_failure():
    params = {"config_b64": "e30=", "fail_on_breach": "true"}
    s = rj.schedule_job_settings(
        definition_name="orders",
        definition_id="d1",
        runner_job_id=42,
        params=params,
        cron="0 0 6 * * ?",
        timezone="UTC",
        paused=True,
        notify=["a@x.com"],
    )
    assert s["tasks"] == [
        {"task_key": "run_reconciliation", "run_job_task": {"job_id": 42, "job_parameters": params}}
    ]
    assert s["schedule"]["pause_status"] == "PAUSED"
    assert s["email_notifications"] == {"on_failure": ["a@x.com"]}
    assert s["max_concurrent_runs"] == 1 and s["tags"]["definition_id"] == "d1"


def job(run_id, life, result=None, trigger="ONE_TIME", definition="d1", message=None):
    return rj.job_run_out(
        {
            "run_id": int(run_id),
            "trigger": trigger,
            "start_time": 1_765_350_000_000,
            "end_time": 0 if life != "TERMINATED" else 1_765_350_060_000,
            "state": {
                "life_cycle_state": life,
                "result_state": result,
                "state_message": message,
            },
            "job_parameters": [
                {"name": "definition_id", "value": definition},
                {"name": "config_version_id", "value": "cv2"},
                {"name": "requested_by", "value": "a@x.com"},
                {"name": "config_path", "default": "/x.json"},
            ],
        }
    )


def test_job_run_out():
    j = job(7, "RUNNING", trigger="RUN_JOB_TASK")
    assert j["run_id"] == "7" and j["definition_id"] == "d1" and j["active"]
    assert j["trigger"] == "schedule" and j["requested_by"] == "a@x.com"
    assert j["start_time"].endswith("Z") and j["end_time"] is None
    assert job(7, "TERMINATED", "SUCCESS")["active"] is False


def test_display_status():
    assert rj.display_status("PASSED", job(1, "TERMINATED", "SUCCESS")) == ("PASSED", None)
    assert rj.display_status("FAILED", None) == ("FAILED", None)
    assert rj.display_status("RUNNING", job(1, "RUNNING"))[0] == "RUNNING"
    assert rj.display_status(None, job(1, "QUEUED"))[0] == "QUEUED"
    assert rj.display_status(None, job(1, "RUNNING"))[0] == "STARTING"
    assert rj.display_status("RUNNING", job(1, "TERMINATED", "CANCELED", message="by a"))[0] == (
        "CANCELED"
    )
    status, msg = rj.display_status(None, job(1, "INTERNAL_ERROR", "FAILED", message="boom"))
    assert (status, msg) == ("ERROR", "boom")
    assert rj.display_status("RUNNING", None) == ("RUNNING", None)


def test_merge_runs_adds_runs_without_results_and_sorts():
    summaries = [
        {"run_id": "1", "status": "RUNNING", "started_at": "2026-12-10T10:00:00.000Z"},
        {"run_id": "2", "status": "PASSED", "started_at": "2026-12-09T10:00:00.000Z"},
    ]
    jobs = [job(1, "TERMINATED", "CANCELED"), job(3, "PENDING")]
    out = rj.merge_runs(summaries, jobs, {"cv2": 2})
    by = {r["run_id"]: r for r in out}
    assert by["1"]["status"] == "CANCELED" and by["1"]["has_results"]
    assert by["2"]["status"] == "PASSED" and by["2"]["requested_by"] is None
    assert by["3"] == {**by["3"], "status": "QUEUED", "has_results": False, "version": 2}
    # Newest first; run 3 started in 2025 (epoch ms in job()).
    assert [r["run_id"] for r in out] == ["1", "2", "3"]
