"""Power BI request budget for scheduled measure checks (PB6)."""

from backend.budget import (
    DEFAULT_REQUESTS,
    Scheduled,
    budget_warning,
    model_connections,
    requests_per_run,
)

MODEL = {"kind": "powerbi_model", "connection": "Recon_PBI", "workspace_id": "w", "dataset_id": "d"}
TABLE = {"catalog": "c", "schema": "s", "table": "t"}


def test_requests_per_run_from_evidence_or_the_minimum():
    cfg = {"source": TABLE, "target": MODEL}
    assert model_connections(cfg) == {"recon_pbi"}
    assert requests_per_run(cfg, None) == DEFAULT_REQUESTS
    assert requests_per_run({"source": MODEL, "target": MODEL}, None) == 2 * DEFAULT_REQUESTS
    ev = {"source": {"connector": "databricks"}, "target": {"connector": "powerbi", "requests": 37}}
    assert requests_per_run(cfg, ev) == 37
    assert requests_per_run({"source": TABLE, "target": TABLE}, None) == 0


def sched(name, cron="0 0 6 * * ?", tz="UTC", requests=40, paused=False, conn="recon_pbi"):
    return Scheduled(name, cron, tz, paused, frozenset({conn}), requests)


def test_checks_starting_together_over_the_limit_warn():
    assert budget_warning(sched("a"), [sched("b"), sched("c")]) is None  # 3 × 40 = 120
    w = budget_warning(sched("a", requests=50), [sched("b", requests=50), sched("c")])
    assert w and "3 measure checks" in w and "about 140 Power BI requests" in w
    assert "b, c" in w and "different start times" in w


def test_no_warning_when_apart_paused_other_connection_or_under_the_limit():
    this = sched("a", requests=70)
    assert budget_warning(this, [sched("b", cron="0 30 6 * * ?", requests=70)]) is None
    assert budget_warning(this, [sched("b", tz="Asia/Kolkata", requests=70)]) is None
    assert budget_warning(this, [sched("b", paused=True, requests=70)]) is None
    assert budget_warning(this, [sched("b", conn="other", requests=70)]) is None
    assert budget_warning(this, [sched("b", requests=50)]) is None  # 120, at the limit
    assert budget_warning(this, [sched("b", requests=51)]) is not None
    assert budget_warning(sched("a", paused=True, requests=70), [sched("b", requests=70)]) is None
