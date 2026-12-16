"""Tests for sandbox.studies.pz1_positioning_fade_banded: the study of PZ1. SANDBOX, exploration, no claim.

Synthetic data only: bar frames, metrics rows and funding rows drawn in memory, hand-built small cases, and fake pulls
built in `tmp_path`. No real pull is read. Every seed in this file is a literal from 46100 to 46199. The registered
bootstrap seed of the module is read in one test and never drawn on: every test that reaches `score_series`,
`run_cell` or `run` uses the fixture `test_seed`, which sets the module's `BOOT_SEED` to 46100, and an automatic
fixture fails any draw made while the registered value is set.

The metrics rows of the fake pulls are the world of the count's test file (`test_sandbox_checks_pz1_readings.py`) on
the real first bar of the span, 2021-12-01 00:00 UTC: 18 bars of 4 hours, the first coin damaged and the second clean.
"""

from __future__ import annotations

import ast
import builtins
import gzip
import hashlib
import inspect
import io
import json
import math
import os
import re
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import sandbox
from r4 import costs as r4_costs
from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import causality, dr1_book, dr2_book, pulls, pz1_reading, runlog, runner, t1_bars
from sandbox.bars import resample
from sandbox.causality import CausalCase
from sandbox.checks import pz1_readings as check
from sandbox.studies import c1m_carry_positioning
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as dr2
from sandbox.studies import pz1_positioning_fade_banded as m

COMMIT = "c" * 40
FIXED_NOW = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
M5 = 300_000
HOUR = 3_600_000
H1 = HOUR
H4 = 4 * HOUR
DAY = 86_400_000
T0 = pz1_reading.FIRST_OPEN_MS
FIRST = T0
SPAN_BARS = 18
SPAN_END = T0 + SPAN_BARS * H4
CELL_IDS = [
    "pz1-w180-b25",
    "pz1-w180-b50",
    "pz1-w360-b25",
    "pz1-w360-b50",
    "pz1-w720-b25",
    "pz1-w720-b50",
]
REGISTERED_SEED = 20270271
NAN = float("nan")
BTC = "BTCUSDT"
ETH = "ETHUSDT"
LOCKED = "AERGOUSDT"
GARBAGE = b"this is not a zip file"
EARLY_TEXT = "2.7183"
LATE_TEXT = "9.99"
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)
SEALED_NAME = re.compile(r"2025-01")


# 1. Fixtures


@pytest.fixture
def test_seed(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The module's bootstrap seed set to a test seed, and its cache of index sequences emptied before and after."""
    monkeypatch.setattr(m, "BOOT_SEED", 46100)
    m._INDEX_CACHE.clear()
    yield 46100
    m._INDEX_CACHE.clear()


@pytest.fixture(autouse=True)
def never_draw_on_the_registered_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any draw of index sequences while the module's seed is still the registered one."""
    real = m._indices

    def guarded(n: int, resamples: int) -> np.ndarray:
        assert m.BOOT_SEED != REGISTERED_SEED, "a test drew on the registered seed"
        return real(n, resamples)

    monkeypatch.setattr(m, "_indices", guarded)


# 2. Helpers


def good_config() -> dict[str, Any]:
    return {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.BOOT_SEED,
        "datasets": [{"id": name, "path": "/nowhere", "kind": "sums"} for name in m.DATASET_IDS],
    }


def context_of(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.pz1_positioning_fade_banded",
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=False,
        include_lockbox=False,
        seed=m.BOOT_SEED,
        run_dir=run_dir,
    )


def short_span(monkeypatch: pytest.MonkeyPatch, n_bars: int) -> None:
    """The span of the study read from `pz1_reading` at call time, cut to `n_bars` bars from the real first bar."""
    monkeypatch.setattr(pz1_reading, "END_MS", T0 + n_bars * H4)


def bar_frame(rng: np.random.Generator, count: int, price: float | None = None) -> pd.DataFrame:
    """4h bars from the first open of the span. A random walk, or a flat price when `price` is given."""
    if price is None:
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, count)))
        opens = np.concatenate(([100.0], close[:-1]))
    else:
        close = np.full(count, price)
        opens = np.full(count, price)
    return pd.DataFrame(
        {
            "openTime": FIRST + np.arange(count, dtype=np.int64) * H4,
            "open": opens,
            "high": np.maximum(opens, close) * 1.001,
            "low": np.minimum(opens, close) * 0.999,
            "close": close,
        }
    )


def funding_frame(settle_ms: Sequence[int], interval_hours: float = 8.0, rate: float = 0.0001) -> pd.DataFrame:
    """Funding rows as `t1_bars.load_funding_rows` gives them, each one millisecond past its hour."""
    stamps = np.array(settle_ms, dtype=np.int64) + 1
    return pd.DataFrame(
        {"time": stamps, "rate": np.full(stamps.size, rate), "intervalHours": np.full(stamps.size, interval_hours)}
    )


