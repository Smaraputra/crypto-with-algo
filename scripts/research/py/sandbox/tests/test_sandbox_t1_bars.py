"""Tests for sandbox.t1_bars: the bar treatment of study T1 on synthetic pull folders and a synthetic export.

Everything is built in `tmp_path`: hourly bars from a seeded walk, pulled zips in the archive's CSV layout, an export of
gzipped JSON lines. The helpers at the top are public so that the study's tests reuse them. No real file is read.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, HISTORY_END, bars, runner, t1_bars, t1_cells, t1_signals
from sandbox.bars import BAR_COLUMNS, resample
from sandbox.costs import COIN_SLIPPAGE_BPS
from sandbox.pulls import open_pull
from sandbox.studies import m1_atlas

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
START_MS = 1_731_888_000_000  # Monday 2024-11-18 00:00 UTC
SYMBOLS = ("BTCUSDT", "ETHUSDT")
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
KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"
)


# 1. Builders of synthetic files. Public, reused by the study's tests.


def hourly(seed: int, price: float, count: int, start_ms: int = START_MS) -> pd.DataFrame:
    """Seeded hourly bars: every bar holds its own open and close in its range, volume is positive."""
    rng = np.random.default_rng(seed)
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.006, size=count)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, size=count)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, size=count)))
    volume = rng.uniform(10.0, 1000.0, size=count)
    return pd.DataFrame(
        {
            "openTime": start_ms + np.arange(count, dtype=np.int64) * HOUR_MS,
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


def flatten(frame: pd.DataFrame, rows: list[int], price: float | None = None) -> pd.DataFrame:
    """The frame with the bars at `rows` made flat and empty: volume 0 and open = high = low = close = `price`.

    `price` defaults to the close of the bar before the first row, so that several rows in a run share one price.
    """
    out = frame.copy()
    level = float(out["close"].iloc[rows[0] - 1]) if price is None else price
    for column in ("open", "high", "low", "close"):
        out.loc[out.index[rows], column] = level
    for column in ("volume", "quoteVolume", "trades", "takerBuyVolume"):
        out.loc[out.index[rows], column] = 0.0
    return out


def month_of(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000, tz=UTC).strftime("%Y-%m")


def _write_zip(directory: Path, key: str, member: str, text: str) -> str:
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


def build_kline_pull(
    directory: Path,
    dataset: str,
    frames: dict[str, pd.DataFrame],
    *,
    month_key: Callable[[int], str] = month_of,
    garbage: tuple[str, ...] = (),
) -> Path:
    """A pulled klines folder (`um-1h`, `spot-1d` and so on): one monthly zip per coin and month, in CSV.

    `month_key` names the month file a bar goes in. A month in `garbage` gets a zip whose content is not a zip, so that
    reading it fails: a reader that opens a sealed file shows itself.
    """
    market, interval = dataset.split("-")
    step = {"1h": HOUR_MS, "1d": DAY_MS}[interval]
    prefix = "data/spot" if market == "spot" else "data/futures/um"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, frame in frames.items():
        months = frame["openTime"].map(month_key)
        grouped = list(frame.groupby(months, sort=True))
        entries.append({"symbol": symbol, "flags": [], "files": len(grouped)})
        for month, part in grouped:
            key = f"{prefix}/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{month}.zip"
            if month in garbage:
                path = directory.joinpath("zips", *key.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"this is not a zip file")
                sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
            else:
                rows = part[list(BAR_COLUMNS)].itertuples(index=False, name=None)
                text = "\n".join([KLINE_HEADER, *(kline_line(row, step) for row in rows)]) + "\n"
                sums.append(_write_zip(directory, key, f"{symbol}-{interval}-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return _finish_pull(directory, dataset, entries, manifest, sums)


def build_funding_pull(
    directory: Path,
    times: dict[str, list[tuple[int, float]]],
    *,
    interval_hours: int = 8,
    garbage: tuple[str, ...] = (),
) -> Path:
    """A pulled `um-funding` folder from (time in ms, rate) rows per coin, one monthly zip per coin and month."""
    header = "calc_time,funding_interval_hours,last_funding_rate"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, rows in times.items():
        by_month: dict[str, list[str]] = {}
        for time_ms, rate in rows:
            by_month.setdefault(month_of(time_ms), []).append(f"{time_ms},{interval_hours},{rate}")
        entries.append({"symbol": symbol, "flags": [], "files": len(by_month)})
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            if month in garbage:
                path = directory.joinpath("zips", *key.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"this is not a zip file")
                sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
            else:
                text = "\n".join([header, *lines]) + "\n"
                sums.append(_write_zip(directory, key, f"{symbol}-fundingRate-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return _finish_pull(directory, "um-funding", entries, manifest, sums)


def settle_rows(start_ms: int, count: int, every_hours: int = 8, offset_ms: int = 1) -> list[tuple[int, float]]:
    """`count` settlements from `start_ms`, each `offset_ms` past its hour as the archive writes them, rates varying."""
    return [
        (start_ms + k * every_hours * HOUR_MS + offset_ms, 0.0001 * (1 if k % 5 else -1) * (1 + k % 3))
        for k in range(count)
    ]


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


def make_world(
    root: Path,
    perp: dict[str, pd.DataFrame],
    *,
    export: dict[str, pd.DataFrame] | None = None,
    spot: bool = False,
    funding: dict[str, list[tuple[int, float]]] | None = None,
    pull_month: Callable[[int], str] = month_of,
) -> dict[str, Path]:
    """The export and the pulled folders of a world whose pulled perp bars are `perp` and whose export is `export`.

    The pulled 1d bars are the aggregate of the pulled hourly bars (complete days only). With `spot` the folders
    `spot-1h` and `spot-1d` hold the same bars, which M1's loader needs. Funding defaults to one settlement every 8
    hours over the span of each coin, on the hour grid, one millisecond late.
    """
    daily = {symbol: resample(frame, "1h", "1d")[0] for symbol, frame in perp.items()}
    paths = {
        "research-p3c": write_export(root / "export", export if export is not None else perp),
        "um-1h": build_kline_pull(root / "um-1h", "um-1h", perp, month_key=pull_month),
        "um-1d": build_kline_pull(root / "um-1d", "um-1d", daily, month_key=pull_month),
    }
    if funding is None:
        funding = {
            symbol: settle_rows(((int(frame["openTime"].iloc[0]) + 7 * HOUR_MS) // (8 * HOUR_MS)) * 8 * HOUR_MS, 200)
            for symbol, frame in perp.items()
        }
    paths["um-funding"] = build_funding_pull(root / "um-funding", funding)
    if spot:
        paths["spot-1h"] = build_kline_pull(root / "spot-1h", "spot-1h", perp)
        paths["spot-1d"] = build_kline_pull(root / "spot-1d", "spot-1d", daily)
    return paths


def pulls_of(paths: dict[str, Path]) -> tuple[Any, Any, Path]:
    """The opened `um-1h` and `um-1d` pulls and the export folder."""
    return open_pull(paths["um-1h"]), open_pull(paths["um-1d"]), paths["research-p3c"]


def treated(paths: dict[str, Path], symbol: str, timeframe: str) -> t1_bars.CoinBars:
    hour, day, export = pulls_of(paths)
    return t1_bars.load_coin_bars(day if timeframe == "1d" else hour, export, symbol, timeframe)


def is_flat(frame: pd.DataFrame) -> np.ndarray:
    """The flat zero-volume bars by their definition, written again here."""
    o, h, lo, c, v = (frame[name].to_numpy(dtype=np.float64) for name in ("open", "high", "low", "close", "volume"))
    return (v == 0.0) & (o == h) & (h == lo) & (lo == c)


COUNT = 24 * 50  # 50 days from START_MS, which ends on 2025-01-06: the last days lie in the sealed span
BEFORE_END = (EXPLORE_END_MS - START_MS) // HOUR_MS  # the hourly bars of the fixture that close by 2025-01-01


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Two coins. BTC holds a lone flat hour, a flat 4h bucket and a hole in the pulled bars that the export fills. ETH
    holds a hole in both sources, and its export repairs three bars."""
    root = tmp_path_factory.mktemp("t1-bars")
    base = {s: hourly(10 + i, 100.0 / (i + 1), COUNT) for i, s in enumerate(SYMBOLS)}
    btc = flatten(flatten(base["BTCUSDT"], [100]), [400, 401, 402, 403])
    eth = base["ETHUSDT"]
    export_btc = btc.copy()
    export_eth = eth.copy()
    export_eth.loc[[300, 301, 302], "close"] *= 1.01  # three repaired bars, they differ from the pulled ones
    export_eth.loc[[300, 301, 302], "high"] = export_eth.loc[[300, 301, 302], "high"] * 1.02
    pulled_btc = btc.drop(index=range(700, 705)).reset_index(drop=True)  # five bars that only the export holds
    pulled_eth = eth.drop(index=[900, 901, 902]).reset_index(drop=True)  # a hole in both sources
    export_eth = export_eth.drop(index=[900, 901, 902]).reset_index(drop=True)
    perp = {"BTCUSDT": pulled_btc, "ETHUSDT": pulled_eth}
    paths = make_world(
        root,
        perp,
        export={"BTCUSDT": export_btc, "ETHUSDT": export_eth},
        spot=True,
    )
    return {"paths": paths, "root": root, "btc": btc, "eth": eth}


