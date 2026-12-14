"""ReconConfig: the versioned configuration contract.

The wizard writes it, Lakebase stores it as an immutable config version, and the
runner job reads it. Engine-specific configs (Lakebridge, DataComPy) are derived
from it; nothing downstream should depend on engine config shapes directly.
"""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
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


class ReconConfig(_Strict):
    schema_version: int = SCHEMA_VERSION
    name: Identifier
    description: str = ""
    source: TableRef
    target: TableRef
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
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version {self.schema_version}")
        if self.checks.column_compare and not self.join_keys:
            raise ValueError("column_compare needs join_keys (use row_hash for keyless checks)")
        if self.target.system != SourceSystem.DATABRICKS:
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

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True, indent=2)

    def content_hash(self) -> str:
        """SHA-256 of the canonical JSON. Runs record it; the app links runs to config
        versions with it, so formatting differences in a config file don't matter."""
        return hashlib.sha256(self.to_json().encode()).hexdigest()

    @classmethod
    def from_json(cls, data: str) -> ReconConfig:
        return cls.model_validate_json(data)
