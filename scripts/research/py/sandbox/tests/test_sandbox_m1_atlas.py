"""Tests for sandbox.studies.m1_atlas on a small synthetic export.

Sizing: two coins, 120 days of seeded hourly bars (40 spot only, then 80 with a perp), 100 draws of each null,
the fewest the runner accepts. The one run through the runner uses 4h and 1d (800 draws over two coins) and is
shared by the tests that read it. The determinism test runs one coin at 1d three times. Everything else computes
at most a few draws.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import sys
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, HISTORY_END, causality, runner
from sandbox.atlas import against_band, bar_returns, outside_share_consistent, pooled_per_bar
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS, resample
from sandbox.costs import BINANCE_FUTURES_TAKER_FEE, cost_per_side
from sandbox.episodes import EPISODE_COLUMNS, channel_breakout
from sandbox.measures import net_of_cost, rule_trades, trade_funding
from sandbox.runlog import MARK, ledger_count
from sandbox.studies import m1_atlas

STUDY = "sandbox.studies.m1_atlas"
COMMIT = "a" * 40
FIXED_NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

HOUR_MS = 3_600_000
FOUR_HOURS_MS = 4 * HOUR_MS
START_MS = 1_609_718_400_000  # Monday 2021-01-04 00:00 UTC
SPOT_ONLY_DAYS = 40
TOTAL_DAYS = 120
PERP_START_MS = START_MS + SPOT_ONLY_DAYS * DAY_MS
END_MS = START_MS + TOTAL_DAYS * DAY_MS
SYMBOLS = ["BTCUSDT", "ETHUSDT"]
ALL_TIMEFRAMES = ["1h", "4h", "1d", "1w"]
# Bars per era at each timeframe. The spot week that holds the first perp day is incomplete in the spot era.
ERA_BARS = {"1h": (960, 1920), "4h": (240, 480), "1d": (40, 80), "1w": (5, 11)}

TRADE_KEYS = {"bars", "trades", "openAtEnd", "meanNetPerTrade", "longNetPerBar", "shortNetPerBar"}
FUNDING_KEYS = {
    "fundingCovered",
    "fundingUncovered",
    "fundingUncoveredAtChange",
    "coveredNetPerTrade",
    "coveredNetPerTradeWithFunding",
}
SIGN_KEYS = {"pSign", "nullsDisagree"}
NULLS = ["joint-block-shuffle", "joint-sign-flip"]
ARTIFACTS = {
    "catalogue.parquet",
    "table1.csv",
    "table2.csv",
    "table3_overlap.csv",
    "table3_lateness.csv",
    "table3_summary.csv",
    "table4.csv",
    "table4_share.csv",
    "thresholds.csv",
    "usage.csv",
    "records.csv",
    "years.csv",
    "nulls.csv",
    "data.csv",
    "daily.parquet",
    "trades.parquet",
}
DAILY_COLUMNS = {
    "recordId": "string",
    "era": "string",
    "timeframe": "string",
    "symbol": "string",
    "day": "int64",
    "bars": "int32",
    "gross": "double",
    "cost": "double",
    "net": "double",
    "longNet": "double",
    "shortNet": "double",
}
TRADES_COLUMNS = {
    "recordId": "string",
    "era": "string",
    "timeframe": "string",
    "symbol": "string",
    "sign": "int64",
    "signalIdx": "int64",
    "exitSignalIdx": "int64",
    "entryIdx": "int64",
    "exitIdx": "int64",
    "entryTime": "int64",
    "exitTime": "int64",
    "entryPrice": "double",
    "exitPrice": "double",
    "gross": "double",
    "markedOpen": "bool",
    "year": "int64",
    "net": "double",
    "fundingPaid": "double",
    "covered": "bool",
    "atIntervalChange": "bool",
}
FUNDING_TRADE_COLUMNS = ("fundingPaid", "covered", "atIntervalChange")
_EXPORT_NAMES = {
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


def _hourly(seed: int, price: float, count: int = TOTAL_DAYS * 24) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.006, size=count)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, size=count)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, size=count)))
    volume = rng.uniform(10.0, 1000.0, size=count)
    return pd.DataFrame(
        {
            "openTime": START_MS + np.arange(count, dtype=np.int64) * HOUR_MS,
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


def _write_rows(directory: Path, relative: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
    return {"path": relative, "sha256": r4_data.sha256_file(path)}


def _series(symbol: str, perp_from_ms: int = PERP_START_MS) -> tuple[pd.DataFrame, pd.DataFrame]:
    """A coin's hourly spot bars over all 120 days, and its perp bars from `perp_from_ms`, 0.1% above the spot."""
    spot = _hourly(100 + SYMBOLS.index(symbol), 100.0 / (SYMBOLS.index(symbol) + 1))
    perp = spot[spot["openTime"] >= perp_from_ms].reset_index(drop=True)
    perp[["open", "high", "low", "close"]] = perp[["open", "high", "low", "close"]] * 1.001
    return spot, perp


def _build_export(
    directory: Path, *, perp: dict[str, pd.DataFrame] | None = None, no_daily: tuple[str, ...] = ()
) -> Path:
    """An export whose spot files cover all 120 days and whose perp files start on day 40 unless `perp` says otherwise.

    `perp` maps a coin to its hourly perp bars. The 4h and 1d files are the aggregate of the 1h bars. The study
    reads the export's perp 1h and 1d files only: its spot and 4h files are there to show that they are ignored.
    A coin in `no_daily` has no perp 1d file, so the pulled 1d bars alone give its perp 1d series.
    """
    files: list[dict[str, str]] = []
    for symbol in SYMBOLS:
        spot, default_perp = _series(symbol)
        for folder, hourly in (("candles", spot), ("perp", (perp or {}).get(symbol, default_perp))):
            for timeframe in ("1h", "4h", "1d"):
                if folder == "perp" and timeframe == "1d" and symbol in no_daily:
                    continue
                frame = hourly if timeframe == "1h" else resample(hourly, "1h", timeframe)[0]
                rows = frame.rename(columns=_EXPORT_NAMES).to_dict("records")
                files.append(_write_rows(directory, f"{folder}/{symbol}/{timeframe}.jsonl.gz", rows))

    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def _write_zip(directory: Path, key: str, member: str, text: str) -> str:
    """One zip of a pulled folder, and its line of SHA256SUMS."""
    path = directory.joinpath("zips", *key.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, text)
    return f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n"


def _finish_pull(
    directory: Path, dataset: str, entries: list[dict[str, Any]], manifest: list[dict[str, str]], sums: list[str]
) -> Path:
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": entries, "toMonth": "2026-10"}
    (directory / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


def _month_of(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000, tz=UTC).strftime("%Y-%m")


def _build_funding_pull(
    directory: Path, *, symbols: tuple[str, ...] = tuple(SYMBOLS), empty: tuple[str, ...] = ()
) -> Path:
    """A pulled `um-funding` folder: one monthly zip per coin and month, in the archive's CSV layout.

    The settlements cover the perp era at every 8 hours, with the same rates as the old export fixture. Each time
    is one millisecond past its hour, as the archive writes it, so the study's rounding to the hour is exercised.
    A coin in `empty` has one zip that holds only the header.
    """
    header = "calc_time,funding_interval_hours,last_funding_rate"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    for symbol in symbols:
        by_month: dict[str, list[str]] = {}
        if symbol not in empty:
            for k in range((TOTAL_DAYS - SPOT_ONLY_DAYS) * 3):
                time_ms = PERP_START_MS + k * 8 * HOUR_MS
                rate = 0.0001 * (1 if k % 5 else -1)
                by_month.setdefault(_month_of(time_ms), []).append(f"{time_ms + 1},8,{rate}")
        else:
            by_month["2021-02"] = []
        entries.append({"symbol": symbol, "flags": [], "files": len(by_month)})
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            sums.append(
                _write_zip(directory, key, f"{symbol}-fundingRate-{month}.csv", "\n".join([header, *lines]) + "\n")
            )
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return _finish_pull(directory, "um-funding", entries, manifest, sums)


KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"
)


def _kline_line(row: tuple[Any, ...], step_ms: int) -> str:
    time_ms, open_, high, low, close, volume, quote, count, taker = row
    # repr keeps every digit, so that a pulled bar equals the export's bar of the same series exactly.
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


