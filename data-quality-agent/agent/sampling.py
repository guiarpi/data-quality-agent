"""Load the row sample every task analyses.

All CSV reading goes through `load_sample`, so every task sees the same rows
and every report can say exactly how they were chosen.

Methods (config `sampling.method`):
  head        the first `sample_rows` rows — fast, but skewed for any file
              sorted by date, ID or region.
  random      (default) a uniform random sample without replacement. One pass
              over the file in chunks: each row gets a seeded random key and the
              rows with the smallest keys are kept, so memory is bounded by the
              sample plus one chunk and the result does not depend on chunk size.
  stratified  an equal random share from each stratum of `sampling.stratify_by`
              (e.g. `created_date` by month). A first pass counts rows per
              stratum; strata smaller than their share give all their rows and
              the shortfall is spread over the rest.

A Parquet file (.parquet, .pq) is read through DuckDB as text, as if exported
to CSV, so it is sampled and typed exactly like a CSV; it needs the duckdb
package. With `execution.backend: duckdb` the tasks read the whole file
instead (agent/fullscan.py) and SampleInfo.method is "full".

Sampled rows keep their original file order. When the file has no more rows
than `sample_rows`, every method returns the whole file.

Null handling: only empty cells are null by default. pandas' own default also
turns "N/A", "NA", "null", "None" and similar strings into NaN, which hid the
most common placeholders from the placeholder check. Add strings to
`sampling.na_values` to treat them as null again.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

METHODS = ("head", "random", "stratified")
STRATIFY_UNITS = ("year", "month", "day", "value")

DEFAULTS: dict[str, Any] = {
    "method": "random",
    "seed": 42,
    "stratify_by": None,
    "stratify_unit": "month",
    "chunk_size": 100_000,
    "na_values": [],
}

_KEY = "__sample_key"
_ROW = "__sample_row"
_STRATUM = "__sample_stratum"
_MISSING_STRATUM = "(missing)"


class SamplingError(ValueError):
    """Raised for an invalid sampling configuration."""


@dataclass(frozen=True)
class SampleInfo:
    method: str
    seed: int | None
    sample_rows: int
    rows_sampled: int
    rows_in_file: int | None  # None when the file was not read to the end
    stratify_by: str | None = None
    stratify_unit: str | None = None
    strata: int | None = None

    def describe(self) -> str:
        """One line for report headers, e.g.
        'random sample (seed 42): 50,000 of 1,203,551 rows'."""
        of = f" of {self.rows_in_file:,}" if self.rows_in_file is not None else ""
        if self.method == "full":
            return f"all {self.rows_sampled:,} rows (full file, DuckDB backend)"
        if self.rows_in_file is not None and self.rows_sampled >= self.rows_in_file:
            return f"all {self.rows_sampled:,} rows (file has no more than sample_rows = {self.sample_rows:,})"
        if self.method == "head":
            return f"first {self.rows_sampled:,} rows{of} (head — not representative of a sorted file)"
        if self.method == "random":
            return f"random sample (seed {self.seed}): {self.rows_sampled:,}{of} rows"
        return (
            f"stratified sample by `{self.stratify_by}` ({self.stratify_unit}, "
            f"{self.strata} strata, seed {self.seed}): {self.rows_sampled:,}{of} rows"
        )

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def sampling_config(config: dict[str, Any]) -> dict[str, Any]:
    """Merge the `sampling:` config section over the defaults and validate it."""
    cfg = {**DEFAULTS, **(config.get("sampling") or {})}
    cfg["sample_rows"] = int(
        (config.get("sampling") or {}).get(
            "sample_rows", (config.get("data_dictionary") or {}).get("sample_rows", 50_000)
        )
    )
    if cfg["method"] not in METHODS:
        raise SamplingError(f"sampling.method must be one of {METHODS}, got {cfg['method']!r}")
    if cfg["method"] == "stratified" and not cfg["stratify_by"]:
        raise SamplingError("sampling.method 'stratified' needs sampling.stratify_by (a column name)")
    if cfg["stratify_unit"] not in STRATIFY_UNITS:
        raise SamplingError(
            f"sampling.stratify_unit must be one of {STRATIFY_UNITS}, got {cfg['stratify_unit']!r}"
        )
    if cfg["sample_rows"] <= 0:
        raise SamplingError("sample_rows must be positive")
    if int(cfg["chunk_size"]) <= 0:
        raise SamplingError("sampling.chunk_size must be positive")
    return cfg


def read_kwargs(cfg: dict[str, Any]) -> dict[str, Any]:
    """read_csv options shared by every method: only empty cells are null,
    plus any strings listed in sampling.na_values."""
    return {
        "low_memory": False,
        "keep_default_na": False,
        "na_values": [""] + [str(v) for v in (cfg.get("na_values") or [])],
    }


def load_sample(csv_path: Path, config: dict[str, Any]) -> tuple[pd.DataFrame, SampleInfo]:
    """Read the configured sample of `csv_path`."""
    cfg = sampling_config(config)
    n = cfg["sample_rows"]
    kwargs = read_kwargs(cfg)

    if cfg["method"] == "head" and _is_parquet(csv_path):
        parts, got = [], 0
        for chunk in _raw_chunks(csv_path, n):
            parts.append(chunk)
            got += len(chunk)
            if got > n:
                break
        raw = pd.concat(parts, ignore_index=True)
        rows_in_file = len(raw) if len(raw) <= n else None
        raw = raw.head(n)
        return _reparse(raw, kwargs), SampleInfo("head", None, n, len(raw), rows_in_file)
    if cfg["method"] == "head":
        df = pd.read_csv(csv_path, nrows=n, **kwargs)
        # Reading fewer than n rows means we reached the end of the file.
        rows_in_file = len(df) if len(df) < n else None
        return df, SampleInfo("head", None, n, len(df), rows_in_file)

    rng = np.random.default_rng(int(cfg["seed"]))
    chunk_size = int(cfg["chunk_size"])

    if cfg["method"] == "random":
        raw, total = _random_rows(csv_path, n, rng, chunk_size)
        info = SampleInfo("random", int(cfg["seed"]), n, len(raw), total)
    else:
        column = _resolve_column(csv_path, cfg["stratify_by"])
        unit = cfg["stratify_unit"]
        counts = _count_strata(csv_path, column, unit, chunk_size)
        quotas = _allocate(counts, n)
        raw, total = _stratified_rows(csv_path, column, unit, quotas, rng, chunk_size)
        info = SampleInfo(
            "stratified", int(cfg["seed"]), n, len(raw), total,
            stratify_by=column, stratify_unit=unit, strata=len(counts),
        )

    return _reparse(raw, kwargs), info


def load_columns(csv_path: Path, columns: list[str], config: dict[str, Any]) -> pd.DataFrame:
    """Every row of `columns` as text, not a sample.

    For checks that need the complete set of values, such as the keys of a
    parent table: a sampled parent would make present keys look missing.
    Columns are matched case-insensitively; a missing one raises SamplingError.
    Null handling follows the sampling config, as for samples.
    """
    cfg = sampling_config(config)
    resolved = [_resolve_column(csv_path, c, what="column") for c in columns]
    if _is_parquet(csv_path):
        null = set(read_kwargs(cfg)["na_values"])
        frames = [raw.where(~raw.isin(null))
                  for raw in _raw_chunks(csv_path, int(cfg["chunk_size"]), usecols=resolved) if len(raw)]
    else:
        chunks = pd.read_csv(csv_path, usecols=resolved, dtype=str, chunksize=int(cfg["chunk_size"]),
                             **read_kwargs(cfg))
        frames = list(chunks)
    if not frames:
        return pd.DataFrame(columns=resolved, dtype=str)
    return pd.concat(frames, ignore_index=True)[resolved]


def describe_sample(info: SampleInfo | None, df: pd.DataFrame) -> str:
    """Report-header text; falls back to the row count when no info is known."""
    return info.describe() if info is not None else f"{len(df):,} rows (sampling method not recorded)"


# ── Internals ────────────────────────────────────────────────────────────────


def _is_parquet(path: Path) -> bool:
    from agent.fullscan import is_parquet
    return is_parquet(path)


def _parquet_reader() -> Any:
    from agent import fullscan
    if not fullscan.duckdb_available():
        raise SamplingError("reading a Parquet file needs the duckdb package (pip install duckdb)")
    return fullscan


def _raw_chunks(csv_path: Path, chunk_size: int, usecols: list[str] | None = None):
    """Yield chunks as untouched strings, so selection never depends on how a
    chunk's dtypes happen to be inferred."""
    if _is_parquet(csv_path):
        return _parquet_reader().raw_chunks(csv_path, chunk_size, usecols)
    return pd.read_csv(
        csv_path, dtype=str, keep_default_na=False, na_filter=False,
        chunksize=chunk_size, usecols=usecols,
    )


