"""Full-file execution with DuckDB (backlog F4).

With `execution.backend: duckdb` the checks count every row of the file
instead of a sample, for CSV and Parquet files, including files larger than
memory. DuckDB is free, open-source and runs in-process (pip install duckdb).
The default backend, `pandas`, keeps the sample.

How it works:

  1. DuckDB copies the file once into a table in a temporary database on
     disk, every column as text (a Parquet file is read as if exported to
     CSV). DuckDB spills to disk, so the file need not fit in memory.
  2. Tasks get a `FullFrame` instead of the sample DataFrame. It answers
     `.columns` and `len()` from the table and loads a column only when a task
     asks for it: `frame[col]` reads that one column from DuckDB and parses it
     with pandas' CSV reader, exactly as a whole-file `pd.read_csv` would type
     it (inference is per column). The checks therefore run their usual
     pandas code on complete columns: the same code, so the same answers, as
     on a sample that held every row.
  3. Memory is bounded by the columns one check needs at a time (one column
     for most checks, the key columns for a key rule), not by the file.
     Loaded columns stay cached up to `execution.cache_mb` (default 512 MB),
     so a file that fits is read once per column; beyond it the least
     recently used columns are dropped and read again when needed.
     Duplicate rows are found column by column too (agent/tasks/duplicate_rows.py).

Data types and dictionary checks also run on the full columns. Nothing
changes in the reports except the "Sample:" line, which says the whole file
was read.
"""
from __future__ import annotations

import io
import shutil
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

BACKENDS = ("pandas", "duckdb")
PARQUET_SUFFIXES = (".parquet", ".pq")
_TABLE = "src"


class FullScanError(ValueError):
    """An invalid execution config, or a file DuckDB cannot read."""


def execution_config(config: dict[str, Any]) -> dict[str, Any]:
    cfg = {"backend": "pandas", "memory_limit": None, "temp_directory": None, "cache_mb": 512,
           **(config.get("execution") or {})}
    if cfg["backend"] not in BACKENDS:
        raise FullScanError(f"execution.backend must be one of {BACKENDS}, got {cfg['backend']!r}")
    if isinstance(cfg["cache_mb"], bool) or not isinstance(cfg["cache_mb"], (int, float)) or cfg["cache_mb"] < 0:
        raise FullScanError("execution.cache_mb must be a number of megabytes, 0 or more")
    return cfg


def duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
    except ImportError:
        return False
    return True


def is_parquet(path: Path) -> bool:
    return Path(path).suffix.casefold() in PARQUET_SUFFIXES