def _build_kline_pull(directory: Path, dataset: str, frames: dict[str, pd.DataFrame]) -> Path:
    """A pulled klines folder (`um-1h`, `spot-1d` and so on): one monthly zip per coin and month, in CSV."""
    market, interval = dataset.split("-")
    step = {"1h": HOUR_MS, "1d": DAY_MS}[interval]
    prefix = "data/spot" if market == "spot" else "data/futures/um"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    for symbol, frame in frames.items():
        months = frame["openTime"].map(_month_of)
        grouped = list(frame.groupby(months, sort=True))
        entries.append({"symbol": symbol, "flags": [], "files": len(grouped)})
        for month, part in grouped:
            key = f"{prefix}/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{month}.zip"
            lines = [_kline_line(row, step) for row in part[list(BAR_COLUMNS)].itertuples(index=False, name=None)]
            text = "\n".join([KLINE_HEADER, *lines]) + "\n"
            sums.append(_write_zip(directory, key, f"{symbol}-{interval}-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return _finish_pull(directory, dataset, entries, manifest, sums)


def _build_pulls(
    root: Path,
    *,
    perp: dict[str, pd.DataFrame] | None = None,
    without: dict[str, tuple[str, ...]] | None = None,
    daily: dict[str, pd.DataFrame] | None = None,
    spot: dict[str, pd.DataFrame] | None = None,
    spot_daily: dict[str, pd.DataFrame] | None = None,
) -> dict[str, Path]:
    """The five pulled folders, by dataset id, holding the same bars as `_build_export` unless `perp` says otherwise.

    `perp` maps a coin to its hourly perp bars (the pulled 1d bars are their aggregate unless `daily` gives a coin's
    perp 1d bars). `spot` and `spot_daily` do the same for the spot folders, and a coin's spot 1d bars are the
    aggregate of the hourly bars that lie on the hour grid unless `spot_daily` gives them. `without` maps a dataset id
    to the coins that the folder leaves out.
    """
    left_out = without or {}
    perp_frames = {symbol: _series(symbol)[1] for symbol in SYMBOLS} | (perp or {})
    spot_frames = {symbol: _series(symbol)[0] for symbol in SYMBOLS} | (spot or {})
    folders: dict[str, Path] = {}
    for market, frames in (("um", perp_frames), ("spot", spot_frames)):
        for interval in ("1h", "1d"):
            dataset = f"{market}-{interval}"
            given = (daily or {}) if dataset == "um-1d" else (spot_daily or {}) if dataset == "spot-1d" else {}
            kept = {
                symbol: frame
                if interval == "1h"
                else given.get(symbol, resample(frame[frame["openTime"] % HOUR_MS == 0], "1h", "1d")[0])
                for symbol, frame in frames.items()
                if symbol not in left_out.get(dataset, ())
            }
            folders[dataset] = _build_kline_pull(root / dataset, dataset, kept)
    folders["um-funding"] = _build_funding_pull(root / "um-funding")
    return folders


def _config(export: Path, pulls: dict[str, Path], timeframes: list[str], **changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": 20261202,
        "datasets": [
            {"id": "p3c", "path": str(export), "kind": "export"},
            *({"id": dataset, "path": str(pulls[dataset]), "kind": "sums"} for dataset in m1_atlas.PULL_IDS),
        ],
        "symbols": list(SYMBOLS),
        "timeframes": list(timeframes),
        "draws": 100,
        "d3_draws_1h": 100,
        "nulls": list(NULLS),
        "perp_start_source": "the synthetic fixture: the first perp bar of every coin",
        "vol_split": True,
    }
    config.update(changes)
    if "perp_start" not in changes:
        # Each coin's first perp bar is on day 40, so that the old spot era and its numbers hold.
        config["perp_start"] = {symbol: PERP_START_MS for symbol in config["symbols"]}
    return config


def _paths_only() -> dict[str, Path]:
    """Pulled folders that do not exist, for the tests that only parse a config."""
    return {dataset: Path(f"/{dataset}") for dataset in m1_atlas.PULL_IDS}


def _context(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study=STUDY,
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


def _loaded(export: Path, pulls: dict[str, Path], run_dir: Path, timeframes: list[str], **changes: Any):
    """Settings, coins and surrogate inputs, as `run` builds them."""
    context = _context(_config(export, pulls, timeframes, **changes), run_dir)
    settings = m1_atlas.parse_config(context.config)
    data = m1_atlas.load_market(context, settings)
    return settings, data, m1_atlas.draw_inputs(data, settings)


SMALL_FLOOR = 2


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic series hold a few dozen bars per segment, far under the study's floor: lower the floor to 2."""
    monkeypatch.setattr(m1_atlas, "MIN_SEGMENT_BARS", SMALL_FLOOR)


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_export(tmp_path_factory.mktemp("m1-export"))


@pytest.fixture(scope="module")
def pulls(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return _build_pulls(tmp_path_factory.mktemp("m1-pulls"))


@pytest.fixture(scope="module")
def full_run(
    export: Path, pulls: dict[str, Path], tmp_path_factory: pytest.TempPathFactory
) -> tuple[runner.RunRecord, Path]:
    root = tmp_path_factory.mktemp("m1-full")
    revision = root / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(m1_atlas.WORKERS_ENV, raising=False)
        patch.setattr(m1_atlas, "MIN_SEGMENT_BARS", SMALL_FLOOR)  # a module scoped fixture cannot use `small_floor`
        record = runner.run_study(
            m1_atlas,
            STUDY,
            _config(export, pulls, ["4h", "1d"]),
            root / "out",
            revision_file=revision,
            now=lambda: FIXED_NOW,
        )
    return record, root / "out"


# 1. The plan.


def test_1_plan_over_all_timeframes_charges_52(
    export: Path, pulls: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, small_floor: None
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    context = _context(_config(export, pulls, ALL_TIMEFRAMES), tmp_path / "run")

    planned = m1_atlas.plan(context)

    runner.validate_plan(planned)
    expected = {"m1-atlas"}
    for timeframe in ALL_TIMEFRAMES:
        expected.add(f"m1-baseline-{timeframe}")
        for lag in (0, 1):
            expected.update(f"m1-d2-{n}-{timeframe}-lag{lag}" for n in (20, 55, 100))
            expected.update(f"m1-d4-{n}-{timeframe}-lag{lag}" for n in (20, 50, 200))
    by_id = {item.record_id: item for item in planned}
    assert len(planned) == 53
    assert set(by_id) == expected
    assert sum(item.configurations for item in planned) == 52
    kinds = [item.kind for item in planned]
    assert (kinds.count("descriptive"), kinds.count("trial"), kinds.count("control")) == (1, 48, 4)
    assert all(item.input == "price-ohlcv" and item.universe == "BTCUSDT,ETHUSDT" for item in planned)

    atlas_record = by_id["m1-atlas"]
    assert (atlas_record.horizon, atlas_record.target, atlas_record.configurations) == ("mixed", "direction", 0)
    assert atlas_record.span == (START_MS, END_MS)
    for timeframe, horizon in (("1h", "1h"), ("4h", "4h-8h"), ("1d", "1d"), ("1w", "ge-1w")):
        trial = by_id[f"m1-d4-50-{timeframe}-lag1"]
        control = by_id[f"m1-baseline-{timeframe}"]
        assert (trial.horizon, trial.kind, trial.target, trial.configurations) == (horizon, "trial", "direction", 1)
        assert (control.horizon, control.kind, control.target, control.configurations) == (
            horizon,
            "control",
            "control",
            1,
        )
    assert by_id["m1-baseline-1h"].span == (START_MS, END_MS)
    # The last complete perp week closes a day before the daily data ends.
    assert by_id["m1-baseline-1w"].span == (START_MS, END_MS - DAY_MS)

    cases = m1_atlas.causal_cases(context)
    assert [case.name for case in cases] == ["known_states-BTCUSDT-perp-4h", "vol_tercile-BTCUSDT-1h"]
    assert causality.check_all(cases, seed=context.seed) == 2


def test_1_the_tercile_case_has_values_and_survives_altered_prices() -> None:
    # A price near 0.5, so that the check's altered rows go below zero.
    frame = _hourly(7, 0.5, count=10_000)
    case = causality.CausalCase(name="tercile", build=m1_atlas._tercile_at_open, frame=frame)

    causality.check_causal(case)

    values = m1_atlas._tercile_at_open(frame)["volTercile"]
    assert values.iloc[:8760].isna().all()
    assert values.iloc[-1] in (1.0, 2.0, 3.0)


def test_1_a_coin_without_a_spot_pull_has_no_spot_era(export: Path, tmp_path: Path, small_floor: None) -> None:
    # The export keeps ETHUSDT's spot files: they are not read, so the coin has no spot era.
    no_spot = {"spot-1h": ("ETHUSDT",), "spot-1d": ("ETHUSDT",)}
    folders = _build_pulls(tmp_path / "pulls", without=no_spot)

    settings, data, inputs = _loaded(export, folders, tmp_path / "run", ALL_TIMEFRAMES)

    assert data["ETHUSDT"].spot_missing == frozenset(ALL_TIMEFRAMES)
    assert data["BTCUSDT"].spot_missing == frozenset()
    for timeframe, (spot_bars, perp_bars) in ERA_BARS.items():
        spot = data["BTCUSDT"].bars["spot"][timeframe]
        assert len(spot) == spot_bars
        assert len(data["BTCUSDT"].bars["perp"][timeframe]) == perp_bars
        assert len(data["ETHUSDT"].bars["spot"][timeframe]) == 0
        assert list(inputs[("spot", timeframe)].bars) == ["BTCUSDT"]
        assert list(inputs[("perp", timeframe)].bars) == SYMBOLS
        step = {"1h": HOUR_MS, "4h": FOUR_HOURS_MS, "1d": DAY_MS, "1w": 7 * DAY_MS}[timeframe]
        assert int(spot["openTime"].iloc[-1]) + step <= int(data["BTCUSDT"].bars["perp"][timeframe]["openTime"].iloc[0])
    table = m1_atlas._data_table(data, settings)
    section = m1_atlas._left_out_section(table)
    assert "- spot 4h ETHUSDT: left out (no spot file)" in section.splitlines()
    assert "- ETHUSDT 1d" in section.splitlines()
    header = m1_atlas._spot_header(table)
    assert header.startswith("Spot era dropped, so these spot rows hold fewer coins")
    assert "ETHUSDT 4h (no spot file)" in header
    assert "BTCUSDT" not in header
    assert m1_atlas._spot_header(table[table["symbol"] == "BTCUSDT"]).startswith("Spot era dropped for no coin")


# 2. Config refusals.


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("include_holdout_a", False),
        ("include_lockbox", False),
        ("seed", -1),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "sums"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}, {"id": "b", "path": "/b", "kind": "export"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "sums"}, {"id": "b", "path": "/b", "kind": "sums"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}, {"id": "b", "path": "/b", "kind": "file"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}, {"id": "a", "path": "/b", "kind": "sums"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}, {"path": "/b", "kind": "sums"}]),
        ("datasets", [{"id": "a", "path": "/a", "kind": "export"}, "sums"]),
        (
            "datasets",
            [
                {"id": "a", "path": "/a", "kind": "export"},
                {"id": "b", "path": "/b", "kind": "sums"},
                {"id": "c", "path": "/c", "kind": "sums"},
            ],
        ),
        ("symbols", []),
        ("symbols", ["BTCUSDT", "BTCUSDT"]),
        ("symbols", ["NOPEUSDT"]),
        ("timeframes", []),
        ("timeframes", "4h"),
        ("timeframes", ["4h", "4h"]),
        ("timeframes", ["2h"]),
        ("draws", 99),
        ("draws", 100.0),
        ("d3_draws_1h", -1),
        ("d3_draws_1h", 101),
        ("d3_draws_1h", True),
        ("nulls", ["joint-block-shuffle"]),
        ("nulls", ["joint-sign-flip"]),
        ("nulls", ["joint-sign-flip", "joint-block-shuffle"]),
        ("nulls", ["joint-block-shuffle", "joint-sign-flip", "joint-sign-flip"]),
        ("nulls", []),
        ("nulls", "joint-block-shuffle"),
    ],
)
def test_2_config_refusals(key: str, value: object) -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"])
    config[key] = value

    with pytest.raises(ValueError, match=key):
        m1_atlas.parse_config(config)


def test_2_missing_and_unknown_keys_are_refused() -> None:
    config = _config(Path("/p3c"), _paths_only(), ["1d", "4h"], d3_draws_1h=0)
    settings = m1_atlas.parse_config(config)
    assert settings.timeframes == ("4h", "1d")
    assert settings.first_timeframe == "1d"
    assert settings.nulls == tuple(NULLS)

    with pytest.raises(ValueError, match="unknown"):
        m1_atlas.parse_config({**config, "workers": 2})
    del config["draws"]
    with pytest.raises(ValueError, match="missing"):
        m1_atlas.parse_config(config)


def test_2_a_config_without_nulls_is_refused() -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"])
    del config["nulls"]

    with pytest.raises(ValueError, match="missing.*nulls"):
        m1_atlas.parse_config(config)


def test_2_the_refusal_of_the_nulls_names_the_clarification() -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"], nulls=["joint-block-shuffle"])

    with pytest.raises(ValueError, match="M1 runs both nulls"):
        m1_atlas.parse_config(config)


def test_2_worker_count_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    assert m1_atlas.worker_count() == 1
    monkeypatch.setenv(m1_atlas.WORKERS_ENV, "6")
    assert m1_atlas.worker_count() == 6
    for text in ("0", "-1", "two", "1.5", ""):
        monkeypatch.setenv(m1_atlas.WORKERS_ENV, text)
        with pytest.raises(ValueError, match=m1_atlas.WORKERS_ENV):
            m1_atlas.worker_count()


# 3. A full run through the real runner.