def funding_rows(rng: np.random.Generator, n_bars: int) -> pd.DataFrame:
    """Settlements every 8 hours from 8 hours before the span to past its end, with varying rates."""
    settle = FIRST - 8 * HOUR + np.arange(n_bars // 2 + 4, dtype=np.int64) * 8 * HOUR
    rows = funding_frame(settle.tolist())
    rows["rate"] = rng.normal(0.0, 0.0001, len(rows))
    return rows


def make_panel(
    rng: np.random.Generator, symbols: Sequence[str], n_bars: int, drops: dict[str, list[int]] | None = None
) -> dr1.Panel:
    frames: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        frame = bar_frame(rng, n_bars)
        rows = (drops or {}).get(symbol, [])
        frames[symbol] = frame.drop(index=rows).reset_index(drop=True) if rows else frame
    return dr1.build_panel(frames, H4, FIRST, FIRST + n_bars * H4)


def funding_arrays(panel: dr1.Panel, funding_by_coin: dict[str, pd.DataFrame]) -> dict[str, tuple[Any, Any]]:
    """The settlements of each coin inside the span, written again for the direct calls of the book."""
    out: dict[str, tuple[Any, Any]] = {}
    for symbol in panel.symbols:
        rows = t1_bars.settlements(funding_by_coin[symbol])
        instants = rows["settleTime"].to_numpy(dtype=np.int64)
        keep = (instants >= panel.first_open_ms) & (instants <= panel.end_ms)
        out[symbol] = (instants[keep], rows["rate"].to_numpy(dtype=np.float64)[keep])
    return out


def loop_counts(panel: dr1.Panel, z: np.ndarray, first_day: int) -> tuple[int, int]:
    """The coin-bars of the series and the ones without a z, by a plain loop over the grid."""
    coin_bars = 0
    no_z = 0
    for t in range(int(panel.open_ms.size)):
        if int(panel.open_ms[t]) // DAY < first_day:
            continue
        for i in range(len(panel.symbols)):
            if not math.isfinite(panel.opens[t, i]):
                continue
            coin_bars += 1
            if not (t >= 1 and math.isfinite(panel.opens[t - 1, i]) and math.isfinite(z[t - 1, i])):
                no_z += 1
    return coin_bars, no_z


def expected_target(z: np.ndarray, has: np.ndarray, t: int, i: int) -> float:
    """The target of row t for coin i by the rule: minus tanh of the z of bar t - 2 over 3, NaN where none exists."""
    if t >= 2 and has[t - 1, i] and has[t - 2, i] and math.isfinite(z[t - 2, i]):
        return -math.tanh(float(z[t - 2, i]) / 3.0)
    return NAN


def scored(low: float, high: float) -> dr1.Scored:
    return dr1.Scored(point=0.0, low=low, high=high, draws=np.empty(0))


def metrics_frame(values: np.ndarray, first_time: int = T0 + M5) -> pd.DataFrame:
    """A metrics frame of 5-minute rows from `first_time`, as `pulls.load_metrics` gives it (two columns are read)."""
    time = first_time + M5 * np.arange(values.size, dtype=np.int64)
    return pd.DataFrame({"time": time, pz1_reading.COLUMN: values.astype(np.float64)})


# 3. A small hand-built case: 18 bars of 4h, two coins, a series that starts on its second day


def hand_case(day0: int = 18991) -> tuple[dr1.Panel, dr2.CellSeries]:
    """Bars 0 to 5 are day0, 6 to 11 the next day, 12 to 17 the one after. The series holds the last two days.

    The numbers are binary fractions so that the means and sums are exact. Bar 2 holds values that lie before the
    series and must stay out of every figure that counts the bars of the series. The default day0 makes the two days
    of the series 2021-12-31 and 2022-01-01.
    """
    n_bars = 18
    open_ms = day0 * DAY + np.arange(n_bars, dtype=np.int64) * H4
    opens = np.full((n_bars, 2), 100.0)
    opens[7, 1] = NAN
    opens[17, 0] = NAN
    panel = dr1.Panel(
        symbols=("A", "B"),
        length_ms=H4,
        first_open_ms=int(open_ms[0]),
        end_ms=int(open_ms[-1]) + H4,
        open_ms=open_ms,
        opens=opens,
        closes=opens.copy(),
        bad_bars={"A": 0, "B": 0},
        missing={"A": 1, "B": 1},
    )
    traded = np.zeros(n_bars)
    traded[2] = 4.0
    traded[6], traded[7], traded[8], traded[9] = 0.25, 0.5, 0.125, 0.125
    fills = np.zeros((n_bars, 2), dtype=bool)
    fills[[7, 9, 14], 0] = True
    fills[[6, 8], 1] = True
    long = np.zeros(n_bars)
    long[2] = 9.0
    long[6:12] = 0.125
    long[12:] = 0.25
    short = np.zeros(n_bars)
    short[6:9] = -0.5
    rows = [
        (0.0, -0.25),
        (0.25, -0.25),
        (0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.25),
        (-0.25, 0.25),
        (0.25, 0.25),
        (0.25, 0.25),
        (0.25, 0.0),
        (0.25, 0.0),
    ]
    weights = np.zeros((n_bars, 2))
    weights[6:] = np.array(rows)
    no_z = np.zeros((n_bars, 2), dtype=bool)
    for t, i in ((2, 0), (6, 0), (8, 1), (17, 1)):
        no_z[t, i] = True
    book = dr2_book.BookResult(
        gross=long + short,
        free=long + short,
        cost=np.zeros(n_bars),
        traded=traded,
        long=long,
        short=short,
        weights=weights,
        fills=fills,
        targets=np.full((n_bars, 2), NAN),
        no_z=no_z,
        funding=(),
        m=np.zeros(2),
    )
    daily = dr1_book.DailySeries(
        days=np.array([day0 + 1, day0 + 2], dtype=np.int64),
        gross=np.array([-0.75, 1.5]),
        free=np.array([-0.5, 1.0]),
        cost=np.array([0.125, 0.25]),
        funding=np.array([0.0625, -0.0625]),
        net=np.array([-0.9375, 1.3125]),
        net_free=np.array([-0.6875, 0.8125]),
    )
    return panel, dr2.CellSeries(z=np.zeros((n_bars, 2)), book=book, daily=daily)


def empty_daily() -> dr1_book.DailySeries:
    nothing = np.empty(0)
    return dr1_book.DailySeries(
        days=np.empty(0, dtype=np.int64),
        gross=nothing,
        free=nothing,
        cost=nothing,
        funding=nothing,
        net=nothing,
        net_free=nothing,
    )


# 4. Constants, config and plan


def test_01_the_constants() -> None:
    assert m.BOOT_SEED == REGISTERED_SEED  # read here, never drawn on
    assert m.STUDY_ID == "pz1-positioning-fade-banded"
    assert m.CELLS == (
        ("pz1-w180-b25", 180, 0.25),
        ("pz1-w180-b50", 180, 0.5),
        ("pz1-w360-b25", 360, 0.25),
        ("pz1-w360-b50", 360, 0.5),
        ("pz1-w720-b25", 720, 0.25),
        ("pz1-w720-b50", 720, 0.5),
    )
    assert [cell[0] for cell in m.CELLS] == CELL_IDS
    assert m.TIMEFRAME == "4h"
    assert m.LENGTH_MS == H4 == pz1_reading.LENGTH_MS
    assert m.DATASET_IDS == ("um-1h", "um-funding", "research-p3c", "um-metrics")
    assert m.CONFIG_KEYS == ("include_holdout_a", "include_lockbox", "seed", "datasets")
    assert (m.RESAMPLES, m.MEAN_BLOCK) == (10_000, 20.0)
    assert (m.RESAMPLES, m.MEAN_BLOCK) == (dr2.RESAMPLES, dr2.MEAN_BLOCK)
    assert m.ALPHA == 0.05 / 6
    assert m.Z_MIN_SAMPLES == 30 == dr2_book.Z_MIN_SAMPLES
    assert inspect.signature(m.score_series).parameters["resamples"].default == 10_000
    assert m.NULL_NAME is dr2.NULL_NAME
    assert m.SEGMENT_LABEL is dr2.SEGMENT_LABEL
    assert m.COST_TEXT is dr2.COST_TEXT
    assert m.HEADER_LINE == (
        "SANDBOX, exploration, no claim. PZ1: six charged cells, read first and alone by the research lead."
    )
    assert m.NO_POSITION_NOTE == "NOT READABLE: the book never held a position"
    assert m.COUNT_FIGURES == ("days", "coinBars", "noZ") == dr2.COUNT_FIGURES
    # The figure names are DR2's with the two years replaced by four, in that place.
    names = list(dr2.FIGURE_NAMES)
    at = names.index("net2023")
    assert names[at : at + 2] == ["net2023", "net2024"]
    assert m.FIGURE_NAMES == tuple([*names[:at], "net2021", "net2022", "net2023", "net2024", *names[at + 2 :]])
    assert m.FIGURE_NAMES == (
        "grossMean",
        "costMean",
        "fundingMean",
        "netMean",
        "netFreeMean",
        "tradedPerDay",
        "tradesPerDay",
        "barsBetweenTrades",
        "longMean",
        "shortMean",
        "netWeight",
        "absNetWeight",
        "net2021",
        "net2022",
        "net2023",
        "net2024",
        "sharpe",
        "days",
        "coinBars",
        "noZ",
    )
    # The span is the real one unless a test patches it: 6,756 bars from 2021-12-01 00:00 UTC.
    assert T0 == int(datetime(2021, 12, 1, tzinfo=UTC).timestamp()) * 1000
    assert int(pz1_reading.grid().size) == 6756


def test_02_parse_config_accepts_the_good_config() -> None:
    assert m.parse_config(good_config()) is None


def test_02_parse_config_refuses_bad_configs() -> None:
    def changed(**changes: Any) -> dict[str, Any]:
        config = good_config()
        config.update(changes)
        return config

    without_datasets = good_config()
    del without_datasets["datasets"]
    two_of_one = good_config()
    two_of_one["datasets"] = [dict(two_of_one["datasets"][0]) for _ in range(4)]
    extra_dataset = good_config()
    extra_dataset["datasets"].append({"id": "um-1d", "path": "/nowhere", "kind": "sums"})
    too_few = good_config()
    too_few["datasets"] = too_few["datasets"][:3]
    wrong_id = good_config()
    wrong_id["datasets"][3]["id"] = "um-bookdepth"
    bad = [
        "not a dict",
        changed(workers=2),
        without_datasets,
        changed(include_holdout_a=True),
        changed(include_lockbox=True),
        changed(include_holdout_a=0),
        changed(include_lockbox=None),
        changed(seed=46110),
        changed(seed=46111),
        changed(seed=True),
        changed(seed=float(m.BOOT_SEED)),
        changed(datasets="um-1h"),
        too_few,
        two_of_one,
        extra_dataset,
        wrong_id,
    ]
    for config in bad:
        with pytest.raises(ValueError):
            m.parse_config(config)


def test_02_parse_config_follows_the_module_seed(test_seed: int) -> None:
    config = good_config()
    assert config["seed"] == test_seed
    assert m.parse_config(config) is None
    config["seed"] = REGISTERED_SEED
    with pytest.raises(ValueError):
        m.parse_config(config)


def test_03_plan_gives_six_trial_records_and_reads_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the plan read a file")

    monkeypatch.setattr(m, "load_market", fail)
    monkeypatch.setattr(pulls, "open_pull", fail)
    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    monkeypatch.setattr(c1m_carry_positioning, "read_metrics_frames", fail)
    # The span is read from `pz1_reading` at call time, so a patched span shows in the plan.
    monkeypatch.setattr(pz1_reading, "FIRST_OPEN_MS", T0 + DAY)
    monkeypatch.setattr(pz1_reading, "END_MS", T0 + 10 * DAY)
    planned = m.plan(context_of(good_config(), tmp_path / "does-not-exist"))
    runner.validate_plan(planned)
    assert [item.record_id for item in planned] == CELL_IDS
    for item in planned:
        assert item.kind == "trial"
        assert item.universe == "signal-10"
        assert item.span == (T0 + DAY, T0 + 10 * DAY)
        assert item.input == "open-interest-positioning" and item.input in runner.INPUTS
        assert item.horizon == "4h-8h" and item.horizon in runner.HORIZONS
        assert item.target == "direction" and item.target in runner.TARGETS
        assert item.configurations == 1


def test_03_plan_reads_the_real_span_when_nothing_is_patched(tmp_path: Path) -> None:
    planned = m.plan(context_of(good_config(), tmp_path))
    assert {item.span for item in planned} == {(pz1_reading.FIRST_OPEN_MS, pz1_reading.END_MS)}
    assert len(planned) == 6


# 5. Fake pulls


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


def day_of(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d")


def metrics_line(t_ms: int, value: str) -> str:
    """A metrics row of eight fields: the ratio read by PZ1 is the seventh (count_long_short_ratio)."""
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


def add_late_entry(pull_dir: Path, symbol: str, period: str = "2026-11") -> None:
    """List a period that starts at the end of the sandbox's history, with a file that is not a zip file."""
    key = f"data/late/{symbol}/{symbol}-{period}.zip"
    path = pull_dir.joinpath("zips", *key.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(GARBAGE)
    with (pull_dir / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"key": key, "symbol": symbol, "period": period}) + "\n")


def bar_of(t_ms: int) -> int:
    """The bar of a row time inside the span: the bar whose open is before it and whose close is at or after it."""
    return (t_ms - T0 - 1) // H4


def damaged_text(bar: int) -> str:
    return f"{1.0 + 0.01 * bar:.2f}"


def clean_text(bar: int) -> str:
    return f"{0.5 + 0.01 * bar:.2f}"


def damaged_rows() -> dict[int, str]:
    """The rows of the damaged coin by time. A bar b holds the text of `damaged_text(b)` unless said.

    The grid rows run every 5 minutes from T0 + 5 minutes to the end of the span, 864 rows (3 days of 288), and then:
        bar 3 loses its 48 rows: no row.
        bar 5 has an empty value at its last row (the close of the bar), 47 earlier rows valid.
        bar 8 has the text 0 at its last row, 47 earlier rows valid.
        bar 9 holds an extra row at 14:02:30 of the second day, off the 5-minute grid: 49 rows.
        The row of the second day at 02:00 (bar 6) is also held by a monthly file, with equal fields: one duplicate.
        Rows before the span: T0 - 5 minutes and T0 (the one at T0 is the close of the bar before bar 0).
        Rows after the span: 5 and 10 minutes after its end.
    """
    rows = {t: damaged_text(bar_of(t)) for t in range(T0 + M5, SPAN_END + 1, M5)}
    for t in range(T0 + 3 * H4 + M5, T0 + 4 * H4 + 1, M5):
        del rows[t]
    rows[T0 + 6 * H4] = ""
    rows[T0 + 9 * H4] = "0"
    rows[T0 + DAY + 14 * H1 + 150_000] = damaged_text(9)
    rows[T0 - M5] = EARLY_TEXT
    rows[T0] = EARLY_TEXT
    rows[SPAN_END + M5] = LATE_TEXT
    rows[SPAN_END + 2 * M5] = LATE_TEXT
    return rows


def damaged_metrics(symbol: str) -> list[tuple[str, str, str | bytes]]:
    rows = damaged_rows()
    by_day: dict[str, list[int]] = {}
    for t in sorted(rows):
        by_day.setdefault(day_of(t), []).append(t)
    entries: list[tuple[str, str, str | bytes]] = [
        (symbol, day, metrics_text([metrics_line(t, rows[t]) for t in times])) for day, times in sorted(by_day.items())
    ]
    held_twice = T0 + DAY + 2 * H1
    entries.append((symbol, "2021-12", metrics_text([metrics_line(held_twice, rows[held_twice])])))
    return entries


def clean_metrics(symbol: str) -> list[tuple[str, str, str | bytes]]:
    lines = [metrics_line(t, clean_text(bar_of(t))) for t in range(T0 + M5, SPAN_END + 1, M5)]
    return [(symbol, "2021-12", metrics_text(lines))]


def random_metrics(symbol: str, rng: np.random.Generator, n_bars: int) -> list[tuple[str, str, str | bytes]]:
    times = range(T0 + M5, T0 + n_bars * H4 + 1, M5)
    values = rng.uniform(0.5, 2.0, len(times))
    lines = [metrics_line(t, repr(float(value))) for t, value in zip(times, values, strict=True)]
    return [(symbol, "2021-12", metrics_text(lines))]


def expected_damaged_readings() -> np.ndarray:
    """The reading of each of the 18 bars of the damaged coin by hand: the text of the bar's last row, or NaN.

    Bar 3 has no row, bar 5 has an empty last row and bar 8 a last row of 0, so those three have no reading. A valid
    row before the last one does not stand in.
    """
    out = np.array([float(damaged_text(b)) for b in range(SPAN_BARS)])
    out[[3, 5, 8]] = np.nan
    return out


def expected_clean_readings() -> np.ndarray:
    return np.array([float(clean_text(b)) for b in range(SPAN_BARS)])


# Rows in the frame of the damaged coin: 2 before the span + 816 grid rows (864 less the 48 of bar 3) + 1 off-grid row
# + 2 after the span = 821 (the row held by two files is kept once, duplicateRows 1). Rows in the span (after T0, up
# to the end of the span included): 816 + 1 = 817. Not finite: the empty value of bar 5 = 1. Not positive: the 0 of
# bar 8 = 1. Valid: 817 - 2 = 815. Off the 5-minute grid: 1. Bars 18: no row 1 (bar 3), last row not valid 2 (bars 5
# and 8), with a reading 18 - 3 = 15. Both invalid last rows have 47 valid rows before them: earlier valid 2. Last
# row at the close: every bar with a row, as each close has a grid row = 17. Exactly 48 rows: 17 bars with a row less
# bar 9 (49 rows) = 16. First bar with a reading 0 (T0), last 17 (opens T0 + 68 hours = 2021-12-03 20:00). Bars
# without a reading: 3, 5, 8, none next to another: longest run 1. First row 2021-11-30 23:55, last row 2021-12-04
# 00:10 (10 minutes after the end of the span).
DAMAGED_REPORT: dict[str, Any] = {
    "rows": 821,
    "firstTime": "2021-11-30T23:55:00Z",
    "lastTime": "2021-12-04T00:10:00Z",
    "sealedRows": 0,
    "sealedFiles": 0,
    "afterEndRows": 0,
    "duplicateRows": 1,
    "rowsInSpan": 817,
    "rowsValid": 815,
    "rowsNotFinite": 1,
    "rowsNotPositive": 1,
    "rowsOffGrid": 1,
    "bars": 18,
    "barsWithReading": 15,
    "barsNoRow": 1,
    "barsLastRowInvalid": 2,
    "barsEarlierRowValid": 2,
    "barsLastRowAtClose": 17,
    "barsFullRows": 16,
    "firstBarWithReading": "2021-12-01T00:00:00Z",
    "lastBarWithReading": "2021-12-03T20:00:00Z",
    "longestRunWithoutReading": 1,
}
# The clean coin holds the 864 grid rows and nothing else: every bar has 48 rows, the last of them at its close.
CLEAN_REPORT: dict[str, Any] = {
    "rows": 864,
    "firstTime": "2021-12-01T00:05:00Z",
    "lastTime": "2021-12-04T00:00:00Z",
    "sealedRows": 0,
    "sealedFiles": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "rowsInSpan": 864,
    "rowsValid": 864,
    "rowsNotFinite": 0,
    "rowsNotPositive": 0,
    "rowsOffGrid": 0,
    "bars": 18,
    "barsWithReading": 18,
    "barsNoRow": 0,
    "barsLastRowInvalid": 0,
    "barsEarlierRowValid": 0,
    "barsLastRowAtClose": 18,
    "barsFullRows": 18,
    "firstBarWithReading": "2021-12-01T00:00:00Z",
    "lastBarWithReading": "2021-12-03T20:00:00Z",
    "longestRunWithoutReading": 0,
}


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


class CountingFrames(Mapping[str, pd.DataFrame]):
    """A mapping that records each symbol asked for, around the one that `read_metrics_frames` returns."""

    def __init__(self, inner: Mapping[str, pd.DataFrame]) -> None:
        self.inner = inner
        self.taken: list[str] = []

    def __getitem__(self, symbol: str) -> pd.DataFrame:
        self.taken.append(symbol)
        return self.inner[symbol]

    def __iter__(self) -> Iterator[str]:
        return iter(self.inner)

    def __len__(self) -> int:
        return len(self.inner)


def two_coin_world(
    tmp_path: Path, rng: np.random.Generator, symbols: tuple[str, str], metrics: list[tuple[str, str, str | bytes]]
) -> dict[str, Path]:
    """The three pulls and the export of two coins over the 18 bars of the short span, with the given metrics rows."""
    paths = make_bar_world(tmp_path / "world", rng, symbols, SPAN_BARS)
    paths["um-metrics"] = write_pull(tmp_path / "world" / "um-metrics", "um-metrics", metrics)
    return paths


# 6. The market


def test_04_load_market_reads_the_readings_and_reports_every_count_of_the_count_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46121)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    market = m.load_market(paths)

    assert list(market.bars) == [BTC, ETH] and list(market.funding) == [BTC, ETH]
    assert market.panel.symbols == (BTC, ETH)
    np.testing.assert_array_equal(market.panel.open_ms, pz1_reading.grid())
    assert market.panel.open_ms.size == SPAN_BARS
    assert market.readings.shape == (SPAN_BARS, 2) and market.readings.dtype == np.float64
    assert market.locked_removed == 0
    # By hand: the reading of a bar is the text of its last row, NaN for bar 3, 5 and 8.
    np.testing.assert_array_equal(market.readings[:, 0], expected_damaged_readings())
    np.testing.assert_array_equal(market.readings[:, 1], expected_clean_readings())
    assert int(np.isnan(market.readings[:, 0]).sum()) == 3

    # The reading and the report are the functions of brief 58a, on the same frame and the same grid.
    frames, removed = c1m_carry_positioning.read_metrics_frames(pulls.open_pull(paths["um-metrics"]))
    assert removed == 0
    opens = pz1_reading.grid()
    for column, symbol in enumerate((BTC, ETH)):
        frame = frames[symbol]
        np.testing.assert_array_equal(
            market.readings[:, column], pz1_reading.frame_readings(frame, opens, pz1_reading.LENGTH_MS)
        )
        count = check.metrics_block(frame, opens)
        assert market.metrics[symbol] == count
        assert list(market.metrics[symbol]) == list(count)
    assert list(market.metrics) == [BTC, ETH]
    assert market.metrics[BTC] == DAMAGED_REPORT
    assert market.metrics[ETH] == CLEAN_REPORT
    # The four time keys are UTC text and every other value is a plain int.
    for report in market.metrics.values():
        for key, value in report.items():
            if key in ("firstTime", "lastTime", "firstBarWithReading", "lastBarWithReading"):
                assert isinstance(value, str)
            else:
                assert type(value) is int, key


