"""Engine routing rule (PLAN.md section 4). Lakebridge is the default engine."""

from __future__ import annotations

from dataclasses import dataclass, field

from recon_engine.models import Engine, ReconConfig, SourceSystem


@dataclass(frozen=True)
class RoutingDecision:
    engine: Engine
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class RoutingError(ValueError):
    pass


def route(config: ReconConfig) -> RoutingDecision:
    needs_insensitive = config.options.ignore_case or config.options.ignore_spaces

    if config.source.system != SourceSystem.DATABRICKS:
        # Spike S6 (2026-12-17, PLAN §8 #15): Lakebridge reads SQL Server datetime2 as
        # 7-digit text, so every timestamp differs, and its lower(trim()) workaround
        # reports NULL rows missing on both sides. DataComPy through the foreign catalog
        # was right, strict and insensitive.
        system = config.source.system.value
        if not config.join_keys:
            raise RoutingError(f"{system} sources need join keys: they are compared with datacompy")
        if config.engine == Engine.LAKEBRIDGE:
            raise RoutingError(f"{system} sources are compared with datacompy, not lakebridge")
        return RoutingDecision(Engine.DATACOMPY, [f"{system} source: compared with datacompy"])

    if config.engine == Engine.DATACOMPY:
        if not config.join_keys:
            raise RoutingError("datacompy needs join_keys; keyless row-hash checks need lakebridge")
        return RoutingDecision(Engine.DATACOMPY, ["engine set explicitly"])

    if config.engine == Engine.LAKEBRIDGE:
        warnings = []
        if needs_insensitive:
            warnings.append(
                "Lakebridge compares case- and space-sensitively; add lower()/trim() "
                "transformations or switch to datacompy"
            )
        return RoutingDecision(Engine.LAKEBRIDGE, ["engine set explicitly"], warnings)

    # engine == auto
    if config.full_detail:
        return RoutingDecision(Engine.DATACOMPY, ["complete exception file requested"])
    if needs_insensitive and config.join_keys:
        return RoutingDecision(
            Engine.DATACOMPY, ["case/space-insensitive comparison is not supported by Lakebridge"]
        )
    if needs_insensitive:
        return RoutingDecision(
            Engine.LAKEBRIDGE,
            ["no join keys, so datacompy cannot run"],
            ["case/space-insensitive options are ignored by Lakebridge row-hash checks"],
        )
    return RoutingDecision(Engine.LAKEBRIDGE, ["default engine"])