def test_3_full_run_logs_and_charges(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, out = full_run

    assert len(record.rows) == 27
    assert all(row["status"] == "ok" for row in record.rows)
    count = ledger_count(out, "2026-12")
    assert (count.configurations, count.trial_configurations, count.control_configurations) == (26, 24, 2)
    assert count.unfinished_run_ids == ()
    assert count.bad_lines == 0

    result = json.loads((record.run_dir / "result.json").read_text(encoding="utf-8"))
    assert {entry["path"] for entry in result["artifacts"]} == ARTIFACTS
    assert all((record.run_dir / name).is_file() for name in ARTIFACTS)

    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert MARK in report.splitlines()
    for heading in (
        "## Catalogue",
        "## Daily series and trades",
        "## BTCUSDT lateness at 1h and 1d",
        "## What this cannot show",
    ):
        assert heading in report
    assert "A p value over 26 rows and two eras" in report
    assert "Two nulls, 100 draws of each for every segment" in report
    # The fixture's export holds every pulled perp bar, identical: 80 days of hourly bars for each of two coins.
    assert (
        "Perp 1h bars from the pulls, summed over 2 coins: 3840 pulled, 3840 also in the export, 0 differ "
        "(the export's bar is used where the two differ)."
    ) in report.splitlines()
    assert (
        "- The sign surrogate keeps every bar's absolute return and gives each bar position one random sign "
        "shared by all coins. It removes drift, so a rule that is long most of the time in a rising market "
        "beats it by drift alone: read `pSign` of a rule line against `pSign` of the baseline line of the same "
        "timeframe and era."
    ) in report.splitlines()


def test_3_scored_records_hold_two_eras_with_their_nulls(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    records = pd.read_csv(record.run_dir / "records.csv").set_index(["recordId", "era"])
    assert len(records) == 52
    assert len(pd.read_csv(record.run_dir / "nulls.csv")) == 52 * 2 * 100

    for row in record.rows:
        if row["kind"] == "descriptive":
            assert row["figures"] == [] and row["cost"] is None
            continue
        assert "taker fee 5 bps" in row["cost"]
        assert "perp cost applied to spot prices, no funding, short side not tradable at the time" in row["notes"]
        assert [figure["label"] for figure in row["figures"]] == ["perp", "spot"]
        for figure in row["figures"]:
            assert (figure["nullDraws"], figure["nullName"]) == (100, "joint-block-shuffle")
            assert figure["observed"] == figure["net"]
            assert sum(year["n"] for year in figure["years"]) == figure["extra"]["bars"]
            table_row = records.loc[(row["recordId"], figure["label"])]
            assert table_row["observed"] == pytest.approx(figure["observed"], rel=1e-12, abs=1e-15)
            assert table_row["p"] == pytest.approx(figure["p"], rel=1e-12)
            assert figure["extra"]["pSign"] == pytest.approx(table_row["pSign"], rel=1e-12)
            assert figure["extra"]["nullsDisagree"] == float(table_row["nullsDisagree"])
        perp, spot = (figure["extra"] for figure in row["figures"])
        assert set(spot) == TRADE_KEYS | SIGN_KEYS
        assert set(perp) == TRADE_KEYS | FUNDING_KEYS | SIGN_KEYS
        assert perp["fundingCovered"] + perp["fundingUncovered"] == perp["trades"]
        assert perp["fundingUncoveredAtChange"] == 0.0

    by_id = {row["recordId"]: row for row in record.rows}
    assert by_id["m1-d2-20-4h-lag0"]["figures"][0]["extra"]["fundingCovered"] > 0


def test_3_tables_agree_with_the_catalogue(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    episodes = pq.read_table(record.run_dir / "catalogue.parquet").to_pandas()
    first_table = pd.read_csv(record.run_dir / "table1.csv")

    assert list(episodes.columns) == ["symbol", "timeframe", "era", *EPISODE_COLUMNS, "volTercile", "volSource"]
    assert len(episodes) > 0
    assert len(episodes) == first_table[first_table["symbol"] == "ALL"]["episodes"].sum()
    assert (episodes[episodes["era"] == "spot"]["tStart"] < PERP_START_MS).all()
    assert (episodes[episodes["era"] == "perp"]["tStart"] >= PERP_START_MS).all()
    # Under 365 days of hourly history, so no episode has a tercile.
    assert episodes["volTercile"].isna().all()

    usage = pd.read_csv(record.run_dir / "usage.csv")
    assert len(usage) == 8
    # Both coins have every bar, so no block is ever skipped.
    assert (usage["meanSkippedShare"] == 0.0).all()
    band = pd.read_csv(record.run_dir / "table4.csv")
    assert (band[(band["definition"] == "D3_0") & (band["feature"] == "count")]["draws"] == 100).all()
    shares = pd.read_csv(record.run_dir / "table4_share.csv")
    assert shares["outside"].sum() == band["outside"].sum()

    data_table = pd.read_csv(record.run_dir / "data.csv")
    for era, position in (("spot", 0), ("perp", 1)):
        for timeframe in ("1h", "4h", "1d"):
            chosen = data_table[(data_table["era"] == era) & (data_table["timeframe"] == timeframe)]
            assert chosen["bars"].tolist() == [ERA_BARS[timeframe][position]] * 2


def test_3_table4_and_the_nulls_file_hold_both_nulls(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    band = pd.read_csv(record.run_dir / "table4.csv")
    shares = pd.read_csv(record.run_dir / "table4_share.csv")
    nulls = pd.read_csv(record.run_dir / "nulls.csv")

    for frame in (band, shares, nulls):
        assert set(frame["null"]) == set(NULLS)
    # The same rows once per null, with the same real figure and each null's own band.
    assert band.groupby("null").size().nunique() == 1
    keys = ["era", "timeframe", "symbol", "definition", "feature"]
    first, second = (band[band["null"] == null].reset_index(drop=True) for null in NULLS)
    pd.testing.assert_frame_equal(first[keys], second[keys])
    pd.testing.assert_series_equal(first["real"], second["real"])
    assert not np.allclose(first["high"], second["high"], equal_nan=True)
    assert (band["draws"].dropna() <= 100).all()
    assert shares.groupby("null").size().tolist() == [4, 4]
    assert nulls.groupby("null").size().tolist() == [52 * 100, 52 * 100]

    # The random-walk share check is made on each null's own rows.
    for row in shares.itertuples(index=False):
        of_null = band[(band["null"] == row.null) & (band["era"] == row.era) & (band["timeframe"] == row.timeframe)]
        compared = of_null["distance"].notna()
        assert row.rows == int(compared.sum())
        assert row.outside == int(of_null.loc[compared, "outside"].sum())
        consistent, p = outside_share_consistent(int(row.outside), int(row.rows))
        assert row.consistent == consistent
        assert row.p == pytest.approx(p, rel=1e-9)


def test_3_records_carry_the_second_null_beside_the_tested_one(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    records = pd.read_csv(record.run_dir / "records.csv", float_precision="round_trip")
    nulls = pd.read_csv(record.run_dir / "nulls.csv", float_precision="round_trip")
    columns = list(records.columns)
    draws = {
        key: group["netPerBar"].to_numpy(dtype=np.float64) for key, group in nulls.groupby(["recordId", "era", "null"])
    }

    assert columns.index("pSign") == columns.index("p") + 1
    assert columns.index("nullsDisagree") == columns.index("p") + 2
    for row in records.itertuples(index=False):
        shuffle = draws[(row.recordId, row.era, NULLS[0])]
        sign = draws[(row.recordId, row.era, NULLS[1])]
        assert len(shuffle) == len(sign) == row.nullDraws == 100
        assert row.p == pytest.approx(r4_stats.p_value(row.observed, shuffle), rel=1e-12)
        assert row.pSign == pytest.approx(r4_stats.p_value(row.observed, sign), rel=1e-12)
        assert bool(row.nullsDisagree) == ((row.p <= 0.05) != (row.pSign <= 0.05))
    assert records["nullsDisagree"].dtype == bool
    assert not np.array_equal(records["p"].to_numpy(), records["pSign"].to_numpy())


# 4. A hand check of one record.


@pytest.mark.parametrize("era", ["perp", "spot"])
def test_4_observed_net_per_bar_recomputes_from_the_bars(full_run: tuple[runner.RunRecord, Path], era: str) -> None:
    record, _ = full_run
    row = next(row for row in record.rows if row["recordId"] == "m1-d2-20-4h-lag0")
    figure = next(figure for figure in row["figures"] if figure["label"] == era)

    frames: list[pd.DataFrame] = []
    trade_count = 0
    net_of_trades = 0.0
    for symbol in SYMBOLS:
        # The 4h bars are the aggregate of the series' own 1h bars, built here and not read from a folder.
        spot_hourly, perp_hourly = _series(symbol)
        bars = resample(perp_hourly if era == "perp" else spot_hourly, "1h", "4h")[0]
        if era == "spot":
            bars = bars[bars["openTime"] + FOUR_HOURS_MS <= PERP_START_MS].reset_index(drop=True)
        episodes = channel_breakout(bars, FOUR_HOURS_MS, 20)
        trades, _ = rule_trades(episodes, bars, FOUR_HOURS_MS, delay=0, mark_open_at_end=True)
        cost = cost_per_side(symbol, None, fee=BINANCE_FUTURES_TAKER_FEE, tail_bps=None)
        frames.append(bar_returns(trades, bars, cost))
        trade_count += len(trades)
        net_of_trades += float((trades["gross"] - 2.0 * cost).sum())
    pooled = pooled_per_bar(frames)

    assert trade_count > 0
    assert figure["extra"]["trades"] == trade_count
    assert figure["observed"] == pytest.approx(pooled["net"], rel=1e-12, abs=1e-15)
    assert figure["gross"] == pytest.approx(pooled["gross"], rel=1e-12, abs=1e-15)
    # The same figure from the trades alone: their net returns spread over every bar of the segment.
    assert figure["observed"] == pytest.approx(net_of_trades / pooled["bars"], rel=1e-9, abs=1e-12)


# 4b. The daily series and the trades of the real bars.

LINE = "m1-d2-20-4h-lag0"


def _hand_bars(symbol: str, era: str, timeframe: str) -> pd.DataFrame:
    """One coin's bars of an era, built from the series' own 1h bars and not read from a folder."""
    spot_hourly, perp_hourly = _series(symbol)
    bars = resample(perp_hourly if era == "perp" else spot_hourly, "1h", timeframe)[0]
    if era == "spot":
        bars = bars[bars["openTime"] + INTERVAL_MS[timeframe] <= PERP_START_MS].reset_index(drop=True)
    return bars


def _hand_trades(symbol: str, era: str) -> tuple[pd.DataFrame, pd.DataFrame, float]:
    """The trades of LINE on one coin, its bars and its cost per side, in the order of the stored rows."""
    bars = _hand_bars(symbol, era, "4h")
    trades, _ = rule_trades(
        channel_breakout(bars, FOUR_HOURS_MS, 20), bars, FOUR_HOURS_MS, delay=0, mark_open_at_end=True
    )
    order = np.argsort(trades["entryTime"].to_numpy(), kind="stable")
    cost = cost_per_side(symbol, None, fee=BINANCE_FUTURES_TAKER_FEE, tail_bps=None)
    return trades.iloc[order].reset_index(drop=True), bars, cost


def _series_files(run_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    return (
        pq.read_table(run_dir / "daily.parquet").to_pandas(),
        pq.read_table(run_dir / "trades.parquet").to_pandas(),
    )


def test_4_the_two_series_files_hold_their_columns_types_and_order(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    daily, trades = _series_files(record.run_dir)
    for name, columns in (("daily.parquet", DAILY_COLUMNS), ("trades.parquet", TRADES_COLUMNS)):
        table = pq.read_table(record.run_dir / name)
        assert table.schema.names == list(columns)
        assert {field.name: str(field.type) for field in table.schema} == columns
        assert table.schema.metadata[b"mark"] == MARK.encode("utf-8")

    keys = ["recordId", "era", "symbol", "day"]
    assert len(daily) > 0
    assert not daily.duplicated(keys).any()
    assert daily[keys].equals(daily.sort_values(keys, kind="stable")[keys])
    assert set(daily["recordId"]) == {row["recordId"] for row in record.rows if row["recordId"] != "m1-atlas"}
    assert (daily["bars"] >= 1).all()
    assert np.array_equal(daily["day"].to_numpy() % DAY_MS, np.zeros(len(daily), dtype=np.int64))

    keys = ["recordId", "era", "symbol", "entryTime"]
    assert len(trades) > 0
    assert trades[keys].equals(trades.sort_values(keys, kind="stable")[keys])

    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    for name, frame in (("daily.parquet", daily), ("trades.parquet", trades)):
        assert f"{name} holds {len(frame)} rows." in report
        path = record.run_dir / name
        assert f"| {name} | {r4_data.sha256_file(path)} | {path.stat().st_size} |" in report.splitlines()
    assert (
        "The daily series and the trades are the run's own returns, written so that no later reading needs a "
        "second charged run. No figure is tested on them here."
    ) in report


def test_4_the_daily_net_over_the_bars_is_the_reported_net_per_bar_of_every_line_and_segment(
    full_run: tuple[runner.RunRecord, Path],
) -> None:
    record, _ = full_run
    daily, _ = _series_files(record.run_dir)
    sums = daily.groupby(["recordId", "era"])[["net", "bars"]].sum()

    checked = 0
    for row in record.rows:
        for figure in row.get("figures", []):
            of_line = sums.loc[(row["recordId"], figure["label"])]
            assert of_line["net"] / of_line["bars"] == pytest.approx(figure["observed"], rel=1e-9, abs=1e-15)
            assert of_line["bars"] == figure["extra"]["bars"]
            checked += 1
    assert checked == len(sums) == 52


@pytest.mark.parametrize("era", ["perp", "spot"])
def test_4_the_daily_rows_of_one_coin_recompute_from_its_bars(
    full_run: tuple[runner.RunRecord, Path], era: str
) -> None:
    record, _ = full_run
    daily, _ = _series_files(record.run_dir)
    trades, bars, cost = _hand_trades("BTCUSDT", era)
    returns = bar_returns(trades, bars, cost)
    expected = (
        returns.assign(day=returns["openTime"] // DAY_MS * DAY_MS)
        .groupby("day")
        .agg(
            bars=("openTime", "size"),
            gross=("gross", "sum"),
            cost=("cost", "sum"),
            longNet=("longNet", "sum"),
            shortNet=("shortNet", "sum"),
        )
    )
    expected["net"] = expected["gross"] - expected["cost"]
    stored = daily[(daily["recordId"] == LINE) & (daily["era"] == era) & (daily["symbol"] == "BTCUSDT")]

    assert len(trades) > 0
    assert (stored["timeframe"] == "4h").all()
    assert stored["day"].tolist() == expected.index.tolist()
    assert stored["bars"].tolist() == expected["bars"].tolist()
    assert int(stored["bars"].sum()) == len(bars)
    for name in ("gross", "cost", "net", "longNet", "shortNet"):
        np.testing.assert_allclose(stored[name].to_numpy(), expected[name].to_numpy(), rtol=1e-9, atol=1e-15)


def test_4_the_trades_file_holds_every_trade_with_its_net_and_funding(
    full_run: tuple[runner.RunRecord, Path], export: Path, pulls: dict[str, Path], tmp_path: Path, small_floor: None
) -> None:
    record, _ = full_run
    _, trades = _series_files(record.run_dir)
    table = pq.read_table(record.run_dir / "trades.parquet")
    counts = trades.groupby(["recordId", "era"]).size()
    for row in record.rows:
        for figure in row.get("figures", []):
            of_line = trades[(trades["recordId"] == row["recordId"]) & (trades["era"] == figure["label"])]
            assert counts.get((row["recordId"], figure["label"]), 0) == figure["extra"]["trades"]
            if figure["label"] == "perp":
                assert figure["extra"]["fundingCovered"] == int(of_line["covered"].sum())
                assert figure["extra"]["fundingUncovered"] == int((~of_line["covered"].astype(bool)).sum())
                assert figure["extra"]["fundingUncoveredAtChange"] == int(
                    (~of_line["covered"].astype(bool) & of_line["atIntervalChange"].astype(bool)).sum()
                )

    # Spot trades carry no funding at all, in the file as arrow nulls. A perp trade has all three columns set.
    spot = trades["era"] == "spot"
    assert spot.sum() > 0 and (~spot).sum() > 0
    for name in FUNDING_TRADE_COLUMNS:
        assert table.column(name).null_count == spot.sum()
    perp = trades[~spot]
    assert perp["covered"].notna().all() and perp["atIntervalChange"].notna().all()
    assert perp["fundingPaid"].notna().tolist() == perp["covered"].astype(bool).tolist()

    _, data, _ = _loaded(export, pulls, tmp_path / "run", ["4h", "1d"])
    for era in ("perp", "spot"):
        expected, _, cost = _hand_trades("BTCUSDT", era)
        stored = trades[
            (trades["recordId"] == LINE) & (trades["era"] == era) & (trades["symbol"] == "BTCUSDT")
        ].reset_index(drop=True)
        assert len(expected) > 0
        assert (stored["timeframe"] == "4h").all()
        pd.testing.assert_frame_equal(stored[list(expected.columns)], expected)
        np.testing.assert_array_equal(stored["net"].to_numpy(), net_of_cost(expected, cost))
        if era == "perp":
            funded = trade_funding(expected, data["BTCUSDT"].funding)
            # The whole column is object because of its spot nulls, so the perp rows are cast back to bool.
            held = stored[list(funded.columns)].astype({"covered": bool, "atIntervalChange": bool})
            pd.testing.assert_frame_equal(held, funded)
            assert list(funded.columns) == list(FUNDING_TRADE_COLUMNS)


def test_4_the_files_hold_the_real_bars_and_no_surrogate_draw(
    full_run: tuple[runner.RunRecord, Path], export: Path, pulls: dict[str, Path], tmp_path: Path, small_floor: None
) -> None:
    record, _ = full_run
    daily, _ = _series_files(record.run_dir)
    _, _, inputs = _loaded(export, pulls, tmp_path / "run", ["4h", "1d"])
    expected = {
        (rule.record_id(timeframe), era, symbol, int(day))
        for (era, timeframe), segment in inputs.items()
        for rule in m1_atlas.RULES
        for symbol, frame in segment.bars.items()
        for day in (frame["openTime"] // DAY_MS * DAY_MS).unique()
    }
    keys = list(zip(daily["recordId"], daily["era"], daily["symbol"], daily["day"].astype(int), strict=True))

    assert len(keys) == len(expected)
    assert set(keys) == expected


def test_4_the_check_refuses_a_daily_series_that_does_not_add_up(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run
    daily, _ = _series_files(record.run_dir)
    records = pd.read_csv(record.run_dir / "records.csv")
    m1_atlas._check_daily(daily, records)

    changed_net = daily.copy()
    changed_net.loc[0, "net"] += 1e-3
    with pytest.raises(ValueError, match="net per bar"):
        m1_atlas._check_daily(changed_net, records)

    changed_bars = daily.copy()
    changed_bars.loc[0, "bars"] += 1
    with pytest.raises(ValueError, match="bars"):
        m1_atlas._check_daily(changed_bars, records)

    lost_line = daily[daily["recordId"] != LINE]
    with pytest.raises(ValueError, match="disagree"):
        m1_atlas._check_daily(lost_line, records)


def test_4_time_and_preflight_write_no_series_file(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1d"])), encoding="utf-8")
    working = tmp_path / "cwd"
    working.mkdir()
    monkeypatch.chdir(working)

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0
    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0
    capsys.readouterr()

    assert not [path for path in tmp_path.rglob("*") if path.suffix == ".parquet"]
    assert list(working.iterdir()) == []


# 5. Determinism, and surrogate draws.


def _direct_run(config: dict[str, Any], run_dir: Path) -> tuple[dict, dict[str, bytes], pd.DataFrame, list[str]]:
    context = _context(config, run_dir)
    planned = m1_atlas.plan(context)
    output = m1_atlas.run(context, planned)
    runner.validate_results(planned, output.results)
    nulls = {
        (result.record_id, segment.label): np.asarray(segment.null_draws)
        for result in output.results
        for segment in result.segments
    }
    # The two series files are compared byte for byte, the catalogue below as a frame.
    kept = (m1_atlas.DAILY_FILE, m1_atlas.TRADES_FILE)
    files = {name: (run_dir / name).read_bytes() for name in output.artifacts if name.endswith(".csv") or name in kept}
    return nulls, files, pq.read_table(run_dir / "catalogue.parquet").to_pandas(), output.sections


def _null_rows(files: dict[str, bytes], null: str) -> pd.DataFrame:
    """The rows of one null in a run's nulls.csv."""
    frame = pd.read_csv(io.BytesIO(files["nulls.csv"]))
    return frame[frame["null"] == null].reset_index(drop=True)


def test_5_same_config_same_draws_for_any_number_of_workers(
    export: Path, pulls: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, small_floor: None
) -> None:
    config = _config(export, pulls, ["1d"], symbols=["BTCUSDT"])
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    first = _direct_run(config, tmp_path / "first")
    again = _direct_run(config, tmp_path / "again")
    monkeypatch.setenv(m1_atlas.WORKERS_ENV, "2")
    parallel = _direct_run(config, tmp_path / "parallel")

    assert np.unique(first[0][("m1-baseline-1d", "perp")]).size > 1
    assert set(_null_rows(first[1], NULLS[1])["null"]) == {NULLS[1]}
    assert _null_rows(first[1], NULLS[1])["netPerBar"].nunique() > 1
    for other in (again, parallel):
        for null in NULLS:
            pd.testing.assert_frame_equal(_null_rows(other[1], null), _null_rows(first[1], null))
        assert other[0].keys() == first[0].keys()
        for key, draws in first[0].items():
            np.testing.assert_array_equal(other[0][key], draws)
        assert other[1] == first[1]
        pd.testing.assert_frame_equal(other[2], first[2])
        assert other[3] == first[3]


def test_5_a_draw_without_d3_holds_no_d3_row(export: Path, pulls: dict[str, Path], tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, pulls, tmp_path / "run", ["1h"], d3_draws_1h=10)
    assert m1_atlas.include_d3("1h", 9, settings)
    assert not m1_atlas.include_d3("1h", 10, settings)
    assert m1_atlas.include_d3("4h", 99, settings)

    with_d3 = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "1h", 0, True))
    without = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "1h", 0, False))

    assert len(with_d3.nets) == 13
    assert without.nets == with_d3.nets
    assert "D3_0" in set(with_d3.shapes["definition"])
    assert "D3_0" not in set(without.shapes["definition"])
    pd.testing.assert_frame_equal(
        with_d3.shapes[with_d3.shapes["definition"] != "D3_0"].reset_index(drop=True), without.shapes
    )
    assert without.d3_seconds == 0.0
    band = against_band(with_d3.shapes, [with_d3.shapes, without.shapes])
    counts = band[band["feature"] == "count"]
    assert (counts[counts["definition"] == "D3_0"]["draws"] == 1).all()
    assert (counts[counts["definition"] == "D2_20"]["draws"] == 2).all()


def test_5_eras_and_draws_use_their_own_random_numbers(export: Path, pulls: dict[str, Path], tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, pulls, tmp_path / "run", ["4h"])

    first = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 0, True))
    second = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 1, True))
    other_seed = m1_atlas.surrogate_draw(inputs, settings.seed + 1, m1_atlas.DrawTask("perp", "4h", 0, True))

    assert first.nets != second.nets
    assert first.nets != other_seed.nets


def test_5_each_null_has_its_own_seed_and_the_block_shuffle_seed_is_unchanged(
    export: Path, pulls: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _, inputs = _loaded(export, pulls, tmp_path / "run", ["4h"])
    states: dict[str, dict[str, Any]] = {}

    def spy(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any) -> Any:
            states[name] = args[-1].bit_generator.state
            return real(*args)

        return wrapper

    monkeypatch.setattr(m1_atlas, "joint_surrogates", spy("shuffle", m1_atlas.joint_surrogates))
    monkeypatch.setattr(m1_atlas, "joint_sign_surrogates", spy("sign", m1_atlas.joint_sign_surrogates))

    shuffle = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 3, True))
    sign = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 3, True, NULLS[1]))

    # Era code 0 (perp), timeframe code 1 (4h), draw 3. The sign draw adds a fifth number.
    assert states["shuffle"] == np.random.default_rng([settings.seed, 0, 1, 3]).bit_generator.state
    assert states["sign"] == np.random.default_rng([settings.seed, 0, 1, 3, 1]).bit_generator.state
    assert shuffle.skipped == {symbol: 0.0 for symbol in SYMBOLS}
    assert sign.skipped == {}
    assert shuffle.nets != sign.nets
    assert set(shuffle.nets) == set(sign.nets)
    assert set(sign.shapes["definition"]) == set(shuffle.shapes["definition"])