def test_04_the_report_of_an_empty_frame_has_none_in_the_four_time_keys() -> None:
    empty = pd.DataFrame({"time": np.empty(0, dtype=np.int64), pz1_reading.COLUMN: np.empty(0, dtype=np.float64)})
    opens = T0 + H4 * np.arange(3, dtype=np.int64)
    got = m._metrics_report(empty, opens, H4)
    assert got == check.metrics_block(empty, opens)
    for key in ("firstTime", "lastTime", "firstBarWithReading", "lastBarWithReading"):
        assert got[key] == "none"
    assert got["rows"] == 0 and got["barsNoRow"] == 3 and got["sealedRows"] == 0


def test_04_the_frame_of_a_coin_is_taken_once_per_coin_and_the_reader_is_called_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46122)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    real = c1m_carry_positioning.read_metrics_frames
    wrappers: list[CountingFrames] = []

    def wrapped(pull: Any) -> tuple[Mapping[str, pd.DataFrame], int]:
        frames, removed = real(pull)
        wrappers.append(CountingFrames(frames))
        return wrappers[-1], removed

    monkeypatch.setattr(c1m_carry_positioning, "read_metrics_frames", wrapped)
    m.load_market(paths)
    assert len(wrappers) == 1
    assert wrappers[0].taken == [BTC, ETH]


def test_04_a_panel_grid_that_differs_from_the_grid_of_the_reading_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46123)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    real_grid = pz1_reading.grid
    monkeypatch.setattr(pz1_reading, "grid", lambda *args, **kwargs: real_grid(*args, **kwargs)[:-1])
    with pytest.raises(ValueError, match="grid"):
        m.load_market(paths)


def test_04_a_coin_that_the_metrics_pull_does_not_hold_raises_key_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46124)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), damaged_metrics(BTC))
    with pytest.raises(KeyError):
        m.load_market(paths)


@pytest.mark.parametrize("dataset", ["um-1h", "um-funding", "um-metrics"])
def test_04_a_manifest_period_at_the_end_of_history_refuses_the_run_before_any_file_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset: str
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46125)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    # 2026-11 starts exactly at the end of the sandbox's history, so it is not dropped by name as sealed.
    add_late_entry(paths[dataset], BTC)
    with spy_on_opens(monkeypatch) as recorded, pytest.raises(ValueError) as caught:
        m.load_market(paths)
    text = str(caught.value)
    assert dataset in text and "end of the sandbox's history" in text
    assert "2026-11" not in text and str(tmp_path) not in text
    assert [p for p in recorded if p.endswith(".zip")] == []
    assert recorded, "the spy saw no read at all"


def test_04_a_late_period_of_a_coin_outside_the_two_is_not_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46126)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    add_late_entry(paths["um-metrics"], "OTHERUSDT")
    market = m.load_market(paths)
    assert list(market.metrics) == [BTC, ETH]


def test_04_a_row_at_the_end_of_exploration_stops_the_run_with_the_coin_and_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dr1, "COINS", (BTC, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46127)
    paths = two_coin_world(tmp_path, rng, (BTC, ETH), [*damaged_metrics(BTC), *clean_metrics(ETH)])
    late = pd.DataFrame(
        {
            "time": np.array([sandbox.EXPLORE_END_MS], dtype=np.int64),
            pz1_reading.COLUMN: np.array([1.5], dtype=np.float64),
        }
    )

    def yields_a_late_row(_pull: Any) -> tuple[Mapping[str, pd.DataFrame], int]:
        return {BTC: late, ETH: late}, 0

    monkeypatch.setattr(c1m_carry_positioning, "read_metrics_frames", yields_a_late_row)
    with pytest.raises(ValueError, match=BTC) as caught:
        m.load_market(paths)
    assert "1.5" not in str(caught.value)