def _reparse(raw: pd.DataFrame, kwargs: dict[str, Any]) -> pd.DataFrame:
    """Re-read the selected raw rows through read_csv, so dtypes are inferred
    exactly as a normal read of those rows would infer them."""
    buf = io.StringIO()
    raw.to_csv(buf, index=False)
    buf.seek(0)
    return pd.read_csv(buf, **kwargs)


def _random_rows(
    csv_path: Path, n: int, rng: np.random.Generator, chunk_size: int
) -> tuple[pd.DataFrame, int]:
    keep: pd.DataFrame | None = None
    total = 0
    for chunk in _raw_chunks(csv_path, chunk_size):
        chunk = chunk.assign(**{_KEY: rng.random(len(chunk)), _ROW: np.arange(total, total + len(chunk))})
        total += len(chunk)
        keep = chunk if keep is None else pd.concat([keep, chunk], ignore_index=True)
        if len(keep) > n:
            keep = keep.nsmallest(n, _KEY)
    if keep is None:
        return _empty(csv_path), 0
    keep = keep.sort_values(_ROW)
    return keep.drop(columns=[_KEY, _ROW]), total


def _empty(csv_path: Path) -> pd.DataFrame:
    if _is_parquet(csv_path):
        return pd.DataFrame({c: pd.Series([], dtype=str) for c in _parquet_reader().header(csv_path)})
    return pd.read_csv(csv_path, dtype=str, nrows=0)