def test_5_an_unknown_null_is_refused(export: Path, pulls: dict[str, Path], tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, pulls, tmp_path / "run", ["4h"])

    with pytest.raises(ValueError, match="unknown null"):
        m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 0, True, "joint-nothing"))


def test_5_the_draws_come_back_by_null_era_and_timeframe(
    export: Path, pulls: dict[str, Path], tmp_path: Path, small_floor: None
) -> None:
    settings, _, inputs = _loaded(export, pulls, tmp_path / "run", ["1d"], symbols=["BTCUSDT"])

    outcomes = m1_atlas._run_draws(inputs, settings, 1)

    assert list(outcomes) == [(null, era, "1d") for null in NULLS for era in ("perp", "spot")]
    assert all(len(draws) == 100 for draws in outcomes.values())
    assert all(draw.skipped == {} for draw in outcomes[(NULLS[1], "perp", "1d")])
    assert all(set(draw.skipped) == {"BTCUSDT"} for draw in outcomes[(NULLS[0], "perp", "1d")])


def test_5_weekly_segments_without_episodes_still_make_the_tables(
    export: Path, pulls: dict[str, Path], tmp_path: Path, small_floor: None
) -> None:
    settings, data, inputs = _loaded(export, pulls, tmp_path / "run", ["1w"])

    tables = m1_atlas._describe(data, inputs, True)
    outcomes = {
        (null, *key): [m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask(*key, 0, True, null))]
        for null in NULLS
        for key in inputs
    }
    band, shares, usage = m1_atlas._against_chance(tables["catalogue"], inputs, outcomes)

    # Eleven weekly bars at most are too few for any definition.
    assert len(tables["catalogue"]) == 0
    # Both eras, 13 definition columns, each pooled and per coin.
    assert len(tables["table1"]) == 2 * 13 * 3
    assert (tables["table1"]["episodes"] == 0).all()
    # One row per era and null, the two nulls of a segment next to each other.
    assert shares["era"].tolist() == ["perp", "perp", "spot", "spot"]
    assert shares["null"].tolist() == NULLS * 2
    assert len(usage) == 4
    assert set(band["era"]) == {"perp", "spot"}
    assert set(band["null"]) == set(NULLS)


# 6. The timing tool.


def _files(*roots: Path) -> set[Path]:
    return {path for root in roots for path in root.rglob("*")}