def test_05_the_seal_and_the_locked_entries_through_load_market(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked_pair = (LOCKED, "2024-12-31")
    assert locked_pair in c1m_carry_positioning.LOCKED_METRICS_FILES
    monkeypatch.setattr(dr1, "COINS", (LOCKED, ETH))
    short_span(monkeypatch, SPAN_BARS)
    rng = np.random.default_rng(46128)
    metrics = [
        *damaged_metrics(LOCKED),
        (LOCKED, "2024-12-31", GARBAGE),
        (LOCKED, "2025-01-01", GARBAGE),
        *clean_metrics(ETH),
    ]
    paths = two_coin_world(tmp_path, rng, (LOCKED, ETH), metrics)
    manifest = (paths["um-metrics"] / "manifest.jsonl").read_text(encoding="utf-8")
    assert "2024-12-31" in manifest and "2025-01-01" in manifest
    # Both files are not zip files, so a read of either would fail the run.
    with spy_on_opens(monkeypatch) as recorded:
        market = m.load_market(paths)
    names = {Path(p).name for p in recorded}
    # The spies saw the reads of the unsealed files, so a missing sealed path is not a missing spy.
    assert {f"{LOCKED}-2021-12-02.zip", f"{ETH}-2021-12.zip"} <= names
    assert [p for p in recorded if SEALED_NAME.search(Path(p).name)] == []
    assert [p for p in recorded if Path(p).name == f"{LOCKED}-2024-12-31.zip"] == []
    assert market.locked_removed == 1
    # The sealed file is counted and never opened, and no row of it reaches the frame.
    assert market.metrics[LOCKED]["sealedFiles"] == 1
    assert market.metrics[LOCKED]["rows"] == DAMAGED_REPORT["rows"]
    assert market.metrics[ETH]["sealedFiles"] == 0
    np.testing.assert_array_equal(market.readings[:, 0], expected_damaged_readings())


# 7. The reading decides


def test_06_a_bar_whose_last_row_is_empty_has_no_reading_no_z_and_no_decision_uses_it() -> None:
    rng = np.random.default_rng(46131)
    n_bars = 60
    panel = dr1.build_panel({BTC: bar_frame(rng, n_bars)}, H4, FIRST, FIRST + n_bars * H4)
    funding = {BTC: funding_rows(rng, n_bars)}
    per_bar = H4 // M5
    values = rng.uniform(0.5, 2.0, n_bars * per_bar)
    whole = metrics_frame(values)
    b = 45
    last = (b + 1) * per_bar - 1  # the row at the close of bar b: time T0 + 5 minutes x (1 + index) = T0 + (b + 1) x 4h
    assert int(whole["time"].iloc[last]) == T0 + (b + 1) * H4
    broken = whole.copy()
    broken.loc[last, pz1_reading.COLUMN] = np.nan
    # An earlier row of the bar is valid.
    assert math.isfinite(float(broken[pz1_reading.COLUMN].iloc[last - 1]))

    with_value = pz1_reading.frame_readings(whole, panel.open_ms, panel.length_ms)[:, None]
    without = pz1_reading.frame_readings(broken, panel.open_ms, panel.length_ms)[:, None]
    # A bar whose last row is valid has that value as its reading, and the broken bar has none.
    assert with_value[b, 0] == values[last]
    assert math.isnan(without[b, 0])
    other = 50
    assert without[other, 0] == values[(other + 1) * per_bar - 1]
    assert np.isfinite(np.delete(without[:, 0], b)).all()

    z_without = m.window_z(180, panel, without)
    z_with = m.window_z(180, panel, with_value)
    assert math.isnan(z_without[b, 0]) and math.isfinite(z_with[b, 0])
    assert np.isfinite(z_without[b + 1 :, 0]).all()

    book = dr2.cell_series(z_without, 0.25, panel, funding).book
    assert bool(book.no_z[b + 1, 0])
    assert math.isnan(book.targets[b + 2, 0])
    assert not bool(book.fills[b + 2, 0])
    # With the earlier valid row standing in, the bar would have a z and the decision at b + 2 would exist.
    reference = dr2.cell_series(z_with, 0.25, panel, funding).book
    assert not bool(reference.no_z[b + 1, 0])
    assert reference.targets[b + 2, 0] == -math.tanh(float(z_with[b, 0]) / 3.0)


def test_07_window_z_is_trailing_z_of_the_readings_for_each_window() -> None:
    rng = np.random.default_rng(46132)
    symbols = (BTC, ETH, "SOLUSDT")
    n_bars = 400
    panel = make_panel(rng, symbols, n_bars, drops={ETH: [50, 51, 52, 120, 121, 399]})
    has = np.isfinite(panel.opens)
    assert not has.all()
    readings = rng.uniform(0.5, 2.0, panel.opens.shape)
    readings[rng.random(readings.shape) < 0.1] = np.nan
    results = {}
    for window in (180, 360, 720):
        z = m.window_z(window, panel, readings)
        np.testing.assert_array_equal(z, dr2_book.trailing_z(readings, has, window=window, min_samples=30))
        assert z.shape == readings.shape == panel.opens.shape
        assert np.isfinite(z).any()
        # A bar without a reading has no z, and so has a grid index without a bar.
        assert np.isnan(z[np.isnan(readings)]).all()
        assert np.isnan(z[~has]).all()
        results[window] = z
    assert not np.array_equal(results[180], results[360], equal_nan=True)
    assert not np.array_equal(results[360], results[720], equal_nan=True)


def test_08_the_target_at_c_uses_the_z_of_the_bar_that_closed_at_c_minus_4h() -> None:
    rng = np.random.default_rng(46133)
    symbols = (BTC, ETH)
    n_bars = 260
    panel = make_panel(rng, symbols, n_bars)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    per_bar = H4 // M5
    # Coin 0 reads 1.5 plus or minus 0.3 to 0.4 by the parity of the bar, so that its z flips sign every bar.
    wobble = rng.uniform(0.3, 0.4, n_bars)
    sign = np.where(np.arange(n_bars) % 2 == 0, 1.0, -1.0)
    bar_values = 1.5 + sign * wobble
    frame = metrics_frame(np.repeat(bar_values, per_bar))
    first = pz1_reading.frame_readings(frame, panel.open_ms, panel.length_ms)
    # The reading of a bar is the value of the last row inside it.
    np.testing.assert_array_equal(first, bar_values)
    readings = np.column_stack([first, rng.uniform(0.5, 2.0, n_bars)])
    has = np.isfinite(panel.opens)
    for window in (180, 360, 720):
        z = m.window_z(window, panel, readings)
        targets = dr2.cell_series(z, 0.25, panel, funding_by_coin).book.targets
        for i in range(2):
            for t in range(n_bars):
                want = expected_target(z, has, t, i)
                if math.isnan(want):
                    assert math.isnan(targets[t, i]), (window, t, i)
                else:
                    assert targets[t, i] == want, (window, t, i)
        finite = np.isfinite(targets[:, 0])
        assert finite[31:].all() and not finite[:31].any()
        for t in range(32, n_bars):
            z_now, z_prev, z_old = z[t - 1, 0], z[t - 2, 0], z[t - 3, 0]
            # The z of the bar closing at c and the z of the bar that closed at c - 8h have the other sign.
            assert np.sign(z_now) == -np.sign(z_prev) != 0.0
            assert np.sign(z_old) == -np.sign(z_prev)
            assert targets[t, 0] == -math.tanh(z_prev / 3.0)
            # So a build with lag 0 or lag 2 would not give this value.
            assert targets[t, 0] != -math.tanh(z_now / 3.0)
            assert targets[t, 0] != -math.tanh(z_old / 3.0)


# 8. One cell


def test_09_run_cell_on_a_synthetic_market_with_missing_bars(test_seed: int) -> None:
    rng = np.random.default_rng(46134)
    n_bars = 720  # 120 days
    symbols = dr1.COINS
    drops = {
        "ADAUSDT": [150, 151, 400],
        "BNBUSDT": list(range(10, 24)),
        "ETHUSDT": [n_bars - 1],
        "SOLUSDT": [300],
    }
    panel = make_panel(rng, symbols, n_bars, drops=drops)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    has = np.isfinite(panel.opens)
    readings = rng.uniform(0.5, 2.0, panel.opens.shape)
    z = m.window_z(180, panel, readings)
    z[rng.random(z.shape) < 0.05] = np.nan
    assert not has.all()

    cell = m.run_cell("pz1-w180-b25", z, 0.25, panel, funding_by_coin, resamples=200)
    direct = dr2_book.run_book(
        panel.open_ms,
        panel.opens,
        panel.closes,
        z,
        panel.symbols,
        [r4_costs.coin_slippage_bps(symbol) for symbol in symbols],
        funding_arrays(panel, funding_by_coin),
        panel.length_ms,
        0.25,
    )
    built = cell.series
    for name in ("gross", "free", "cost", "traded", "long", "short", "weights", "fills", "targets", "no_z", "m"):
        np.testing.assert_array_equal(getattr(built.book, name), getattr(direct, name), err_msg=name)
    assert built.book.funding == direct.funding
    assert built.z is z
    expected_daily = dr2_book.daily_series(panel.open_ms, direct)
    for name in ("days", "gross", "free", "cost", "funding", "net", "net_free"):
        np.testing.assert_array_equal(getattr(built.daily, name), getattr(expected_daily, name), err_msg=name)
    # The costs are charged: fees and slippage on what was traded, and funding on what was held.
    assert float(np.sum(built.book.cost)) > 0.0
    assert len(built.book.funding) > 0
    assert float(np.sum(built.daily.funding)) != 0.0
    assert built.daily.days.size > 100

    covered = dr1.coverage(panel, direct.weights, funding_by_coin)
    assert cell.cell_id == "pz1-w180-b25"
    assert cell.uncovered_share == covered.share
    assert cell.coverage.held_count == covered.held_count > 0
    assert cell.coverage.uncovered_count == covered.uncovered_count
    for symbol in symbols:
        np.testing.assert_array_equal(cell.coverage.held[symbol], covered.held[symbol])
        np.testing.assert_array_equal(cell.coverage.uncovered[symbol], covered.uncovered[symbol])
        assert cell.coverage.gaps[symbol] == covered.gaps[symbol]

    first_day = int(built.daily.days[0])
    coin_bars, no_z = loop_counts(panel, z, first_day)
    assert (cell.coin_bars, cell.no_z) == (coin_bars, no_z)
    assert cell.no_z_share == no_z / coin_bars
    assert 0 < no_z < coin_bars
    # The last bar is counted: nine coins have a bar there, and the count with the last row left out is smaller.
    assert int(np.isfinite(panel.opens[-1]).sum()) == 9
    shorter = dr1.Panel(
        symbols=panel.symbols,
        length_ms=panel.length_ms,
        first_open_ms=panel.first_open_ms,
        end_ms=panel.end_ms,
        open_ms=panel.open_ms[:-1],
        opens=panel.opens[:-1],
        closes=panel.closes[:-1],
        bad_bars=panel.bad_bars,
        missing=panel.missing,
    )
    assert loop_counts(shorter, z[:-1], first_day)[0] == coin_bars - 9
    assert dr2.coin_bar_counts(panel, built.book, built.daily) == (coin_bars, no_z, no_z / coin_bars)

    again = m.score_series(built.daily.net, resamples=200, verify_r4=False)
    assert (cell.net.point, cell.net.low, cell.net.high) == (again.point, again.low, again.high)
    assert cell.outcome == dr1.cell_outcome(
        cell.uncovered_share, int(cell.series.daily.days.size), cell.no_z_share, cell.net, cell.net_free
    )
    assert cell.outcome == "NOT READABLE"  # 120 days are fewer than 600
    assert cell.figures["days"] == float(built.daily.days.size)
    assert cell.figures["coinBars"] == float(coin_bars)
    assert cell.figures["noZ"] == float(no_z)
    assert set(cell.figures) == set(m.FIGURE_NAMES)


def test_09_a_band_of_one_half_trades_less_than_a_band_of_one_quarter() -> None:
    rng = np.random.default_rng(46135)
    symbols = (BTC, ETH, "SOLUSDT")
    panel = make_panel(rng, symbols, 400)
    funding_by_coin = {symbol: funding_rows(rng, 400) for symbol in symbols}
    z = m.window_z(180, panel, rng.uniform(0.5, 2.0, panel.opens.shape))
    narrow = dr2.cell_series(z, 0.25, panel, funding_by_coin)
    wide = dr2.cell_series(z, 0.5, panel, funding_by_coin)
    assert int(narrow.book.fills.sum()) > int(wide.book.fills.sum()) > 0
    assert float(np.sum(narrow.book.traded)) > float(np.sum(wide.book.traded))


# 9. The interval and its draws


def test_10_score_series_equals_bootstrap_ci_exactly(test_seed: int) -> None:
    series = (
        np.random.default_rng(46106).normal(0.001, 0.02, 3),
        np.random.default_rng(46107).normal(0.001, 0.02, 50),
        np.random.default_rng(46108).normal(0.001, 0.02, 730),
    )
    caches = (dict(dr1._INDEX_CACHE), dict(dr2._INDEX_CACHE))
    for arr in series:
        got = m.score_series(arr, resamples=200, verify_r4=True)
        ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 200, m.MEAN_BLOCK, 46100, alpha=0.05 / 6)
        assert (got.point, got.low, got.high) == ref
        assert got.draws.shape == (200,)
        ordered = np.sort(got.draws)
        assert got.low == r4_stats._percentile(ordered, m.ALPHA / 2.0)
        assert got.high == r4_stats._percentile(ordered, 1.0 - m.ALPHA / 2.0)
        assert got.point == float(np.mean(arr))
    # One entry per (length, resamples).
    assert sorted(m._INDEX_CACHE) == [(3, 200), (50, 200), (730, 200)]
    m.score_series(series[1], resamples=200)
    m.score_series(series[1], resamples=100)
    assert sorted(m._INDEX_CACHE) == [(3, 200), (50, 100), (50, 200), (730, 200)]
    # The caches of DR1's and DR2's scorers are not touched.
    for before, now in zip(caches, (dr1._INDEX_CACHE, dr2._INDEX_CACHE), strict=True):
        assert set(now) == set(before)
        assert all(now[key] is before[key] for key in before)


def test_10_the_two_series_of_one_cell_draw_the_same_index_sequences(test_seed: int) -> None:
    first = np.random.default_rng(46109).normal(0.0, 0.01, 50)
    second = np.random.default_rng(46112).normal(0.0, 0.01, 50)
    one = m.score_series(first, resamples=200)
    two = m.score_series(second, resamples=200)
    assert list(m._INDEX_CACHE) == [(50, 200)]
    indices = m._INDEX_CACHE[(50, 200)]
    np.testing.assert_array_equal(one.draws, np.array([float(np.mean(first[row])) for row in indices]))
    np.testing.assert_array_equal(two.draws, np.array([float(np.mean(second[row])) for row in indices]))
    # The cached sequences are the ones `bootstrap_ci` draws for this length and seed.
    rng = np.random.default_rng(46100)
    for row in indices[:5]:
        np.testing.assert_array_equal(row, r4_stats.stationary_bootstrap_indices(50, m.MEAN_BLOCK, rng))


