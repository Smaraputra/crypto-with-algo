"""Tests for sandbox.studies.pm1_positioning_module: the study of PM1. SANDBOX, exploration, no claim.

Synthetic data only: bar frames, metrics rows and funding rows drawn in memory, hand-built small cases and fake pulls
built in `tmp_path`. No real pull is read. Every seed in this file is a literal from 48,000 to 48,999. The three
registered seeds of the module are read in two tests (test 1 and test 19) and never drawn on: an automatic fixture
fails any draw stream, and any case frame, made while a registered value is set, so every test that reaches a draw or a
case frame sets the module's seed constants to test seeds first.

The fake pulls are the helpers of `test_sandbox_pz1_study.py`, copied (a test file is never imported). The metrics rows
of the end-to-end test come from `random_metrics`, so a z exists past the 30 samples its window needs.
"""

from __future__ import annotations

import ast
import builtins
import gzip
import hashlib
import io
import json
import math
import os
import re
import tokenize
import zipfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

import sandbox
from r4 import costs as r4_costs
from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import causality, dr1_book, dr2_book, pz1_reading, runlog, runner, surrogates, t1_bars
from sandbox.bars import resample
from sandbox.causality import CausalCase
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2
from sandbox.studies import pm1_positioning_module as m
from sandbox.studies import pz1_positioning_fade_banded as pz1

COMMIT = "c" * 40
FIXED_NOW = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
M5 = 300_000
HOUR = 3_600_000
H4 = 4 * HOUR
DAY = 24 * HOUR
T0 = pz1_reading.FIRST_OPEN_MS
NAN = float("nan")
LINE_IDS = [
    "pm1-acct-w180-b25-4h-d0",
    "pm1-acct-w180-b25-4h-d1",
    "pm1-acct-w180-b50-4h-d0",
    "pm1-acct-w180-b50-4h-d1",
    "pm1-acct-w360-b25-4h-d0",
    "pm1-acct-w360-b25-4h-d1",
    "pm1-acct-w360-b50-4h-d0",
    "pm1-acct-w360-b50-4h-d1",
    "pm1-acct-w720-b25-4h-d0",
    "pm1-acct-w720-b25-4h-d1",
    "pm1-acct-w720-b50-4h-d0",
    "pm1-acct-w720-b50-4h-d1",
]
ALL_IDS = [*LINE_IDS, "pm1-baseline-4h"]
LINE_ROWS = [
    ("pm1-acct-w180-b25-4h-d0", 180, 0.25, 0),
    ("pm1-acct-w180-b25-4h-d1", 180, 0.25, 1),
    ("pm1-acct-w180-b50-4h-d0", 180, 0.5, 0),
    ("pm1-acct-w180-b50-4h-d1", 180, 0.5, 1),
    ("pm1-acct-w360-b25-4h-d0", 360, 0.25, 0),
    ("pm1-acct-w360-b25-4h-d1", 360, 0.25, 1),
    ("pm1-acct-w360-b50-4h-d0", 360, 0.5, 0),
    ("pm1-acct-w360-b50-4h-d1", 360, 0.5, 1),
    ("pm1-acct-w720-b25-4h-d0", 720, 0.25, 0),
    ("pm1-acct-w720-b25-4h-d1", 720, 0.25, 1),
    ("pm1-acct-w720-b50-4h-d0", 720, 0.5, 0),
    ("pm1-acct-w720-b50-4h-d1", 720, 0.5, 1),
]
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)
VIEW_NAMES = {
    "pSign",
    "figureWithFunding",
    "long",
    "short",
    "cost",
    "fills",
    "drawFillsMean",
    "noZShare",
    "meanDailyNet",
    "meanDailyNetFree",
}
# The three registered seeds, captured at import. They are read here and never drawn on.
REGISTERED = (m.MODULE_SEED, m.SIGN_SEED, m.CASE_SEED)


# 1. Fixtures


@pytest.fixture(autouse=True)
def never_draw_on_the_registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail a draw stream on a registered seed, and a case frame while the module's case seed is a registered one."""
    real_stream = m.draw_stream
    real_case = m._case_frame

    def guarded_stream(seed: int, draw: int) -> list[int]:
        assert seed not in REGISTERED, "a test drew on a registered seed"
        return real_stream(seed, draw)

    def guarded_case(k: int) -> pd.DataFrame:
        assert m.CASE_SEED not in REGISTERED, "a test built a case frame on the registered case seed"
        return real_case(k)

    monkeypatch.setattr(m, "draw_stream", guarded_stream)
    monkeypatch.setattr(m, "_case_frame", guarded_case)


@pytest.fixture
def module_test_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module's three seed constants set to test seeds, and the workers variable cleared."""
    monkeypatch.setattr(m, "MODULE_SEED", 48020)
    monkeypatch.setattr(m, "SIGN_SEED", 48021)
    monkeypatch.setattr(m, "CASE_SEED", 48022)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)


# 2. Helpers


def good_config() -> dict[str, Any]:
    return {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.MODULE_SEED,
        "datasets": [{"id": name, "path": "/nowhere", "kind": "sums"} for name in m.DATASET_IDS],
    }


def context_of(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.pm1_positioning_module",
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=False,
        include_lockbox=False,
        seed=m.MODULE_SEED,
        run_dir=run_dir,
    )


def short_span(monkeypatch: pytest.MonkeyPatch, n_bars: int) -> None:
    """The span of the study read from `pz1_reading` at call time, cut to `n_bars` bars from the real first bar."""
    monkeypatch.setattr(pz1_reading, "END_MS", T0 + n_bars * H4)


def bar_frame(rng: np.random.Generator, count: int) -> pd.DataFrame:
    """4h bars from the first open of the span, a random walk. Five columns are enough for `dr1.build_panel`."""
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, count)))
    opens = np.concatenate(([100.0], close[:-1]))
    return pd.DataFrame(
        {
            "openTime": T0 + np.arange(count, dtype=np.int64) * H4,
            "open": opens,
            "high": np.maximum(opens, close) * 1.001,
            "low": np.minimum(opens, close) * 0.999,
            "close": close,
        }
    )


def full_bars(
    rng: np.random.Generator, count: int, start: int = 0, bad: Sequence[int] = (), drop: Sequence[int] = ()
) -> pd.DataFrame:
    """4h bars with all nine bar columns, from the bar `start` of the span (a negative start is before it).

    A row in `bad` gets a high below its low (a bar `bad_range_mask` marks), a row in `drop` is removed. The rows are
    numbered before the drop.
    """
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, count)))
    opens = np.concatenate(([100.0], close[:-1]))
    volume = rng.uniform(10.0, 1000.0, count)
    frame = pd.DataFrame(
        {
            "openTime": T0 + (start + np.arange(count, dtype=np.int64)) * H4,
            "open": opens,
            "high": np.maximum(opens, close) * 1.002,
            "low": np.minimum(opens, close) * 0.998,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(count, 100.0),
            "takerBuyVolume": volume * 0.5,
        }
    )
    for row in bad:
        frame.loc[row, "high"] = frame.loc[row, "low"] * 0.5
    return frame.drop(index=list(drop)).reset_index(drop=True)


def funding_frame(settle_ms: Sequence[int], rate: Sequence[float] | float = 0.0001) -> pd.DataFrame:
    """Funding rows as `t1_bars.load_funding_rows` gives them, each one millisecond past its hour."""
    stamps = np.array(settle_ms, dtype=np.int64) + 1
    rates = np.full(stamps.size, rate) if isinstance(rate, float) else np.array(rate, dtype=np.float64)
    return pd.DataFrame({"time": stamps, "rate": rates, "intervalHours": np.full(stamps.size, 8.0)})


def funding_rows(rng: np.random.Generator, n_bars: int) -> pd.DataFrame:
    """Settlements every 8 hours from 8 hours before the span to past its end, with varying rates."""
    settle = T0 - 8 * HOUR + np.arange(n_bars // 2 + 4, dtype=np.int64) * 8 * HOUR
    return funding_frame(settle.tolist(), rng.normal(0.0, 0.0001, settle.size).tolist())


def make_panel(
    rng: np.random.Generator, symbols: Sequence[str], n_bars: int, drops: dict[str, list[int]] | None = None
) -> dr1.Panel:
    frames: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        frame = bar_frame(rng, n_bars)
        rows = (drops or {}).get(symbol, [])
        frames[symbol] = frame.drop(index=rows).reset_index(drop=True) if rows else frame
    return dr1.build_panel(frames, H4, T0, T0 + n_bars * H4)


def funding_arrays(panel: dr1.Panel, funding_by_coin: dict[str, pd.DataFrame]) -> dict[str, tuple[Any, Any]]:
    """The settlements of each coin inside the span, written again for the direct calls of the book."""
    out: dict[str, tuple[Any, Any]] = {}
    for symbol in panel.symbols:
        rows = t1_bars.settlements(funding_by_coin[symbol])
        instants = rows["settleTime"].to_numpy(dtype=np.int64)
        keep = (instants >= panel.first_open_ms) & (instants <= panel.end_ms)
        out[symbol] = (instants[keep], rows["rate"].to_numpy(dtype=np.float64)[keep])
    return out


def slippage_of(panel: dr1.Panel) -> list[float]:
    return [r4_costs.coin_slippage_bps(symbol) for symbol in panel.symbols]


def random_z(rng: np.random.Generator, shape: tuple[int, int]) -> np.ndarray:
    z = rng.normal(0.0, 1.0, shape)
    z[rng.random(shape) < 0.08] = NAN
    return z


def hand_panel(opens: np.ndarray, closes: np.ndarray, open_ms: np.ndarray, symbols: Sequence[str]) -> dr1.Panel:
    """A panel built by hand. `opens` and `closes` are (T, N), NaN where a coin has no bar."""
    return dr1.Panel(
        symbols=tuple(symbols),
        length_ms=H4,
        first_open_ms=int(open_ms[0]),
        end_ms=int(open_ms[-1]) + H4,
        open_ms=open_ms,
        opens=opens,
        closes=closes,
        bad_bars={symbol: 0 for symbol in symbols},
        missing={symbol: int(np.isnan(opens[:, i]).sum()) for i, symbol in enumerate(symbols)},
    )


def hand_book(weights: np.ndarray, fills: np.ndarray, cost: np.ndarray) -> dr2_book.BookResult:
    """A book with the three arrays a figure reads: the weights (capital units), the fills and the cost per bar."""
    n_bars, n_coins = weights.shape
    return dr2_book.BookResult(
        gross=np.zeros(n_bars),
        free=np.zeros(n_bars),
        cost=cost,
        traded=np.zeros(n_bars),
        long=np.zeros(n_bars),
        short=np.zeros(n_bars),
        weights=weights,
        fills=fills,
        targets=np.full((n_bars, n_coins), NAN),
        no_z=np.zeros((n_bars, n_coins), dtype=bool),
        funding=(),
        m=np.zeros(n_coins),
    )


def expected_d0_target(z: np.ndarray, has: np.ndarray, t: int) -> float:
    """The target at row t of a one-coin book: minus tanh of the z of bar t - 2 over 3, NaN where none exists."""
    if t >= 2 and has[t - 1] and has[t - 2] and math.isfinite(z[t - 2, 0]):
        return -math.tanh(float(z[t - 2, 0]) / dr2_book.SCALE)
    return NAN


def expected_d1_target(z: np.ndarray, has: np.ndarray, t: int) -> float:
    """The same one row later: the z of bar t - 3, which needs bar t - 3 itself (and bars t - 1 and t - 2)."""
    if t >= 3 and has[t - 1] and has[t - 2] and has[t - 3] and math.isfinite(z[t - 3, 0]):
        return -math.tanh(float(z[t - 3, 0]) / dr2_book.SCALE)
    return NAN


# 3. Fake pulls (the helpers of the PZ1 test file, copied)


KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"
)
KLINE_COLUMNS = ("openTime", "open", "high", "low", "close", "volume", "quoteVolume", "trades", "takerBuyVolume")
EXPORT_NAMES = {
    "openTime": "t",
    "open": "o",
    "high": "h",
    "low": "l",
    "close": "c",
    "volume": "v",
    "quoteVolume": "qv",
    "trades": "n",
    "takerBuyVolume": "tbv",
}