def test_6_timing_tool_prints_one_line_per_segment_and_writes_nothing(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1h", "1d"], d3_draws_1h=10)), encoding="utf-8")
    working = tmp_path / "cwd"
    working.mkdir()
    monkeypatch.chdir(working)
    before = _files(tmp_path, export, *pulls.values())

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0

    lines = capsys.readouterr().out.splitlines()
    # One line per coin and perp series come first, then the segment lines and the total.
    segments = lines[2 * len(SYMBOLS) : -1]
    assert [line.split(":")[0] for line in segments] == ["perp 1h", "perp 1d", "spot 1h", "spot 1d"]
    assert segments[0].endswith("D3 in 10") and segments[1].endswith("D3 in 100")
    assert all(f"{null} one draw " in line for line in segments for null in NULLS)
    assert lines[-1].startswith("total: ") and "hours" in lines[-1]
    assert _files(tmp_path, export, *pulls.values()) == before


def test_6_timing_tool_exits_2_for_a_bad_config(
    export: Path, pulls: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1d"], draws=5)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 2
    assert capsys.readouterr().err.startswith("bad config: ")
    assert m1_atlas.main(["time", "--config", str(tmp_path / "absent.json")]) == 2


def test_6_timing_tool_exits_0_on_the_pulled_funding(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1d"], draws=100)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines()[-1].startswith("total: ")
    data = m1_atlas.load_market(
        _context(_config(export, pulls, ["1d"]), tmp_path / "run"),
        m1_atlas.parse_config(_config(export, pulls, ["1d"])),
    )
    for coin in data.values():
        assert list(coin.funding.columns) == ["time", "rate", "intervalHours"]
        assert list(coin.funding.index) == list(range(len(coin.funding)))
        assert len(coin.funding) == (TOTAL_DAYS - SPOT_ONLY_DAYS) * 3
        # The pull keeps the archive's millisecond past the hour, the rounding is the funding measure's.
        assert (coin.funding["time"] % HOUR_MS == 1).all()


@pytest.mark.parametrize("empty", [(), ("ETHUSDT",)])
def test_6_a_coin_without_funding_in_the_pull_exits_2_and_is_named(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    empty: tuple[str, ...],
) -> None:
    # Without ETHUSDT in the pull at all, or with an ETHUSDT file that holds only the header.
    pull = _build_funding_pull(
        tmp_path / "funding", symbols=("BTCUSDT", "ETHUSDT") if empty else ("BTCUSDT",), empty=empty
    )
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps(_config(export, {**pulls, "um-funding": pull}, ["1d"], draws=100)), encoding="utf-8"
    )

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("bad config: ETHUSDT: no funding rows in the pull ")
    assert str(pull) in lines[0]


# 8. The bars come from the pulls, the export's repaired bars win.

# Hours of the repaired scenario, counted from the first perp bar.
VOLUME_HOUR = PERP_START_MS + 100 * HOUR_MS  # BTCUSDT: the export's volume is twice the pulled volume
TINY_HOUR = PERP_START_MS + 200 * HOUR_MS  # ETHUSDT: the export's close is 1e-12 (relative) off, not a difference
PERP_HOURS = (TOTAL_DAYS - SPOT_ONLY_DAYS) * 24
BAR_COLUMN_LIST = list(BAR_COLUMNS)


def _repaired_perp() -> dict[str, pd.DataFrame]:
    """The export's perp bars: the pulled ones, but for the volume of BTCUSDT at VOLUME_HOUR and a tiny change."""
    btc = _series("BTCUSDT")[1]
    btc.loc[btc["openTime"] == VOLUME_HOUR, "volume"] *= 2.0
    eth = _series("ETHUSDT")[1]
    eth.loc[eth["openTime"] == TINY_HOUR, "close"] *= 1.0 + 1e-12
    return {"BTCUSDT": btc, "ETHUSDT": eth}


@pytest.fixture(scope="module")
def repaired(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Path]]:
    """An export that differs from the pulled perp bars at two hours, and the (unchanged) pulls."""
    export_dir = _build_export(tmp_path_factory.mktemp("m1-repaired-export"), perp=_repaired_perp())
    return export_dir, _build_pulls(tmp_path_factory.mktemp("m1-repaired-pulls"))


def test_8_an_export_bar_wins_and_the_counts_say_so(repaired: tuple[Path, dict[str, Path]], tmp_path: Path) -> None:
    export_dir, folders = repaired

    _, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["1d"])

    btc, eth = data["BTCUSDT"], data["ETHUSDT"]
    expected_1h = _repaired_perp()["BTCUSDT"]
    pd.testing.assert_frame_equal(btc.bars["perp"]["1h"], expected_1h[BAR_COLUMN_LIST])
    # Only the one row is not the pulled row: every other row equals the pulled series' row.
    pulled_1h = _series("BTCUSDT")[1]
    changed = (btc.bars["perp"]["1h"][BAR_COLUMN_LIST] != pulled_1h[BAR_COLUMN_LIST]).any(axis=1)
    assert changed.sum() == 1
    row = btc.bars["perp"]["1h"][btc.bars["perp"]["1h"]["openTime"] == VOLUME_HOUR].iloc[0]
    assert row["volume"] == 2.0 * float(pulled_1h[pulled_1h["openTime"] == VOLUME_HOUR]["volume"].iloc[0])
    # The 1d bar of that day is the export's 1d bar, which is the aggregate of the export's own hours.
    pd.testing.assert_frame_equal(btc.bars["perp"]["1d"], resample(expected_1h, "1h", "1d")[0][BAR_COLUMN_LIST])

    assert btc.overlay == {
        "1h": m1_atlas.OverlayCounts(pulled=PERP_HOURS, replaced=PERP_HOURS, differ=1),
        "1d": m1_atlas.OverlayCounts(pulled=PERP_HOURS // 24, replaced=PERP_HOURS // 24, differ=1),
    }
    # A change under the relative tolerance of 1e-9 replaces the bar but is not a difference.
    assert eth.overlay == {
        "1h": m1_atlas.OverlayCounts(pulled=PERP_HOURS, replaced=PERP_HOURS, differ=0),
        "1d": m1_atlas.OverlayCounts(pulled=PERP_HOURS // 24, replaced=PERP_HOURS // 24, differ=0),
    }
    eth_1h = eth.bars["perp"]["1h"]
    tiny = eth_1h[eth_1h["openTime"] == TINY_HOUR]["close"].iloc[0]
    assert tiny == _repaired_perp()["ETHUSDT"].loc[200, "close"]
    assert tiny != _series("ETHUSDT")[1].loc[200, "close"]


def test_8_rows_only_in_the_pulls_and_only_in_the_export_are_both_kept(tmp_path: Path) -> None:
    perp = {symbol: _series(symbol)[1] for symbol in SYMBOLS}
    # Days 40 to 110 are pulled and days 60 to 120 are exported: the pulls alone hold 20 days, the export 10.
    start, middle = PERP_START_MS + 20 * DAY_MS, PERP_START_MS + 70 * DAY_MS
    pulled = {symbol: frame[frame["openTime"] < middle].reset_index(drop=True) for symbol, frame in perp.items()}
    exported = {symbol: frame[frame["openTime"] >= start].reset_index(drop=True) for symbol, frame in perp.items()}
    export_dir = _build_export(tmp_path / "export", perp=exported)
    folders = _build_pulls(tmp_path / "pulls", perp=pulled)

    _, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["4h"])

    for symbol in SYMBOLS:
        bars = data[symbol].bars["perp"]
        pd.testing.assert_frame_equal(bars["1h"], perp[symbol][BAR_COLUMN_LIST])
        pd.testing.assert_frame_equal(bars["1d"], resample(perp[symbol], "1h", "1d")[0][BAR_COLUMN_LIST])
        assert bars["1h"]["openTime"].is_monotonic_increasing and bars["1h"]["openTime"].is_unique
        assert data[symbol].overlay["1h"] == m1_atlas.OverlayCounts(
            pulled=len(pulled[symbol]), replaced=50 * 24, differ=0
        )
        assert data[symbol].overlay["1d"] == m1_atlas.OverlayCounts(pulled=70, replaced=50, differ=0)
        assert str(bars["1h"]["openTime"].dtype) == "int64"


def test_8_a_perp_coin_without_a_pull_exits_2_and_is_named(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for dataset, interval in (("um-1h", "1h"), ("um-1d", "1d")):
        folders = _build_pulls(tmp_path / dataset, without={dataset: ("ETHUSDT",)})
        config_file = tmp_path / f"{dataset}.json"
        config_file.write_text(json.dumps(_config(export, folders, ["1d"], draws=100)), encoding="utf-8")

        assert m1_atlas.main(["time", "--config", str(config_file)]) == 2

        lines = capsys.readouterr().err.splitlines()
        assert len(lines) == 1
        assert lines[0].startswith(f"bad config: ETHUSDT: no perp {interval} bars in the pull ")
        assert str(folders[dataset]) in lines[0]


def test_8_a_folder_with_the_wrong_dataset_is_refused_and_named(
    export: Path, pulls: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wrong = {**pulls, "um-1h": pulls["spot-1h"]}
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, wrong, ["1d"], draws=100)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("bad config: ")
    assert str(pulls["spot-1h"]) in lines[0] and "'spot-1h'" in lines[0] and "'um-1h'" in lines[0]


DATASET_REFUSALS = {
    "a pull is missing": lambda ds: [e for e in ds if e["id"] != "um-funding"],
    "a spot pull is missing": lambda ds: [e for e in ds if e["id"] != "spot-1d"],
    "the export is missing": lambda ds: [e for e in ds if e["kind"] != "export"],
    "a wrong id": lambda ds: [{**e, "id": "um-1hh"} if e["id"] == "um-1h" else e for e in ds],
    "a duplicate id": lambda ds: [{**e, "id": "um-1h"} if e["id"] == "um-1d" else e for e in ds],
    "the export has a pull's id": lambda ds: [{**e, "id": "um-1h"} if e["kind"] == "export" else e for e in ds],
    "two exports": lambda ds: [{**e, "kind": "export"} if e["id"] == "spot-1d" else e for e in ds],
    "a pull of another kind": lambda ds: [{**e, "kind": "file"} if e["id"] == "spot-1h" else e for e in ds],
    "an extra dataset": lambda ds: [*ds, {"id": "extra", "path": "/extra", "kind": "sums"}],
}


@pytest.mark.parametrize("mutate", DATASET_REFUSALS.values(), ids=DATASET_REFUSALS.keys())
def test_8_a_config_without_exactly_the_six_datasets_is_refused(mutate: Callable[[list[dict[str, Any]]], Any]) -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"])
    assert m1_atlas.parse_config(config).funding_dataset_id == "um-funding"
    config["datasets"] = mutate(config["datasets"])

    with pytest.raises(ValueError, match=r"config\['datasets'\] must hold exactly 6 datasets") as raised:
        m1_atlas.parse_config(config)
    assert "um-funding" in str(raised.value) and "spot-1d" in str(raised.value)


def test_8_the_directories_are_the_export_and_the_five_pulls(export: Path, pulls: dict[str, Path]) -> None:
    config = _config(export, pulls, ["4h"])

    assert m1_atlas.data_directories(config) == m1_atlas.Directories(
        export=str(export),
        funding=str(pulls["um-funding"]),
        perp_1h=str(pulls["um-1h"]),
        perp_1d=str(pulls["um-1d"]),
        spot_1h=str(pulls["spot-1h"]),
        spot_1d=str(pulls["spot-1d"]),
    )
    hash(m1_atlas.data_directories(config))


def test_8_the_4h_bars_are_the_aggregate_of_the_1h_bars_and_a_gap_drops_its_bucket(tmp_path: Path) -> None:
    gap = PERP_START_MS + 50 * HOUR_MS  # the third hour of a 4h bucket
    bucket = gap - gap % FOUR_HOURS_MS
    perp = {}
    for symbol in SYMBOLS:
        frame = _series(symbol)[1]
        perp[symbol] = frame[frame["openTime"] != gap].reset_index(drop=True) if symbol == "BTCUSDT" else frame
    repaired_btc = perp["BTCUSDT"].copy()
    repaired_btc.loc[repaired_btc["openTime"] == PERP_START_MS + 7 * HOUR_MS, "volume"] *= 3.0
    # Both sources lack the hour, so the overlay cannot fill it. The export also repairs one volume.
    export_dir = _build_export(tmp_path / "export", perp={**perp, "BTCUSDT": repaired_btc})
    folders = _build_pulls(tmp_path / "pulls", perp=perp)

    _, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["4h"])

    btc = data["BTCUSDT"].bars
    hourly = btc["perp"]["1h"]
    assert len(hourly) == PERP_HOURS - 1
    pd.testing.assert_frame_equal(hourly, repaired_btc[BAR_COLUMN_LIST])
    four_hour = btc["perp"]["4h"]
    pd.testing.assert_frame_equal(four_hour, resample(hourly, "1h", "4h")[0][BAR_COLUMN_LIST])
    assert len(four_hour) == PERP_HOURS // 4 - 1
    assert bucket not in set(four_hour["openTime"])
    # The repaired hour is inside the second bucket of the perp era.
    second = four_hour[four_hour["openTime"] == PERP_START_MS + FOUR_HOURS_MS].iloc[0]
    assert second["volume"] == pytest.approx(hourly["volume"].iloc[4:8].sum(), rel=1e-12)
    # The other coin has every hour.
    assert len(data["ETHUSDT"].bars["perp"]["4h"]) == PERP_HOURS // 4
    # Spot 4h bars are the aggregate of the pulled spot 1h bars, up to the first perp 4h bar.
    spot_hourly = _series("BTCUSDT")[0]
    expected_spot = resample(spot_hourly, "1h", "4h")[0]
    expected_spot = expected_spot[expected_spot["openTime"] + FOUR_HOURS_MS <= int(four_hour["openTime"].iloc[0])]
    pd.testing.assert_frame_equal(btc["spot"]["4h"], expected_spot.reset_index(drop=True)[BAR_COLUMN_LIST])


def test_8_the_spot_era_ends_at_the_first_perp_bar_of_the_overlaid_series(tmp_path: Path) -> None:
    export_dir = _build_export(tmp_path / "export")  # the export's perp starts on day 40
    # A perp pull that starts on day 20 gives the coin a shorter spot era than the export alone would.
    early = _series("BTCUSDT", perp_from_ms=START_MS + 20 * DAY_MS)[1]
    folders = _build_pulls(tmp_path / "early", perp={"BTCUSDT": early})
    # A perp pull that starts on day 60 does not shorten the era the other way: the export's earlier bars are kept.
    late = _series("BTCUSDT", perp_from_ms=START_MS + 60 * DAY_MS)[1]
    later = _build_pulls(tmp_path / "late", perp={"BTCUSDT": late})

    _, data, _ = _loaded(export_dir, folders, tmp_path / "run-early", ["4h"])
    _, data_late, _ = _loaded(export_dir, later, tmp_path / "run-late", ["4h"])

    cases = (
        (data, 20, 100, {"1h": 20 * 24, "4h": 20 * 6, "1d": 20}),
        (data_late, 40, 80, {"1h": 40 * 24, "4h": 40 * 6, "1d": 40}),
    )
    for found, spot_days, perp_days, spot_bars in cases:
        btc = found["BTCUSDT"].bars
        for timeframe, count in spot_bars.items():
            assert len(btc["spot"][timeframe]) == count
            first_perp = int(btc["perp"][timeframe]["openTime"].iloc[0])
            assert first_perp == START_MS + spot_days * DAY_MS
            assert int(btc["spot"][timeframe]["openTime"].iloc[-1]) + m1_atlas.INTERVAL_MS[timeframe] == first_perp
        assert len(btc["perp"]["1h"]) == perp_days * 24
        # The other coin's perp starts on day 40 in both.
        assert len(found["ETHUSDT"].bars["spot"]["1h"]) == 40 * 24
    assert data["BTCUSDT"].overlay["1h"] == m1_atlas.OverlayCounts(pulled=100 * 24, replaced=80 * 24, differ=0)
    assert data_late["BTCUSDT"].overlay["1h"] == m1_atlas.OverlayCounts(pulled=60 * 24, replaced=60 * 24, differ=0)


def test_8_the_time_output_holds_the_counts_of_every_coin_and_series_before_the_segments(
    repaired: tuple[Path, dict[str, Path]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    export_dir, folders = repaired
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export_dir, folders, ["1d"])), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0

    lines = capsys.readouterr().out.splitlines()
    tail = "(the export's bar is used)"
    assert lines[:4] == [
        f"BTCUSDT perp 1h: {PERP_HOURS} pulled, {PERP_HOURS} also in the export, 1 differ {tail}",
        f"BTCUSDT perp 1d: {PERP_HOURS // 24} pulled, {PERP_HOURS // 24} also in the export, 1 differ {tail}",
        f"ETHUSDT perp 1h: {PERP_HOURS} pulled, {PERP_HOURS} also in the export, 0 differ {tail}",
        f"ETHUSDT perp 1d: {PERP_HOURS // 24} pulled, {PERP_HOURS // 24} also in the export, 0 differ {tail}",
    ]
    assert lines[4].startswith("perp 1d: ") and lines[-1].startswith("total: ")
    # No figure of a return is printed with the counts.
    assert all(line.split(":")[0] in ("perp 1d", "spot 1d", "total") for line in lines[4:])


def test_8_the_report_header_sums_the_counts_over_the_coins(
    repaired: tuple[Path, dict[str, Path]], tmp_path: Path
) -> None:
    export_dir, folders = repaired
    _, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["1d"])

    header = m1_atlas._bars_header(data)

    tail = "(the export's bar is used where the two differ)."
    assert header == [
        f"Perp 1h bars from the pulls, summed over 2 coins: {2 * PERP_HOURS} pulled, {2 * PERP_HOURS} also in "
        f"the export, 1 differ {tail}",
        f"Perp 1d bars from the pulls, summed over 2 coins: {2 * PERP_HOURS // 24} pulled, "
        f"{2 * PERP_HOURS // 24} also in the export, 1 differ {tail}",
    ]


# 7. The funding rule check.


@pytest.mark.parametrize(
    ("at_change", "trades", "flagged"),
    [
        (0, 0, False),
        (0, 100, False),
        (1, 101, False),
        (1, 100, False),
        (100, 10_000, False),
        (101, 10_000, True),
        (1, 99, True),
        (2, 100, True),
    ],
)
def test_7_funding_rule_flags_more_than_one_percent(at_change: int, trades: int, flagged: bool) -> None:
    assert m1_atlas.funding_rule_flagged(at_change, trades) is flagged


def test_7_funding_section_names_the_flagged_rows_first() -> None:
    with pytest.raises(ValueError):
        m1_atlas.funding_rule_flagged(3, 2)
    records = pd.DataFrame(
        {
            "recordId": ["m1-a", "m1-b", "m1-a"],
            "era": ["perp", "perp", "spot"],
            "trades": [100.0, 100.0, 50.0],
            "fundingUncovered": [5.0, 1.0, np.nan],
            "fundingUncoveredAtChange": [2.0, 1.0, np.nan],
        }
    )

    flagged = m1_atlas._funding_section(records)
    clear = m1_atlas._funding_section(records.iloc[1:])

    assert flagged.splitlines()[0] == "FUNDING RULE CHECK: m1-a"
    assert "200 trades, 6 read funding not included, 3 of those" in flagged
    assert "FUNDING RULE CHECK" not in clear
    assert "100 trades, 1 read funding not included, 1 of those" in clear
    assert "sum over table rows, a trade can appear in more than one row, not a portfolio figure" in clear


# 9. The floor, the perp start and the preflight.

BTC_ETH_START = {symbol: PERP_START_MS for symbol in SYMBOLS}
# The perp of the early scenario was listed 14 days and 5 hours before its first pulled bar.
EARLY_START_MS = PERP_START_MS - 14 * DAY_MS - 5 * HOUR_MS
# The same hours, counted from the first perp bar of BTCUSDT, in the planted scenario of the preflight.
MISSING_HOUR = PERP_START_MS + 10 * DAY_MS + 5 * HOUR_MS
FLAT_HOUR = PERP_START_MS + 12 * DAY_MS + 3 * HOUR_MS
BAD_DAY = PERP_START_MS + 15 * DAY_MS


def test_9_the_floor_is_250_and_a_coin_under_it_is_left_out_with_its_bar_count(tmp_path: Path) -> None:
    assert m1_atlas.MIN_SEGMENT_BARS == 250
    perp = {
        "BTCUSDT": _series("BTCUSDT")[1].iloc[:249].reset_index(drop=True),
        "ETHUSDT": _series("ETHUSDT")[1].iloc[:250].reset_index(drop=True),
    }
    export_dir = _build_export(tmp_path / "export", perp=perp)
    folders = _build_pulls(tmp_path / "pulls", perp=perp)

    settings, data, inputs = _loaded(export_dir, folders, tmp_path / "run", ["1h"])

    assert [len(data[symbol].bars["perp"]["1h"]) for symbol in SYMBOLS] == [249, 250]
    assert list(inputs[("perp", "1h")].bars) == ["ETHUSDT"]
    assert list(inputs[("spot", "1h")].bars) == SYMBOLS
    table = m1_atlas._data_table(data, settings)
    chosen = table[(table["era"] == "perp") & (table["timeframe"] == "1h")].set_index("symbol")
    assert chosen["inSegment"].to_dict() == {"BTCUSDT": False, "ETHUSDT": True}
    lines = m1_atlas._left_out_section(table).splitlines()
    assert "- perp 1h BTCUSDT: left out (249 bars)" in lines
    assert not any("ETHUSDT" in line and "left out" in line for line in lines)
    assert "A coin is tested in an era and timeframe only with at least 250 bars there." in lines