def _literal(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def source_sql(path: Path) -> str:
    """A DuckDB table expression reading `path` with every column as text."""
    if is_parquet(path):
        return f"read_parquet({_literal(path)})"
    return f"read_csv({_literal(path)}, all_varchar=true, header=true)"


def parse_text(raw: pd.DataFrame, kwargs: dict[str, Any]) -> pd.DataFrame:
    """Raw text columns ("" for empty) typed as pd.read_csv types them."""
    buf = io.StringIO()
    raw.to_csv(buf, index=False)
    buf.seek(0)
    return pd.read_csv(buf, **kwargs)


def _connect(cfg: dict[str, Any], database: str = ":memory:") -> Any:
    import duckdb

    con = duckdb.connect(database)
    if cfg.get("memory_limit"):
        con.execute(f"SET memory_limit = {_literal(cfg['memory_limit'])}")
    if cfg.get("temp_directory"):
        con.execute(f"SET temp_directory = {_literal(cfg['temp_directory'])}")
    return con


def _varchar_select(con: Any, source: str) -> str:
    columns = [row[0] for row in con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()]
    return ", ".join(f"CAST({_ident(c)} AS VARCHAR) AS {_ident(c)}" for c in columns)


# ---------------------------------------------------------------------------
# Raw reading, also used by agent.sampling for Parquet samples
# ---------------------------------------------------------------------------

def header(path: Path) -> list[str]:
    con = _connect({})
    try:
        return [row[0] for row in con.execute(f"DESCRIBE SELECT * FROM {source_sql(path)}").fetchall()]
    finally:
        con.close()


def raw_chunks(path: Path, chunk_size: int, usecols: list[str] | None = None) -> Iterator[pd.DataFrame]:
    """The file as text chunks with "" for empty cells, like pandas'
    `dtype=str, na_filter=False` reader (agent.sampling._raw_chunks)."""
    con = _connect({})
    try:
        source = source_sql(path)
        if usecols is None:
            select = _varchar_select(con, source)
        else:
            select = ", ".join(f"CAST({_ident(c)} AS VARCHAR) AS {_ident(c)}" for c in usecols)
        result = con.execute(f"SELECT {select} FROM {source}")
        vectors = max(1, -(-int(chunk_size) // 2048))
        yielded = False
        while True:
            chunk = result.fetch_df_chunk(vectors)
            if chunk is None or chunk.empty:
                break
            yielded = True
            yield chunk.fillna("").astype(object)
        if not yielded:
            names = usecols or header(path)
            yield pd.DataFrame({c: pd.Series([], dtype=object) for c in names})
    finally:
        con.close()


# ---------------------------------------------------------------------------
# The whole file, column by column
# ---------------------------------------------------------------------------

class FullFile:
    """A CSV or Parquet file copied into a temporary DuckDB database as text."""

    def __init__(self, path: Path, config: dict[str, Any]) -> None:
        from agent.sampling import read_kwargs, sampling_config

        self.path = Path(path)
        self.cfg = execution_config(config)
        self.read_kwargs = read_kwargs(sampling_config(config))
        self._dir = tempfile.mkdtemp(prefix="dq_fullscan_", dir=self.cfg.get("temp_directory"))
        try:
            self._con = _connect(self.cfg, str(Path(self._dir) / "scan.duckdb"))
            source = source_sql(self.path)
            self._con.execute(
                f"CREATE TABLE {_TABLE} AS SELECT {_varchar_select(self._con, source)} FROM {source}")
            self.columns = [row[0] for row in self._con.execute(f"DESCRIBE {_TABLE}").fetchall()]
            self.rows = int(self._con.execute(f"SELECT count(*) FROM {_TABLE}").fetchone()[0])
        except Exception as exc:
            self.close()
            raise FullScanError(f"DuckDB could not read {self.path}: {exc}") from exc

    def raw(self, columns: list[str]) -> pd.DataFrame:
        select = ", ".join(_ident(c) for c in columns)
        return self._con.execute(f"SELECT {select} FROM {_TABLE}").df().fillna("").astype(object)

    def typed(self, columns: list[str]) -> pd.DataFrame:
        if self.rows == 0:
            return parse_text(pd.DataFrame(columns=columns), self.read_kwargs)
        return parse_text(self.raw(columns), self.read_kwargs)

    def close(self) -> None:
        con = getattr(self, "_con", None)
        if con is not None:
            con.close()
            self._con = None
        shutil.rmtree(self._dir, ignore_errors=True)

    def __del__(self) -> None:  # temporary database removed with the object
        try:
            self.close()
        except Exception:
            pass


class FullFrame:
    """Stands in for the sample DataFrame: every row of the file, loaded a
    column at a time. Supports what the checks use and nothing else, so a
    check that needs more fails loudly instead of loading the whole file:

      frame.columns, frame.index, len(frame), frame.shape, frame.empty
      frame[col]          one complete column (pd.Series), cached
      frame[[a, b]]       those complete columns as a pd.DataFrame
      frame.take(rows)    the given row positions, all columns
      frame.select(cols)  a FullFrame of fewer columns (nothing loaded)
    """

    def __init__(self, source: FullFile, columns: list[str] | None = None,
                 cache: "OrderedDict[str, pd.Series] | None" = None) -> None:
        self._source = source
        self._columns = list(source.columns if columns is None else columns)
        self._cache: OrderedDict[str, pd.Series] = OrderedDict() if cache is None else cache
        self._budget = float(source.cfg["cache_mb"]) * 1024 * 1024
        self._sizes: dict[str, int] = {}
        self.loads = 0

    @property
    def columns(self) -> pd.Index:
        return pd.Index(self._columns)

    @property
    def index(self) -> pd.RangeIndex:
        return pd.RangeIndex(self._source.rows)

    @property
    def shape(self) -> tuple[int, int]:
        return (self._source.rows, len(self._columns))

    @property
    def empty(self) -> bool:
        return self._source.rows == 0 or not self._columns

    @property
    def path(self) -> Path:
        return self._source.path

    def __len__(self) -> int:
        return self._source.rows

    def __contains__(self, name: object) -> bool:
        return name in self._columns

    def __iter__(self) -> Iterator[str]:
        return iter(self._columns)

    def _column(self, name: str) -> pd.Series:
        if name not in self._columns:
            raise KeyError(name)
        if name in self._cache:
            self._cache.move_to_end(name)
            return self._cache[name]
        series = self._source.typed([name])[name]
        self.loads += 1
        self._cache[name] = series
        self._sizes[name] = int(series.memory_usage(index=False, deep=True))
        # Least recently used first; the column just loaded always stays.
        while len(self._cache) > 1 and sum(self._sizes[c] for c in self._cache) > self._budget:
            self._cache.popitem(last=False)
        return series

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self._column(key)
        if isinstance(key, (list, tuple, pd.Index)):
            names = list(key)
            missing = [n for n in names if n not in self._columns]
            if missing:
                raise KeyError(missing)
            if not names:
                return pd.DataFrame(index=self.index)
            return pd.DataFrame({n: self._column(n) for n in names}, columns=names)
        raise TypeError(f"FullFrame supports frame[column] and frame[[columns]], not {type(key).__name__}")

    def select(self, columns: list[str]) -> "FullFrame":
        missing = [c for c in columns if c not in self._columns]
        if missing:
            raise KeyError(missing)
        view = FullFrame(self._source, columns, self._cache)
        view._sizes = self._sizes
        return view

    def take(self, positions: list[int]) -> pd.DataFrame:
        """Rows at `positions` (file order positions), every column, typed as
        the full columns are; loads each column once."""
        positions = list(positions)
        return pd.DataFrame({c: self._column(c).iloc[positions].reset_index(drop=True)
                             for c in self._columns}, columns=self._columns)

    def reset_index(self, drop: bool = True) -> "FullFrame":
        if not drop:
            raise TypeError("FullFrame.reset_index supports drop=True only")
        return self

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"FullFrame has no {name!r}: this check needs a DataFrame operation that the "
            "full-file backend does not provide (it loads columns one at a time)")


def open_full(path: Path, config: dict[str, Any]) -> tuple[FullFrame, Any]:
    """(FullFrame, SampleInfo) for the whole file."""
    from agent.sampling import SampleInfo

    source = FullFile(path, config)
    info = SampleInfo("full", None, source.rows, source.rows, source.rows)
    return FullFrame(source), info


def load_data(path: Path, config: dict[str, Any]) -> tuple[Any, Any, str | None]:
    """The data every task analyses: (frame, info, note).

    pandas backend: the configured sample. duckdb backend: a FullFrame over
    the whole file; if the duckdb package is missing, the sample, with a note
    saying so (an optional dependency never stops a run).
    """
    from agent.sampling import load_sample

    cfg = execution_config(config)
    if cfg["backend"] == "duckdb":
        if duckdb_available():
            frame, info = open_full(path, config)
            return frame, info, None
        frame, info = load_sample(path, config)
        return frame, info, ("execution.backend is duckdb but the duckdb package is not installed "
                             "(pip install duckdb): using the sample instead")
    frame, info = load_sample(path, config)
    return frame, info, None
