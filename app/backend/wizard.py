"""Configuration wizard logic that needs no warehouse: column matching, type families,
key candidates and config checks. The warehouse-backed parts live in `checks_sql.py`.

Issues have a severity:
- error: the config cannot be saved (invalid, unreadable table, unknown column, ...)
- warning: it can be saved, but a run will not do what the user expects
- info: worth knowing (columns not compared, compatible type differences, engine choice)
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from pydantic import ValidationError

from recon_engine.models import ReconConfig
from recon_engine.plan import ColumnPlan, PlanError, plan_columns
from recon_engine.routing import RoutingError, route


@dataclass(frozen=True)
class Issue:
    severity: str  # error | warning | info
    message: str
    field: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# ---------- types ----------

_FAMILIES = [
    ("integer", re.compile(r"^(tinyint|smallint|int|integer|bigint|byte|short|long)$")),
    ("decimal", re.compile(r"^(decimal|numeric|dec)(\(.*\))?$")),
    ("float", re.compile(r"^(float|double|real)$")),
    ("string", re.compile(r"^(string|varchar(\(.*\))?|char(\(.*\))?)$")),
    ("date", re.compile(r"^date$")),
    ("timestamp", re.compile(r"^timestamp(_ntz|_ltz)?$")),
    ("boolean", re.compile(r"^boolean$")),
    ("binary", re.compile(r"^binary$")),
]
NUMERIC = {"integer", "decimal", "float"}


def type_family(spark_type: str) -> str:
    t = spark_type.strip().lower()
    for name, rx in _FAMILIES:
        if rx.match(t):
            return name
    return "complex"


def compatible(a: str, b: str) -> bool:
    """Can values of these types be compared without a transform?"""
    fa, fb = type_family(a), type_family(b)
    if fa == "complex" or fb == "complex":
        return a.lower() == b.lower()
    return fa == fb or (fa in NUMERIC and fb in NUMERIC) or {fa, fb} == {"date", "timestamp"}


def is_numeric(spark_type: str) -> bool:
    return type_family(spark_type) in NUMERIC


# ---------- column matching ----------


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def match_columns(source: dict[str, str], target: dict[str, str]) -> list[dict]:
    """One row per target column with its best source match.

    match: "name" (same name, case-insensitive), "similar" (same name ignoring
    underscores, e.g. CustomerName vs customer_name), or None.
    """
    by_lower = {s.lower(): s for s in source}
    by_norm: dict[str, str] = {}
    for s in source:
        by_norm.setdefault(_norm(s), s)
    used: set[str] = set()
    rows = []
    for t, ttype in target.items():
        s = by_lower.get(t.lower())
        how = "name" if s else None
        if s is None:
            cand = by_norm.get(_norm(t))
            if cand and cand.lower() not in {x.lower() for x in target}:
                s, how = cand, "similar"
        if s is not None and s.lower() in used:
            s, how = None, None
        if s is not None:
            used.add(s.lower())
        rows.append(
            {
                "target": t,
                "target_type": ttype,
                "source": s,
                "source_type": source.get(s) if s else None,
                "match": how,
                "compatible": compatible(source[s], ttype) if s else None,
            }
        )
    return rows


def unmatched_source(source: dict[str, str], rows: list[dict]) -> list[str]:
    used = {r["source"].lower() for r in rows if r["source"]}
    return [s for s in source if s.lower() not in used]


_KEY_NAME = re.compile(r"(^id$|_id$|key$|_no$|_num$|_number$|_code$|^code$|^pk_|_pk$)")


def key_candidates(rows: list[dict], limit: int = 8) -> list[str]:
    """Matched columns that could be join keys, most likely first."""
    scored = []
    for i, r in enumerate(rows):
        if not r["source"] or not r["compatible"]:
            continue
        fam = type_family(r["target_type"])
        if fam in {"float", "boolean", "binary", "complex", "timestamp"}:
            continue
        score = (0 if _KEY_NAME.search(r["target"].lower()) else 1, 0 if fam == "integer" else 1, i)
        scored.append((score, r["target"]))
    return [name for _, name in sorted(scored)[:limit]]


# ---------- config checks ----------


def parse_config(data: dict) -> tuple[ReconConfig | None, list[Issue]]:
    try:
        return ReconConfig.model_validate(data), []
    except ValidationError as e:
        issues = []
        for err in e.errors():
            loc = ".".join(str(p) for p in err["loc"]) or None
            msg = err["msg"].removeprefix("Value error, ")
            issues.append(Issue("error", msg, loc))
        return None, issues


def plan_issues(
    config: ReconConfig, source: dict[str, str], target: dict[str, str]
) -> tuple[ColumnPlan | None, list[Issue]]:
    try:
        plan = plan_columns(config, source, target)
    except PlanError as e:
        return None, [Issue("error", str(e))]

    issues: list[Issue] = []
    for col, st, tt in plan.type_mismatches:
        if compatible(st, tt):
            issues.append(
                Issue("info", f"{col}: source is {st}, target is {tt}; compared as values", col)
            )
        else:
            issues.append(
                Issue(
                    "error",
                    f"{col}: source is {st}, target is {tt}. These can't be compared directly;"
                    " exclude the column or add a transform such as cast(... AS string).",
                    col,
                )
            )
    if plan.only_in_source:
        issues.append(
            Issue("info", "Only in source, not compared: " + ", ".join(plan.only_in_source))
        )
    if plan.only_in_target:
        issues.append(
            Issue("info", "Only in target, not compared: " + ", ".join(plan.only_in_target))
        )
    target_lower = {c.lower(): ty for c, ty in target.items()}
    for t in config.tolerances:
        ty = target_lower.get(t.column.lower())
        if ty and not is_numeric(ty):
            issues.append(
                Issue("error", f"Tolerance on {t.column}: {ty} is not a numeric type", t.column)
            )
    if config.checks.column_compare and not plan.compare_columns:
        issues.append(Issue("warning", "No columns left to compare besides the join keys."))
    return plan, issues


def routing_issues(config: ReconConfig) -> tuple[dict | None, list[Issue]]:
    try:
        d = route(config)
    except RoutingError as e:
        return None, [Issue("error", str(e), "engine")]
    issues = [Issue("warning", w, "engine") for w in d.warnings]
    return {"engine": d.engine.value, "reasons": d.reasons}, issues


def has_errors(issues: list[Issue]) -> bool:
    return any(i.severity == "error" for i in issues)


def blocks_data_checks(issues: list[Issue]) -> bool:
    """Errors that make reading the data pointless. A problem with the name doesn't:
    the filters and the key can still be checked while the user picks another name."""
    return any(i.severity == "error" and i.field != "name" for i in issues)


def free_name(base: str, taken: set[str]) -> str:
    """`base`, or the first of base_2, base_3, ... that no reconciliation uses yet,
    hidden ones included."""
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"