def test_9_a_timeframe_where_no_coin_reaches_the_floor_in_either_era_fails_the_plan(
    export: Path, pulls: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    # Daily bars: 80 in the perp era and 40 in the spot era, both under 250.
    context = _context(_config(export, pulls, ["1h", "1d"]), tmp_path / "run")

    with pytest.raises(ValueError, match=r"no coin has at least 250 bars at 1d in either era"):
        m1_atlas.plan(context)


def test_9_a_perp_start_before_the_first_bar_shortens_the_spot_era_and_the_gap_is_reported(
    export: Path, pulls: dict[str, Path], tmp_path: Path
) -> None:
    early = {symbol: EARLY_START_MS for symbol in SYMBOLS}
    settings, data, _ = _loaded(export, pulls, tmp_path / "run", ALL_TIMEFRAMES, perp_start=early)
    # EARLY_START_MS is day 25 at 19:00 UTC. The last 1h bar that closes by it opens at 18:00, the last 4h bar at 12:00,
    # and the last full week closes on day 21.
    expected = {"1h": 25 * 24 + 19, "4h": 25 * 6 + 4, "1d": 25, "1w": 3}

    for symbol in SYMBOLS:
        coin = data[symbol]
        for timeframe, count in expected.items():
            spot = coin.bars["spot"][timeframe]
            assert len(spot) == count
            assert int(spot["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] <= EARLY_START_MS
            # The perp era is not touched.
            assert len(coin.bars["perp"][timeframe]) == ERA_BARS[timeframe][1]
        assert coin.perp_start_configured == EARLY_START_MS
        assert coin.first_perp_bar == PERP_START_MS
        assert coin.unread_perp_ms == 14 * DAY_MS + 5 * HOUR_MS

    table = m1_atlas._data_table(data, settings)
    perp_rows = table[table["era"] == "perp"]
    assert (perp_rows["perpStartConfigured"] == EARLY_START_MS).all()
    assert (perp_rows["firstPerpBar"] == PERP_START_MS).all()
    assert (perp_rows["unreadPerpMs"] == 14 * DAY_MS + 5 * HOUR_MS).all()
    assert table[table["era"] == "spot"][["perpStartConfigured", "firstPerpBar", "unreadPerpMs"]].isna().all().all()

    section = m1_atlas._perp_start_section(data, settings.perp_start_source).splitlines()
    assert section[0] == "## Perp listings before the pulled bars"
    assert f"Source of the configured perp starts: {settings.perp_start_source}" in section
    for symbol in SYMBOLS:
        assert (
            f"- {symbol}: the perp was listed 2021-01-29, the pulled bars start 2021-02-13, "
            "the 14.21 days between belong to neither era"
        ) in section
    assert "Every perp's bars start at its listing." not in section
    lines = m1_atlas._perp_start_lines(data)
    assert lines[0] == (
        "BTCUSDT: configured perp start 2021-01-29T19:00:00Z, first perp bar 2021-02-13T00:00:00Z, 14.21 days between"
    )


def test_9_a_perp_start_after_the_first_bar_changes_nothing(
    export: Path, pulls: dict[str, Path], tmp_path: Path
) -> None:
    _, base, _ = _loaded(export, pulls, tmp_path / "base", ALL_TIMEFRAMES)
    late = {symbol: PERP_START_MS + 10 * DAY_MS for symbol in SYMBOLS}
    settings, later, _ = _loaded(export, pulls, tmp_path / "late", ALL_TIMEFRAMES, perp_start=late)

    for symbol in SYMBOLS:
        for era in ("perp", "spot"):
            for timeframe in ALL_TIMEFRAMES:
                pd.testing.assert_frame_equal(later[symbol].bars[era][timeframe], base[symbol].bars[era][timeframe])
        assert later[symbol].perp_start_configured == PERP_START_MS + 10 * DAY_MS
        assert (later[symbol].first_perp_bar, later[symbol].unread_perp_ms) == (PERP_START_MS, 0)
    section = m1_atlas._perp_start_section(later, settings.perp_start_source).splitlines()
    assert "Every perp's bars start at its listing." in section
    assert not any(line.startswith("- ") for line in section)


def test_9_the_report_and_data_table_of_a_run_name_the_perp_start(full_run: tuple[runner.RunRecord, Path]) -> None:
    record, _ = full_run

    report = (record.run_dir / "report.md").read_text(encoding="utf-8").splitlines()
    assert "## Perp listings before the pulled bars" in report
    assert "Source of the configured perp starts: the synthetic fixture: the first perp bar of every coin" in report
    assert "Every perp's bars start at its listing." in report
    data_table = pd.read_csv(record.run_dir / "data.csv")
    perp_rows = data_table[data_table["era"] == "perp"]
    assert (perp_rows["perpStartConfigured"] == PERP_START_MS).all()
    assert (perp_rows["firstPerpBar"] == PERP_START_MS).all()
    assert (perp_rows["unreadPerpMs"] == 0).all()
    assert data_table[data_table["era"] == "spot"]["perpStartConfigured"].isna().all()


def test_9_the_perp_start_is_kept_in_symbol_order_and_hashable() -> None:
    config = _config(
        Path("/p3c"),
        _paths_only(),
        ["4h"],
        symbols=["ETHUSDT", "BTCUSDT"],
        perp_start={"ETHUSDT": PERP_START_MS, "BTCUSDT": 1_546_300_800_000},
    )

    settings = m1_atlas.parse_config(config)

    assert settings.perp_start == (("BTCUSDT", 1_546_300_800_000), ("ETHUSDT", PERP_START_MS))
    assert settings.perp_start_source == config["perp_start_source"]
    hash(settings.perp_start)
    # The last accepted millisecond.
    last = {symbol: EXPLORE_END_MS - 1 for symbol in SYMBOLS}
    assert m1_atlas.parse_config({**config, "symbols": list(SYMBOLS), "perp_start": last}).perp_start[0][1] == (
        EXPLORE_END_MS - 1
    )


def _without(key: str) -> Callable[[dict[str, Any]], None]:
    return lambda config: config.pop(key)


def _with(key: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda config: config.__setitem__(key, value)


PERP_START_REFUSALS = {
    "perp_start missing": (_without("perp_start"), r"missing \['perp_start'\]"),
    "perp_start is a list": (_with("perp_start", [PERP_START_MS]), r"perp_start'\] must be an object"),
    "a symbol missing": (_with("perp_start", {"BTCUSDT": PERP_START_MS}), r"perp_start.*missing \['ETHUSDT'\]"),
    "an extra symbol": (
        _with("perp_start", {**BTC_ETH_START, "SOLUSDT": PERP_START_MS}),
        r"perp_start.*extra \['SOLUSDT'\]",
    ),
    "a float": (
        _with("perp_start", {"BTCUSDT": PERP_START_MS, "ETHUSDT": float(PERP_START_MS)}),
        r"perp_start'\]\['ETHUSDT'\] must be a whole number of milliseconds, got float",
    ),
    "a bool": (
        _with("perp_start", {"BTCUSDT": True, "ETHUSDT": PERP_START_MS}),
        r"perp_start'\]\['BTCUSDT'\] must be a whole number of milliseconds, got bool",
    ),
    "a string": (
        _with("perp_start", {"BTCUSDT": "2021-02-13", "ETHUSDT": PERP_START_MS}),
        r"perp_start'\]\['BTCUSDT'\] must be a whole number of milliseconds, got str",
    ),
    "before 2019-01-01": (
        _with("perp_start", {"BTCUSDT": PERP_START_MS, "ETHUSDT": 1_546_300_799_999}),
        r"perp_start'\]\['ETHUSDT'\] must be at or after 2019-01-01",
    ),
    "at the end of exploration": (
        _with("perp_start", {"BTCUSDT": EXPLORE_END_MS, "ETHUSDT": PERP_START_MS}),
        r"perp_start'\]\['BTCUSDT'\] must be .* before the end of exploration",
    ),
    "after the end of exploration": (
        _with("perp_start", {"BTCUSDT": PERP_START_MS, "ETHUSDT": EXPLORE_END_MS + DAY_MS}),
        r"perp_start'\]\['ETHUSDT'\] must be .* before the end of exploration",
    ),
    "perp_start_source missing": (_without("perp_start_source"), r"missing \['perp_start_source'\]"),
    "perp_start_source empty": (_with("perp_start_source", ""), r"perp_start_source'\] must be a non-empty string"),
    "perp_start_source blank": (_with("perp_start_source", "  "), r"perp_start_source'\] must be a non-empty string"),
    "perp_start_source a number": (_with("perp_start_source", 7), r"perp_start_source'\] must be a non-empty string"),
}


@pytest.mark.parametrize(("mutate", "message"), PERP_START_REFUSALS.values(), ids=PERP_START_REFUSALS.keys())
def test_9_a_config_without_a_valid_perp_start_is_refused(
    mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"])
    m1_atlas.parse_config(config)
    mutate(config)

    with pytest.raises(ValueError, match=message):
        m1_atlas.parse_config(config)


def _planted() -> tuple[pd.DataFrame, pd.DataFrame]:
    """BTCUSDT's perp bars with one hour missing and one flat zero-volume hour, and a 1d bar that does not close
    where its 23:00 hour does."""
    full = _series("BTCUSDT")[1]
    hourly = full[full["openTime"] != MISSING_HOUR].reset_index(drop=True)
    flat = hourly["openTime"] == FLAT_HOUR
    hourly.loc[flat, ["open", "high", "low", "close"]] = float(hourly.loc[flat, "open"].iloc[0])
    hourly.loc[flat, ["volume", "quoteVolume", "takerBuyVolume"]] = 0.0
    # The daily bars are the aggregate of the full series: the archive's 1d bar exists although an hour is missing.
    daily = resample(full, "1h", "1d")[0]
    bad = daily["openTime"] == BAD_DAY
    daily.loc[bad, "close"] = daily.loc[bad, "low"]
    last_hour = full[full["openTime"] == BAD_DAY + 23 * HOUR_MS]["close"].iloc[0]
    assert daily.loc[bad, "close"].iloc[0] != pytest.approx(last_hour, rel=1e-6)
    return hourly, daily


@pytest.fixture(scope="module")
def planted(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Path]]:
    hourly, daily = _planted()
    export_dir = _build_export(
        tmp_path_factory.mktemp("m1-planted-export"), perp={"BTCUSDT": hourly}, no_daily=("BTCUSDT",)
    )
    folders = _build_pulls(
        tmp_path_factory.mktemp("m1-planted-pulls"), perp={"BTCUSDT": hourly}, daily={"BTCUSDT": daily}
    )
    return export_dir, folders


def test_9_preflight_prints_six_blocks_of_counts_and_computes_nothing_else(
    planted: tuple[Path, dict[str, Path]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    export_dir, folders = planted

    def no_draw(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("preflight made a surrogate draw")

    monkeypatch.setattr(m1_atlas, "surrogate_draw", no_draw)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export_dir, folders, ["1h", "1d"])), encoding="utf-8")
    working = tmp_path / "cwd"
    working.mkdir()
    monkeypatch.chdir(working)
    before = _files(tmp_path, export_dir, *folders.values())

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert _files(tmp_path, export_dir, *folders.values()) == before
    headings = [
        "Bars per coin, market and timeframe",
        "Perp bars of the pulls and the export",
        "Spot bars off their grid, dropped",
        "1d closes against the 23:00 UTC 1h close of the same day",
        "Perp start per coin",
        "Segments, a coin is in with at least 2 bars",
    ]
    positions = [lines.index(heading) for heading in headings]
    assert positions == sorted(positions)
    assert all(lines[position - 1] == "" for position in positions[1:])
    blocks = [lines[a + 1 : b - 1] for a, b in zip(positions, [*positions[1:], len(lines) + 1], strict=True)]
    bars, overlay, off_grid, closes, starts, segments = blocks

    first, last = "2021-02-13T00:00:00Z", "2021-05-04T00:00:00Z"
    assert len(bars) == 2 * 2 * 2  # two coins, two eras, the two configured timeframes
    assert (
        f"BTCUSDT perp 1h: 1919 bars, first open {first}, last close {last}, 1 missing steps, "
        "1 flat zero-volume bars, in segment"
    ) in bars
    assert (
        f"BTCUSDT perp 1d: 80 bars, first open {first}, last close {last}, 0 missing steps, "
        "0 flat zero-volume bars, in segment"
    ) in bars
    assert (
        f"ETHUSDT perp 1h: 1920 bars, first open {first}, last close {last}, 0 missing steps, "
        "0 flat zero-volume bars, in segment"
    ) in bars
    assert (
        "BTCUSDT spot 1h: 960 bars, first open 2021-01-04T00:00:00Z, last close 2021-02-13T00:00:00Z, "
        "0 missing steps, 0 flat zero-volume bars, in segment"
    ) in bars

    tail = "(the export's bar is used)"
    assert overlay == [
        f"BTCUSDT perp 1h: 1919 pulled, 1919 also in the export, 0 differ {tail}",
        f"BTCUSDT perp 1d: 80 pulled, 0 also in the export, 0 differ {tail}",
        f"ETHUSDT perp 1h: 1920 pulled, 1920 also in the export, 0 differ {tail}",
        f"ETHUSDT perp 1d: 80 pulled, 80 also in the export, 0 differ {tail}",
    ]

    assert off_grid == ["No spot bar is off its grid."]

    what = "days have a 1d close that differs from the close of the 23:00 UTC 1h bar"
    assert closes == [
        f"BTCUSDT perp: 1 of 80 {what}",
        f"BTCUSDT spot: 0 of 40 {what}",
        f"ETHUSDT perp: 0 of 80 {what}",
        f"ETHUSDT spot: 0 of 40 {what}",
    ]

    assert starts == [
        f"BTCUSDT: configured perp start {first}, first perp bar {first}, 0 days between",
        f"ETHUSDT: configured perp start {first}, first perp bar {first}, 0 days between",
    ]

    assert segments == [
        "perp 1h: in BTCUSDT, ETHUSDT; left out none; 3839 bars of the coins in",
        "perp 1d: in BTCUSDT, ETHUSDT; left out none; 160 bars of the coins in",
        "spot 1h: in BTCUSDT, ETHUSDT; left out none; 1920 bars of the coins in",
        "spot 1d: in BTCUSDT, ETHUSDT; left out none; 80 bars of the coins in",
    ]


def test_9_preflight_exits_1_with_its_line_when_a_timeframe_has_no_perp_segment(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The floor is the study's 250: the 1d series hold 80 perp and 40 spot bars, the 1h series 1920 and 960.
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1h", "1d"])), encoding="utf-8")

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 1

    captured = capsys.readouterr()
    assert captured.err.splitlines() == ["preflight: no coin reaches 250 bars in perp 1d"]
    lines = captured.out.splitlines()
    assert "perp 1h: in BTCUSDT, ETHUSDT; left out none; 3840 bars of the coins in" in lines
    assert "perp 1d: no segment, left out BTCUSDT (80 bars), ETHUSDT (80 bars)" in lines
    assert "spot 1d: no segment, left out BTCUSDT (40 bars), ETHUSDT (40 bars)" in lines


def test_9_preflight_exits_2_for_a_missing_pull_and_a_missing_file(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folders = _build_pulls(tmp_path / "pulls", without={"um-1h": ("ETHUSDT",)})
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, folders, ["1h"])), encoding="utf-8")

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("bad config: ETHUSDT: no perp 1h bars in the pull ")
    assert m1_atlas.main(["preflight", "--config", str(tmp_path / "absent.json")]) == 2
    assert capsys.readouterr().err.startswith("bad config: ")


def _frame(times: list[int], **columns: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"openTime": np.array(times, dtype=np.int64), **columns})


def test_9_missing_steps_counts_the_gaps_between_the_first_and_last_open() -> None:
    # Hours 0, 1, 2, 5, 6 and 10: the gaps hold hours 3 and 4, and hours 7, 8 and 9.
    two_gaps = _frame([h * HOUR_MS for h in (0, 1, 2, 5, 6, 10)])

    assert m1_atlas.missing_steps(two_gaps, HOUR_MS) == 5
    assert m1_atlas.missing_steps(_frame([h * HOUR_MS for h in range(6)]), HOUR_MS) == 0
    assert m1_atlas.missing_steps(_frame([7 * HOUR_MS]), HOUR_MS) == 0
    assert m1_atlas.missing_steps(_frame([]), HOUR_MS) == 0
    # The same open times at a coarser step: one bar every 4 hours is complete.
    assert m1_atlas.missing_steps(_frame([0, 4 * HOUR_MS, 12 * HOUR_MS]), FOUR_HOURS_MS) == 1


def test_9_a_flat_zero_volume_bar_needs_both_conditions() -> None:
    frame = _frame(
        [0, HOUR_MS, 2 * HOUR_MS, 3 * HOUR_MS, 4 * HOUR_MS],
        open=[5.0, 5.0, 5.0, 5.0, 5.0],
        high=[5.0, 5.0, 6.0, 5.0, 5.0],
        low=[5.0, 5.0, 5.0, 4.0, 5.0],
        close=[5.0, 5.0, 5.0, 5.0, 5.5],
        volume=[10.0, 0.0, 0.0, 0.0, 0.0],
    )

    # Bar 0 is flat with volume, bar 1 is flat without, bars 2 to 4 have volume 0 but are not flat.
    assert m1_atlas.flat_zero_volume(frame) == 1
    assert m1_atlas.flat_zero_volume(frame.iloc[:0]) == 0


def test_9_the_daily_close_is_compared_with_the_close_of_the_2300_hour_of_the_same_day() -> None:
    day = START_MS
    daily = _frame(
        [day + k * DAY_MS for k in range(4)],
        close=[10.0, 11.0, 12.0, 13.0],
    )
    # Every day has an hour at 22:00 (never used). Days 0 to 2 have a 23:00 hour: day 0 agrees, day 1 differs,
    # day 2 is off by 1e-12 relative, which is not a difference. Day 3 has no 23:00 hour, so it is not compared.
    hours = [(0, 22, 99.0), (0, 23, 10.0), (1, 22, 11.0), (1, 23, 11.5), (2, 23, 12.0 * (1.0 + 1e-12)), (3, 22, 13.0)]
    hourly = _frame(
        [day + k * DAY_MS + hour * HOUR_MS for k, hour, _ in hours],
        close=[close for _, _, close in hours],
    )

    assert m1_atlas.day_close_mismatches(daily, hourly) == (1, 3)
    assert m1_atlas.day_close_mismatches(daily, hourly.iloc[:0]) == (0, 0)


# 10. Spot bars off their grid, and the withheld volatility split.

OFF_GRID_MS = 28 * 60_000 + 14_800  # the exchange came back from an outage 28 minutes and 14.8 seconds past the hour
OFF_SHARED_HOURS = (5, 6)  # the off-grid bar shares its hour with a regular bar
OFF_ALONE_HOURS = (10, 11, 300)  # the regular bar of the hour is absent
OFF_FIRST_UTC = "2021-01-04T05:28:14Z"
OFF_LAST_UTC = "2021-01-16T12:28:14Z"
OFF_DAY_MS = START_MS + 3 * DAY_MS + 13 * HOUR_MS  # a spot 1d bar that opens at 13:00 UTC
OFF_DAY_UTC = "2021-01-07T13:00:00Z"
OFF_BTC_1H = f"BTCUSDT spot 1h: 5 bars off the 1h grid dropped, {OFF_FIRST_UTC} to {OFF_LAST_UTC}"
OFF_BTC_1D = f"BTCUSDT spot 1d: 1 bars off the 1d grid dropped, {OFF_DAY_UTC} to {OFF_DAY_UTC}"
NO_OFF_GRID = "No spot bar is off its grid."
WITHHELD = (
    "The volatility tercile is withheld in this run (owner, 2026-12-02: the hold on volatility states of the ten "
    "signal coins until the result of `horizon-v1` is committed covers this split). `volTercile` is empty in the "
    "catalogue, Table 2 has its year rows only, and no volatility state of any coin was computed."
)


def _with_off_grid_bars() -> tuple[pd.DataFrame, pd.DataFrame]:
    """BTCUSDT's hourly spot bars with five off-grid bars planted, and its spot 1d bars with one more.

    Two off-grid hourly bars lie in an hour that keeps its regular bar, three lie in an hour whose regular bar is
    absent. The off-grid bars hold the values of the regular bar of their hour, so that a bar that is kept can be
    told from one that is not by its time only.
    """
    clean = _series("BTCUSDT")[0]
    hours = (*OFF_SHARED_HOURS, *OFF_ALONE_HOURS)
    off = clean[clean["openTime"].isin([START_MS + h * HOUR_MS for h in hours])].copy()
    off["openTime"] = off["openTime"] + OFF_GRID_MS
    kept = clean[~clean["openTime"].isin([START_MS + h * HOUR_MS for h in OFF_ALONE_HOURS])]
    hourly = pd.concat([kept, off], ignore_index=True).sort_values("openTime").reset_index(drop=True)
    daily = resample(clean, "1h", "1d")[0]
    stray = daily[daily["openTime"] == START_MS + 3 * DAY_MS].copy()
    stray["openTime"] = OFF_DAY_MS
    return hourly, pd.concat([daily, stray], ignore_index=True).sort_values("openTime").reset_index(drop=True)


@pytest.fixture(scope="module")
def off_grid(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Path]]:
    hourly, daily = _with_off_grid_bars()
    export_dir = _build_export(tmp_path_factory.mktemp("m1-off-export"))
    folders = _build_pulls(
        tmp_path_factory.mktemp("m1-off-pulls"), spot={"BTCUSDT": hourly}, spot_daily={"BTCUSDT": daily}
    )
    return export_dir, folders


def test_10_off_grid_spot_bars_are_dropped_counted_and_never_moved(
    off_grid: tuple[Path, dict[str, Path]], tmp_path: Path
) -> None:
    export_dir, folders = off_grid

    settings, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["4h"])

    btc, eth = data["BTCUSDT"], data["ETHUSDT"]
    first = START_MS + OFF_SHARED_HOURS[0] * HOUR_MS + OFF_GRID_MS
    last = START_MS + OFF_ALONE_HOURS[-1] * HOUR_MS + OFF_GRID_MS
    assert btc.off_grid == {
        "1h": m1_atlas.OffGrid(dropped=5, first=first, last=last),
        "1d": m1_atlas.OffGrid(dropped=1, first=OFF_DAY_MS, last=OFF_DAY_MS),
    }
    assert eth.off_grid == {tf: m1_atlas.OffGrid(dropped=0, first=None, last=None) for tf in ("1h", "1d")}

    # Every regular bar is kept, with its own values and time. Only the hours without a regular bar are empty.
    clean = _series("BTCUSDT")[0]
    expected = clean[
        (clean["openTime"] < PERP_START_MS) & ~clean["openTime"].isin([START_MS + h * HOUR_MS for h in OFF_ALONE_HOURS])
    ]
    spot_1h = btc.bars["spot"]["1h"]
    assert (spot_1h["openTime"] % HOUR_MS == 0).all()
    pd.testing.assert_frame_equal(spot_1h, expected.reset_index(drop=True)[BAR_COLUMN_LIST])
    assert m1_atlas.missing_steps(spot_1h, HOUR_MS) == len(OFF_ALONE_HOURS)
    assert len(spot_1h) == ERA_BARS["1h"][0] - len(OFF_ALONE_HOURS)

    # The 4h bars are built from the bars that are left: a bucket with an empty hour is dropped (hours 10 and 11 share
    # one, hour 300 is in another).
    spot_4h = btc.bars["spot"]["4h"]
    pd.testing.assert_frame_equal(spot_4h, resample(spot_1h, "1h", "4h")[0][BAR_COLUMN_LIST])
    assert len(spot_4h) == ERA_BARS["4h"][0] - 2
    assert (btc.bars["spot"]["1d"]["openTime"] % DAY_MS == 0).all()
    assert OFF_DAY_MS not in set(btc.bars["spot"]["1d"]["openTime"])
    # The coin without planted bars is as before.
    assert len(eth.bars["spot"]["1h"]) == ERA_BARS["1h"][0]

    table = m1_atlas._data_table(data, settings)
    spot = table[table["era"] == "spot"].set_index(["symbol", "timeframe"])["offGridDropped"]
    assert spot[("BTCUSDT", "1h")] == 5 and spot[("BTCUSDT", "1d")] == 1
    assert spot[("ETHUSDT", "1h")] == 0 and spot[("ETHUSDT", "1d")] == 0
    # Not a pulled spot series, not a spot row: empty.
    assert spot[("BTCUSDT", "4h")] is pd.NA or pd.isna(spot[("BTCUSDT", "4h")])
    assert table[table["era"] == "perp"]["offGridDropped"].isna().all()
    assert str(table["offGridDropped"].dtype) == "Int64"


