"""Download a representative sample of NYC 311 Service Requests.

Why not `curl ...?$limit=50000`: the Socrata API returns the newest records
first, even inside a date filter, so a plain limited download covers only the
last few days before it was run. Findings from such a file describe those days,
not the dataset.

This script instead picks random, non-overlapping time windows (30 minutes by
default) spread uniformly over a period (the last 12 complete months by
default) and downloads *every* request created in each window, until it has
about `--target-rows` rows. Every request in the period has the same chance of
being included, across seasons, weekdays and hours of the day.

Run from examples/nyc311/:
    python download_sample.py                       # last 12 complete months
    python download_sample.py --start 2025-12-01 --end 2026-12-01 --seed 42

Writes nyc311.csv plus nyc311_sample.json recording the parameters and the
windows used. The window choice is reproducible from --seed, but NYC updates
records daily, so re-downloading later can return slightly different rows.

Uses only the standard library and pandas. Requests run one at a time.
"""
from __future__ import annotations

import argparse
import io
import json
import random
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ENDPOINT = "https://data.cityofnewyork.us/resource/erm2-nwe9.csv"
TS = "%Y-%m-%dT%H:%M:%S"


def _month_start(d: datetime) -> datetime:
    return d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _default_period() -> tuple[datetime, datetime]:
    end = _month_start(datetime.now(timezone.utc).replace(tzinfo=None))
    start = _month_start(end - timedelta(days=365)) if end.month == 1 else end.replace(year=end.year - 1)
    return start, end


def _ssl_context() -> ssl.SSLContext:
    """Verify HTTPS with certifi's CA bundle when installed, else the system's.

    python.org builds of Python on macOS ship without root certificates until
    "Install Certificates.command" has been run; certifi covers that case.
    """
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_SSL = _ssl_context()


def _fetch(where: str, retries: int = 4) -> pd.DataFrame:
    query = urllib.parse.urlencode({"$where": where, "$order": "created_date", "$limit": 50_000})
    url = f"{ENDPOINT}?{query}"
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=120, context=_SSL) as resp:
                body = resp.read().decode("utf-8")
            # Keep every value exactly as served: no NA conversion, no dtype guessing.
            return pd.read_csv(io.StringIO(body), dtype=str, keep_default_na=False)
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise SystemExit(
                    "ERROR: HTTPS certificate verification failed. Install certifi "
                    "(pip install certifi) or, with python.org Python on macOS, run "
                    "'Install Certificates.command' from the Python folder in Applications."
                ) from exc
            wait = 5 * 2**attempt
            print(f"    request failed ({exc}); retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
        except (TimeoutError, ConnectionError) as exc:
            wait = 5 * 2**attempt
            print(f"    request failed ({exc}); retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"giving up after {retries} attempts: {url}")


def main(argv: list[str] | None = None) -> int:
    default_start, default_end = _default_period()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--start", default=default_start.strftime("%Y-%m-%d"), help="period start (inclusive)")
    p.add_argument("--end", default=default_end.strftime("%Y-%m-%d"), help="period end (exclusive)")
    p.add_argument("--window-minutes", type=int, default=30)
    p.add_argument("--target-rows", type=int, default=50_000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out", type=Path, default=Path("nyc311.csv"))
    args = p.parse_args(argv)

    start = datetime.strptime(args.start, "%Y-%m-%d")
    end = datetime.strptime(args.end, "%Y-%m-%d")
    width = timedelta(minutes=args.window_minutes)
    n_slots = int((end - start) / width)
    if n_slots <= 0:
        print("ERROR: --end must be after --start", file=sys.stderr)
        return 1

    # Random order over all non-overlapping slots; take slots until the target is met.
    slots = list(range(n_slots))
    random.Random(args.seed).shuffle(slots)

    print(f"Sampling {args.window_minutes}-minute windows from {args.start} to {args.end} "
          f"({n_slots:,} possible windows), target ≈ {args.target_rows:,} rows")
    frames: list[pd.DataFrame] = []
    windows: list[dict] = []
    rows = 0
    for slot in slots:
        if rows >= args.target_rows:
            break
        lo = start + slot * width
        hi = lo + width
        where = f"created_date >= '{lo.strftime(TS)}' AND created_date < '{hi.strftime(TS)}'"
        df = _fetch(where)
        frames.append(df)
        windows.append({"start": lo.strftime(TS), "end": hi.strftime(TS), "rows": len(df)})
        rows += len(df)
        if len(windows) % 20 == 0:
            print(f"  {len(windows):>4} windows, {rows:,} rows")

    combined = pd.concat(frames, ignore_index=True, sort=False)
    # Keep the API's column order; any column missing from a window stays empty.
    columns = list(dict.fromkeys(c for f in frames for c in f.columns))
    combined = combined.reindex(columns=columns).fillna("")
    # Rows in time order, as a real extract would be.
    combined = combined.sort_values("created_date", kind="stable")
    combined.to_csv(args.out, index=False)

    meta = {
        "endpoint": ENDPOINT,
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period_start": args.start,
        "period_end": args.end,
        "window_minutes": args.window_minutes,
        "seed": args.seed,
        "windows": len(windows),
        "rows": len(combined),
        "columns": len(columns),
        "window_list": sorted(windows, key=lambda w: w["start"]),
    }
    meta_path = args.out.with_name(args.out.stem + "_sample.json")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(combined):,} rows from {len(windows)} windows → {args.out}")
    print(f"Sampling record → {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