def test_10_score_series_at_the_registered_resamples(test_seed: int) -> None:
    arr = np.random.default_rng(46113).normal(0.0, 0.01, 30)
    got = m.score_series(arr)
    ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 10_000, 20.0, 46100, alpha=0.05 / 6)
    assert (got.point, got.low, got.high) == ref
    assert got.draws.shape == (10_000,)
    assert not np.array_equal(got.draws, np.sort(got.draws))
    assert got.low <= got.point <= got.high


def test_10_score_series_empty_and_bad_input(test_seed: int) -> None:
    empty = m.score_series(np.empty(0))
    assert math.isnan(empty.point) and math.isnan(empty.low) and math.isnan(empty.high)
    assert empty.draws.size == 0
    with pytest.raises(ValueError):
        m.score_series(np.zeros((2, 2)))
    with pytest.raises(ValueError):
        m.score_series([0.1, 0.2], resamples=0)
    with pytest.raises(ValueError):
        m.score_series([0.1, 0.2], resamples=True)


def test_10_score_series_raises_when_the_cache_and_r4_disagree(test_seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    arr = np.random.default_rng(46114).normal(0.0, 0.01, 20)
    monkeypatch.setattr(r4_stats, "bootstrap_ci", lambda *args, **kwargs: (0.0, 0.0, 0.0))
    with pytest.raises(RuntimeError):
        m.score_series(arr, resamples=200, verify_r4=True)
    assert m.score_series(arr, resamples=200, verify_r4=False).draws.size == 200


def test_10_the_module_seed_is_read_when_the_scorer_is_called(test_seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # The fixture empties the cache before and after. The two seeds set below are test seeds of this file's range.
    arr = np.random.default_rng(46115).normal(0.0, 0.01, 40)
    monkeypatch.setattr(m, "BOOT_SEED", 46101)
    m._INDEX_CACHE.clear()
    first = m.score_series(arr, resamples=200)
    monkeypatch.setattr(m, "BOOT_SEED", 46102)
    m._INDEX_CACHE.clear()
    second = m.score_series(arr, resamples=200)
    m._INDEX_CACHE.clear()
    assert first.point == second.point
    assert not np.array_equal(first.draws, second.draws)


# 10. The outcome


def test_11_the_outcome_table_one_case_per_row() -> None:
    pos, neg, span = scored(0.1, 0.3), scored(-0.3, -0.1), scored(-0.1, 0.1)
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 700, 0.0, neg, pos) == "AGAINST"
    assert dr1.cell_outcome(0.0, 700, 0.0, neg, neg) == "AGAINST"
    assert dr1.cell_outcome(0.0, 700, 0.0, span, span) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, span, pos) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, neg) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, scored(-0.1, 0.3)) == "UNRESOLVED"
    # A bound of exactly 0.0 is neither above nor below zero.
    assert dr1.cell_outcome(0.0, 700, 0.0, scored(0.0, 0.3), pos) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, scored(0.0, 0.3)) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, scored(-0.3, 0.0), neg) == "UNRESOLVED"


def test_11_the_three_not_readable_thresholds_just_under_and_just_over() -> None:
    pos, neg = scored(0.1, 0.3), scored(-0.3, -0.1)
    # Exactly 1 percent uncovered, exactly 600 days and exactly 5 percent without a z are readable.
    assert dr1.cell_outcome(0.01, 600, 0.05, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.01, 600, 0.05, neg, neg) == "AGAINST"
    assert dr1.cell_outcome(0.0099, 700, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0101, 700, 0.0, pos, pos) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 601, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 599, 0.0, pos, pos) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 700, 0.0499, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 700, 0.0501, pos, pos) == "NOT READABLE"
    # Not readable is checked first, whatever the intervals say.
    assert dr1.cell_outcome(0.5, 10, 1.0, neg, neg) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 0, 0.0, scored(NAN, NAN), scored(NAN, NAN)) == "NOT READABLE"


def test_11_the_share_without_a_z_decides_the_outcome_of_a_cell(test_seed: int) -> None:
    rng = np.random.default_rng(46136)
    symbols = (BTC, ETH)
    n_bars = 4200  # 700 days
    panel = make_panel(rng, symbols, n_bars)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    z = m.window_z(180, panel, rng.uniform(0.5, 2.0, panel.opens.shape))

    whole = m.run_cell("pz1-w180-b25", z, 0.25, panel, funding_by_coin, resamples=200)
    assert whole.series.daily.days.size >= 600
    assert whole.uncovered_share == 0.0
    assert whole.no_z_share == 0.0
    assert whole.outcome in ("PASS", "AGAINST", "UNRESOLVED")
    assert whole.outcome == dr1.cell_outcome(0.0, int(whole.series.daily.days.size), 0.0, whole.net, whole.net_free)

    holed = z.copy()
    holed[rng.random(holed.shape) < 0.10] = np.nan
    cell = m.run_cell("pz1-w180-b25", holed, 0.25, panel, funding_by_coin, resamples=200)
    assert cell.series.daily.days.size >= 600
    assert cell.uncovered_share == 0.0
    assert 0.05 < cell.no_z_share < 0.2
    assert cell.outcome == "NOT READABLE"
    assert cell.figures["noZ"] > 0.0
    assert cell.no_z / cell.coin_bars == cell.no_z_share

    # Between the two thresholds: 3 percent without a z is readable, where 3 percent uncovered would not be.
    # An exchange of the two shares in the call of the outcome would show here as NOT READABLE.
    light = z.copy()
    light[rng.random(light.shape) < 0.03] = np.nan
    thin = m.run_cell("pz1-w180-b25", light, 0.25, panel, funding_by_coin, resamples=200)
    thin_days = int(thin.series.daily.days.size)
    assert thin_days >= 600
    assert thin.uncovered_share == 0.0
    assert 0.01 < thin.no_z_share < 0.05
    assert thin.outcome in ("PASS", "AGAINST", "UNRESOLVED")
    assert thin.outcome == dr1.cell_outcome(0.0, thin_days, thin.no_z_share, thin.net, thin.net_free)


# 11. The side figures


def test_12_side_figures_by_hand() -> None:
    # The two days of the series are 2021-12-31 and 2022-01-01.
    panel, series = hand_case()
    assert str(np.datetime_as_string(series.daily.days.astype("datetime64[D]")[0])) == "2021-12-31"
    assert dr2.coin_bar_counts(panel, series.book, series.daily) == (22, 3, 3 / 22)
    figures = m.side_figures(panel, series, 22, 3)
    assert set(figures) == set(m.FIGURE_NAMES)
    # The means of the two days: gross (-0.75 + 1.5) / 2, cost (0.125 + 0.25) / 2, funding (0.0625 - 0.0625) / 2, net
    # (-0.9375 + 1.3125) / 2 and net free (-0.6875 + 0.8125) / 2. The year figures are the net of each day alone, as
    # the first day lies in 2021 and the second in 2022. The other figures are those of DR2's hand case, which this
    # one repeats with other dates.
    want = {
        "grossMean": 0.375,
        "costMean": 0.1875,
        "fundingMean": 0.0,
        "netMean": 0.1875,
        "netFreeMean": 0.0625,
        "tradedPerDay": 0.5,
        "tradesPerDay": 2.5,
        "barsBetweenTrades": 3.0,
        "longMean": 1.125,
        "shortMean": -0.75,
        "netWeight": 0.75 / 12,
        "absNetWeight": 2.75 / 12,
        "net2021": -0.9375,
        "net2022": 1.3125,
        "sharpe": 0.1875 / (2.25 / math.sqrt(2.0)) * math.sqrt(365.0),
        "days": 2.0,
        "coinBars": 22.0,
        "noZ": 3.0,
    }
    for name, value in want.items():
        assert figures[name] == pytest.approx(value, rel=1e-12, abs=1e-15), name
    assert figures["net2023"] is None and figures["net2024"] is None
    assert figures["longMean"] + figures["shortMean"] == pytest.approx(figures["grossMean"], abs=1e-15)


def test_12_side_figures_split_the_net_by_year_over_four_days() -> None:
    panel, series = hand_case()
    days = np.array([18991, 18992, 18993, 18994], dtype=np.int64)
    assert list(np.datetime_as_string(days.astype("datetime64[D]"))) == [
        "2021-12-30",
        "2021-12-31",
        "2022-01-01",
        "2022-01-02",
    ]
    zeros = np.zeros(4)
    four = dr1_book.DailySeries(
        days=days,
        gross=zeros,
        free=zeros,
        cost=zeros,
        funding=zeros,
        net=np.array([0.5, -0.25, 0.125, 1.0]),
        net_free=zeros,
    )
    figures = m.side_figures(panel, replace(series, daily=four), 22, 3)
    # 2021 holds the first two days, (0.5 - 0.25) / 2, and 2022 the last two, (0.125 + 1.0) / 2.
    assert figures["net2021"] == 0.125
    assert figures["net2022"] == 0.5625
    assert figures["net2023"] is None and figures["net2024"] is None
    assert figures["netMean"] == 0.34375
    assert figures["days"] == 4.0


def test_12_side_figures_none_cases() -> None:
    panel, series = hand_case()
    none_series = replace(series, daily=empty_daily())
    figures = m.side_figures(panel, none_series, 0, 0)
    assert {name for name, value in figures.items() if value is not None} == {"days", "coinBars", "noZ"}
    assert (figures["days"], figures["coinBars"], figures["noZ"]) == (0.0, 0.0, 0.0)
    for name in ("net2021", "net2022", "net2023", "net2024"):
        assert figures[name] is None

    one_day = dr1_book.DailySeries(
        days=series.daily.days[:1],
        gross=series.daily.gross[:1],
        free=series.daily.free[:1],
        cost=series.daily.cost[:1],
        funding=series.daily.funding[:1],
        net=series.daily.net[:1],
        net_free=series.daily.net_free[:1],
    )
    figures = m.side_figures(panel, replace(series, daily=one_day), 22, 3)
    assert figures["sharpe"] is None
    assert figures["netMean"] == -0.9375
    assert figures["net2021"] == -0.9375 and figures["net2022"] is None
    assert figures["days"] == 1.0

    flat_net = replace(series.daily, net=np.array([0.5, 0.5]))
    assert m.side_figures(panel, replace(series, daily=flat_net), 22, 3)["sharpe"] is None

    one_fill = np.zeros((18, 2), dtype=bool)
    one_fill[7, 0] = True
    lonely = replace(series, book=replace(series.book, fills=one_fill))
    figures = m.side_figures(panel, lonely, 22, 3)
    assert figures["barsBetweenTrades"] is None
    assert figures["tradesPerDay"] == 0.5
    no_fill = replace(series, book=replace(series.book, fills=np.zeros((18, 2), dtype=bool)))
    figures = m.side_figures(panel, no_fill, 22, 3)
    assert figures["barsBetweenTrades"] is None
    assert figures["tradesPerDay"] == 0.0


# 12. The statement

