"""Column planning: which columns are compared, under which names, and what differs.

All column references in ReconConfig (join keys, tolerances, masks, aggregates, exclusions)
use TARGET column names; `column_mapping` translates to source names. Matching is
case-insensitive, like Spark.

Computing the common column set ourselves is required: Lakebridge's data report crashes
when the two sides have different columns, and its schema report ignores target-only
columns (spike S3).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from recon_engine.models import ReconConfig


class PlanError(ValueError):
    pass


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


@dataclass(frozen=True)
class ColumnPlan:
    key_columns: list[str]  # target names
    compare_columns: list[str]  # target names, excluding keys
    source_names: dict[str, str]  # target name -> actual source column name
    source_select: list[str]  # select expressions on source, aliased to target names
    target_select: list[str]
    only_in_source: list[str]
    only_in_target: list[str]
    excluded: list[str]
    type_mismatches: list[tuple[str, str, str]] = field(default_factory=list)  # (col, src, tgt)

    @property
    def all_columns(self) -> list[str]:
        return [*self.key_columns, *self.compare_columns]


def plan_columns(
    config: ReconConfig, source_types: dict[str, str], target_types: dict[str, str]
) -> ColumnPlan:
    src_by_lower = {c.lower(): c for c in source_types}
    tgt_by_lower = {c.lower(): c for c in target_types}
    mapping = {m.target.lower(): m for m in config.column_mapping}
    excluded = {c.lower() for c in config.exclude_columns}

    for m in config.column_mapping:
        if m.target.lower() not in tgt_by_lower:
            raise PlanError(f"column_mapping target {m.target!r} is not in the target table")
        if m.source.lower() not in src_by_lower:
            raise PlanError(f"column_mapping source {m.source!r} is not in the source table")

    common: list[str] = []
    source_names: dict[str, str] = {}
    only_in_target: list[str] = []
    used_source: set[str] = set()
    for t in target_types:
        tl = t.lower()
        if tl in excluded:
            continue
        s_wanted = mapping[tl].source if tl in mapping else t
        s_actual = src_by_lower.get(s_wanted.lower())
        if s_actual is None:
            only_in_target.append(t)
            continue
        common.append(t)
        source_names[t] = s_actual
        used_source.add(s_actual.lower())

    excluded_source = excluded | {mapping[e].source.lower() for e in excluded if e in mapping}
    only_in_source = [
        s for s in source_types if s.lower() not in used_source and s.lower() not in excluded_source
    ]

    common_lower = {c.lower(): c for c in common}

    def resolve(names: list[str], what: str) -> list[str]:
        out = []
        for n in names:
            if n.lower() not in common_lower:
                raise PlanError(f"{what} column {n!r} is not present on both sides")
            out.append(common_lower[n.lower()])
        return out

    keys = resolve(config.join_keys, "join key")
    resolve([t.column for t in config.tolerances], "tolerance")
    resolve(config.masked_columns, "masked")
    for agg in config.checks.aggregates:
        resolve([*agg.columns, *agg.group_by], "aggregate")

    key_set = {k.lower() for k in keys}
    compare = [c for c in common if c.lower() not in key_set]

    source_select, target_select, type_mismatches = [], [], []
    for t in [*keys, *compare]:
        m = mapping.get(t.lower())
        s = source_names[t]
        src_expr = m.source_transform if m and m.source_transform else quote(s)
        tgt_expr = m.target_transform if m and m.target_transform else quote(t)
        source_select.append(f"{src_expr} AS {quote(t)}")
        target_select.append(f"{tgt_expr} AS {quote(t)}")
        transformed = bool(m and (m.source_transform or m.target_transform))
        if not transformed and source_types[s] != target_types[t]:
            type_mismatches.append((t, source_types[s], target_types[t]))

    return ColumnPlan(
        key_columns=keys,
        compare_columns=compare,
        source_names=source_names,
        source_select=source_select,
        target_select=target_select,
        only_in_source=only_in_source,
        only_in_target=only_in_target,
        excluded=sorted(excluded),
        type_mismatches=type_mismatches,
    )