# 2. The frame against M1's loader


def m1_market(paths: dict[str, Path], root: Path) -> dict[str, m1_atlas.CoinData]:
    config = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": 1,
        "datasets": [
            {"id": "p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            *({"id": ds, "path": str(paths[ds]), "kind": "sums"} for ds in m1_atlas.PULL_IDS),
        ],
        "symbols": list(SYMBOLS),
        "timeframes": ["1h", "4h", "1d"],
        "draws": 100,
        "d3_draws_1h": 100,
        "nulls": ["joint-block-shuffle", "joint-sign-flip"],
        "perp_start": {symbol: START_MS for symbol in SYMBOLS},
        "perp_start_source": "the synthetic fixture",
        "vol_split": False,
    }
    context = runner.Context(
        config=config,
        study="t1-bars-test",
        commit="a" * 40,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=1,
        run_dir=root / "run",
    )
    return m1_atlas.load_market(context, m1_atlas.parse_config(config))


@pytest.mark.parametrize("timeframe", ["1h", "4h", "1d"])
@pytest.mark.parametrize("symbol", SYMBOLS)
def test_a_the_frame_equals_m1s_loaded_frame_except_for_the_dropped_flat_bars(
    world: dict[str, Any], symbol: str, timeframe: str
) -> None:
    market = m1_market(world["paths"], world["root"])
    theirs = market[symbol].bars["perp"][timeframe]
    flat = is_flat(theirs)

    mine = treated(world["paths"], symbol, timeframe)

    pd.testing.assert_frame_equal(mine.frame, theirs[~flat].reset_index(drop=True), check_exact=True)
    assert mine.dropped_flat == int(flat.sum())
    assert mine.overlay == t1_bars.OverlayCounts(**vars(market[symbol].overlay["1d" if timeframe == "1d" else "1h"]))