def test_10_the_off_grid_count_is_printed_in_the_header_time_and_preflight(
    off_grid: tuple[Path, dict[str, Path]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    export_dir, folders = off_grid
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export_dir, folders, ["1d"])), encoding="utf-8")
    _, data, _ = _loaded(export_dir, folders, tmp_path / "run", ["1d"])

    header = m1_atlas._bars_header(data)

    assert header[2:] == [OFF_BTC_1H, OFF_BTC_1D]
    assert len(header) == 4

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[4:6] == [OFF_BTC_1H, OFF_BTC_1D]
    assert lines[6].startswith("perp 1d: ")

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0
    lines = capsys.readouterr().out.splitlines()
    heading = lines.index("Spot bars off their grid, dropped")
    assert lines[heading - 1] == "" and lines[heading + 1 : heading + 4] == [OFF_BTC_1H, OFF_BTC_1D, ""]
    assert lines[heading + 4] == "1d closes against the 23:00 UTC 1h close of the same day"
    assert lines.index("Perp bars of the pulls and the export") < heading
    assert NO_OFF_GRID not in lines
    # The dropped hours are part of the missing steps of the series.
    assert (
        f"BTCUSDT spot 1h: {ERA_BARS['1h'][0] - 3} bars, first open 2021-01-04T00:00:00Z, last close "
        "2021-02-13T00:00:00Z, 3 missing steps, 0 flat zero-volume bars, not a configured timeframe"
    ) in lines


def test_10_without_an_off_grid_spot_bar_the_count_is_zero_and_preflight_says_so(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ["1d"])), encoding="utf-8")
    settings, data, _ = _loaded(export, pulls, tmp_path / "run", ["1d"])

    for coin in data.values():
        assert coin.off_grid == {tf: m1_atlas.OffGrid(dropped=0, first=None, last=None) for tf in ("1h", "1d")}
    table = m1_atlas._data_table(data, settings)
    spot = table[(table["era"] == "spot") & table["timeframe"].isin(["1h", "1d"])]
    assert len(spot) == 4 and (spot["offGridDropped"] == 0).all()
    # Nothing is added to the header or to the output of `time`.
    assert len(m1_atlas._bars_header(data)) == 2
    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0
    assert capsys.readouterr().out.splitlines()[4].startswith("perp 1d: ")

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0
    lines = capsys.readouterr().out.splitlines()
    heading = lines.index("Spot bars off their grid, dropped")
    assert lines[heading + 1 : heading + 3] == [NO_OFF_GRID, ""]
    assert not any("off the" in line and "grid dropped" in line for line in lines)