def _resolve_column(csv_path: Path, name: str, what: str = "sampling.stratify_by column") -> str:
    if _is_parquet(csv_path):
        header = _parquet_reader().header(csv_path)
    else:
        header = list(pd.read_csv(csv_path, nrows=0).columns)
    if name in header:
        return name
    by_fold = {c.casefold(): c for c in header}
    if name.casefold() in by_fold:
        return by_fold[name.casefold()]
    raise SamplingError(f"{what} {name!r} is not in the CSV")


def _stratum_labels(values: pd.Series, unit: str) -> pd.Series:
    if unit == "value":
        return values.where(values != "", _MISSING_STRATUM)
    parsed = pd.to_datetime(values, errors="coerce", format="mixed", utc=True)
    fmt = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d"}[unit]
    return parsed.dt.strftime(fmt).fillna(_MISSING_STRATUM)


def _count_strata(csv_path: Path, column: str, unit: str, chunk_size: int) -> dict[str, int]:
    counts: dict[str, int] = {}
    for chunk in _raw_chunks(csv_path, chunk_size, usecols=[column]):
        for label, count in _stratum_labels(chunk[column], unit).value_counts().items():
            counts[label] = counts.get(label, 0) + int(count)
    return counts


def _allocate(counts: dict[str, int], n: int) -> dict[str, int]:
    """Equal share per stratum; strata smaller than their share give all their
    rows and the shortfall is shared among the others."""
    quotas = {s: 0 for s in counts}
    open_strata = sorted(counts)
    remaining = n
    while remaining > 0 and open_strata:
        share, extra = divmod(remaining, len(open_strata))
        next_open = []
        given = 0
        for i, s in enumerate(open_strata):
            want = share + (1 if i < extra else 0)
            take = min(want, counts[s] - quotas[s])
            quotas[s] += take
            given += take
            if quotas[s] < counts[s]:
                next_open.append(s)
        remaining -= given
        if given == 0:
            break
        open_strata = next_open
    return quotas


def _stratified_rows(
    csv_path: Path,
    column: str,
    unit: str,
    quotas: dict[str, int],
    rng: np.random.Generator,
    chunk_size: int,
) -> tuple[pd.DataFrame, int]:
    keep: pd.DataFrame | None = None
    total = 0
    for chunk in _raw_chunks(csv_path, chunk_size):
        chunk = chunk.assign(**{
            _KEY: rng.random(len(chunk)),
            _ROW: np.arange(total, total + len(chunk)),
            _STRATUM: _stratum_labels(chunk[column], unit).to_numpy(),
        })
        total += len(chunk)
        keep = chunk if keep is None else pd.concat([keep, chunk], ignore_index=True)
        rank = keep.groupby(_STRATUM)[_KEY].rank(method="first")
        keep = keep[rank <= keep[_STRATUM].map(quotas)]
    if keep is None:
        return _empty(csv_path), 0
    keep = keep.sort_values(_ROW)
    return keep.drop(columns=[_KEY, _ROW, _STRATUM]), total