def test_a_the_flat_bars_the_fixture_plants_are_dropped_per_timeframe(world: dict[str, Any]) -> None:
    # BTC: five flat hours (a lone one and a run of four), of which the run of four is also one flat 4h bar.
    assert treated(world["paths"], "BTCUSDT", "1h").dropped_flat == 5
    assert treated(world["paths"], "BTCUSDT", "4h").dropped_flat == 1
    assert treated(world["paths"], "BTCUSDT", "1d").dropped_flat == 0
    assert treated(world["paths"], "ETHUSDT", "1h").dropped_flat == 0


def test_a_the_overlay_counts_and_the_export_only_rows(world: dict[str, Any]) -> None:
    eth = treated(world["paths"], "ETHUSDT", "1h")
    btc = treated(world["paths"], "BTCUSDT", "1h")

    assert eth.overlay.pulled == BEFORE_END - 3  # the pull holds every hour of 2024 but the hole
    assert eth.overlay.replaced == BEFORE_END - 3  # the export holds all of them
    assert eth.overlay.differ == 3  # and three of them are repaired
    repaired = eth.frame.set_index("openTime").loc[world["eth"]["openTime"].iloc[300], "close"]
    assert repaired == pytest.approx(float(world["eth"]["close"].iloc[300]) * 1.01)
    # BTC's pull lacks five hours that the export holds: they come from the export alone.
    assert btc.overlay.pulled == BEFORE_END - 5
    assert btc.frame["openTime"].isin(world["btc"]["openTime"].iloc[700:705]).sum() == 5


