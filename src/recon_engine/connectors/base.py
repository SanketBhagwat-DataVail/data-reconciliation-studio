"""Intake-connector contract (Phase 2a, PB2).

A connector reads one side of a check in place, into an in-memory Spark DataFrame,
and says how it read it (the evidence stored with the run). It never writes a table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from recon_engine.models import PowerBIModelSide, ReconConfig


@dataclass(frozen=True)
class GrainColumn:
    alias: str
    column: str
    table: str | None = None


@dataclass(frozen=True)
class GrainMeasure:
    alias: str
    expression: str  # a model measure name, or a SQL aggregate on a table side


@dataclass(frozen=True)
class MeasureGrain:
    """What one side of a measure check reads: the grid of measures by dimensions."""

    dimensions: tuple[GrainColumn, ...]
    measures: tuple[GrainMeasure, ...]


@dataclass(frozen=True)
class SideRead:
    df: Any  # pyspark DataFrame, columns named by the aliases
    evidence: dict[str, Any]


class Connector(Protocol):
    def read(self, spark: Any, side: Any, grain: MeasureGrain) -> SideRead: ...


def grain_for(config: ReconConfig, side_name: str) -> MeasureGrain:
    mc = config.measure_check
    if mc is None:
        raise ValueError("not a measure check")
    if side_name not in ("source", "target"):
        raise ValueError(f"unknown side {side_name!r}")
    return MeasureGrain(
        dimensions=tuple(
            GrainColumn(d.alias, getattr(d, side_name).column, getattr(d, side_name).table)
            for d in mc.dimensions
        ),
        measures=tuple(GrainMeasure(m.alias, getattr(m, side_name)) for m in mc.measures),
    )


def connector_for(side: Any) -> Connector:
    if isinstance(side, PowerBIModelSide):
        from recon_engine.connectors.powerbi import PowerBIModelConnector

        return PowerBIModelConnector()
    raise ValueError(f"no connector for {type(side).__name__}")
