"""Dtype helpers shared by the tasks."""
from __future__ import annotations

import math
from typing import Any

import pandas as pd


def is_text_dtype(series: pd.Series) -> bool:
    """True for columns holding text: ``object`` or pandas ``StringDtype``.

    pandas 3 reads text columns as the ``str`` dtype (a ``StringDtype``) rather
    than ``object``, so a bare ``dtype == object`` check skips every text column
    there. Use this instead.
    """
    return series.dtype == object or isinstance(series.dtype, pd.StringDtype)


# Beyond this magnitude, integer rendering is unreadable (1e308 has 309 digits).
_SCIENTIFIC_FROM = 1e15


def format_number(v: Any) -> str:
    """Format a value for reports: whole floats without '.0', huge or tiny
    magnitudes in scientific notation, and NaN / infinity as words.

    int() is never called on a non-finite float — int(inf) raises
    OverflowError and int(nan) raises ValueError.
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    v = float(v)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "Infinity" if v > 0 else "-Infinity"
    if abs(v) >= _SCIENTIFIC_FROM:
        return f"{v:.4g}"
    if v == int(v):
        return str(int(v))
    return str(round(v, 4))


def to_utc_datetime(series: pd.Series) -> pd.Series:
    """Parse a column as UTC timestamps, reading dates only from text.

    Always errors="coerce", format="mixed", utc=True (see CLAUDE.md). Numeric
    columns are converted to text first: pd.to_datetime treats raw numbers as
    nanoseconds since 1970 (so 5 becomes 1970-01-01) and warns or overflows on
    large values and infinity.
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, utc=True)
    text = series.dropna().astype(str).reindex(series.index)
    try:
        return pd.to_datetime(text, errors="coerce", format="mixed", utc=True)
    except (TypeError, ValueError):
        return pd.to_datetime(text, errors="coerce", utc=True)
