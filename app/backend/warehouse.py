"""SQL warehouse access through the Statement Execution API.

Every call runs with the identity of the WorkspaceClient it is given. Request handlers
pass the signed-in user's client, so Unity Catalog grants apply to that user.
"""

from __future__ import annotations

import json
import time
from typing import Any

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import (
    Disposition,
    ExecuteStatementRequestOnWaitTimeout,
    Format,
    StatementParameterListItem,
    StatementState,
)

_INT = {"BYTE", "SHORT", "INT", "LONG"}
_FLOAT = {"FLOAT", "DOUBLE", "DECIMAL"}
_JSON = {"ARRAY", "MAP", "STRUCT"}
_POLL_S = 0.5
_TIMEOUT_S = 120


class SqlError(Exception):
    """A statement failed. `message` is the warehouse's error text."""

    def __init__(self, message: str, error_code: str | None = None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


def convert(value: str | None, type_name: str) -> Any:
    if value is None:
        return None
    if type_name in _INT:
        return int(value)
    if type_name in _FLOAT:
        return float(value)
    if type_name == "BOOLEAN":
        return value.lower() == "true"
    if type_name in _JSON:
        return json.loads(value)
    return value


class Warehouse:
    def __init__(self, client: WorkspaceClient, warehouse_id: str):
        self.client = client
        self.warehouse_id = warehouse_id

    def query(self, statement: str, params: dict[str, Any] | None = None) -> list[dict]:
        api = self.client.statement_execution
        resp = api.execute_statement(
            statement=statement,
            warehouse_id=self.warehouse_id,
            parameters=[
                StatementParameterListItem(name=k, value=None if v is None else str(v))
                for k, v in (params or {}).items()
            ],
            wait_timeout="30s",
            on_wait_timeout=ExecuteStatementRequestOnWaitTimeout.CONTINUE,
            disposition=Disposition.INLINE,
            format=Format.JSON_ARRAY,
        )
        deadline = time.monotonic() + _TIMEOUT_S
        while resp.status.state in (StatementState.PENDING, StatementState.RUNNING):
            if time.monotonic() > deadline:
                api.cancel_execution(resp.statement_id)
                raise SqlError("statement timed out", "TIMEOUT")
            time.sleep(_POLL_S)
            resp = api.get_statement(resp.statement_id)
        if resp.status.state != StatementState.SUCCEEDED:
            err = resp.status.error
            raise SqlError(
                err.message if err else str(resp.status.state),
                err.error_code.value if err and err.error_code else None,
            )

        cols = [
            (c.name, c.type_name.value if c.type_name else "STRING")
            for c in resp.manifest.schema.columns
        ]
        rows: list[list] = list(resp.result.data_array or []) if resp.result else []
        chunk = resp.result.next_chunk_index if resp.result else None
        while chunk is not None:
            part = api.get_statement_result_chunk_n(resp.statement_id, chunk)
            rows.extend(part.data_array or [])
            chunk = part.next_chunk_index
        return [{n: convert(v, t) for (n, t), v in zip(cols, r, strict=True)} for r in rows]