def test_a_funding_rows_equal_m1s(world: dict[str, Any]) -> None:
    market = m1_market(world["paths"], world["root"])
    pull = open_pull(world["paths"]["um-funding"])

    for symbol in SYMBOLS:
        pd.testing.assert_frame_equal(t1_bars.load_funding_rows(pull, symbol), market[symbol].funding)


# 3. Which bars are dropped


def test_b_a_flat_bar_is_dropped_a_range_bar_with_zero_volume_and_a_bar_with_volume_are_kept(tmp_path: Path) -> None:
    frame = hourly(3, 100.0, 24 * 10)
    flat_row, ranged_row, volume_row = 50, 60, 70
    frame = flatten(frame, [flat_row])
    # Zero volume with a range: open = close but high above low.
    frame = flatten(frame, [ranged_row])
    level = float(frame["close"].iloc[ranged_row])
    frame.loc[frame.index[ranged_row], "high"] = level * 1.01
    frame.loc[frame.index[ranged_row], "low"] = level * 0.99
    # Volume above zero with open = high = low = close.
    price = float(frame["close"].iloc[volume_row - 1])
    frame.loc[frame.index[volume_row], ["open", "high", "low", "close"]] = price
    paths = make_world(tmp_path, {"BTCUSDT": frame})

    found = treated(paths, "BTCUSDT", "1h")

    times = set(found.frame["openTime"])
    assert frame["openTime"].iloc[flat_row] not in times
    assert frame["openTime"].iloc[ranged_row] in times
    assert frame["openTime"].iloc[volume_row] in times
    assert found.dropped_flat == 1
    assert len(found.frame) == len(frame) - 1
    assert not is_flat(found.frame).any()


def test_b_the_mask_reads_a_nan_volume_as_not_zero() -> None:
    frame = hourly(4, 100.0, 5)
    frame = flatten(frame, [2])
    frame.loc[frame.index[3], ["open", "high", "low", "close"]] = 100.0
    frame.loc[frame.index[3], "volume"] = np.nan

    mask = t1_bars.flat_zero_volume_mask(frame)

    assert mask.tolist() == [False, False, True, False, False]


# 4. The end of exploration


def test_c_nothing_at_or_after_the_end_of_exploration_is_returned(world: dict[str, Any]) -> None:
    for symbol in SYMBOLS:
        for timeframe in ("1h", "4h", "1d"):
            found = treated(world["paths"], symbol, timeframe)
            step = bars.INTERVAL_MS[timeframe]
            assert int(found.frame["openTime"].max()) + step <= EXPLORE_END_MS
    # The fixture holds hours of 2025 in the export and in the pulls: they were cut, the last bar is 2024-12-31 23:00.
    assert int(treated(world["paths"], "BTCUSDT", "1h").frame["openTime"].iloc[-1]) == EXPLORE_END_MS - HOUR_MS
    assert int(treated(world["paths"], "BTCUSDT", "1d").frame["openTime"].iloc[-1]) == EXPLORE_END_MS - DAY_MS