FORM_1 = (
    "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio earned above zero "
    "after taker costs in {x} of 6 versions. This is past performance on history the September program may also have "
    "read, and it proves no edge. These cells cannot be nominated under the signed rule: the study writes no delay "
    "arm and no baseline (clause C1 items 3 and 6), it is not a module and no scan reads it, and the C11 exception "
    "covers this diagnostic only. The lead proposes no change that would alter this. Whether a positioning module "
    "should be proposed is a separate question for you, and it would need its own answer on clause C11."
)
FORM_2 = (
    "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio lost after taker costs "
    "in all six versions. The positioning lead is recorded as tested and negative under taker execution in the "
    "versions run (this scale, these three z windows, these two bands)."
)
FORM_3 = (
    "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio could not be read in "
    "any of its six versions (the data checks of the outcome table failed). Nothing is recorded about the lead from "
    "this study."
)
FORM_4 = (
    "From 2021-12-01 to 2024-12-30 the banded per-coin fade of the 4h account long/short ratio after taker costs was "
    "against in {y} of 6 versions, unresolved in {x} and not readable in {w}. The lead is recorded as tested once in "
    "this form. Where a cell is unresolved, the span was too short to tell a modest edge from none."
)


def outcomes_of(*values: str) -> dict[str, str]:
    return dict(zip(CELL_IDS, values, strict=True))


