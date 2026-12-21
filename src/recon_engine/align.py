"""Make a pair of columns comparable before DataComPy sees them. Pure SQL generation.

DataComPy 1.3.0 compares by type, and some pairs come out wrong (spike/FINDINGS.md,
2026-12-21):
- whole numbers are cast to double, so BIGINTs above 2^53 that differ look equal;
- text against a date uses TRY_CAST, so unreadable text equals NULL and a time of day is
  dropped;
- text against a number or a boolean, and structs, maps and binary values, never match,
  even when both sides are the same.

The rule here: never a match that isn't exact, never a difference that is only the type
(the schema check already reports different types).
"""

from __future__ import annotations

from recon_engine.plan import quote

_INTEGERS = ("tinyint", "smallint", "int", "bigint")
_FLOATS = ("float", "double")


def _is_text(t: str) -> bool:
    return t == "string" or t.startswith(("varchar", "char"))


def _is_temporal(t: str) -> bool:
    return t.startswith(("date", "timestamp"))


def _is_number(t: str) -> bool:
    return t in _INTEGERS or t in _FLOATS or t.startswith("decimal")


def _as_text(col: str, t: str) -> str:
    if t.startswith("map<") and "map<" not in t[4:]:  # key order carries no meaning
        return f"to_json(map_from_entries(array_sort(map_entries({col}))))"
    if t.startswith(("struct<", "map<", "array<", "variant")):
        return f"to_json({col})"
    if t == "binary":
        return f"hex({col})"
    return f"cast({col} AS string)"


def align(name: str, source_type: str, target_type: str) -> tuple[str, str] | None:
    """(source expression, target expression) that compare exactly, or None when DataComPy
    already compares this pair of types correctly."""
    col, s, t = quote(name), source_type.lower(), target_type.lower()

    if _is_number(s) and _is_number(t):
        if "bigint" not in (s, t) or s in _FLOATS or t in _FLOATS:
            return None
        exact = [f"cast({col} AS decimal(20,0))" if x in _INTEGERS else col for x in (s, t)]
        return exact[0], exact[1]
    if (_is_text(s) and _is_text(t)) or (_is_temporal(s) and _is_temporal(t)):
        return None
    if "boolean" in (s, t) and (s == t or _is_number(s) or _is_number(t)):
        return None
    if s == t and s.startswith("array<") and "map<" not in s:
        return None
    if (_is_text(s) and _is_temporal(t)) or (_is_temporal(s) and _is_text(t)):
        # Readable text becomes a moment, with its time of day; other text stays as it is.
        text = f"coalesce(cast(try_cast({col} AS timestamp) AS string), {col})"
        moment = f"cast(cast({col} AS timestamp) AS string)"
        return (text, moment) if _is_text(s) else (moment, text)
    return _as_text(col, s), _as_text(col, t)


def select_lists(
    columns: list[str], keys: list[str], source: dict[str, str], target: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Select expressions for both sides; keys and pairs that need nothing stay as is."""
    out_s, out_t = [], []
    for c in columns:
        pair = None if c in keys else align(c, source[c], target[c])
        s, t = pair or (quote(c), quote(c))
        out_s.append(f"{s} AS {quote(c)}")
        out_t.append(f"{t} AS {quote(c)}")
    return out_s, out_t