def test_c_rows_of_the_sealed_span_inside_an_opened_file_are_cut(tmp_path: Path) -> None:
    perp = {"BTCUSDT": hourly(5, 100.0, COUNT)}
    # Every bar of the pulled folder goes in the file of 2024-12, whatever its time, so that an opened file holds
    # 2025 rows.
    paths = make_world(tmp_path, perp, pull_month=lambda _t: "2024-12")

    found = treated(paths, "BTCUSDT", "1h")

    assert int(found.frame["openTime"].max()) + HOUR_MS <= EXPLORE_END_MS
    assert len(found.frame) == int((EXPLORE_END_MS - START_MS) // HOUR_MS)


def test_c_a_pull_file_whose_period_is_sealed_is_never_opened(tmp_path: Path) -> None:
    perp = {"BTCUSDT": hourly(6, 100.0, COUNT)}
    daily = {"BTCUSDT": resample(perp["BTCUSDT"], "1h", "1d")[0]}
    export = write_export(tmp_path / "export", perp)
    # The files of 2025-01 are not zips: reading one would raise.
    one_hour = build_kline_pull(tmp_path / "um-1h", "um-1h", perp, garbage=("2025-01",))
    one_day = build_kline_pull(tmp_path / "um-1d", "um-1d", daily, garbage=("2025-01",))
    bars.reset_refused_rows()

    for timeframe, pull in (("1h", one_hour), ("4h", one_hour), ("1d", one_day)):
        found = t1_bars.load_coin_bars(open_pull(pull), export, "BTCUSDT", timeframe)
        assert len(found.frame) > 0
        assert int(found.frame["openTime"].max()) + bars.INTERVAL_MS[timeframe] <= EXPLORE_END_MS

    assert any("2025-01" in name for name in bars.sealed_files())
    # A garbage file of an open month does fail, which shows that the fixture would catch a read.
    broken = build_kline_pull(tmp_path / "broken", "um-1h", perp, garbage=("2024-12",))
    with pytest.raises(zipfile.BadZipFile):
        t1_bars.load_coin_bars(open_pull(broken), export, "BTCUSDT", "1h")


def test_c_a_funding_file_whose_period_is_sealed_is_never_opened(tmp_path: Path) -> None:
    rows = settle_rows(START_MS, 30 * 3)  # 30 days of settlements: all of 2024-11 and 2024-12 up to day 30 of the run
    rows += settle_rows(EXPLORE_END_MS + 5 * HOUR_MS, 5)  # rows of 2025-01 in a file of their own
    pull = build_funding_pull(tmp_path / "um-funding", {"BTCUSDT": rows}, garbage=("2025-01",))
    bars.reset_refused_rows()

    found = t1_bars.load_funding_rows(open_pull(pull), "BTCUSDT")

    assert len(found) == 90
    assert any("2025-01" in name for name in bars.sealed_files())


# 5. The counts


def test_d_the_counts_on_a_hand_built_case(tmp_path: Path) -> None:
    frame = hourly(7, 100.0, 24 * 12)
    frame = flatten(frame, [30])  # one flat hour on day 1: a missing step once dropped
    frame = frame.drop(index=[100, 101, 102]).reset_index(drop=True)  # a gap of three hours on day 4, in step with it
    frame = frame.drop(index=[130]).reset_index(drop=True)  # and one hour on day 5 (row 130 is the old bar 133)
    paths = make_world(tmp_path, {"BTCUSDT": frame})

    found = treated(paths, "BTCUSDT", "1h")

    assert found.dropped_flat == 1
    assert found.missing_steps == 1 + 3 + 1
    assert found.missing_days == 3  # days 1, 4 and 5 of the run
    assert len(found.frame) == len(frame) - 1
    assert found.overlay == t1_bars.OverlayCounts(pulled=len(frame), replaced=len(frame), differ=0)
    # 4h: the buckets that lost an hour are not complete, so they are gone, and the rest is on the grid.
    four = treated(paths, "BTCUSDT", "4h")
    assert four.dropped_flat == 0
    assert four.missing_steps >= 1
    # 1d: the days that lost an hour are not complete either.
    assert treated(paths, "BTCUSDT", "1d").missing_steps >= 1


def test_d_a_late_start_has_no_missing_steps_before_its_first_bar(tmp_path: Path) -> None:
    early = hourly(8, 100.0, 24 * 20)
    late = hourly(9, 50.0, 24 * 20, start_ms=START_MS + 7 * DAY_MS)
    paths = make_world(tmp_path, {"BTCUSDT": early, "SOLUSDT": late})

    found = treated(paths, "SOLUSDT", "1h")

    assert int(found.frame["openTime"].iloc[0]) == START_MS + 7 * DAY_MS
    assert found.missing_steps == 0
    assert found.missing_days == 0
    assert treated(paths, "BTCUSDT", "1d").frame["openTime"].iloc[0] == START_MS


def test_d_the_settlements_off_the_4h_grid_are_counted(tmp_path: Path) -> None:
    on_grid = [START_MS + 1, START_MS + 8 * HOUR_MS + 2, START_MS + 16 * HOUR_MS]
    # 05:00 and a half hour that rounds up
    off_grid = [START_MS + 5 * HOUR_MS + 1, START_MS + 4 * HOUR_MS + 30 * 60_000]
    rows = [(t, 0.0001) for t in sorted(on_grid + off_grid)]
    pull = build_funding_pull(tmp_path / "um-funding", {"BTCUSDT": rows})
    funding = t1_bars.load_funding_rows(open_pull(pull), "BTCUSDT")

    assert t1_bars.off_grid_settlements(funding) == 2
    rounded = t1_bars.settlements(funding)
    assert list(rounded.columns) == list(t1_bars.SETTLEMENT_COLUMNS)
    assert rounded["settleTime"].tolist() == sorted(
        [START_MS, START_MS + 5 * HOUR_MS, START_MS + 5 * HOUR_MS, START_MS + 8 * HOUR_MS, START_MS + 16 * HOUR_MS]
    )
    # 04:30 rounds up to 05:00, the same hour as 05:00:00.001.


def test_d_the_missing_step_times_are_the_grid_without_the_bars() -> None:
    frame = hourly(2, 100.0, 10).drop(index=[3, 4, 8]).reset_index(drop=True)

    times = t1_bars.missing_step_times(frame, HOUR_MS)

    assert (times - START_MS).tolist() == [3 * HOUR_MS, 4 * HOUR_MS, 8 * HOUR_MS]
    assert t1_bars.missing_step_times(frame.iloc[:0], HOUR_MS).size == 0


# 6. 4h is built from the overlaid hourly bars, and the flat bars go from the final frame


def test_e_4h_is_the_resample_of_the_hourly_bars_and_the_flat_bars_go_after_it(world: dict[str, Any]) -> None:
    hourly_full = world["btc"]  # the pulled bars plus the five hours that only the export holds: all the hours
    flat_hour_bucket = int(hourly_full["openTime"].iloc[100]) // (4 * HOUR_MS) * (4 * HOUR_MS)
    flat_bucket = int(hourly_full["openTime"].iloc[400])
    resampled = resample(hourly_full, "1h", "4h")[0]
    expected = resampled[~is_flat(resampled)].reset_index(drop=True)

    mine = treated(world["paths"], "BTCUSDT", "4h").frame

    mine = mine[mine["openTime"] + 4 * HOUR_MS <= EXPLORE_END_MS].reset_index(drop=True)
    expected = expected[expected["openTime"] + 4 * HOUR_MS <= EXPLORE_END_MS].reset_index(drop=True)
    pd.testing.assert_frame_equal(mine, expected, check_exact=True)
    # The bucket with one flat hour stays (its other hours trade), and the all-flat bucket is gone.
    assert flat_hour_bucket in set(mine["openTime"])
    assert flat_bucket not in set(mine["openTime"])


def test_e_dropping_the_flat_hours_before_the_resample_gives_another_4h_frame(world: dict[str, Any]) -> None:
    hourly_full = world["btc"]
    stripped = hourly_full[~is_flat(hourly_full)].reset_index(drop=True)
    other_order = resample(stripped, "1h", "4h")[0]
    other_order = other_order[other_order["openTime"] + 4 * HOUR_MS <= EXPLORE_END_MS]
    mine = treated(world["paths"], "BTCUSDT", "4h").frame

    # Chosen order: 4h bars of every complete bucket, minus the all-flat one. Other order: also loses the bucket
    # that held the lone flat hour, because `resample` keeps complete buckets only.
    only_mine = set(mine["openTime"]) - set(other_order["openTime"])
    assert only_mine == {int(hourly_full["openTime"].iloc[100]) // (4 * HOUR_MS) * (4 * HOUR_MS)}
    assert set(other_order["openTime"]) <= set(mine["openTime"])


# 7. Refusals


def test_the_wrong_pull_or_timeframe_is_refused(world: dict[str, Any]) -> None:
    hour, day, export = pulls_of(world["paths"])

    with pytest.raises(ValueError, match="um-1d"):
        t1_bars.load_coin_bars(hour, export, "BTCUSDT", "1d")
    with pytest.raises(ValueError, match="um-1h"):
        t1_bars.load_coin_bars(day, export, "BTCUSDT", "1h")
    with pytest.raises(ValueError, match="timeframe"):
        t1_bars.load_coin_bars(hour, export, "BTCUSDT", "1w")
    with pytest.raises(ValueError, match="no perp 1h bars"):
        t1_bars.load_coin_bars(hour, export, "SOLUSDT", "1h")


def test_a_funding_pull_without_the_coin_or_with_no_rows_is_refused(tmp_path: Path) -> None:
    pull = open_pull(build_funding_pull(tmp_path / "um-funding", {"BTCUSDT": []}))
    with pytest.raises(ValueError, match="no funding rows"):
        t1_bars.load_funding_rows(pull, "BTCUSDT")
    with pytest.raises(ValueError, match="no funding rows"):
        t1_bars.load_funding_rows(pull, "ETHUSDT")
    other = open_pull(build_kline_pull(tmp_path / "um-1h", "um-1h", {"BTCUSDT": hourly(1, 100.0, 48)}))
    with pytest.raises(ValueError, match="um-funding"):
        t1_bars.load_funding_rows(other, "BTCUSDT")


def test_the_ten_signal_coins_are_the_coins_the_costs_price() -> None:
    from sandbox.studies import t1_time_series

    assert set(t1_time_series.SIGNAL_COINS) == set(COIN_SLIPPAGE_BPS)
    assert len(t1_time_series.SIGNAL_COINS) == 10


# 9. Bars that the cell engine refuses


def tear(frame: pd.DataFrame, low_up: list[int], high_down: list[int]) -> pd.DataFrame:
    """The frame with the low of the `low_up` bars above their open and close and the high of `high_down` under them."""
    out = frame.copy()
    for row in low_up:
        out.loc[out.index[row], "low"] = max(out["open"].iloc[row], out["close"].iloc[row]) * 1.01
    for row in high_down:
        out.loc[out.index[row], "high"] = min(out["open"].iloc[row], out["close"].iloc[row]) * 0.99
    return out


def engine_refuses(open_: float, high: float, low: float, close: float) -> bool:
    """True when `t1_cells.run_cell` raises a ValueError on a one-bar series with these prices."""
    one = np.ones(1, dtype=bool)
    zero = np.zeros(1, dtype=bool)
    state = t1_signals.EntryState(one, zero, zero, zero, zero, 0)
    try:
        t1_cells.run_cell(
            np.array([open_]),
            np.array([high]),
            np.array([low]),
            np.array([close]),
            np.array([1.0]),
            state,
            zero,
            zero,
            t1_cells.exit_rule("t10"),
            0,
            0.0005,
            flip=False,
        )
    except ValueError:
        return True
    return False


def test_g_the_bad_bar_mask_agrees_with_the_cell_engine_on_hand_built_bars() -> None:
    nan = float("nan")
    cases = [
        (10.0, 11.0, 9.0, 10.5),  # a good bar
        (10.0, 10.0, 10.0, 10.0),  # a flat bar is a good bar for the engine
        (10.0, 10.5, 9.0, 10.5),  # the high equals the close
        (10.0, 9.9, 9.0, 9.5),  # the high is below the open
        (10.0, 11.0, 9.0, 11.5),  # the high is below the close
        (10.0, 11.0, 10.2, 10.5),  # the low is above the open
        (10.0, 11.0, 10.6, 10.5),  # the low is above the close
        (10.0, 9.0, 11.0, 10.0),  # the high is below the low
        (nan, 11.0, 9.0, 10.5),
        (10.0, nan, 9.0, 10.5),
        (10.0, 11.0, nan, 10.5),
        (10.0, 11.0, 9.0, nan),
        (10.0, float("inf"), 9.0, 10.5),
        (0.0, 11.0, 9.0, 10.5),
        (10.0, 11.0, -1.0, 10.5),
    ]
    frame = pd.DataFrame(cases, columns=["open", "high", "low", "close"])

    mask = t1_bars.bad_range_mask(frame)

    assert mask.dtype == np.bool_
    assert mask.tolist() == [engine_refuses(*case) for case in cases]
    assert mask.tolist() == [False, False, False] + [True] * 12


def test_g_the_bad_bars_of_a_coin_are_counted_per_timeframe(tmp_path: Path) -> None:
    clean = hourly(5, 100.0, 24 * 20)
    torn = tear(hourly(6, 50.0, 24 * 20), low_up=[30], high_down=[75, 200])
    paths = make_world(tmp_path, {"BTCUSDT": torn, "ETHUSDT": clean})

    found = {(s, t): treated(paths, s, t) for s in SYMBOLS for t in ("1h", "4h", "1d")}

    assert found[("BTCUSDT", "1h")].bad_bars == 3
    for (symbol, timeframe), coin in found.items():
        assert coin.bad_bars == int(t1_bars.bad_range_mask(coin.frame).sum()), (symbol, timeframe)
        if symbol == "ETHUSDT":
            assert coin.bad_bars == 0


def test_g_a_clean_world_has_no_bad_bar(world: dict[str, Any]) -> None:
    for symbol in SYMBOLS:
        for timeframe in ("1h", "4h", "1d"):
            assert treated(world["paths"], symbol, timeframe).bad_bars == 0
