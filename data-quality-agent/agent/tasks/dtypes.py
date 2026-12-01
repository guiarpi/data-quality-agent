"""Dtype helpers shared by the tasks."""
from __future__ import annotations

import pandas as pd


def is_text_dtype(series: pd.Series) -> bool:
    """True for columns holding text: ``object`` or pandas ``StringDtype``.

    pandas 3 reads text columns as the ``str`` dtype (a ``StringDtype``) rather
    than ``object``, so a bare ``dtype == object`` check skips every text column
    there. Use this instead.
    """
    return series.dtype == object or isinstance(series.dtype, pd.StringDtype)