def test_13_statement_form_1_when_a_cell_passes() -> None:
    nr = "NOT READABLE"
    assert m.statement(outcomes_of("PASS", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED")) == (
        FORM_1.format(x=1)
    )
    assert m.statement(outcomes_of("AGAINST", "AGAINST", nr, "PASS", "AGAINST", "AGAINST")) == FORM_1.format(x=1)
    assert m.statement(outcomes_of("PASS", "PASS", "AGAINST", nr, "AGAINST", "AGAINST")) == FORM_1.format(x=2)
    assert m.statement(outcomes_of(*["PASS"] * 6)) == FORM_1.format(x=6)
    # Form 1 comes before every other form.
    assert m.statement(outcomes_of("PASS", *["AGAINST"] * 5)) == FORM_1.format(x=1)
    assert m.statement(outcomes_of("PASS", *[nr] * 5)) == FORM_1.format(x=1)


def test_13_statement_form_2_when_all_six_are_against() -> None:
    assert m.statement(outcomes_of(*["AGAINST"] * 6)) == FORM_2


def test_13_statement_form_3_when_all_six_are_not_readable() -> None:
    assert m.statement(outcomes_of(*["NOT READABLE"] * 6)) == FORM_3


def test_13_statement_form_4_otherwise_with_its_counts() -> None:
    nr = "NOT READABLE"
    got = m.statement(outcomes_of("AGAINST", "AGAINST", "UNRESOLVED", nr, "AGAINST", "AGAINST"))
    assert got == FORM_4.format(y=4, x=1, w=1)
    got = m.statement(outcomes_of("AGAINST", "AGAINST", "AGAINST", "AGAINST", "AGAINST", "UNRESOLVED"))
    assert got == FORM_4.format(y=5, x=1, w=0)
    assert m.statement(outcomes_of(*["UNRESOLVED"] * 6)) == FORM_4.format(y=0, x=6, w=0)
    # A NOT READABLE cell is counted in w only.
    assert m.statement(outcomes_of("AGAINST", *[nr] * 5)) == FORM_4.format(y=1, x=0, w=5)
    assert m.statement(outcomes_of("UNRESOLVED", "AGAINST", nr, nr, "UNRESOLVED", "AGAINST")) == FORM_4.format(
        y=2, x=2, w=2
    )


def test_13_statement_refuses_a_wrong_set_of_outcomes() -> None:
    with pytest.raises(ValueError):
        m.statement({"pz1-w180-b25": "PASS"})
    with pytest.raises(ValueError):
        m.statement({cell_id: "PASS" for cell_id in CELL_IDS[:5]})
    with pytest.raises(ValueError):
        m.statement(outcomes_of("PASS", "PASS", "PASS", "PASS", "PASS", "MAYBE"))
    with pytest.raises(ValueError):
        m.statement({**outcomes_of(*["PASS"] * 6), "pz1-w999-b99": "PASS"})
    with pytest.raises(ValueError):
        m.statement({"dr2-l1-b25": "PASS", "dr2-l1-b50": "PASS", "dr2-l5-b25": "PASS", "dr2-l5-b50": "PASS"})


# 13. The run-log result of a cell

EXTRA_NAMES = [
    *m.FIGURE_NAMES,
    "netLow",
    "netHigh",
    "netFreeLow",
    "netFreeHigh",
    "uncoveredShare",
    "noZShare",
    "outcome",
]
P_SENTENCE = (
    "The p of this record is the one-sided bootstrap p of a zero mean daily net, from the same resamples as the "
    "interval, recentred at zero. It restates the interval, is not a timing null, is not in PZ1's outcome table and "
    "decides nothing."
)
COST_SENTENCE = (
    "taker fee 5 bps a side plus the coin's r4 slippage on the weight traded, funding from every settlement of the "
    "pull on the weight held before any fill"
)


def hand_cell(series: dr2.CellSeries, panel: dr1.Panel, outcome: str, with_draws: bool = True) -> m.CellResult:
    draws = np.linspace(1.0, 2.0, 150) if with_draws else np.empty(0)
    point = 1.5 if with_draws else NAN
    low, high = (1.0, 2.0) if with_draws else (NAN, NAN)
    days = int(series.daily.days.size)
    coin_bars, no_z, share = (22, 3, 3 / 22) if days else (0, 0, 0.0)
    return m.CellResult(
        cell_id="pz1-w180-b25",
        series=series,
        net=dr1.Scored(point=point, low=low, high=high, draws=draws),
        net_free=dr1.Scored(point=point, low=low - 0.25, high=high + 0.25, draws=draws),
        coverage=dr1.Coverage(held={}, uncovered={}, gaps={}),
        uncovered_share=0.0,
        coin_bars=coin_bars,
        no_z=no_z,
        no_z_share=share,
        outcome=outcome,
        figures=m.side_figures(panel, series, coin_bars, no_z),
    )


def test_14_to_result_of_a_scored_cell(tmp_path: Path) -> None:
    panel, series = hand_case()
    cell = hand_cell(series, panel, "PASS")
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    assert result.record_id == "pz1-w180-b25"
    assert result.cost == COST_SENTENCE
    assert result.notes == f"PASS. {P_SENTENCE}"
    assert m.P_NOTE == P_SENTENCE
    (segment,) = result.segments
    daily = series.daily
    assert segment.label == "book"
    assert segment.observed == 1.5
    assert segment.net == pytest.approx(float(np.sum(daily.net)), abs=1e-15)
    assert segment.gross == pytest.approx(float(np.sum(daily.gross)), abs=1e-15)
    assert segment.null_name == "stationary-bootstrap-recentred"
    draws = np.asarray(segment.null_draws)
    np.testing.assert_array_equal(draws, np.linspace(1.0, 2.0, 150) - 1.5)
    assert float(np.mean(draws)) + segment.observed == pytest.approx(1.5, abs=1e-12)
    # The two days are 2021-12-31 and 2022-01-01, one day in each year.
    assert [(year.year, year.n) for year in segment.years] == [(2021, 1), (2022, 1)]
    assert [(year.gross, year.net) for year in segment.years] == [(-0.75, -0.9375), (1.5, 1.3125)]
    assert set(segment.extra) == set(EXTRA_NAMES)
    assert all(value is None or math.isfinite(value) for value in segment.extra.values())
    assert segment.extra["outcome"] == 1.0
    assert segment.extra["netLow"] == 1.0 and segment.extra["netHigh"] == 2.0
    assert segment.extra["netFreeLow"] == 0.75 and segment.extra["netFreeHigh"] == 2.25
    assert segment.extra["uncoveredShare"] == 0.0
    assert segment.extra["noZShare"] == 3 / 22
    for name in m.FIGURE_NAMES:
        assert segment.extra[name] == cell.figures[name], name


def test_14_to_result_of_an_empty_series_has_no_figure(tmp_path: Path) -> None:
    panel, series = hand_case()
    empty = replace(series, daily=empty_daily())
    cell = hand_cell(empty, panel, "NOT READABLE", with_draws=False)
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    (segment,) = result.segments
    assert result.cost == COST_SENTENCE
    assert result.notes == "NOT READABLE: the book never held a position" == m.NO_POSITION_NOTE
    assert segment.years == ()
    assert segment.gross is None and segment.net is None and segment.observed is None
    assert segment.null_draws is None and segment.null_name is None
    assert segment.extra["days"] == 0.0
    assert segment.extra["grossMean"] is None
    assert segment.extra["net2021"] is None
    assert segment.extra["outcome"] == 0.0
    assert segment.extra["netLow"] is None


# 14. One run through the runner

POWER_TABLE_BRIEF = "\n".join(
    [
        "| True annual Sharpe of the book after costs | Chance of PASS | At a factor of 1.3 |",
        "| ---: | ---: | ---: |",
        "| 0.0 | 0.4% | 0.4% |",
        "| 0.5 | 4% | 3% |",
        "| 1.0 | 19% | 14% |",
        "| 1.5 | 50% | 37% |",
        "| 2.0 | 81% | 67% |",
        "| 3.0 | 99.6% | 98% |",
    ]
)


def refuse_constant(name: str) -> None:
    raise AssertionError(f"the result file holds the constant {name}")


def test_15_run_refuses_planned_records_in_another_order(tmp_path: Path, test_seed: int) -> None:
    context = context_of(good_config(), tmp_path)
    planned = m.plan(context)
    with pytest.raises(ValueError):
        m.run(context, planned[::-1])
    with pytest.raises(ValueError):
        m.run(context, planned[:5])


def test_15_run_study_end_to_end_on_small_folders(
    tmp_path: Path, test_seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The registered count of resamples is covered by the tests of `score_series`. Here the run itself is the subject.
    # The runner refuses fewer than 100 null draws, so 200 stand in.
    monkeypatch.setattr(m, "RESAMPLES", 200)
    n_bars = 42  # seven days
    short_span(monkeypatch, n_bars)
    rng = np.random.default_rng(46141)
    paths = make_bar_world(tmp_path / "world", rng, dr1.COINS, n_bars)
    entries: list[tuple[str, str, str | bytes]] = []
    for symbol in dr1.COINS:
        entries.extend(random_metrics(symbol, rng, n_bars))
    paths["um-metrics"] = write_pull(tmp_path / "world" / "um-metrics", "um-metrics", entries)
    config = {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.BOOT_SEED,
        "datasets": [
            {"id": "um-1h", "path": str(paths["um-1h"]), "kind": "sums"},
            {"id": "um-funding", "path": str(paths["um-funding"]), "kind": "sums"},
            {"id": "research-p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            {"id": "um-metrics", "path": str(paths["um-metrics"]), "kind": "sums"},
        ],
    }
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    record = runner.run_study(
        m,
        "sandbox.studies.pz1_positioning_fade_banded",
        config,
        tmp_path / "out",
        revision_file=revision,
        now=lambda: FIXED_NOW,
    )

    # Six results in order.
    assert [row["recordId"] for row in record.rows] == CELL_IDS
    assert all(row["kind"] == "trial" and row["status"] == "ok" for row in record.rows)
    logged = (tmp_path / "out" / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()
    assert len(logged) == 6
    names = {path.name for path in record.run_dir.iterdir()}
    assert {f"pz1-daily-{cell_id}.csv" for cell_id in CELL_IDS} | {"pz1-result.json"} <= names
    assert {"report.md", "result.json"} <= names
    assert len([name for name in names if name.startswith("pz1-daily-")]) == 6

    text = (record.run_dir / "pz1-result.json").read_text(encoding="utf-8")
    assert text.endswith("}\n")
    payload = json.loads(text, parse_constant=refuse_constant)
    assert set(payload) == {"study", "statement", "cells", "panel", "metrics", "gaps", "bars"}
    assert payload["study"] == "pz1-positioning-fade-banded"
    assert list(payload["cells"]) == CELL_IDS
    # On the short span every cell has fewer than 600 days, so all six are NOT READABLE and the statement is form 3.
    for cell_id in CELL_IDS:
        written = payload["cells"][cell_id]
        assert written["outcome"] == "NOT READABLE"
        assert set(written) == {
            "outcome",
            "net",
            "netFree",
            "uncoveredShare",
            "heldCoinDays",
            "uncoveredCoinDays",
            "coinBars",
            "noZ",
            "noZShare",
            "figures",
        }
        assert set(written["figures"]) == set(m.FIGURE_NAMES)
        assert set(written["net"]) == {"mean", "low", "high"} == set(written["netFree"])
        assert written["figures"]["days"] < 600
    assert payload["statement"] == FORM_3 == m.statement({cell_id: "NOT READABLE" for cell_id in CELL_IDS})
    assert payload["panel"]["bars"] == n_bars
    assert set(payload["panel"]) == {"bars", "badBars", "missing"}
    assert set(payload["gaps"]) == set(dr1.COINS)
    assert set(payload["metrics"]) == {"lockedEntriesRemoved", "perCoin"}
    assert payload["metrics"]["lockedEntriesRemoved"] == 0
    assert list(payload["metrics"]["perCoin"]) == list(dr1.COINS)
    for symbol in dr1.COINS:
        report = payload["metrics"]["perCoin"][symbol]
        assert list(report) == [
            "rows",
            "firstTime",
            "lastTime",
            "sealedRows",
            "sealedFiles",
            "afterEndRows",
            "duplicateRows",
            *pz1_reading.COUNT_KEYS,
        ]
        # 42 bars of 48 rows, every value above zero, the last row of each bar at its close.
        assert report["rows"] == n_bars * 48
        assert report["bars"] == n_bars and report["barsWithReading"] == n_bars and report["barsNoRow"] == 0
        assert report["firstBarWithReading"] == "2021-12-01T00:00:00Z"
        assert report["lastBarWithReading"] == "2021-12-07T20:00:00Z"
        assert report["firstTime"] == "2021-12-01T00:05:00Z" and report["lastTime"] == "2021-12-08T00:00:00Z"
    expected_bars = [
        {
            "timeframe": "4h",
            "symbol": symbol,
            "grid": n_bars,
            "bars": n_bars,
            "torn": 0,
            "without": 0,
            "spanned": n_bars,
            "droppedFlatWholeFrame": 0,
        }
        for symbol in dr1.COINS
    ]
    assert payload["bars"] == expected_bars

    report_text = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert m.HEADER_LINE in report_text
    assert payload["statement"] in report_text
    for cell_id in CELL_IDS:
        assert f"{cell_id}: NOT READABLE. Mean of net " in report_text
    for header in (m.FIGURE_HEADER, m.METRICS_HEADER, dr1.BARS_HEADER, m.POWER_HEADER):
        assert header in report_text, header
    assert (
        report_text.index(m.FIGURE_HEADER)
        < report_text.index(m.METRICS_HEADER)
        < report_text.index(dr1.BARS_HEADER)
        < report_text.index(m.POWER_HEADER)
    )
    assert "Power of the outcome rule, as PZ1 states it:" in report_text
    # The power table is the study brief's, header row included.
    assert POWER_TABLE_BRIEF in report_text
    assert m.POWER_TABLE == POWER_TABLE_BRIEF
    for name in m.FIGURE_NAMES:
        assert f"| {name} |" in report_text, name
    assert "| share of coin-bars without a z |" in report_text
    metrics_header_row = "| " + " | ".join(["Coin", "rows", "firstTime", "lastTime", *pz1_reading.COUNT_KEYS]) + " | "
    assert metrics_header_row in report_text
    for symbol in dr1.COINS:
        assert f"| {symbol} | 2,016 | 2021-12-01T00:05:00Z | 2021-12-08T00:00:00Z |" in report_text
    daily_lines = (record.run_dir / "pz1-daily-pz1-w180-b25.csv").read_text(encoding="utf-8").splitlines()
    assert daily_lines[0] == "day,gross,free,cost,funding,net,netFree"
    assert all(line.startswith("2021-12-") for line in daily_lines[1:])


def test_15_run_gives_each_cell_its_window_and_band(
    tmp_path: Path, test_seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On the short span every cell is NOT READABLE, so the outcomes cannot show a swap of windows or bands between
    # the cells inside `run`. This test records the calls instead and passes each one to the real function unchanged.
    monkeypatch.setattr(m, "RESAMPLES", 200)
    n_bars = 42
    short_span(monkeypatch, n_bars)
    rng = np.random.default_rng(46152)
    paths = make_bar_world(tmp_path / "world", rng, dr1.COINS, n_bars)
    entries: list[tuple[str, str, str | bytes]] = []
    for symbol in dr1.COINS:
        entries.extend(random_metrics(symbol, rng, n_bars))
    paths["um-metrics"] = write_pull(tmp_path / "world" / "um-metrics", "um-metrics", entries)
    config = {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.BOOT_SEED,
        "datasets": [
            {"id": "um-1h", "path": str(paths["um-1h"]), "kind": "sums"},
            {"id": "um-funding", "path": str(paths["um-funding"]), "kind": "sums"},
            {"id": "research-p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            {"id": "um-metrics", "path": str(paths["um-metrics"]), "kind": "sums"},
        ],
    }
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")

    real_window_z = m.window_z
    real_run_cell = m.run_cell
    window_calls: list[tuple[int, np.ndarray]] = []
    cell_calls: list[tuple[str, np.ndarray, float, dict[str, Any]]] = []

    def recording_window_z(window: int, panel: Any, readings: Any) -> np.ndarray:
        result = real_window_z(window, panel, readings)
        window_calls.append((window, result))
        return result

    def recording_run_cell(cell_id: str, z: np.ndarray, band: float, *args: Any, **kwargs: Any) -> Any:
        cell_calls.append((cell_id, z, band, dict(kwargs)))
        return real_run_cell(cell_id, z, band, *args, **kwargs)

    monkeypatch.setattr(m, "window_z", recording_window_z)
    monkeypatch.setattr(m, "run_cell", recording_run_cell)
    runner.run_study(
        m,
        "sandbox.studies.pz1_positioning_fade_banded",
        config,
        tmp_path / "out",
        revision_file=revision,
        now=lambda: FIXED_NOW,
    )

    # One z array per window, for 180, 360 and 720 and no other window.
    assert sorted(window for window, _z in window_calls) == [180, 360, 720]
    z_of_window = {window: z for window, z in window_calls}
    # The six rows, typed out here and not read from `m.CELLS`.
    expected = [
        ("pz1-w180-b25", 180, 0.25),
        ("pz1-w180-b50", 180, 0.5),
        ("pz1-w360-b25", 360, 0.25),
        ("pz1-w360-b50", 360, 0.5),
        ("pz1-w720-b25", 720, 0.25),
        ("pz1-w720-b50", 720, 0.5),
    ]
    assert len(cell_calls) == 6
    for (cell_id, z, band, kwargs), (want_id, want_window, want_band) in zip(cell_calls, expected, strict=True):
        assert cell_id == want_id
        assert band == want_band
        assert z is z_of_window[want_window], cell_id
        assert kwargs["verify_r4"] is True, cell_id
        assert kwargs["resamples"] == 200, cell_id


# 15. Look-ahead cases


def test_16_the_look_ahead_cases_pass() -> None:
    cases = m.causal_cases(context_of(good_config(), Path("/nowhere")))
    assert [case.name for case in cases] == ["pz1-reading", "pz1-z", "pz1-book"]
    assert [len(case.frame) for case in cases] == [864, 700, 400]
    assert list(cases[0].frame.columns) == ["time", "value"]
    assert list(cases[1].frame.columns) == ["time", "reading", "bar"]
    assert list(cases[2].frame.columns) == [
        "time",
        *(f"{kind}_{i}" for i in range(6) for kind in ("open", "close", "z")),
    ]
    # The first row of the reading frame is 5 minutes after the first bar opens, and the other two start at its open.
    assert int(cases[0].frame["time"].iloc[0]) == T0 + M5
    assert int(cases[1].frame["time"].iloc[0]) == T0 and int(cases[2].frame["time"].iloc[0]) == T0
    assert cases[0].frame["time"].dtype == np.int64 and cases[0].frame["value"].dtype == np.float64
    assert 0.03 < float(cases[0].frame["value"].isna().mean()) < 0.2
    assert int((cases[0].frame["value"] == 0.0).sum()) == 8
    assert 0.03 < float(cases[1].frame["reading"].isna().mean()) < 0.2
    assert 0.0 < float((~cases[1].frame["bar"]).mean()) < 0.12
    assert all(0.03 < float(cases[2].frame[f"z_{i}"].isna().mean()) < 0.2 for i in range(6))
    assert causality.check_all(cases, seed=46109) == 3


def test_16_the_reading_builder_that_reads_the_row_after_the_close_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[0]
    leaking = CausalCase(name="pz1-reading-leak", build=lambda frame: m.build_readings(frame, M5), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=46109)


def test_16_the_reading_builder_takes_the_last_row_up_to_the_row_and_has_the_two_columns() -> None:
    values = np.array([1.0, 2.0, NAN, 4.0, 0.0, -1.0, 6.0, 7.0])
    frame = pd.DataFrame({"time": T0 + M5 * (1 + np.arange(8, dtype=np.int64)), "value": values})
    out = m.build_readings(frame)
    assert list(out.columns) == ["time", "reading"]
    assert out.index.equals(frame.index)
    np.testing.assert_array_equal(out["time"].to_numpy(), frame["time"].to_numpy())
    # The interval that closes at s holds the rows after s - 4h up to s, so its last row is the row of s itself. A NaN
    # last row (row 2) gives no reading although rows 0 and 1 are valid, and a zero or a negative value is no reading.
    want = np.array([1.0, 2.0, NAN, 4.0, NAN, NAN, 6.0, 7.0])
    np.testing.assert_array_equal(out["reading"].to_numpy(), want)
    # An interval that ends 5 minutes later would take the row after: each reading is the value of the next row.
    later = m.build_readings(frame, M5)
    np.testing.assert_array_equal(later["reading"].to_numpy(), np.array([2.0, NAN, 4.0, NAN, NAN, 6.0, 7.0, 7.0]))
    # With rows more than 4 hours apart, the interval holds only the row of s.
    sparse_time = T0 + H4 * np.arange(1, 5, dtype=np.int64) + 1
    sparse = pd.DataFrame({"time": sparse_time, "value": np.array([1.5, NAN, 2.5, 3.5])})
    np.testing.assert_array_equal(m.build_readings(sparse)["reading"].to_numpy(), np.array([1.5, NAN, 2.5, 3.5]))


def test_16_the_z_builder_that_reads_the_next_bar_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1]
    leaking = CausalCase(name="pz1-z-leak", build=lambda frame: m.build_z(frame, 1), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=46109)


def test_16_the_z_builder_is_the_trailing_z_of_one_coin() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1]
    frame = case.frame
    out = m.build_z(frame)
    expected = dr2_book.trailing_z(
        frame["reading"].to_numpy()[:, None], frame["bar"].to_numpy(dtype=bool)[:, None], window=180, min_samples=30
    )
    np.testing.assert_array_equal(out["z"].to_numpy(), expected[:, 0])
    assert list(out.columns) == ["z"]
    assert out.index.equals(frame.index)
    assert np.isfinite(out["z"].to_numpy()).sum() > 400
    assert np.isnan(out["z"].to_numpy()[~frame["bar"].to_numpy(dtype=bool)]).all()


def test_16_the_book_builder_that_reads_three_rows_ahead_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[2]
    assert case.build is dr2.build_book
    leaking = CausalCase(name="pz1-book-leak", build=lambda frame: dr2.build_book(frame, 3), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=46109)
    causality.check_causal(case, seed=46109)


# 16. Source tests


def _source_tree() -> tuple[str, ast.Module]:
    source = Path(m.__file__).read_text(encoding="utf-8")
    return source, ast.parse(source)


DR1_NAMES = {
    "COINS",
    "DAY_MS",
    "Panel",
    "build_panel",
    "Coverage",
    "coverage",
    "Scored",
    "cell_outcome",
    "daily_fold",
    "bar_counts",
    "OUTCOME_NOT_READABLE",
    "OUTCOME_PASS",
    "OUTCOME_AGAINST",
    "OUTCOME_UNRESOLVED",
    "OUTCOME_CODE",
    "_open_expected",
    "_years_of",
    "_finite_or_none",
    "_fmt",
    "_fmt_count",
    "_table",
    "_bars_section",
}
DR2_NAMES = {
    "CellSeries",
    "cell_series",
    "coin_bar_counts",
    "build_book",
    "COST_TEXT",
    "NULL_NAME",
    "SEGMENT_LABEL",
    "RESAMPLES",
    "MEAN_BLOCK",
}
FORBIDDEN_NAMES = {
    "BOOT_SEED",
    "_INDEX_CACHE",
    "_indices",
    "_mean_statistic",
    "score_series",
    "run_cell",
    "run",
    "plan",
    "parse_config",
    "statement",
    "side_figures",
    "to_result",
    "causal_cases",
    "level_z",
    "load_market",
    "build_readings",
    "build_z",
    "_reading_frame",
    "_z_frame",
    "_book_frame",
    "_extra",
    "_daily_csv",
    "CellResult",
    "FIGURE_NAMES",
    "ALPHA",
    "CELLS",
    "DATASET_IDS",
    "DepthStop",
    "Market",
    "CoinMarket",
}


def test_17_the_module_imports_exactly_the_modules_the_brief_names() -> None:
    _source, tree = _source_tree()
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            assert base not in ("sandbox.studies.dr1_depth_rank", "sandbox.studies.dr2_depth_fade_banded"), base
            assert base != "sandbox.studies.c1m_carry_positioning", "the reader's module is imported as a module"
            if base in ("sandbox", "r4", "sandbox.studies"):
                imported.update(f"{base}.{alias.name}" for alias in node.names)
            else:
                imported.add(base)
    imported.discard("__future__")
    assert imported == {
        "json",
        "math",
        "collections.abc",
        "dataclasses",
        "datetime",
        "pathlib",
        "typing",
        "numpy",
        "pandas",
        "r4.stats",
        "sandbox",
        "sandbox.pulls",
        "sandbox.t1_bars",
        "sandbox.dr2_book",
        "sandbox.pz1_reading",
        "sandbox.studies.c1m_carry_positioning",
        "sandbox.studies.dr1_depth_rank",
        "sandbox.studies.dr2_depth_fade_banded",
        "sandbox.causality",
        "sandbox.runner",
    }
    for name in ("dr1_book", "measures", "m1_atlas", "c1m_single", "book", "scan", "calibrate_x1", "depth", "bars"):
        assert not any(item.split(".")[-1] == name for item in imported), name
    # The two names of the sandbox package and the exact names taken from `datetime` and `sandbox.runner`.
    taken: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("datetime", "sandbox.runner", "sandbox.causality"):
            taken[node.module] = {alias.name for alias in node.names}
    assert taken == {
        "datetime": {"UTC", "datetime", "timedelta"},
        "sandbox.runner": {"Context", "Planned", "Result", "Segment", "StudyOutput", "Year"},
        "sandbox.causality": {"CausalCase"},
    }
    sandbox_attributes = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "sandbox"
    }
    assert sandbox_attributes == {"EXPLORE_END_MS", "HISTORY_END_MS"}


def test_17_the_module_reads_only_the_named_attributes_of_the_two_study_modules() -> None:
    source, tree = _source_tree()
    read: dict[str, set[str]] = {"dr1": set(), "dr2": set(), "c1m_carry_positioning": set()}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in read:
            read[node.value.id].add(node.attr)
    assert read["dr1"] == DR1_NAMES
    assert read["dr2"] == DR2_NAMES
    assert not read["dr1"] & FORBIDDEN_NAMES and not read["dr2"] & FORBIDDEN_NAMES
    assert read["c1m_carry_positioning"] == {"read_metrics_frames"}
    # `read_metrics_frames` is reached only as an attribute of the module, never as a bare name.
    bare = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "read_metrics_frames"]
    assert bare == []
    for text in ("dr1.BOOT_SEED", "dr1._INDEX_CACHE", "dr1.score_series", "dr2._INDEX_CACHE", "dr2.score_series"):
        assert text not in source, text
    for module_name in ("dr1", "dr2"):
        for name in ("BOOT_SEED", "_indices", "run_cell", "run", "plan", "parse_config", "statement", "causal_cases"):
            assert f"{module_name}.{name}" not in source, (module_name, name)


def _enclosing_functions(tree: ast.Module) -> dict[int, str]:
    """The name of the function that holds each node (by id), "" for a node outside any function."""
    owner: dict[int, str] = {}
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef):
            for inner in ast.walk(function):
                owner[id(inner)] = function.name
    return owner


def test_18_the_module_holds_its_seed_literals_and_nothing_that_reads_a_file_or_a_coin_name() -> None:
    source, tree = _source_tree()
    assert "environ" not in source and "getenv" not in source
    big = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value >= 10_000_000
    ]
    assert big == [REGISTERED_SEED]
    five = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and type(node.value) is int and 10_000 <= node.value <= 99_999
    }
    assert five == {46_900, 46_901, 46_902}
    # The registered seed is written once in the module, as BOOT_SEED, and in no docstring or comment.
    assert len(re.findall(r"202702[357][12]", source)) == 1
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BOOT_SEED" for t in node.targets)
    )
    assert isinstance(assignment.value, ast.Constant) and assignment.value.value == REGISTERED_SEED
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert not [s for s in strings if s.endswith("USDT")]
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    assert not names & {"load_metrics", "read_metrics_file", "read_metrics_files", "load_bars", "load_funding"}
    # `random` appears only as `np.random.default_rng` and a generator's `random` method, in the scorer's index
    # builder and the three frame builders.
    owner = _enclosing_functions(tree)
    random_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "random"]
    assert random_nodes
    assert {owner[id(n)] for n in random_nodes} <= {"_indices", "_reading_frame", "_z_frame", "_book_frame"}
    generators = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "default_rng"]
    assert sorted(owner[id(n)] for n in generators) == ["_book_frame", "_indices", "_reading_frame", "_z_frame"]
    called = {getattr(n.func, "id", getattr(n.func, "attr", "")) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not called & {"open", "read_csv", "read_bytes", "read_text", "ZipFile", "run_book"}
    assert not re.search(r"\b(avol|ats|vret)\b", source)
    assert "SANDBOX, exploration, no claim" in (ast.get_docstring(tree) or "")


def test_18_the_test_file_draws_only_on_test_seeds_and_states_the_registered_seed_once() -> None:
    path = Path(__file__)
    text = path.read_text(encoding="utf-8")
    # The character class writes none of the reserved seeds of PZ1, DR2 and DR1 as a number: it matches the
    # registered seed once in this file and once in the module, and no other.
    assert len(re.findall(r"202702[357][12]", text)) == 1
    assert len(re.findall(r"202702[357][12]", Path(m.__file__).read_text(encoding="utf-8"))) == 1
    tree = ast.parse(text)
    seen = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "default_rng":
            seen += 1
            assert len(node.args) == 1 and not node.keywords
            (seed,) = node.args
            assert isinstance(seed, ast.Constant) and type(seed.value) is int
            assert 46_100 <= seed.value <= 46_199, seed.value
    assert seen > 20
    # The registered seed is the value of exactly one assignment in this file, and is used by test 1 and the guard.
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "REGISTERED_SEED" for t in node.targets)
    ]
    assert len(assignments) == 1
    no_seed_passed = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            isinstance(arg, ast.Name) and arg.id == "REGISTERED_SEED"
            for arg in [*node.args, *(k.value for k in node.keywords)]
        )
    ]
    assert no_seed_passed == []


