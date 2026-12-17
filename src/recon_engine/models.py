"""ReconConfig: the versioned configuration contract.

The wizard writes it, Lakebase stores it as an immutable config version, and the
runner job reads it. Engine-specific configs (Lakebridge, DataComPy) are derived
from it; nothing downstream should depend on engine config shapes directly.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    field_validator,
    model_validator,
)

# Version 1: table ↔ table checks. Version 2 adds Power BI model sides and measure
# checks (Phase 2a, PB1). A v1 config parses, dumps and hashes exactly as before.
SCHEMA_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
# A filter/transform must be one read-only expression. Full validation (parse +
# EXPLAIN as the user) happens in validate.py; this is the cheap first gate.
_FORBIDDEN_SQL = re.compile(
    r";|--|/\*|\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|"
    r"exec|execute|call|copy|optimize|vacuum)\b",
    re.IGNORECASE,
)
# Expressions run as the runner's identity, so they must not reach beyond the row:
# no subqueries, no other data sources, no secrets, no network or model calls.
_FORBIDDEN_FUNCS = re.compile(
    r"\b(select|read_files|secret|try_secret|http_request|remote_query|"
    r"java_method|reflect|ai_[a-z_]+)\b",
    re.IGNORECASE,
)

Identifier = Annotated[str, Field(min_length=1, max_length=255)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SourceSystem(StrEnum):
    DATABRICKS = "databricks"
    SQLSERVER = "sqlserver"
    ORACLE = "oracle"
    SNOWFLAKE = "snowflake"


class Engine(StrEnum):
    AUTO = "auto"
    LAKEBRIDGE = "lakebridge"
    DATACOMPY = "datacompy"


class AggregateFunction(StrEnum):
    COUNT = "count"
    SUM = "sum"
    MIN = "min"
    MAX = "max"
    AVG = "avg"


def _check_identifier(value: str) -> str:
    if not _IDENT.match(value):
        raise ValueError(f"invalid identifier: {value!r}")
    return value


def check_expression(expr: str) -> str:
    """First-pass gate for user-supplied filter/transform SQL expressions."""
    expr = expr.strip()
    if not expr:
        raise ValueError("expression is empty")
    if _FORBIDDEN_SQL.search(expr):
        raise ValueError(f"expression must be a single read-only expression: {expr!r}")
    if m := _FORBIDDEN_FUNCS.search(expr):
        raise ValueError(
            f"expression may only use the row's own columns, not {m.group(0)!r}: {expr!r}"
        )
    return expr


class TableRef(_Strict):
    system: SourceSystem = SourceSystem.DATABRICKS
    catalog: Identifier
    schema_: Identifier = Field(alias="schema")
    table: Identifier
    # Unity Catalog connection name; required for non-Databricks systems.
    connection: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @field_validator("catalog", "schema_", "table")
    @classmethod
    def _ident(cls, v: str) -> str:
        return _check_identifier(v)

    @model_validator(mode="after")
    def _connection_rule(self) -> TableRef:
        if self.system != SourceSystem.DATABRICKS and not self.connection:
            raise ValueError(f"{self.system} source needs a Unity Catalog connection")
        return self

    @property
    def full_name(self) -> str:
        return f"{self.catalog}.{self.schema_}.{self.table}"


def _check_model_name(value: str, what: str) -> str:
    """Power BI table, column and measure names: any text but control characters.
    The connector escapes them in DAX; they are checked against the model metadata."""
    if not value.strip():
        raise ValueError(f"{what} is empty")
    if any(ch in value for ch in "\r\n\t\x00"):
        raise ValueError(f"{what} contains control characters: {value!r}")
    return value


class PowerBIModelSide(_Strict):
    """A Power BI / Fabric semantic model, read in place through `executeQueries`.

    `connection` is the Unity Catalog HTTP connection that holds the service
    principal's credentials; users need USE CONNECTION on it (PB0 access model)."""

    kind: Literal["powerbi_model"] = "powerbi_model"
    connection: Identifier
    workspace_id: str
    dataset_id: str
    # Names as picked in the wizard, for display only: the ids decide what is read.
    workspace_name: str | None = Field(default=None, max_length=256)
    dataset_name: str | None = Field(default=None, max_length=256)

    @field_validator("connection")
    @classmethod
    def _ident(cls, v: str) -> str:
        return _check_identifier(v)

    @field_validator("workspace_id", "dataset_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        if not _UUID.match(v):
            raise ValueError(f"not a Power BI id (GUID): {v!r}")
        return v.lower()


def _side_kind(value: Any) -> str:
    kind = value.get("kind") if isinstance(value, dict) else getattr(value, "kind", None)
    return kind if kind == "powerbi_model" else "table"


# A table side has no `kind` field, so v1 configs keep their exact JSON.
Side = Annotated[
    Annotated[TableRef, Tag("table")] | Annotated[PowerBIModelSide, Tag("powerbi_model")],
    Discriminator(_side_kind),
]


class ColumnMapping(_Strict):
    source: Identifier
    target: Identifier
    # Optional per-side transformations, e.g. "trim(status)".
    source_transform: str | None = None
    target_transform: str | None = None

    @field_validator("source", "target")
    @classmethod
    def _ident(cls, v: str) -> str:
        return _check_identifier(v)

    @field_validator("source_transform", "target_transform")
    @classmethod
    def _expr(cls, v: str | None) -> str | None:
        return None if v is None else check_expression(v)


class ColumnTolerance(_Strict):
    column: Identifier
    abs_tol: float = Field(default=0.0, ge=0)
    rel_tol: float = Field(default=0.0, ge=0)


class AggregateCheck(_Strict):
    function: AggregateFunction
    columns: list[Identifier] = Field(min_length=1)
    group_by: list[Identifier] = Field(default_factory=list)


class Checks(_Strict):
    row_count: bool = True
    schema_: bool = Field(default=True, alias="schema")
    # Row-hash comparison without keys (Lakebridge `row` report).
    row_hash: bool = False
    # Key-based column-by-column comparison (needs join_keys).
    column_compare: bool = True
    aggregates: list[AggregateCheck] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class CompareOptions(_Strict):
    ignore_case: bool = False
    ignore_spaces: bool = False


class Thresholds(_Strict):
    """Pass/fail rules. A check fails when the observed rate exceeds the limit."""

    max_mismatch_pct: float = Field(default=0.0, ge=0, le=100)
    max_missing_pct: float = Field(default=0.0, ge=0, le=100)
    max_row_count_diff_pct: float = Field(default=0.0, ge=0, le=100)


class DimensionPick(_Strict):
    """One side of a grain column: a column of the side's table, or `table` +
    `column` in a Power BI model."""

    column: str
    table: str | None = None

    @model_validator(mode="after")
    def _names(self) -> DimensionPick:
        _check_model_name(self.column, "column name")
        if self.table is not None:
            _check_model_name(self.table, "table name")
        return self


class MeasureDimension(_Strict):
    alias: Identifier
    source: DimensionPick
    target: DimensionPick

    @field_validator("alias")
    @classmethod
    def _ident(cls, v: str) -> str:
        return _check_identifier(v)


class MeasurePair(_Strict):
    """A measure compared on both sides. Each side is a measure name on a Power BI
    side, or a SQL aggregate expression (e.g. `sum(amount)`) on a table side."""

    alias: Identifier
    source: str
    target: str
    abs_tol: float = Field(default=0.0, ge=0)
    rel_tol: float = Field(default=0.0, ge=0)

    @field_validator("alias")
    @classmethod
    def _ident(cls, v: str) -> str:
        return _check_identifier(v)


class MeasureCheck(_Strict):
    """Compare measures at an agreed grain (Phase 2a). Queries are unfiltered."""

    dimensions: list[MeasureDimension] = Field(default_factory=list)
    measures: list[MeasurePair] = Field(min_length=1)
    # SUMMARIZECOLUMNS drops rows where every measure is blank, so a row missing on
    # one side counts as zeros when this is on.
    blank_equals_zero: bool = True

    @model_validator(mode="after")
    def _unique_aliases(self) -> MeasureCheck:
        aliases = [d.alias.lower() for d in self.dimensions] + [
            m.alias.lower() for m in self.measures
        ]
        if len(set(aliases)) != len(aliases):
            raise ValueError("dimension and measure aliases must be unique")
        return self


_V2_FIELDS = {"measure_check"}
# Checks that read rows; a measure check reads grids only.
_NO_ROW_CHECKS = {"row_count": False, "schema": False, "column_compare": False}


class ReconConfig(_Strict):
    schema_version: int = SCHEMA_VERSION
    name: Identifier
    description: str = ""
    source: Side
    target: Side
    join_keys: list[Identifier] = Field(default_factory=list)
    # Only columns whose names differ need mapping; same-named columns match by default.
    column_mapping: list[ColumnMapping] = Field(default_factory=list)
    exclude_columns: list[Identifier] = Field(default_factory=list)
    source_filter: str | None = None
    target_filter: str | None = None
    checks: Checks = Field(default_factory=Checks)
    options: CompareOptions = Field(default_factory=CompareOptions)
    tolerances: list[ColumnTolerance] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    # Columns hashed/masked before mismatch values are written.
    masked_columns: list[Identifier] = Field(default_factory=list)
    engine: Engine = Engine.AUTO
    # Max mismatch rows stored per bucket; full counts are always recorded.
    mismatch_sample_cap: int = Field(default=10_000, ge=0)
    # True when a complete exception file is required (forces DataComPy).
    full_detail: bool = False
    # Version 2: compare measures at a grain instead of rows.
    measure_check: MeasureCheck | None = None

    @model_validator(mode="before")
    @classmethod
    def _defaults(cls, data: Any) -> Any:
        """Version-1 files often omit `schema_version`, and must stay version 1 so
        their hash doesn't change. A measure check defaults to no row checks."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        v2 = data.get("measure_check") is not None or any(
            _side_kind(data.get(side)) != "table" for side in ("source", "target")
        )
        data.setdefault("schema_version", 2 if v2 else 1)
        if data.get("measure_check") is not None:
            data.setdefault("checks", dict(_NO_ROW_CHECKS))
        return data

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _check_identifier(v)

    @field_validator("source_filter", "target_filter")
    @classmethod
    def _filter(cls, v: str | None) -> str | None:
        return None if v is None else check_expression(v)

    @field_validator("join_keys", "exclude_columns", "masked_columns")
    @classmethod
    def _unique_idents(cls, v: list[str]) -> list[str]:
        for item in v:
            _check_identifier(item)
        lowered = [x.lower() for x in v]
        if len(set(lowered)) != len(lowered):
            raise ValueError(f"duplicate columns: {v}")
        return v

    @model_validator(mode="after")
    def _cross_field(self) -> ReconConfig:
        if self.schema_version not in SUPPORTED_VERSIONS:
            raise ValueError(f"unsupported schema_version {self.schema_version}")
        if self.schema_version < 2 and (self.measure_check is not None or self.has_model_side):
            raise ValueError("Power BI sides and measure checks need schema_version 2")
        if self.measure_check is not None:
            self._measure_rules(self.measure_check)
        elif self.has_model_side:
            raise ValueError("a Power BI model side needs a measure_check")
        if self.checks.column_compare and not self.join_keys:
            raise ValueError("column_compare needs join_keys (use row_hash for keyless checks)")
        if isinstance(self.target, TableRef) and self.target.system != SourceSystem.DATABRICKS:
            raise ValueError("target must be a Databricks table")
        keys = {k.lower() for k in self.join_keys}
        clash = keys & {c.lower() for c in self.exclude_columns}
        if clash:
            raise ValueError(f"join keys cannot be excluded: {sorted(clash)}")
        tol_cols = [t.column.lower() for t in self.tolerances]
        if len(set(tol_cols)) != len(tol_cols):
            raise ValueError("one tolerance per column")
        if self.full_detail and self.engine == Engine.LAKEBRIDGE:
            raise ValueError(
                "full_detail needs the datacompy engine (Lakebridge samples mismatches)"
            )
        return self

    def _measure_rules(self, mc: MeasureCheck) -> None:
        c = self.checks
        if c.row_count or c.schema_ or c.column_compare or c.row_hash or c.aggregates:
            raise ValueError("a measure check runs no row checks; turn them off in checks")
        if self.join_keys or self.column_mapping or self.exclude_columns or self.tolerances:
            raise ValueError(
                "a measure check uses its dimensions as the key: leave join_keys,"
                " column_mapping, exclude_columns and tolerances empty"
            )
        if self.engine == Engine.LAKEBRIDGE:
            raise ValueError("measure checks run on the datacompy engine")
        for side_name in ("source", "target"):
            side = getattr(self, side_name)
            is_model = isinstance(side, PowerBIModelSide)
            if is_model and getattr(self, f"{side_name}_filter") is not None:
                raise ValueError(f"a Power BI {side_name} is queried unfiltered; remove the filter")
            if isinstance(side, TableRef) and side.system != SourceSystem.DATABRICKS:
                raise ValueError("measure checks read Databricks tables or Power BI models")
            for d in mc.dimensions:
                pick: DimensionPick = getattr(d, side_name)
                if is_model and pick.table is None:
                    raise ValueError(f"dimension {d.alias}: the {side_name} model needs a table")
                if not is_model:
                    if pick.table is not None:
                        raise ValueError(
                            f"dimension {d.alias}: a {side_name} table column takes no table"
                        )
                    # A table side's dimension is a column or a row expression, e.g.
                    # trunc(order_date, 'MM') for a month grain (PB3).
                    check_expression(pick.column)
            for m in mc.measures:
                value: str = getattr(m, side_name)
                if is_model:
                    _check_model_name(value, f"measure {m.alias} ({side_name})")
                else:
                    check_expression(value)

    @property
    def has_model_side(self) -> bool:
        return isinstance(self.source, PowerBIModelSide) or isinstance(
            self.target, PowerBIModelSide
        )

    def to_json(self) -> str:
        # Fields added in version 2 are left out while unset, so v1 configs keep
        # the exact JSON (and content hash) they had before.
        unset = {f for f in _V2_FIELDS if getattr(self, f) is None}
        return self.model_dump_json(by_alias=True, indent=2, exclude=unset or None)

    def content_hash(self) -> str:
        """SHA-256 of the canonical JSON. Runs record it; the app links runs to config
        versions with it, so formatting differences in a config file don't matter."""
        return hashlib.sha256(self.to_json().encode()).hexdigest()

    @classmethod
    def from_json(cls, data: str) -> ReconConfig:
        return cls.model_validate_json(data)