def test_10_an_off_grid_perp_bar_is_still_refused(tmp_path: Path) -> None:
    perp = _series("BTCUSDT")[1]
    stray = perp[perp["openTime"] == PERP_START_MS + 5 * HOUR_MS].copy()
    stray["openTime"] = stray["openTime"] + OFF_GRID_MS
    crooked = pd.concat([perp, stray], ignore_index=True).sort_values("openTime").reset_index(drop=True)
    export_dir = _build_export(tmp_path / "export")
    folders = _build_pulls(tmp_path / "pulls", perp={"BTCUSDT": crooked})

    with pytest.raises(ValueError, match=r"openTime values must be aligned to 1h"):
        _loaded(export_dir, folders, tmp_path / "run", ["4h"])


VOL_SPLIT_REFUSALS = {
    "missing": (_without("vol_split"), r"missing \['vol_split'\]"),
    "zero": (_with("vol_split", 0), r"vol_split'\] must be true or false, got 0"),
    "one": (_with("vol_split", 1), r"vol_split'\] must be true or false, got 1"),
    "a string": (_with("vol_split", "false"), r"vol_split'\] must be true or false, got 'false'"),
    "none": (_with("vol_split", None), r"vol_split'\] must be true or false, got None"),
}


@pytest.mark.parametrize(("mutate", "message"), VOL_SPLIT_REFUSALS.values(), ids=VOL_SPLIT_REFUSALS.keys())
def test_10_vol_split_must_be_a_boolean(mutate: Callable[[dict[str, Any]], None], message: str) -> None:
    config = _config(Path("/p3c"), _paths_only(), ["4h"])
    assert m1_atlas.parse_config(config).vol_split is True
    mutate(config)

    with pytest.raises(ValueError, match=message):
        m1_atlas.parse_config(config)


def test_10_the_config_hash_and_the_settings_tell_the_two_modes_apart() -> None:
    on = _config(Path("/p3c"), _paths_only(), ["4h"], vol_split=True)
    off = _config(Path("/p3c"), _paths_only(), ["4h"], vol_split=False)

    assert runner.config_hash(on) != runner.config_hash(off)
    assert m1_atlas.parse_config(on) != m1_atlas.parse_config(off)
    assert (m1_atlas.parse_config(on).vol_split, m1_atlas.parse_config(off).vol_split) == (True, False)


def _no_tercile(*args: Any, **kwargs: Any) -> None:
    raise AssertionError("a volatility tercile was computed with vol_split false")


@pytest.fixture(scope="module")
def withheld_run(
    export: Path, pulls: dict[str, Path], tmp_path_factory: pytest.TempPathFactory
) -> tuple[runner.RunRecord, Path]:
    """The same run as `full_run` with `vol_split` false, in which `measures.vol_tercile` raises when called."""
    root = tmp_path_factory.mktemp("m1-withheld")
    revision = root / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(m1_atlas.WORKERS_ENV, raising=False)
        patch.setattr(m1_atlas, "MIN_SEGMENT_BARS", SMALL_FLOOR)
        patch.setattr(m1_atlas, "vol_tercile", _no_tercile)
        record = runner.run_study(
            m1_atlas,
            STUDY,
            _config(export, pulls, ["4h", "1d"], vol_split=False),
            root / "out",
            revision_file=revision,
            now=lambda: FIXED_NOW,
        )
    return record, root / "out"


def test_10_a_run_without_the_split_computes_no_tercile_and_keeps_the_columns(
    full_run: tuple[runner.RunRecord, Path], withheld_run: tuple[runner.RunRecord, Path]
) -> None:
    full, _ = full_run
    withheld, _ = withheld_run

    assert len(withheld.rows) == 27 and all(row["status"] == "ok" for row in withheld.rows)
    kept = pq.read_table(full.run_dir / "catalogue.parquet").to_pandas()
    found = pq.read_table(withheld.run_dir / "catalogue.parquet").to_pandas()
    assert list(found.columns) == list(kept.columns)
    assert found.dtypes.to_dict() == kept.dtypes.to_dict()
    assert len(found) == len(kept) > 0
    assert found["volTercile"].isna().all()
    assert (found["volSource"] == "withheld").all()
    leaving = ["volTercile", "volSource"]
    pd.testing.assert_frame_equal(found.drop(columns=leaving), kept.drop(columns=leaving))


def test_10_table2_holds_its_year_rows_only_and_they_are_the_rows_of_the_split_run(
    full_run: tuple[runner.RunRecord, Path], withheld_run: tuple[runner.RunRecord, Path]
) -> None:
    full, _ = full_run
    withheld, _ = withheld_run
    kept = pd.read_csv(full.run_dir / "table2.csv")
    found = pd.read_csv(withheld.run_dir / "table2.csv")

    assert set(kept["group"]) == {"year", "volTercile"}
    assert set(found["group"]) == {"year"}
    pd.testing.assert_frame_equal(found, kept[kept["group"] == "year"].reset_index(drop=True))


def test_10_the_run_does_not_depend_on_the_split(
    full_run: tuple[runner.RunRecord, Path], withheld_run: tuple[runner.RunRecord, Path]
) -> None:
    full, _ = full_run
    withheld, _ = withheld_run

    for name in ("records.csv", "nulls.csv", "years.csv", "daily.parquet", "trades.parquet"):
        assert (withheld.run_dir / name).read_bytes() == (full.run_dir / name).read_bytes(), name
    assert (withheld.run_dir / "daily.parquet").stat().st_size > 0
    assert [row["recordId"] for row in withheld.rows] == [row["recordId"] for row in full.rows]


def test_10_the_report_says_that_the_tercile_is_withheld_only_when_it_is(
    full_run: tuple[runner.RunRecord, Path], withheld_run: tuple[runner.RunRecord, Path]
) -> None:
    full, _ = full_run
    withheld, _ = withheld_run
    split_report = (full.run_dir / "report.md").read_text(encoding="utf-8")
    report = (withheld.run_dir / "report.md").read_text(encoding="utf-8")
    read = "it splices spot before perp. The perp era of a coin and timeframe starts at the firstOpen of its perp row"

    # Once in the header lines and once in the catalogue section.
    assert report.count(WITHHELD) == 2
    assert read not in report
    assert "The perp era of a coin and timeframe starts at the firstOpen of its perp row in data.csv." in report
    assert "withheld" not in split_report
    assert read in split_report


def test_10_time_preflight_and_the_causal_cases_compute_no_tercile_without_the_split(
    export: Path,
    pulls: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    small_floor: None,
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    monkeypatch.setattr(m1_atlas, "vol_tercile", _no_tercile)
    config = _config(export, pulls, ["4h", "1d"], vol_split=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    context = _context(config, tmp_path / "run")

    runner.validate_plan(m1_atlas.plan(context))
    cases = m1_atlas.causal_cases(context)
    assert [case.name for case in cases] == ["known_states-BTCUSDT-perp-4h"]
    assert causality.check_all(cases, seed=context.seed) == 1
    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("total: ")
    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0
    assert "Segments, a coin is in with at least 2 bars" in capsys.readouterr().out.splitlines()


# 11. The sealed span (owner, 2026-12-02): the study reads and writes nothing from 2025-01-01 00:00 UTC onward.

SEALED_START_MS = 1_730_678_400_000  # Monday 2024-11-04 00:00 UTC, so that the 120 days cross 2025-01-01
DRIFT_PER_HOUR = 0.003


@pytest.fixture
def across_the_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, small_floor: None) -> dict[str, Any]:
    """Two coins with strongly rising bars from 2024-11-04 to 2025-03-04, the perp era from 2024-12-14.

    Every pulled zip of a period from 2025-01 onward is replaced by bytes that are not a zip, so that a run that
    opened one would fail. The export's perp files hold bars on both sides of the end.
    """
    this = sys.modules[__name__]
    original = this._hourly

    def rising(seed: int, price: float, count: int = TOTAL_DAYS * 24) -> pd.DataFrame:
        frame = original(seed, price, count)
        factor = np.exp(DRIFT_PER_HOUR * np.arange(count, dtype=np.float64))
        frame[["open", "high", "low", "close"]] = frame[["open", "high", "low", "close"]].mul(factor, axis=0)
        return frame

    monkeypatch.setattr(this, "START_MS", SEALED_START_MS)
    monkeypatch.setattr(this, "PERP_START_MS", SEALED_START_MS + SPOT_ONLY_DAYS * DAY_MS)
    monkeypatch.setattr(this, "END_MS", SEALED_START_MS + TOTAL_DAYS * DAY_MS)
    monkeypatch.setattr(this, "_hourly", rising)
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)

    export = _build_export(tmp_path / "export")
    pulls = _build_pulls(tmp_path / "pulls")
    corrupted = 0
    for folder in pulls.values():
        for archive in (folder / "zips").rglob("*.zip"):
            if re.search(r"-(2025|2026)-\d{2}\.zip$", archive.name):
                archive.write_bytes(b"sealed, never opened")
                corrupted += 1
    assert corrupted > 0
    return {"export": export, "pulls": pulls, "tmp": tmp_path}


def _plain_text(lines: list[str]) -> str:
    return "\n".join(lines)


def test_11_no_segment_holds_a_bar_that_closes_after_the_end(across_the_end: dict[str, Any]) -> None:
    export, pulls, tmp = across_the_end["export"], across_the_end["pulls"], across_the_end["tmp"]
    _settings, data, inputs = _loaded(export, pulls, tmp / "run", ALL_TIMEFRAMES)

    perp_last: dict[str, int] = {}
    for coin in data.values():
        for era in ("spot", "perp"):
            for timeframe, frame in coin.bars[era].items():
                if len(frame):
                    assert int(frame["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] <= EXPLORE_END_MS
        perp_last = {timeframe: int(frame["openTime"].iloc[-1]) for timeframe, frame in coin.bars["perp"].items()}
        # The last kept hourly and daily bar is the one that closes exactly at the end.
        assert perp_last["1h"] + HOUR_MS == EXPLORE_END_MS
        assert perp_last["1d"] + DAY_MS == EXPLORE_END_MS
        assert perp_last["4h"] + FOUR_HOURS_MS == EXPLORE_END_MS
        # 2024-12-30 is a Monday: its week closes on 2025-01-06, so it is not built from the days before the end.
        assert perp_last["1w"] == EXPLORE_END_MS - 2 * DAY_MS - 7 * DAY_MS
        assert perp_last["1w"] + 7 * DAY_MS <= EXPLORE_END_MS
    for segment in inputs.values():
        for frame in segment.bars.values():
            assert (frame["openTime"] < EXPLORE_END_MS).all()


def test_11_the_series_files_hold_no_day_and_no_trade_after_the_end_and_an_open_trade_is_marked_at_the_last_bar(
    across_the_end: dict[str, Any],
) -> None:
    export, pulls, tmp = across_the_end["export"], across_the_end["pulls"], across_the_end["tmp"]
    revision = tmp / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    record = runner.run_study(
        m1_atlas,
        STUDY,
        _config(export, pulls, ["4h", "1d", "1w"]),
        tmp / "out",
        revision_file=revision,
        now=lambda: FIXED_NOW,
    )

    daily, trades = _series_files(record.run_dir)
    assert len(daily) > 0
    assert (daily["day"] + DAY_MS <= EXPLORE_END_MS).all()
    assert int(daily["day"].max()) == EXPLORE_END_MS - DAY_MS
    assert len(trades) > 0
    assert (trades["entryTime"] < EXPLORE_END_MS).all()
    assert (trades["exitTime"] <= EXPLORE_END_MS).all()
    open_trades = trades[trades["markedOpen"]]
    assert len(open_trades) > 0

    data = _loaded(export, pulls, tmp / "run", ["4h", "1d", "1w"])[1]
    checked = 0
    for trade in open_trades.itertuples():
        frame = data[trade.symbol].bars[trade.era][trade.timeframe]
        last_bar = frame.iloc[-1]
        # An open trade is marked at the close of the last kept bar of its own segment, and at that bar's close price.
        assert trade.exitTime == int(last_bar["openTime"]) + INTERVAL_MS[trade.timeframe]
        assert trade.exitPrice == float(last_bar["close"])
        checked += 1
    assert checked == len(open_trades)
    perp_open = open_trades[(open_trades["era"] == "perp") & (open_trades["timeframe"] != "1w")]
    assert len(perp_open) > 0
    assert (perp_open["exitTime"] == EXPLORE_END_MS).all()

    report = (record.run_dir / "report.md").read_text(encoding="utf-8").splitlines()
    assert "| explore end (exclusive) | 2025-01-01T00:00:00Z |" in report
    sealed = [line for line in report if line.startswith("SEALED: dataset p3c")]
    assert len(sealed) == 1
    assert sealed[0].startswith("SEALED: dataset p3c holds 0 files and ")
    assert any(line.startswith("SEALED: dataset um-1h holds ") and " 0 rows" in line for line in report)
    assert not any(line.startswith("PULL DEFECT") for line in report)
    assert all(row["exploreEnd"] == "2025-01-01T00:00:00Z" for row in record.rows)
    assert all(row["span"][1] <= EXPLORE_END_MS for row in record.rows)


def test_11_preflight_starts_with_the_sealed_span_and_shows_no_last_close_after_the_end(
    across_the_end: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    export, pulls, tmp = across_the_end["export"], across_the_end["pulls"], across_the_end["tmp"]
    config_file = tmp / "config.json"
    config_file.write_text(json.dumps(_config(export, pulls, ALL_TIMEFRAMES)), encoding="utf-8")

    assert m1_atlas.main(["preflight", "--config", str(config_file)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "Exploration ends before 2025-01-01T00:00:00Z. The span from there to 2026-11-01T00:00:00Z is sealed and "
        "not read."
    )
    assert lines[1] == ""
    assert lines[2] == "Bars per coin, market and timeframe"
    block = lines[3 : lines.index("", 3)]
    closes = [re.search(r"last close (\S+),", line) for line in block]
    assert len(block) > 0
    assert all(match is not None for match in closes)
    # A segment without a bar prints "n/a" for its last close.
    assert all(match.group(1) == "n/a" or match.group(1) <= "2025-01-01T00:00:00Z" for match in closes if match)
    assert any(match.group(1) == "2025-01-01T00:00:00Z" for match in closes if match)