def hourly(rng: np.random.Generator, price: float, count: int, start_ms: int) -> pd.DataFrame:
    """Hourly bars: every bar holds its own open and close in its range, volume is positive."""
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.006, size=count)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, size=count)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, size=count)))
    volume = rng.uniform(10.0, 1000.0, size=count)
    return pd.DataFrame(
        {
            "openTime": start_ms + np.arange(count, dtype=np.int64) * HOUR,
            "open": opens,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(count, 100.0),
            "takerBuyVolume": volume * 0.5,
        }
    )


def month_of(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000, tz=UTC).strftime("%Y-%m")


def write_zip(directory: Path, key: str, member: str, text: str) -> str:
    path = directory.joinpath("zips", *key.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, text)
    return f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n"


def finish_pull(
    directory: Path, dataset: str, entries: list[dict[str, Any]], manifest: list[dict[str, str]], sums: list[str]
) -> Path:
    plan = {"dataset": dataset, "historyEnd": sandbox.HISTORY_END, "symbols": entries, "toMonth": "2026-10"}
    (directory / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


def kline_line(row: tuple[Any, ...], step_ms: int) -> str:
    time_ms, open_, high, low, close, volume, quote, count, taker = row
    numbers = [repr(float(value)) for value in (open_, high, low, close, volume)]
    return ",".join(
        [
            str(int(time_ms)),
            *numbers,
            str(int(time_ms) + step_ms - 1),
            repr(float(quote)),
            repr(float(count)),
            repr(float(taker)),
            "0",
            "0",
        ]
    )


def build_kline_pull(directory: Path, frames: dict[str, pd.DataFrame]) -> Path:
    """A pulled `um-1h` folder: one monthly zip per coin and month, in CSV."""
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, frame in frames.items():
        months = frame["openTime"].map(month_of)
        grouped = list(frame.groupby(months, sort=True))
        entries.append({"symbol": symbol, "flags": [], "files": len(grouped)})
        for month, part in grouped:
            key = f"data/futures/um/monthly/klines/{symbol}/1h/{symbol}-1h-{month}.zip"
            rows = part[list(KLINE_COLUMNS)].itertuples(index=False, name=None)
            text = "\n".join([KLINE_HEADER, *(kline_line(row, HOUR) for row in rows)]) + "\n"
            sums.append(write_zip(directory, key, f"{symbol}-1h-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return finish_pull(directory, "um-1h", entries, manifest, sums)


def settle_rows(start_ms: int, count: int) -> list[tuple[int, float]]:
    """`count` settlements from `start_ms`, one millisecond past its hour as the archive writes them."""
    return [(start_ms + k * 8 * HOUR + 1, 0.0001 * (1 if k % 5 else -1) * (1 + k % 3)) for k in range(count)]


def build_funding_pull(directory: Path, times: dict[str, list[tuple[int, float]]]) -> Path:
    header = "calc_time,funding_interval_hours,last_funding_rate"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, rows in times.items():
        by_month: dict[str, list[str]] = {}
        for time_ms, rate in rows:
            by_month.setdefault(month_of(time_ms), []).append(f"{time_ms},8,{rate}")
        entries.append({"symbol": symbol, "flags": [], "files": len(by_month)})
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            text = "\n".join([header, *lines]) + "\n"
            sums.append(write_zip(directory, key, f"{symbol}-fundingRate-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return finish_pull(directory, "um-funding", entries, manifest, sums)


def write_export(directory: Path, perp: dict[str, pd.DataFrame]) -> Path:
    """An export folder with `perp/<symbol>/1h.jsonl.gz` and `1d.jsonl.gz` (the 1d file is the aggregate of the 1h)."""
    files: list[dict[str, str]] = []
    for symbol, hourly_frame in perp.items():
        for timeframe in ("1h", "1d"):
            frame = hourly_frame if timeframe == "1h" else resample(hourly_frame, "1h", "1d")[0]
            relative = f"perp/{symbol}/{timeframe}.jsonl.gz"
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                for row in frame.rename(columns=EXPORT_NAMES).to_dict("records"):
                    handle.write(json.dumps(row) + "\n")
            files.append({"path": relative, "sha256": r4_data.sha256_file(path)})
    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def make_bar_world(root: Path, rng: np.random.Generator, symbols: Sequence[str], n_bars: int) -> dict[str, Path]:
    """The export and the pulled folders `um-1h` and `um-funding` of `n_bars` bars of 4h from the first bar."""
    perp = {symbol: hourly(rng, 10.0 * (i + 1), n_bars * 4, T0) for i, symbol in enumerate(symbols)}
    funding = {
        symbol: settle_rows(((int(frame["openTime"].iloc[0]) + 7 * HOUR) // (8 * HOUR)) * 8 * HOUR, 200)
        for symbol, frame in perp.items()
    }
    return {
        "research-p3c": write_export(root / "export", perp),
        "um-1h": build_kline_pull(root / "um-1h", perp),
        "um-funding": build_funding_pull(root / "um-funding", funding),
    }


def stamp(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


def metrics_line(t_ms: int, value: str) -> str:
    """A metrics row of eight fields: the ratio read by the study is the seventh (count_long_short_ratio)."""
    return f"{stamp(t_ms)},SYM,1000.5,5000000.5,1.5,2.5,{value},0.9"


def metrics_text(lines: Sequence[str]) -> str:
    return "\n".join([METRICS_HEADER, *lines]) + "\n"


def write_pull(root: Path, dataset: str, entries: Sequence[tuple[str, str, str | bytes]]) -> Path:
    """A pull folder: plan, manifest, sums and zips. Bytes are written as they are (a file that is not a zip file)."""
    root.mkdir(parents=True, exist_ok=True)
    symbols = sorted({symbol for symbol, _period, _content in entries})
    plan = {
        "dataset": dataset,
        "historyEnd": sandbox.HISTORY_END,
        "symbols": [{"symbol": s, "flags": []} for s in symbols],
    }
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    for symbol, period, content in entries:
        key = f"data/{dataset}/{symbol}/{symbol}-{period}.zip"
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(f"{symbol}-{period}.csv", content)
        manifest.append({"key": key, "symbol": symbol, "period": period})
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (root / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return root


def random_metrics(symbol: str, rng: np.random.Generator, n_bars: int) -> list[tuple[str, str, str | bytes]]:
    times = range(T0 + M5, T0 + n_bars * H4 + 1, M5)
    values = rng.uniform(0.5, 2.0, len(times))
    lines = [metrics_line(t, repr(float(value))) for t, value in zip(times, values, strict=True)]
    return [(symbol, "2021-12", metrics_text(lines))]


class SpyZip(zipfile.ZipFile):
    recorded: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r" and isinstance(file, str | os.PathLike):
            SpyZip.recorded.append(os.fsdecode(file))
        super().__init__(file, mode, *args, **kwargs)


@contextmanager
def spy_on_opens(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every path given to `open` and to `zipfile.ZipFile` is recorded. The spies are removed after the block."""
    recorded: list[str] = []
    SpyZip.recorded = recorded
    real_open = builtins.open

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str | bytes | os.PathLike):
            recorded.append(os.fsdecode(file))
        return real_open(file, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(zipfile, "ZipFile", SpyZip)
        mp.setattr(builtins, "open", spy_open)
        mp.setattr(io, "open", spy_open)
        yield recorded


# 4. A small fake market for the draws: three coins, 60 bars, one gap and one bad bar in the second coin

FAKE_COINS = ("AAA", "BBB", "CCC")
FAKE_BARS = 60
GAP_BAR = 20
BAD_BAR = 10


def fake_world(monkeypatch: pytest.MonkeyPatch) -> tuple[pz1.Market, dict[str, pd.DataFrame]]:
    """The fake market and the frames of the draws. The coin list and the span are patched where the module reads them.

    Each frame holds one bar before the span (row 0), the 60 bars of the span (rows 1 to 60) and one bar that opens at
    the end of the span (row 61). The second coin has no bar at the bar 20 of the span (row 21 dropped) and a bar 10
    whose high is below its low (row 11, a bar that `bad_range_mask` marks).
    """
    monkeypatch.setattr(dr1, "COINS", FAKE_COINS)
    short_span(monkeypatch, FAKE_BARS)
    rng = np.random.default_rng(48011)
    frames = {
        "AAA": full_bars(rng, FAKE_BARS + 2, start=-1),
        "BBB": full_bars(rng, FAKE_BARS + 2, start=-1, bad=(BAD_BAR + 1,), drop=(GAP_BAR + 1,)),
        "CCC": full_bars(rng, FAKE_BARS + 2, start=-1),
    }
    bars = {
        symbol: t1_bars.CoinBars(
            frame=frame,
            overlay=t1_bars.OverlayCounts(pulled=len(frame), replaced=0, differ=0),
            dropped_flat=0,
            missing_steps=0,
            missing_days=0,
            bad_bars=0,
        )
        for symbol, frame in frames.items()
    }
    panel = dr1.build_panel(frames, H4, T0, T0 + FAKE_BARS * H4)
    market = pz1.Market(
        bars=bars,
        funding={},
        panel=panel,
        readings=np.full(panel.opens.shape, 1.0),
        metrics={},
        locked_removed=0,
    )
    return market, m.draw_frames(market)


def fake_inputs(market: pz1.Market, frames: dict[str, pd.DataFrame]) -> m.DrawInputs:
    rng = np.random.default_rng(48012)
    shape = market.panel.opens.shape
    return m.DrawInputs(
        frames=frames,
        z_by_line={"line-a": random_z(rng, shape), "line-b": random_z(rng, shape)},
        bands={"line-a": 0.25, "line-b": 0.5},
        slippage=(3.0, 4.0, 5.0),
    )


def draw_values(market: pz1.Market) -> dict[str, Any]:
    """The keyword values of one draw: the two test seeds, the span of the panel and its grid."""
    panel = market.panel
    return {
        "seed": 48020,
        "sign_seed": 48021,
        "first_open_ms": panel.first_open_ms,
        "end_ms": panel.end_ms,
        "length_ms": H4,
        "block_len": m.BLOCK_LEN,
        "real_open_ms": panel.open_ms,
        "symbols": panel.symbols,
    }


# 5. The constants, the config and the plan


def test_01_the_constants_and_the_thirteen_ids() -> None:
    # The three registered seeds are read here and never drawn on.
    assert m.MODULE_SEED == 20270291
    assert m.SIGN_SEED == 20270292
    assert m.CASE_SEED == 20270293
    assert REGISTERED == (20270291, 20270292, 20270293)
    assert m.STUDY_ID == "pm1-positioning-module"
    assert m.TIMEFRAME == "4h"
    assert m.LENGTH_MS == H4 == pz1.LENGTH_MS
    assert m.WINDOWS == (180, 360, 720)
    assert m.BANDS == (0.25, 0.5)
    assert m.DELAYS == (0, 1)
    assert m.DRAWS == 200 and m.SIGN_DRAWS == 200
    assert m.NULL_NAME == "joint-block-shuffle" and m.SIGN_NULL_NAME == "joint-sign-flip"
    assert m.SEGMENT_LABEL == "book"
    assert m.BLOCK_LEN == surrogates.BLOCK_BARS["4h"] == 6
    assert m.WORKERS_ENV == "PM1_WORKERS" and m.MAX_WORKERS == 6
    assert m.BASELINE_ID == "pm1-baseline-4h"
    assert m.DATASET_IDS == pz1.DATASET_IDS and m.CONFIG_KEYS == pz1.CONFIG_KEYS
    assert "SANDBOX, exploration, no claim" in m.HEADER_LINE
    assert m.line_ids() == ALL_IDS and len(m.line_ids()) == 13
    specs = m.line_specs()
    assert [(s.line_id, s.window, s.band, s.delay) for s in specs] == LINE_ROWS
    assert len({s.line_id for s in specs}) == 12


def test_02_parse_config_accepts_the_registered_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    m.parse_config(good_config())
    for count in ("1", "2", "6"):
        monkeypatch.setenv(m.WORKERS_ENV, count)
        m.parse_config(good_config())


def test_02_parse_config_refuses_every_deviation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    refused: list[dict[str, Any]] = []
    unknown = good_config()
    unknown["extra"] = 1
    refused.append(unknown)
    missing = good_config()
    del missing["include_lockbox"]
    refused.append(missing)
    for flag in ("include_holdout_a", "include_lockbox"):
        flagged = good_config()
        flagged[flag] = True
        refused.append(flagged)
    for seed in (48001, m.SIGN_SEED, m.CASE_SEED, float(m.MODULE_SEED), True, None):
        bad_seed = good_config()
        bad_seed["seed"] = seed
        refused.append(bad_seed)
    too_few = good_config()
    too_few["datasets"] = too_few["datasets"][:-1]
    refused.append(too_few)
    too_many = good_config()
    too_many["datasets"] = [*too_many["datasets"], dict(too_many["datasets"][0])]
    refused.append(too_many)
    renamed = good_config()
    renamed["datasets"] = [dict(entry, id=entry["id"] + "x") for entry in renamed["datasets"]]
    refused.append(renamed)
    not_dicts = good_config()
    not_dicts["datasets"] = ["um-1h", "um-funding", "research-p3c", "um-metrics"]
    refused.append(not_dicts)
    for config in refused:
        with pytest.raises(ValueError):
            m.parse_config(config)
    with pytest.raises(ValueError):
        m.parse_config([1, 2])
    for value in ("0", "7", "02", "x", "", "-1", "+2", "1.5", " 2"):
        monkeypatch.setenv(m.WORKERS_ENV, value)
        with pytest.raises(ValueError):
            m.parse_config(good_config())


def test_02_worker_count_reads_the_variable_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.worker_count() == 1
    monkeypatch.setenv(m.WORKERS_ENV, "3")
    assert m.worker_count() == 3
    monkeypatch.setenv(m.WORKERS_ENV, "6")
    assert m.worker_count() == 6
    monkeypatch.setenv(m.WORKERS_ENV, "7")
    with pytest.raises(ValueError):
        m.worker_count()


def test_03_plan_gives_thirteen_records_and_reads_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    end = T0 + 18 * H4
    monkeypatch.setattr(pz1_reading, "END_MS", end)
    context = context_of(good_config(), tmp_path)
    with spy_on_opens(monkeypatch) as recorded:
        planned = m.plan(context)
    assert recorded == []
    assert [item.record_id for item in planned] == ALL_IDS
    assert [item.kind for item in planned] == ["trial"] * 12 + ["control"]
    for item in planned:
        # The span is read from pz1_reading at call time.
        assert item.span == (T0, end)
        assert item.universe == "signal-10" and item.input == "open-interest-positioning"
        assert item.horizon == "4h-8h" and item.configurations == 1
    assert [item.target for item in planned] == ["direction"] * 12 + ["control"]
    runner.validate_plan(planned)


def test_03_plan_refuses_a_bad_config(tmp_path: Path) -> None:
    bad = good_config()
    bad["seed"] = 48001
    with pytest.raises(ValueError):
        m.plan(context_of(bad, tmp_path))


# 6. The delay arm


def test_04_delay_z_by_hand() -> None:
    # Six bars, two coins. The second coin has no bar at row 2. The z of row r is [r + 1, 10 * (r + 1)].
    z = np.array([[1.0, 10.0], [2.0, 20.0], [3.0, 30.0], [4.0, 40.0], [5.0, 50.0], [6.0, 60.0]])
    has = np.ones((6, 2), dtype=bool)
    has[2, 1] = False
    before = z.copy()
    out = m.delay_z(z, has)
    # Row 0 has no row before it. Row t takes the z of row t - 1 when that coin had a bar at t - 1. Row 3 of the
    # second coin would take the z of row 2, where the coin has no bar, so it is NaN.
    want = np.array([[NAN, NAN], [1.0, 10.0], [2.0, 20.0], [3.0, NAN], [4.0, 40.0], [5.0, 50.0]])
    np.testing.assert_array_equal(out, want)
    np.testing.assert_array_equal(z, before)
    assert out.shape == z.shape and out.dtype == np.float64
    # A NaN z on a bar stays NaN one row later.
    z_nan = z.copy()
    z_nan[1, 0] = NAN
    assert math.isnan(m.delay_z(z_nan, has)[2, 0])
    # One row: only the NaN row 0.
    assert np.isnan(m.delay_z(np.array([[1.0]]), np.array([[True]]))).all()
    with pytest.raises(ValueError):
        m.delay_z(z, has[:, :1])
    with pytest.raises(ValueError):
        m.delay_z(z[:, 0], has[:, 0])


def test_05_the_delay_arm_at_the_book() -> None:
    # One coin, 12 bars, a z of distinct signs per bar. The book decides at row t from the z of bar t - 2 (d0). The d1
    # book is given the z one row later, so it decides at row t from the z of bar t - 3.
    n = 12
    open_ms = T0 + np.arange(n, dtype=np.int64) * H4
    z = np.array([0.6, -0.9, 1.2, -1.5, 0.3, -0.6, 0.9, -1.2, 1.5, -0.3, 0.6, -0.9])[:, None]
    for removed in (None, 3):
        has = np.ones(n, dtype=bool)
        if removed is not None:
            has[removed] = False
        opens = np.where(has, 100.0 + 2.0 * np.arange(n), NAN)[:, None]
        closes = opens * 1.001
        d0 = dr2_book.run_book(open_ms, opens, closes, z, ["A"], [3.0], {}, H4, 0.25)
        d1 = dr2_book.run_book(open_ms, opens, closes, m.delay_z(z, has[:, None]), ["A"], [3.0], {}, H4, 0.25)
        want0 = np.array([expected_d0_target(z, has, t) for t in range(n)])
        want1 = np.array([expected_d1_target(z, has, t) for t in range(n)])
        np.testing.assert_array_equal(d0.targets[:, 0], want0)
        np.testing.assert_array_equal(d1.targets[:, 0], want1)
        if removed is None:
            # Row 6: d0 uses the z of bar 4 (0.3), d1 the z of bar 3 (-1.5).
            assert d0.targets[6, 0] == -math.tanh(0.3 / 3.0)
            assert d1.targets[6, 0] == -math.tanh(-1.5 / 3.0)
            assert d0.targets[2, 0] == -math.tanh(0.6 / 3.0) and math.isnan(d1.targets[2, 0])
        else:
            # Bar 3 is removed: at row 6 the d1 book has no z (it needs bar 3) and takes no decision, and the d0 book
            # still decides on the z of bar 4.
            assert math.isnan(d1.targets[6, 0])
            assert d0.targets[6, 0] == -math.tanh(0.3 / 3.0)
            # Row 7: both decide, d1 on the z of bar 4.
            assert d1.targets[7, 0] == -math.tanh(0.3 / 3.0)


# 7. The cost of each coin-bar and the tested figure


def test_06_coin_costs_tie_to_the_book_and_the_gross_to_the_returns() -> None:
    rng = np.random.default_rng(48010)
    n_bars = 300
    symbols = dr1.COINS[:4]
    panel = make_panel(
        rng, symbols, n_bars, drops={symbols[0]: [50, 51, 120], symbols[1]: [10], symbols[3]: [200, 201, 202]}
    )
    z = random_z(rng, (n_bars, 4))
    slip = slippage_of(panel)
    book = dr2_book.run_book(panel.open_ms, panel.opens, panel.closes, z, panel.symbols, slip, {}, H4, 0.25)
    assert int(book.fills.sum()) > 20
    costs = m.coin_costs(panel, book, slip)
    assert costs.shape == panel.opens.shape
    has = np.isfinite(panel.opens)
    assert (costs[~has] == 0.0).all()
    for t in range(n_bars):
        total = math.fsum(costs[t].tolist()) * dr2_book.SLEEVE
        assert math.isclose(total, float(book.cost[t]), rel_tol=1e-9, abs_tol=1e-15), t
    # The bar by bar walk of the rules, written as a plain loop: the same cost for every coin-bar.
    for i in range(4):
        q = 0.0
        for t in range(n_bars):
            if not has[t, i]:
                continue
            price = float(panel.opens[t, i])
            weight = float(book.weights[t, i])
            paid = 0.0
            if book.fills[t, i]:
                paid = abs(weight - q * price) * (dr2_book.FEE_BPS + slip[i]) / 1e4 / dr2_book.SLEEVE
            assert costs[t, i] == pytest.approx(paid, rel=1e-9, abs=1e-18)
            q = weight / price
    # Tie to the gross of the book: the weights times the returns, summed over the coin-bars.
    ret = dr1_book._bar_returns(panel.opens, panel.closes, has)[0]
    mine = math.fsum((book.weights[has] * ret[has]).tolist())
    assert abs(mine - math.fsum(book.gross.tolist())) < 1e-12
    # A weight changed on a fill bar breaks the row sum and raises, naming the bar index.
    fill_t, fill_i = next(
        (t, i) for t, i in zip(*np.nonzero(book.fills), strict=True) if abs(book.weights[t, i]) > 0.01
    )
    tampered = book.weights.copy()
    tampered[fill_t, fill_i] += 0.01
    with pytest.raises(RuntimeError, match="bar index"):
        m.coin_costs(panel, replace(book, weights=tampered), slip)
    # A weight changed on the own bar before a fill is the exposure held at the fill, so it raises too.
    own_before = None
    for t, i in zip(*np.nonzero(book.fills), strict=True):
        own = np.flatnonzero(has[:, i])
        pos = int(np.searchsorted(own, t))
        if pos >= 1:
            own_before = (int(own[pos - 1]), int(i))
            break
    assert own_before is not None
    tampered = book.weights.copy()
    tampered[own_before] += 0.01
    with pytest.raises(RuntimeError, match="bar index"):
        m.coin_costs(panel, replace(book, weights=tampered), slip)
    with pytest.raises(ValueError):
        m.coin_costs(panel, book, slip[:3])


def hand_five_bars() -> tuple[dr1.Panel, np.ndarray]:
    """One coin, 5 bars at 2021-12-31 16:00, 20:00, 2022-01-01 00:00, 04:00 and 08:00 (day 18993 is 2022-01-01).

    The opens are 100, 125, 100, 100, 200 and the last close 150. The returns, open to the next open, are 125 / 100 - 1
    = 0.25, 100 / 125 - 1 = -0.2, 0, 200 / 100 - 1 = 1 and 150 / 200 - 1 = -0.25, so the log returns are ln 1.25,
    ln 0.8, 0, ln 2 and ln 0.75.
    """
    open_ms = 18993 * DAY + (np.arange(5, dtype=np.int64) - 2) * H4
    opens = np.array([[100.0], [125.0], [100.0], [100.0], [200.0]])
    closes = opens.copy()
    closes[4, 0] = 150.0
    return hand_panel(opens, closes, open_ms, ["A"]), open_ms


def test_07_line_figure_by_hand_long() -> None:
    panel, _open_ms = hand_five_bars()
    # One fill at bar 1 to the weight 0.05 (capital units), then the weights follow the open: q = 0.05 / 125 = 0.0004,
    # so the weight is 0.04 at the opens of 100, and 0.08 at the open of 200. In sleeve units (a tenth): 0, 0.5, 0.4,
    # 0.4, 0.8. The fill moves 0.05 at the cost (5 + 3) bps: 0.05 * 8e-4 = 4e-5 of capital, 4e-4 in sleeve units.
    weights = np.array([[0.0], [0.05], [0.04], [0.04], [0.08]])
    fills = np.zeros((5, 1), dtype=bool)
    fills[1, 0] = True
    book = hand_book(weights, fills, np.array([0.0, 4e-5, 0.0, 0.0, 0.0]))
    out = m.line_figure(panel, book, [3.0])
    gross_terms = [0.0, 0.5 * math.log(0.8), 0.0, 0.4 * math.log(2.0), 0.8 * math.log(0.75)]
    gross = sum(gross_terms)
    assert out.coin_bars == 5 and out.fills == 1
    assert out.gross == pytest.approx(gross / 5, rel=1e-12)
    assert out.cost == pytest.approx(4e-4 / 5, rel=1e-12)
    assert out.figure == pytest.approx((gross - 4e-4) / 5, rel=1e-12)
    # Every position is long: the whole net is the long part and the short part is empty.
    assert out.long == pytest.approx(out.figure, rel=1e-12) and out.short == 0.0
    # Bars 0 and 1 are on 2021-12-31 (the cost is at bar 1) and bars 2 to 4 on 2022-01-01.
    assert [row[0] for row in out.by_year] == [2021, 2022]
    assert [row[1] for row in out.by_year] == [2, 3]
    assert out.by_year[0][2] == pytest.approx(gross_terms[1] / 2, rel=1e-12)
    assert out.by_year[0][3] == pytest.approx((gross_terms[1] - 4e-4) / 2, rel=1e-12)
    assert out.by_year[1][2] == pytest.approx(sum(gross_terms[2:]) / 3, rel=1e-12)
    assert out.by_year[1][3] == pytest.approx(sum(gross_terms[2:]) / 3, rel=1e-12)
    # The same book on a wrong slippage no longer ties to the book's cost: no cost can be dropped or changed.
    with pytest.raises(RuntimeError, match="bar index"):
        m.line_figure(panel, book, [0.0])


def test_07_line_figure_by_hand_short_and_close_to_flat() -> None:
    panel, _open_ms = hand_five_bars()
    fills = np.zeros((5, 1), dtype=bool)
    fills[1, 0] = True
    short = hand_book(
        np.array([[0.0], [-0.05], [-0.04], [-0.04], [-0.08]]), fills, np.array([0.0, 4e-5, 0.0, 0.0, 0.0])
    )
    out = m.line_figure(panel, short, [3.0])
    gross = -(0.5 * math.log(0.8) + 0.4 * math.log(2.0) + 0.8 * math.log(0.75))
    assert out.figure == pytest.approx((gross - 4e-4) / 5, rel=1e-12)
    assert out.short == pytest.approx(out.figure, rel=1e-12) and out.long == 0.0
    # A close to flat at bar 3: the weights 0, 0.05, 0.04, 0, 0 with fills at bars 1 and 3. The exit moves 0.04
    # (4e-4 * 100) at 8 bps: 0.04 * 8e-4 = 3.2e-5 of capital, 3.2e-4 in sleeve units. Its weight is 0 and the cost is
    # booked in the side held before the fill (long).
    flat_fills = np.zeros((5, 1), dtype=bool)
    flat_fills[[1, 3], 0] = True
    flat = hand_book(
        np.array([[0.0], [0.05], [0.04], [0.0], [0.0]]), flat_fills, np.array([0.0, 4e-5, 0.0, 3.2e-5, 0.0])
    )
    out = m.line_figure(panel, flat, [3.0])
    assert out.fills == 2
    assert out.cost == pytest.approx((4e-4 + 3.2e-4) / 5, rel=1e-12)
    assert out.figure == pytest.approx((0.5 * math.log(0.8) - 4e-4 - 3.2e-4) / 5, rel=1e-12)
    assert out.long == pytest.approx(out.figure, rel=1e-12) and out.short == 0.0
    assert out.long + out.short == pytest.approx(out.figure, rel=1e-12)


def test_08_a_book_with_no_position_has_the_figure_zero() -> None:
    panel, _open_ms = hand_five_bars()
    book = hand_book(np.zeros((5, 1)), np.zeros((5, 1), dtype=bool), np.zeros(5))
    out = m.line_figure(panel, book, [3.0])
    assert out.figure == 0.0 and out.gross == 0.0 and out.cost == 0.0
    assert out.coin_bars == 5 and out.fills == 0 and out.long == 0.0 and out.short == 0.0
    assert [(row[0], row[1], row[2], row[3]) for row in out.by_year] == [(2021, 2, 0.0, 0.0), (2022, 3, 0.0, 0.0)]
    # A coin with a missing bar counts only the bars it has.
    opens = np.array([[100.0, NAN], [100.0, 100.0], [100.0, NAN]])
    gapped = hand_panel(opens, opens.copy(), 18993 * DAY + np.arange(3, dtype=np.int64) * H4, ["A", "B"])
    empty = hand_book(np.zeros((3, 2)), np.zeros((3, 2), dtype=bool), np.zeros(3))
    assert m.line_figure(gapped, empty, [3.0, 3.0]).coin_bars == 4
    # No coin-bar at all is refused.
    none = np.full((3, 1), NAN)
    with pytest.raises(ValueError):
        m.line_figure(
            hand_panel(none, none.copy(), 18993 * DAY + np.arange(3, dtype=np.int64) * H4, ["A"]), empty, [3.0]
        )


# 8. The baseline


def test_09_the_baseline_by_hand() -> None:
    # Six bars from 2021-12-31 16:00. Coin A has all six, coin B starts at bar 2 (two bars later).
    # A opens 100, 200, 100, 100, 100, 100, last close 150: returns 1, -0.5, 0, 0, 0, 0.5.
    # B opens 50, 100, 100, 100 at bars 2 to 5, last close 100: returns 1, 0, 0, 0.
    # The log returns sum to ln 2 + ln 0.5 + ln 1.5 + ln 2 = ln 3, over 10 coin-bars.
    # The entry costs are (5 + 3) bps = 8e-4 for A at bar 0 and (5 + 7) bps = 1.2e-3 for B at bar 2, once each.
    open_ms = 18993 * DAY + (np.arange(6, dtype=np.int64) - 2) * H4
    opens = np.array([[100.0, NAN], [200.0, NAN], [100.0, 50.0], [100.0, 100.0], [100.0, 100.0], [100.0, 100.0]])
    closes = opens.copy()
    closes[5] = [150.0, 100.0]
    panel = hand_panel(opens, closes, open_ms, ["A", "B"])
    # The settlements. A: at its first open (rate 0.001, not charged), at bar 2 (0.0004), at bar 4 (-0.0001) and at the
    # end of the span (0.05, not charged). B: before its first open (0.002, not charged), at its first open (0.003, not
    # charged) and at bar 3 (0.0002). Charged: 0.0004 - 0.0001 + 0.0002 = 0.0005 over 10 coin-bars.
    funding = {
        "A": funding_frame(
            [int(open_ms[0]), int(open_ms[2]), int(open_ms[4]), panel.end_ms], [0.001, 0.0004, -0.0001, 0.05]
        ),
        "B": funding_frame([int(open_ms[1]), int(open_ms[2]), int(open_ms[3])], [0.002, 0.003, 0.0002]),
    }
    out = m.baseline_figure(panel, funding, [3.0, 7.0], panel.end_ms)
    assert out.coin_bars == 10
    assert out.gross == pytest.approx(math.log(3.0) / 10, rel=1e-12)
    assert out.entry_cost == pytest.approx(2e-3 / 10, rel=1e-12)
    assert out.figure == pytest.approx((math.log(3.0) - 2e-3) / 10, rel=1e-12)
    assert out.funding == pytest.approx(0.0005 / 10, rel=1e-9)
    # 2021: bars 0 and 1 of A, ln 2 + ln 0.5 = 0 and the entry cost of A. 2022: bars 2 to 5 of both (8 coin-bars),
    # ln 1.5 + ln 2 = ln 3 and the entry cost of B.
    assert [(row[0], row[1]) for row in out.by_year] == [(2021, 2), (2022, 8)]
    assert out.by_year[0][2] == pytest.approx(0.0, abs=1e-15)
    assert out.by_year[0][3] == pytest.approx(-8e-4 / 2, rel=1e-12)
    assert out.by_year[1][2] == pytest.approx(math.log(3.0) / 8, rel=1e-12)
    assert out.by_year[1][3] == pytest.approx((math.log(3.0) - 1.2e-3) / 8, rel=1e-12)
    # The record: one segment, no draws and no p, the extras of the brief.
    result = m.baseline_result(out)
    assert result.record_id == m.BASELINE_ID and result.cost == dr2.COST_TEXT
    (segment,) = result.segments
    assert segment.label == "book" and segment.observed is None
    assert segment.null_draws is None and segment.null_name is None
    assert segment.net == out.figure and segment.gross == out.gross
    assert set(segment.extra) == {"entryCost", "funding", "figureWithFunding"}
    assert segment.extra["figureWithFunding"] == pytest.approx(out.figure - out.funding, rel=1e-12)
    assert [(y.year, y.n) for y in segment.years] == [(2021, 2), (2022, 8)]
    context = context_of(good_config(), Path("/nowhere"))
    control = next(item for item in m.plan(context) if item.record_id == m.BASELINE_ID)
    runner.validate_results([control], [result])
    with pytest.raises(ValueError):
        m.baseline_figure(
            hand_panel(np.full((3, 1), NAN), np.full((3, 1), NAN), open_ms[:3], ["A"]), funding, [3.0], panel.end_ms
        )


# 9. The frames of the draws


def test_10_draw_frames_cut_the_span_and_drop_the_bad_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    market, frames = fake_world(monkeypatch)
    assert tuple(frames) == FAKE_COINS
    for frame in frames.values():
        times = frame["openTime"].to_numpy()
        # The bar before the span (row 0) and the bar that opens at the end of the span (row 61) are cut.
        assert times.min() >= T0 and times.max() + H4 <= T0 + FAKE_BARS * H4
        assert frame.index.equals(pd.RangeIndex(len(frame)))
    assert len(frames["AAA"]) == len(frames["CCC"]) == FAKE_BARS
    # The second coin lost the bad bar and the gap.
    assert len(frames["BBB"]) == FAKE_BARS - 2
    assert (T0 + BAD_BAR * H4) not in set(frames["BBB"]["openTime"]) and (T0 + GAP_BAR * H4) not in set(
        frames["BBB"]["openTime"]
    )
    # The panel of the frames is the real panel, bar for bar.
    rebuilt = dr1.build_panel(frames, H4, T0, T0 + FAKE_BARS * H4)
    assert rebuilt.symbols == market.panel.symbols
    np.testing.assert_array_equal(rebuilt.open_ms, market.panel.open_ms)
    np.testing.assert_array_equal(rebuilt.opens, market.panel.opens)
    np.testing.assert_array_equal(rebuilt.closes, market.panel.closes)
    assert math.isnan(market.panel.opens[BAD_BAR, 1]) and math.isnan(market.panel.opens[GAP_BAR, 1])
    assert market.panel.bad_bars["BBB"] == 1 and market.panel.missing["BBB"] == 1


# 10. The draws


def test_11_the_block_draw_on_a_fake_market(monkeypatch: pytest.MonkeyPatch) -> None:
    market, frames = fake_world(monkeypatch)
    inputs = fake_inputs(market, frames)
    values = draw_values(market)
    task = m.DrawTask(m.NULL_NAME, True, 3)
    # The stream is [seed, draw].
    assert m.draw_stream(48020, 3) == [48020, 3]
    drawn, usage = surrogates.joint_surrogates(dict(frames), H4, m.BLOCK_LEN, np.random.default_rng([48020, 3]))
    panel_draw, skipped = m.surrogate_panel(frames, task, **values)
    assert panel_draw.symbols == market.panel.symbols
    # The prices are those of the same stream's surrogate frames, rebuilt in the real order (gate 140, note 3).
    rebuilt = dr1.build_panel(
        {symbol: drawn[symbol] for symbol in market.panel.symbols}, H4, values["first_open_ms"], values["end_ms"]
    )
    np.testing.assert_array_equal(panel_draw.opens, rebuilt.opens)
    np.testing.assert_array_equal(panel_draw.closes, rebuilt.closes)
    np.testing.assert_array_equal(panel_draw.open_ms, market.panel.open_ms)
    for column, symbol in enumerate(FAKE_COINS):
        assert skipped[symbol] == 1.0 - usage[symbol].blocks_used / usage[symbol].blocks_total
        assert int(np.isfinite(panel_draw.opens[:, column]).sum()) == len(drawn[symbol])
    # The coin with a gap skips at least one block, so it comes out shorter, and the other two keep every bar.
    assert skipped["AAA"] == 0.0 and skipped["CCC"] == 0.0 and skipped["BBB"] > 0.0
    assert len(drawn["BBB"]) < len(frames["BBB"])
    assert len(drawn["AAA"]) == FAKE_BARS and len(drawn["CCC"]) == FAKE_BARS
    # Its draw panel holds its first n bars at the real open times and no bar at the open times of its last real bars.
    real_times = frames["BBB"]["openTime"].to_numpy()
    kept = len(drawn["BBB"])
    first_positions = (real_times[:kept] - T0) // H4
    last_positions = (real_times[kept:] - T0) // H4
    finite = np.isfinite(panel_draw.opens[:, 1])
    assert np.flatnonzero(finite).tolist() == first_positions.tolist()
    assert not finite[last_positions].any() and last_positions.size > 0
    # Two calls give equal figures, fills and skipped shares.
    first = m.surrogate_draw(inputs, task, **values)
    again = m.surrogate_draw(inputs, task, **values)
    assert first == again
    assert first.skipped == skipped and set(first.figures) == {"line-a", "line-b"}
    # The figure of a draw is the figure of the book run on the draw panel with the real z and no funding.
    for line_id in ("line-a", "line-b"):
        book = dr2_book.run_book(
            panel_draw.open_ms,
            panel_draw.opens,
            panel_draw.closes,
            inputs.z_by_line[line_id],
            panel_draw.symbols,
            inputs.slippage,
            {},
            H4,
            inputs.bands[line_id],
        )
        expected = m.line_figure(panel_draw, book, inputs.slippage)
        assert first.figures[line_id] == expected.figure and first.fills[line_id] == expected.fills
    # The sign seed does not touch a block draw, and the module seed does.
    other_sign, _ = m.surrogate_panel(frames, task, **{**values, "sign_seed": 48099})
    np.testing.assert_array_equal(other_sign.opens, panel_draw.opens)
    other_seed, _ = m.surrogate_panel(frames, task, **{**values, "seed": 48098})
    assert not np.array_equal(other_seed.opens, panel_draw.opens, equal_nan=True)
    # The real z reaches the book as it is: the same array, never recomputed or changed.
    z_before = {line_id: z.copy() for line_id, z in inputs.z_by_line.items()}
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real_run_book = dr2_book.run_book

    def recording(*args: Any, **kwargs: Any) -> dr2_book.BookResult:
        calls.append((args, kwargs))
        return real_run_book(*args, **kwargs)

    monkeypatch.setattr(dr2_book, "run_book", recording)
    m.surrogate_draw(inputs, task, **values)
    assert len(calls) == 2
    for (args, kwargs), line_id in zip(calls, ("line-a", "line-b"), strict=True):
        assert kwargs == {} and len(args) == 9
        assert args[3] is inputs.z_by_line[line_id]
        assert args[5] == inputs.slippage and args[6] == {} and args[7] == H4 and args[8] == inputs.bands[line_id]
    for line_id, z in z_before.items():
        np.testing.assert_array_equal(inputs.z_by_line[line_id], z)


def test_11_the_report_of_the_coins_that_misalign() -> None:
    # Four coins P, Q, R and S over 10 bars. P and Q miss bar 4 and R misses bar 5, S has every bar. A coin has a
    # return at position t when it has bars t - 1 and t. P and Q have none at positions 4 and 5, R has none at 5 and 6.
    has = np.ones((10, 4), dtype=bool)
    has[4, 0] = has[4, 1] = False
    has[5, 2] = False
    symbols = ["P", "Q", "R", "S"]
    # P: R has a return at position 4 (bars 3, 4), Q has none at 4 or 5, S has both: [R, S]. Q is the same: [R, S].
    # R: P has a return at 6 (bars 5, 6), Q too, S at both: [P, Q, S].
    assert m.misaligning_coins(has, symbols, ["P", "Q", "R"]) == {
        "P": ["R", "S"],
        "Q": ["R", "S"],
        "R": ["P", "Q", "S"],
    }
    assert m.misaligning_coins(has, symbols, []) == {}
    assert m.misaligning_coins(has, symbols, ["S"]) == {"S": []}


def test_11_the_report_of_the_gap_coin_of_the_fake_market(monkeypatch: pytest.MonkeyPatch) -> None:
    market, frames = fake_world(monkeypatch)
    has = np.isfinite(market.panel.opens)
    # The second coin has no bar at bars 10 and 20 (positions 10, 11, 20 and 21 have no return), the other two have
    # every bar and a return at all of them: the list of the second coin is the other two.
    assert m.misaligning_coins(has, market.panel.symbols, ["BBB"]) == {"BBB": ["AAA", "CCC"]}
    task = m.DrawTask(m.NULL_NAME, True, 0)
    values = draw_values(market)
    shares = [m.surrogate_draw(fake_inputs(market, frames), replace(task, draw=d), **values).skipped for d in range(3)]
    summary = m.skipped_summary(
        [m.DrawResult(figures={}, fills={}, skipped=share) for share in shares], market.panel.symbols
    )
    assert summary["AAA"] == (0.0, 0.0) and summary["CCC"] == (0.0, 0.0)
    mean, largest = summary["BBB"]
    assert largest == max(share["BBB"] for share in shares) and mean == pytest.approx(
        sum(share["BBB"] for share in shares) / 3, rel=1e-12
    )
    assert 0.0 < mean <= largest <= 1.0


def test_12_the_sign_draw_keeps_every_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    market, frames = fake_world(monkeypatch)
    values = draw_values(market)
    task = m.DrawTask(m.SIGN_NULL_NAME, False, 2)
    assert m.draw_stream(48021, 2) == [48021, 2]
    drawn = surrogates.joint_sign_surrogates(dict(frames), H4, np.random.default_rng([48021, 2]))
    panel_draw, skipped = m.surrogate_panel(frames, task, **values)
    assert skipped == {}
    # Every coin keeps its bar count and its open times, including the coin with a gap.
    np.testing.assert_array_equal(np.isfinite(panel_draw.opens), np.isfinite(market.panel.opens))
    for column, symbol in enumerate(FAKE_COINS):
        assert int(np.isfinite(panel_draw.opens[:, column]).sum()) == len(drawn[symbol]) == len(frames[symbol])
    assert not np.array_equal(panel_draw.opens, market.panel.opens, equal_nan=True)
    rebuilt = dr1.build_panel(drawn, H4, T0, T0 + FAKE_BARS * H4)
    np.testing.assert_array_equal(rebuilt.opens, panel_draw.opens)
    # The module seed does not touch a sign draw, and the sign seed does.
    other_module, _ = m.surrogate_panel(frames, task, **{**values, "seed": 48098})
    np.testing.assert_array_equal(other_module.opens, panel_draw.opens)
    other_sign, _ = m.surrogate_panel(frames, task, **{**values, "sign_seed": 48099})
    assert not np.array_equal(other_sign.opens, panel_draw.opens, equal_nan=True)
    # A draw panel off the real grid raises.
    with pytest.raises(RuntimeError):
        m.surrogate_panel(frames, task, **{**values, "real_open_ms": market.panel.open_ms + 1})
    result = m.surrogate_draw(fake_inputs(market, frames), task, **values)
    assert result.skipped == {} and set(result.figures) == {"line-a", "line-b"}


def test_13_one_worker_and_two_workers_give_the_same_draws(
    monkeypatch: pytest.MonkeyPatch, module_test_seeds: None
) -> None:
    market, frames = fake_world(monkeypatch)
    inputs = fake_inputs(market, frames)
    monkeypatch.setattr(m, "DRAWS", 4)
    monkeypatch.setattr(m, "SIGN_DRAWS", 4)
    monkeypatch.setattr(m, "MODULE_SEED", 48020)
    monkeypatch.setattr(m, "SIGN_SEED", 48021)
    tasks = m.draw_tasks()
    assert [(t.null, t.block, t.draw) for t in tasks] == [(m.NULL_NAME, True, d) for d in range(4)] + [
        (m.SIGN_NULL_NAME, False, d) for d in range(4)
    ]
    one = m.run_draws(inputs, market.panel, 1)
    two = m.run_draws(inputs, market.panel, 2)
    assert list(one) == [m.NULL_NAME, m.SIGN_NULL_NAME]
    for name in one:
        assert len(one[name]) == 4
        assert [d.figures for d in one[name]] == [d.figures for d in two[name]]
        assert [d.fills for d in one[name]] == [d.fills for d in two[name]]
        assert [d.skipped for d in one[name]] == [d.skipped for d in two[name]]
    assert all(d.skipped for d in one[m.NULL_NAME]) and not any(d.skipped for d in one[m.SIGN_NULL_NAME])
    # The guard of test 21 is active in the parent: the one-worker run went through the wrapped stream function.
    assert m.draw_stream.__name__ == "guarded_stream"
    # The block draws differ from one draw to the next, the first block draw is the one of `[48020, 0]`.
    assert len({tuple(d.figures.values()) for d in one[m.NULL_NAME]}) > 1
    first = m.surrogate_draw(inputs, tasks[0], **draw_values(market))
    assert one[m.NULL_NAME][0] == first


# 11. The d0 lines and the funding


def book_world(seed_rows: int = 120) -> tuple[dr1.Panel, np.ndarray, list[float], dict[str, pd.DataFrame]]:
    rng = np.random.default_rng(48040)
    symbols = dr1.COINS[:3]
    panel = make_panel(rng, symbols, seed_rows, drops={symbols[1]: [30, 31]})
    funding = {symbol: funding_rows(rng, seed_rows) for symbol in symbols}
    return panel, random_z(rng, panel.opens.shape), slippage_of(panel), funding


def test_14_the_d0_lines_reuse_dr2_unchanged() -> None:
    panel, z, slip, funding = book_world()
    real = m.real_line("line", z, 0.25, panel, funding, slip)
    direct = dr2_book.run_book(
        panel.open_ms, panel.opens, panel.closes, z, panel.symbols, slip, funding_arrays(panel, funding), H4, 0.25
    )
    assert int(direct.fills.sum()) > 5
    book = real.series.book
    np.testing.assert_array_equal(book.weights, direct.weights)
    np.testing.assert_array_equal(book.fills, direct.fills)
    np.testing.assert_array_equal(book.cost, direct.cost)
    assert book.funding == direct.funding
    reference = dr2.cell_series(z, 0.25, panel, funding)
    for name in ("days", "gross", "free", "cost", "funding", "net", "net_free"):
        np.testing.assert_array_equal(getattr(real.series.daily, name), getattr(reference.daily, name))
    assert real.line_id == "line"
    assert real.figure == m.line_figure(panel, direct, slip)
    assert real.funding == m.funding_view(direct, real.figure.coin_bars)
    # The view `figureWithFunding` is the figure less a funding view that is not 0 here (gate 140, note 2).
    assert real.funding != 0.0
    views = m.line_views(real, [0.0], [0.0], [0])
    assert views["figureWithFunding"] == real.figure.figure - real.funding
    has = np.isfinite(panel.opens)
    assert real.no_z_share == int((direct.no_z & has).sum()) / real.figure.coin_bars
    assert real.mean_daily_net == float(np.mean(reference.daily.net))
    assert real.mean_daily_net_free == float(np.mean(reference.daily.net_free))


def test_15_the_tested_figure_has_no_funding() -> None:
    panel, z, slip, funding = book_world()
    with_funding = dr2_book.run_book(
        panel.open_ms, panel.opens, panel.closes, z, panel.symbols, slip, funding_arrays(panel, funding), H4, 0.25
    )
    without = dr2_book.run_book(panel.open_ms, panel.opens, panel.closes, z, panel.symbols, slip, {}, H4, 0.25)
    assert with_funding.funding and without.funding == ()
    # Funding changes no weight and no fill, so the tested figure is the same, field for field.
    assert m.line_figure(panel, with_funding, slip) == m.line_figure(panel, without, slip)
    coin_bars = m.line_figure(panel, without, slip).coin_bars
    assert m.funding_view(without, coin_bars) == 0.0
    assert m.funding_view(with_funding, coin_bars) != 0.0
    with pytest.raises(ValueError):
        m.funding_view(without, 0)


# 12. One run through the runner


def refuse_constant(name: str) -> None:
    raise AssertionError(f"the result file holds the constant {name}")


def test_16_run_study_end_to_end_on_small_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The runner refuses fewer than 100 null draws, so 100 stand in for the 200 of each null.
    monkeypatch.setattr(m, "DRAWS", 100)
    monkeypatch.setattr(m, "SIGN_DRAWS", 100)
    monkeypatch.setattr(m, "MODULE_SEED", 48030)
    monkeypatch.setattr(m, "SIGN_SEED", 48031)
    monkeypatch.setattr(m, "CASE_SEED", 48032)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    n_bars = 60
    short_span(monkeypatch, n_bars)
    rng = np.random.default_rng(48033)
    paths = make_bar_world(tmp_path / "world", rng, dr1.COINS, n_bars)
    entries: list[tuple[str, str, str | bytes]] = []
    for symbol in dr1.COINS:
        entries.extend(random_metrics(symbol, rng, n_bars))
    paths["um-metrics"] = write_pull(tmp_path / "world" / "um-metrics", "um-metrics", entries)
    config = {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.MODULE_SEED,
        "datasets": [
            {"id": "um-1h", "path": str(paths["um-1h"]), "kind": "sums"},
            {"id": "um-funding", "path": str(paths["um-funding"]), "kind": "sums"},
            {"id": "research-p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            {"id": "um-metrics", "path": str(paths["um-metrics"]), "kind": "sums"},
        ],
    }
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")

    # Record what the run hands to the line function and what the window function gives.
    real_window_z = pz1.window_z
    real_line = m.real_line
    window_calls: list[tuple[int, np.ndarray]] = []
    line_calls: list[tuple[str, np.ndarray, float]] = []

    def recording_window_z(window: int, panel: Any, readings: Any) -> np.ndarray:
        result = real_window_z(window, panel, readings)
        window_calls.append((window, result))
        return result

    def recording_line(line_id: str, z_line: np.ndarray, band: float, *args: Any) -> Any:
        line_calls.append((line_id, z_line, band))
        return real_line(line_id, z_line, band, *args)

    monkeypatch.setattr(pz1, "window_z", recording_window_z)
    monkeypatch.setattr(m, "real_line", recording_line)

    record = runner.run_study(
        m,
        "sandbox.studies.pm1_positioning_module",
        config,
        tmp_path / "out",
        revision_file=revision,
        now=lambda: FIXED_NOW,
    )

    # Thirteen results in order: twelve trials and the control.
    assert [row["recordId"] for row in record.rows] == ALL_IDS
    assert [row["kind"] for row in record.rows] == ["trial"] * 12 + ["control"]
    assert all(row["status"] == "ok" for row in record.rows)
    logged = (tmp_path / "out" / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()
    assert len(logged) == 13
    names = {path.name for path in record.run_dir.iterdir()}
    assert {m.RESULT_FILE, m.POSITIONS_FILE, "report.md", "result.json"} <= names
    for row in record.rows[:12]:
        (figure,) = row["figures"]
        assert figure["label"] == "book" and figure["nullName"] == m.NULL_NAME and figure["nullDraws"] == 100
        assert set(figure["extra"]) == VIEW_NAMES
        assert figure["observed"] == figure["net"] and 0.0 < figure["p"] <= 1.0
        assert 0.0 < figure["extra"]["pSign"] <= 1.0
        assert figure["extra"]["fills"] == int(figure["extra"]["fills"])
    (base,) = record.rows[12]["figures"]
    assert base["observed"] is None and base["p"] is None and base["nullName"] is None and base["nullDraws"] is None
    assert set(base["extra"]) == {"entryCost", "funding", "figureWithFunding"}
    # At least one trial line trades on the real bars and on some draw.
    assert any(row["figures"][0]["extra"]["fills"] > 0 for row in record.rows[:12])
    assert any(row["figures"][0]["extra"]["drawFillsMean"] > 0 for row in record.rows[:12])
    # The entry cost of the baseline: every coin pays (fee + its slippage) once, over 10 coins of 60 bars.
    entry = sum((dr2_book.FEE_BPS + r4_costs.coin_slippage_bps(symbol)) / 1e4 for symbol in dr1.COINS) / 600
    assert base["extra"]["entryCost"] == pytest.approx(entry, rel=1e-9)

    # The windows, bands and delays each line was given.
    assert sorted(window for window, _z in window_calls) == [180, 360, 720]
    z_of_window = {window: z for window, z in window_calls}
    assert [(line_id, band) for line_id, _z, band in line_calls] == [(row[0], row[2]) for row in LINE_ROWS]
    for (line_id, z_line, _band), (want_id, window, _want_band, delay) in zip(line_calls, LINE_ROWS, strict=True):
        assert line_id == want_id
        shifted = m.delay_z(z_of_window[window], np.ones(z_of_window[window].shape, dtype=bool))
        want = z_of_window[window] if delay == 0 else shifted
        np.testing.assert_array_equal(z_line, want)

    # The result file: no NaN, the keys of the brief, the figures of each line.
    text = (record.run_dir / m.RESULT_FILE).read_text(encoding="utf-8")
    assert text.endswith("\n")
    payload = json.loads(text, parse_constant=refuse_constant)
    assert set(payload) == {"study", "lines", "baseline", "skippedShare", "misalignment", "panel", "bars", "metrics"}
    assert payload["study"] == m.STUDY_ID
    assert list(payload["lines"]) == LINE_IDS
    for row in record.rows[:12]:
        written = payload["lines"][row["recordId"]]
        assert len(written["blockFigures"]) == 100 and len(written["signFigures"]) == 100
        assert written["pBlock"] == pytest.approx(row["figures"][0]["p"], rel=1e-12)
        assert written["pSign"] == pytest.approx(row["figures"][0]["extra"]["pSign"], rel=1e-12)
        assert written["pBlock"] == pytest.approx(
            r4_stats.p_value(written["figure"], np.asarray(written["blockFigures"]))
        )
        assert written["pSign"] == pytest.approx(
            r4_stats.p_value(written["figure"], np.asarray(written["signFigures"]))
        )
        assert written["figure"] == row["figures"][0]["net"]
    # The sign null is not the block null under another name (gate 140, note 1).
    assert any(
        payload["lines"][line_id]["signFigures"] != payload["lines"][line_id]["blockFigures"] for line_id in LINE_IDS
    )
    assert payload["panel"]["bars"] == n_bars
    assert payload["baseline"]["coinBars"] == 600
    assert list(payload["skippedShare"]) == list(dr1.COINS)
    assert all(value == {"mean": 0.0, "max": 0.0} for value in payload["skippedShare"].values())
    assert payload["misalignment"] == {}
    assert list(payload["metrics"]["perCoin"]) == list(dr1.COINS)
    assert len(payload["bars"]) == 10

    # The positions: four columns and one row per line and coin-bar, the baseline at the weight 1.
    table = pq.read_table(record.run_dir / m.POSITIONS_FILE)
    assert table.column_names == ["recordId", "openTime", "symbol", "weight"]
    assert table.schema.equals(m.POSITIONS_SCHEMA)
    assert table.num_rows == 13 * 600
    assert table.column("recordId").to_pylist() == [line_id for line_id in ALL_IDS for _ in range(600)]
    weights = table.column("weight").to_numpy()
    assert (weights[-600:] == 1.0).all()
    assert np.isfinite(weights).all()
    # Trial weights are in sleeve units: a fill from flat needs |target| above the band (at least 0.25), so the largest
    # trial weight is above 2 * SLEEVE (0.2). Weights in capital units would stay near 0.1 or below (gate 139, note 1).
    assert np.abs(weights[:-600]).max() > 2 * dr2_book.SLEEVE
    open_times = table.column("openTime").to_numpy()
    assert open_times.min() == T0 and open_times.max() == T0 + (n_bars - 1) * H4
    assert set(table.column("symbol").to_pylist()) == set(dr1.COINS)

    # The report: the header lines in order, then the sections in order.
    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert m.HEADER_LINE in report and m.R18_LINE in report
    positions = [report.index(m.HEADER_LINE), report.index(m.R18_LINE)]
    positions += [report.index(f"{line_id}: figure ") for line_id in LINE_IDS]
    assert positions == sorted(positions)
    ordered = [m.VIEWS_HEADER, m.SKIPPED_HEADER, m.MISALIGNED_HEADER, dr1.BARS_HEADER, pz1.METRICS_HEADER]
    for header in ordered:
        assert header in report, header
    assert [report.index(header) for header in ordered] == sorted(report.index(header) for header in ordered)
    for name in ("figure", "gross", "pBlock", "pSign", "figureWithFunding", "coinBars", "net2021"):
        assert f"| {name} |" in report, name
    assert "| View | " + " | ".join(ALL_IDS) + " |" in report

    # Planned records in another order or too few are refused before anything is read.
    context = context_of(good_config(), tmp_path / "other")
    planned = m.plan(context)
    with pytest.raises(ValueError):
        m.run(context, planned[::-1])
    with pytest.raises(ValueError):
        m.run(context, planned[:5])


# 13. Look-ahead cases


def test_17_the_look_ahead_cases_pass_and_the_leaks_are_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "CASE_SEED", 48100)
    cases = m.causal_cases(context_of(good_config(), Path("/nowhere")))
    assert [case.name for case in cases] == ["pm1-reading", "pm1-z", "pm1-book-d1"]
    assert [len(case.frame) for case in cases] == [864, 700, 400]
    assert list(cases[0].frame.columns) == ["time", "value"]
    assert list(cases[1].frame.columns) == ["time", "reading", "bar"]
    assert list(cases[2].frame.columns) == [
        "time",
        *(f"{kind}_{i}" for i in range(6) for kind in ("open", "close", "z")),
    ]
    assert int(cases[0].frame["time"].iloc[0]) == T0 + M5
    assert int(cases[1].frame["time"].iloc[0]) == T0 and int(cases[2].frame["time"].iloc[0]) == T0
    assert 0.03 < float(cases[0].frame["value"].isna().mean()) < 0.2
    assert int((cases[0].frame["value"] == 0.0).sum()) == 8
    assert 0.03 < float(cases[1].frame["reading"].isna().mean()) < 0.2
    # The book frame has about 5 percent of missing bars per coin, with the open and the close missing together, and
    # the z kept on some of them, so that the path of `delay_z` for a missing bar is in the check.
    book = cases[2].frame
    for i in range(6):
        gone = book[f"open_{i}"].isna().to_numpy()
        assert 0.01 < float(gone.mean()) < 0.12
        np.testing.assert_array_equal(gone, book[f"close_{i}"].isna().to_numpy())
        assert 0.03 < float(book[f"z_{i}"].isna().mean()) < 0.2
    assert any(
        bool(np.isfinite(book[f"z_{i}"].to_numpy()[book[f"open_{i}"].isna().to_numpy()]).any()) for i in range(6)
    )
    assert causality.check_all(cases, seed=48109) == 3
    # The frames are the same on a second call and differ from one case to the next.
    pd.testing.assert_frame_equal(m._case_frame(2), cases[2].frame)
    assert not m._case_frame(0).equals(m._case_frame(1))
    with pytest.raises(ValueError):
        m._case_frame(3)
    # A reading that takes the row after the close is caught, and so is a z that reads the next bar.
    leaking_reading = CausalCase(
        name="pm1-reading-leak", build=lambda frame: pz1.build_readings(frame, M5), frame=cases[0].frame
    )
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking_reading, seed=48109)
    leaking_z = CausalCase(name="pm1-z-leak", build=lambda frame: pz1.build_z(frame, 1), frame=cases[1].frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking_z, seed=48109)
    # A d1 book that reads the z four rows ahead is caught. A lead of 3 is not asserted either way. The brief says a
    # lead of 3 is not caught on the d1 book, but the delay is applied inside the callable here, so a lead of 3 reads
    # the z of row t at the decision of row t and truncation removes it.
    leaking_book = CausalCase(
        name="pm1-book-leak", build=lambda frame: dr2.build_book(m._delayed_frame(frame), 4), frame=cases[2].frame
    )
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking_book, seed=48109)
    # The callable of the d1 case is the delayed frame run through the book of DR2.
    frame = cases[2].frame
    pd.testing.assert_frame_equal(cases[2].build(frame), dr2.build_book(m._delayed_frame(frame)))
    delayed = m._delayed_frame(frame)
    for i in range(6):
        has = np.isfinite(frame[f"open_{i}"].to_numpy())
        np.testing.assert_array_equal(
            delayed[f"z_{i}"].to_numpy(), m.delay_z(frame[f"z_{i}"].to_numpy()[:, None], has[:, None])[:, 0]
        )


# 14. Source tests


def _source_tree(path: str | None = None) -> tuple[str, ast.Module]:
    source = Path(path or m.__file__).read_text(encoding="utf-8")
    return source, ast.parse(source)


def _attributes_of(tree: ast.Module, name: str) -> set[str]:
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == name
    }


def test_18_the_module_imports_what_the_brief_names_and_calls_nothing_of_the_forbidden() -> None:
    source, tree = _source_tree()
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {
        "__future__",
        "collections.abc",
        "concurrent.futures",
        "dataclasses",
        "json",
        "math",
        "multiprocessing",
        "numpy",
        "os",
        "pandas",
        "pathlib",
        "pyarrow",
        "pyarrow.parquet",
        "r4",
        "re",
        "sandbox",
        "sandbox.causality",
        "sandbox.runner",
        "sandbox.studies",
        "typing",
    }
    assert _attributes_of(tree, "pz1") <= {
        "LENGTH_MS",
        "DATASET_IDS",
        "CONFIG_KEYS",
        "FIGURE_YEARS",
        "Market",
        "load_market",
        "window_z",
        "build_readings",
        "build_z",
        "_metrics_section",
    }
    forbidden = {
        "score_series",
        "run_cell",
        "causal_cases",
        "_reading_frame",
        "_z_frame",
        "_book_frame",
        "BOOT_SEED",
        "_INDEX_CACHE",
        "_indices",
    }
    for module in ("pz1", "dr1", "dr2"):
        assert not _attributes_of(tree, module) & forbidden
    assert _attributes_of(tree, "dr2") <= {"cell_series", "CellSeries", "COST_TEXT", "build_book", "_funding_arrays"}
    assert _attributes_of(tree, "dr1") <= {
        "COINS",
        "DAY_MS",
        "Panel",
        "build_panel",
        "bar_counts",
        "_years_of",
        "_finite_or_none",
        "_fmt",
        "_fmt_count",
        "_table",
        "_bars_section",
    }
    assert _attributes_of(tree, "pz1_reading") <= {"FIRST_OPEN_MS", "END_MS", "ROW_STEP_MS"}
    assert "read_metrics_frames" not in source and "c1m_carry_positioning" not in source
    # The nulls are drawn through the surrogates of the package only.
    assert _attributes_of(tree, "surrogates") <= {"BLOCK_BARS", "joint_surrogates", "joint_sign_surrogates"}


def _enclosing_names(tree: ast.Module) -> dict[int, str]:
    """For every node id inside a function, the name of the outermost function that holds it."""
    owner: dict[int, str] = {}
    for top in tree.body:
        if isinstance(top, ast.FunctionDef):
            for node in ast.walk(top):
                owner[id(node)] = top.name
    return owner


def test_19_source_of_the_module_and_of_this_file() -> None:
    source, tree = _source_tree()
    # The module holds the three registered seeds and no other integer of eight digits or more.
    big = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
        and node.value >= 10_000_000
    ]
    assert sorted(big) == [20270291, 20270292, 20270293]
    # Each digit string is written once, and the three spare seeds of the brief are not written at all.
    for seed in (20270291, 20270292, 20270293):
        assert source.count(str(seed)) == 1
    for seed in (20270294, 20270295, 20270296):
        assert str(seed) not in source
    assert not [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith("USDT")
    ]
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                called.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                called.add(node.func.attr)
    assert not called & {"open", "read_csv", "read_bytes", "read_text", "ZipFile"}
    assert re.search(r"\b(" + "|".join(["avol", "ats", "vret"]) + r")\b", source) is None
    assert "SANDBOX, exploration, no claim" in (ast.get_docstring(tree) or "")
    assert source.isascii() and "EXPLORE" not in source
    comments = [
        token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]
    assert comments and not [text for text in comments if ";" in text]
    # This file: every `default_rng` takes a seed literal from 48,000 to 48,999 (a stream adds a draw index below
    # 1,000), and the registered seeds appear only as constants read in test 1 and test 19.
    this_source, this_tree = _source_tree(__file__)
    for node in ast.walk(this_tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "default_rng":
            (argument,) = node.args
            parts = argument.elts if isinstance(argument, ast.List) else [argument]
            for part in parts:
                assert isinstance(part, ast.Constant) and isinstance(part.value, int), ast.dump(part)
            # A stream `[seed, draw]` holds the test seed first and a draw index after it.
            assert 48_000 <= parts[0].value <= 48_999, parts[0].value
            assert all(0 <= part.value < 1_000 for part in parts[1:]), [part.value for part in parts]
    owner = _enclosing_names(this_tree)
    for node in ast.walk(this_tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, int)
            and not isinstance(node.value, bool)
            and node.value >= 10_000_000
        ):
            assert owner.get(id(node), "").startswith(("test_01_", "test_19_")), node.value
    assert this_source.isascii()


def test_20_no_cost_switch_reaches_the_book() -> None:
    _source, tree = _source_tree()
    switch = re.compile(r"(fee|free|nocost|no_cost|cost_off|zero_cost|without|skip_cost)", re.IGNORECASE)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            for argument in arguments:
                assert switch.search(argument.arg) is None, (node.name, argument.arg)
            for default in [*node.args.defaults, *node.args.kw_defaults]:
                assert not (isinstance(default, ast.Constant) and isinstance(default.value, bool)), node.name
    for name in ("line_figure", "coin_costs"):
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
        assert [a.arg for a in function.args.args] == (["panel", "book", "slippage_bps"]), name
    # Every call of the book gives its nine inputs by position and overrides no fee, scale or sleeve.
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_book"
    ]
    assert len(calls) == 1
    for call in calls:
        assert len(call.args) == 9 and not call.keywords


# 15. The guard


def test_21_the_guard_refuses_the_registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    for seed in REGISTERED:
        with pytest.raises(AssertionError):
            m.draw_stream(seed, 0)
    # A test seed passes, and the stream is [seed, draw].
    assert m.draw_stream(48050, 7) == [48050, 7]
    # The case frames are guarded by the module's case seed, read at call time.
    assert m.CASE_SEED in REGISTERED
    with pytest.raises(AssertionError):
        m._case_frame(0)
    monkeypatch.setattr(m, "CASE_SEED", 48051)
    assert len(m._case_frame(0)) == 864
    # A block draw on a registered module seed is refused through the stream function.
    market, frames = fake_world(monkeypatch)
    values = draw_values(market)
    with pytest.raises(AssertionError):
        m.surrogate_panel(frames, m.DrawTask(m.NULL_NAME, True, 0), **{**values, "seed": REGISTERED[0]})
    with pytest.raises(AssertionError):
        m.surrogate_panel(frames, m.DrawTask(m.SIGN_NULL_NAME, False, 0), **{**values, "sign_seed": REGISTERED[1]})


# 16. The sign of funding


def test_22_a_long_pays_a_positive_rate_and_a_short_receives_it() -> None:
    # One coin at a flat price of 100 over 12 bars, a z of -3 or +3 on every bar. The target is -tanh(z / 3): tanh 1 =
    # 0.7616 long for z = -3, short for z = 3. The book enters at bar 2 with the weight 0.1 * 0.7616 and one settlement
    # at the open of bar 6 charges rate * contracts * price = 0.001 * 0.1 * 0.7616 (the price does not move).
    n = 12
    open_ms = T0 + np.arange(n, dtype=np.int64) * H4
    opens = np.full((n, 1), 100.0)
    panel = hand_panel(opens, opens.copy(), open_ms, ["A"])
    funding = {"A": ([int(open_ms[6])], [0.001])}
    charge = 0.001 * dr2_book.SLEEVE * math.tanh(1.0)
    for sign, expected in ((-1.0, charge), (1.0, -charge)):
        z = np.full((n, 1), 3.0 * sign)
        book = dr2_book.run_book(open_ms, opens, opens.copy(), z, ["A"], [3.0], funding, H4, 0.25)
        assert len(book.funding) == 1
        view = m.funding_view(book, n)
        assert view == pytest.approx(expected / dr2_book.SLEEVE / n, rel=1e-9)
        figure = m.line_figure(panel, book, [3.0]).figure
        if sign < 0.0:
            assert view > 0.0
            # The long paid the funding, so the figure with funding is below the figure.
            assert figure - view < figure
        else:
            assert view < 0.0
            assert figure - view > figure
