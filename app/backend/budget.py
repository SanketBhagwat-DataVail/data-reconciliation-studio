"""Power BI request budget for scheduled measure checks (PB6). Pure logic.

Power BI allows 120 requests a minute per identity, and every run through the same
connection uses the same service principal. Each run paces itself under 100 a minute, but
runs that start together add up; past 120 the service answers 429 and the runs wait a
minute before retrying (so they slow down, and can fail after five retries).

The app warns when a schedule is saved and the measure checks starting at the same time on
the same connection need more than the limit together.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SERVICE_LIMIT = 120  # requests a minute per identity (Power BI)
# A model side with no run yet: refresh history before and after, the count, one page.
DEFAULT_REQUESTS = 4


@dataclass(frozen=True)
class Scheduled:
    name: str
    cron: str
    timezone: str
    paused: bool
    connections: frozenset[str] = field(default_factory=frozenset)  # Power BI connections
    requests: int = 0  # Power BI requests per run


def model_connections(config: dict) -> frozenset[str]:
    return frozenset(
        ref["connection"].lower()
        for ref in (config.get("source") or {}, config.get("target") or {})
        if ref.get("kind") == "powerbi_model"
    )


def requests_per_run(config: dict, evidence: dict | None) -> int:
    """Power BI requests one run makes: from its last run's evidence when there is one,
    else the minimum for each model side."""
    sides = sum(
        1
        for ref in (config.get("source") or {}, config.get("target") or {})
        if ref.get("kind") == "powerbi_model"
    )
    if isinstance(evidence, dict):
        seen = [
            int(e["requests"])
            for e in (evidence.get("source"), evidence.get("target"))
            if isinstance(e, dict) and e.get("connector") == "powerbi" and e.get("requests")
        ]
        if seen:
            return sum(seen)
    return sides * DEFAULT_REQUESTS


def _start(cron: str) -> tuple[str, ...]:
    """Second, minute and hour of a Quartz cron: two schedules with the same ones (and the
    same time zone) may start in the same minute."""
    return tuple(cron.split()[:3])


def starts_together(a: Scheduled, b: Scheduled) -> bool:
    return a.timezone == b.timezone and _start(a.cron) == _start(b.cron)


def budget_warning(this: Scheduled, others: list[Scheduled]) -> str | None:
    """A warning when the measure checks starting with `this` on one of its connections
    need more Power BI requests together than the service allows a minute."""
    if this.paused or not this.connections:
        return None
    for conn in sorted(this.connections):
        together = [
            o for o in others if not o.paused and conn in o.connections and starts_together(this, o)
        ]
        total = this.requests + sum(o.requests for o in together)
        if together and total > SERVICE_LIMIT:
            names = ", ".join(sorted(o.name for o in together))
            return (
                f"{len(together) + 1} measure checks on the connection {conn} start at the same"
                f" time ({names} and this one) and need about {total} Power BI requests, more"
                f" than the {SERVICE_LIMIT} a minute Power BI allows the connection's service"
                " principal. They will slow down waiting for Power BI, and can fail. Give them"
                " different start times."
            )
    return None