def test_18_the_test_file_reads_no_pull_and_no_metrics_file_by_a_reader_of_the_package() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    assert not names & {"load_metrics", "read_metrics_file", "read_kline_file", "read_funding_file"}


# 17. No cost switch


def test_19_no_cost_switch_reaches_the_book() -> None:
    _source, tree = _source_tree()
    assert list(inspect.signature(m.run_cell).parameters) == [
        "cell_id",
        "z",
        "band",
        "panel",
        "funding_by_coin",
        "verify_r4",
        "resamples",
    ]
    assert list(inspect.signature(dr2.cell_series).parameters) == ["z", "band", "panel", "funding_by_coin"]
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            arguments = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
            for name in arguments:
                assert not re.search(r"cost|fee|slip|scale|sleeve|nocost", name), (node.name, name)
    # The module never calls the book itself: the cell goes through DR2's function with its fixed fee, scale, sleeve.
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "run_book"
    ]
    assert calls == []


# 18. The sign of funding


def _one_settlement_book(sign: float, rate: float) -> tuple[dr2.CellSeries, float]:
    """One coin at a flat price, a z that opens a position at the first decision, and one settlement while it is held.

    The z is -2 times `sign`, so the target is minus tanh of it over 3: a long for sign 1 and a short for sign -1. The
    decision at bar 2 fills at its open, and the one settlement lies at the open of bar 4. The coin is held over it.
    """
    rng = np.random.default_rng(46151)
    n_bars = 12
    panel = dr1.build_panel({BTC: bar_frame(rng, n_bars, price=100.0)}, H4, FIRST, FIRST + n_bars * H4)
    z = np.full((n_bars, 1), NAN)
    z[0, 0] = -2.0 * sign
    funding = {BTC: funding_frame([T0 + 4 * H4], rate=rate)}
    series = dr2.cell_series(z, 0.25, panel, funding)
    target = -math.tanh(-2.0 * sign / 3.0)
    return series, target


def test_20_a_long_pays_a_positive_rate_and_a_short_receives_it() -> None:
    long_series, long_target = _one_settlement_book(1.0, 0.0001)
    zero_series, _ = _one_settlement_book(1.0, 0.0)
    assert long_target > 0.25
    (charge,) = long_series.book.funding
    settle_ms, coin, amount = charge
    assert settle_ms == T0 + 4 * H4 and coin == 0
    # The charge is the rate times the weight held, 0.1 of capital times the target, at the settlement.
    assert amount > 0.0
    assert amount == pytest.approx(0.0001 * long_target * 0.1, rel=1e-9)
    daily = long_series.daily
    assert float(daily.funding[0]) == amount and float(np.sum(daily.funding[1:])) == 0.0
    np.testing.assert_array_equal(daily.net, daily.gross - daily.cost - daily.funding)
    assert float(daily.net[0]) < float(zero_series.daily.net[0])
    assert float(daily.net[0]) == pytest.approx(float(zero_series.daily.net[0]) - amount, abs=1e-15)

    short_series, short_target = _one_settlement_book(-1.0, 0.0001)
    assert short_target < -0.25
    (short_charge,) = short_series.book.funding
    assert short_charge[2] < 0.0
    assert short_charge[2] == pytest.approx(-amount, rel=1e-9)
    short_daily = short_series.daily
    assert float(short_daily.funding[0]) == short_charge[2]
    np.testing.assert_array_equal(short_daily.net, short_daily.gross - short_daily.cost - short_daily.funding)
    zero_short, _ = _one_settlement_book(-1.0, 0.0)
    assert float(short_daily.net[0]) > float(zero_short.daily.net[0])
