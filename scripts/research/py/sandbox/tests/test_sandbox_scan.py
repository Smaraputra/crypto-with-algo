"""Tests for sandbox.scan, the scan of clause C1, on synthetic runs only.

The M1 study runs once on the small synthetic export of `test_sandbox_m1_atlas` (two coins, 4h and 1d, 100 draws of
each null) and every end-to-end test works on a copy of that output root. Nothing here reads real study output.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import math
import re
import shutil
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import test_sandbox_m1_atlas as m1t

from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, HISTORY_END_MS, runlog, runner, scan
from sandbox.atlas import bar_returns
from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.measures import trade_funding
from sandbox.studies import m1_atlas

SCAN_NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
FAST_RESAMPLES = 60
FIXTURE_CELLS = 26  # 4h and 1d: 12 trials and one control on each of the two timeframes
STUDY = "m1_atlas"
LOGGED = "sandbox.studies.m1_atlas"
DEBUG: list[Any] = []


@pytest.fixture(autouse=True)
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic segments hold a few dozen bars, far under the study's floor: lower the study's floor to 2."""
    monkeypatch.setattr(m1_atlas, "MIN_SEGMENT_BARS", m1t.SMALL_FLOOR)


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Few bootstrap resamples, for the tests that scan a whole run but do not test item 6."""
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)


def _run_m1(root: Path, export: Path, pulls: dict[str, Path], timeframes: list[str]) -> runner.RunRecord:
    root.mkdir(parents=True, exist_ok=True)
    revision = root / "REVISION"
    revision.write_text(f"{m1t.COMMIT}\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(m1_atlas.WORKERS_ENV, raising=False)
        patch.setattr(m1_atlas, "MIN_SEGMENT_BARS", m1t.SMALL_FLOOR)
        return runner.run_study(
            m1_atlas,
            m1t.STUDY,
            m1t._config(export, pulls, timeframes),
            root / "out",
            revision_file=revision,
            now=lambda: m1t.FIXED_NOW,
        )


@pytest.fixture(scope="module")
def fixture_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, runner.RunRecord]:
    """One M1 run on the synthetic export: its output root and its run record."""
    base = tmp_path_factory.mktemp("scan-fixture")
    export = m1t._build_export(base / "export")
    pulls = m1t._build_pulls(base / "pulls")
    record = _run_m1(base / "run", export, pulls, ["4h", "1d"])
    return base / "run" / "out", record


def _registry_of(timeframes: tuple[str, ...]) -> scan.StudySpec:
    """The M1 registry entry cut to the timeframes of a fixture run: 13 charged records on each of them."""
    full = scan.STUDIES[STUDY]
    cells = tuple(cell for cell in full.cells if cell.timeframe in timeframes)
    spec = dataclasses.replace(full, planned_cells=13 * len(timeframes), cells=cells)
    assert len(spec.charged_ids) == spec.planned_cells
    return spec


@pytest.fixture
def fixture_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry says 52 charged cells for a full M1 run. The fixture run has two timeframes: 26 of them."""
    spec = _registry_of(("4h", "1d"))
    assert spec.planned_cells == FIXTURE_CELLS
    monkeypatch.setattr(scan, "STUDIES", {STUDY: spec})
    # X1 is registered in the shipped registry, so the fixture's registry holds M1 only and X1 stays a brief here.
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {"x1_cross_section": 3_370})


@pytest.fixture
def root(fixture_run: tuple[Path, runner.RunRecord], tmp_path: Path, fixture_registry: None) -> Path:
    """A fresh copy of the fixture run's output root, which a scan may write into."""
    target = tmp_path / "out"
    shutil.copytree(fixture_run[0], target)
    return target


@dataclasses.dataclass(frozen=True)
class Reloaded:
    """What a scan reloads from a fixture run: the market, and the perp rows of the two parquet files."""

    out_root: Path
    run_dir: Path
    pick: scan.RunPick
    config: dict[str, Any]
    market: scan.Market
    trades: pd.DataFrame
    daily: pd.DataFrame


@pytest.fixture(scope="module")
def reloaded(fixture_run: tuple[Path, runner.RunRecord]) -> Reloaded:
    out_root = fixture_run[0]
    pick = scan.complete_runs(out_root, LOGGED)[0]
    run_dir = out_root / "runs" / LOGGED / pick.run_id
    config = scan._report_config(run_dir)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m1_atlas, "MIN_SEGMENT_BARS", m1t.SMALL_FLOOR)
        market = scan._m1_load(config, pick.rows[0])
    trades = pq.read_table(run_dir / m1_atlas.TRADES_FILE).to_pandas()
    daily = pq.read_table(run_dir / m1_atlas.DAILY_FILE).to_pandas()
    return Reloaded(
        out_root, run_dir, pick, config, market, trades[trades["era"] == "perp"], daily[daily["era"] == "perp"]
    )


def _rebuild(loaded: Reloaded, record_id: str, **changes: Any) -> scan.SeriesBuild:
    """`build_series` for one record of the fixture run, with any input replaced through `changes`."""
    timeframe = str(loaded.daily[loaded.daily["recordId"] == record_id]["timeframe"].iloc[0])
    inputs = {
        "bars": loaded.market.bars[timeframe],
        "costs": loaded.market.costs[timeframe],
        "funding": loaded.market.funding,
        "trades": loaded.trades[loaded.trades["recordId"] == record_id],
        "daily": loaded.daily[loaded.daily["recordId"] == record_id],
        "step_ms": INTERVAL_MS[timeframe],
        "hour_span": loaded.market.hour_span,
    }
    inputs.update(changes)
    return scan.build_series(record_id, **inputs)


def _record_ids(loaded: Reloaded) -> list[str]:
    return sorted(loaded.daily["recordId"].unique())


def _busy(loaded: Reloaded) -> str:
    """The rule record of the run with the most trades, so that a test can alter one of them."""
    counts = loaded.trades[~loaded.trades["recordId"].str.contains("baseline")].groupby("recordId").size()
    return str(counts.sort_values(ascending=False, kind="mergesort").index[0])


# (a) Reconstruction.


def test_a_every_record_of_the_run_reconstructs(reloaded: Reloaded) -> None:
    ids = _record_ids(reloaded)

    series = {record_id: _rebuild(reloaded, record_id) for record_id in ids}

    assert len(ids) == 26  # 12 trials and one baseline on each of two timeframes
    assert all(len(built.days) > 0 and built.n_coins == 2 for built in series.values())
    # A coin with no trade is still one of the N: some record has a coin with no trade in trades.parquet.
    traded = reloaded.trades.groupby("recordId")["symbol"].nunique()
    assert (traded.reindex(ids).fillna(0) < 2).any()


def test_a_the_rebuild_equals_bar_returns_bar_by_bar(reloaded: Reloaded) -> None:
    record_id = _busy(reloaded)
    timeframe = record_id.split("-")[-2]
    for symbol, bars in reloaded.market.bars[timeframe].items():
        rows = reloaded.trades[(reloaded.trades["recordId"] == record_id) & (reloaded.trades["symbol"] == symbol)]
        logged = bar_returns(rows, bars, reloaded.market.costs[timeframe][symbol])
        daily = reloaded.daily[(reloaded.daily["recordId"] == record_id) & (reloaded.daily["symbol"] == symbol)]
        per_day = logged.assign(day=logged["openTime"] // DAY_MS * DAY_MS).groupby("day")[["gross", "cost"]].sum()
        np.testing.assert_allclose(per_day["gross"].to_numpy(), daily["gross"].to_numpy(), rtol=1e-9, atol=1e-15)
        np.testing.assert_allclose(per_day["cost"].to_numpy(), daily["cost"].to_numpy(), rtol=1e-9, atol=1e-15)
    _rebuild(reloaded, record_id)


def test_a_an_altered_daily_value_fails_naming_record_coin_and_day(reloaded: Reloaded) -> None:
    record_id = _busy(reloaded)
    daily = reloaded.daily[reloaded.daily["recordId"] == record_id].copy()
    row = daily.index[3]
    symbol, day = daily.loc[row, "symbol"], int(daily.loc[row, "day"])
    stored = float(daily.loc[row, "net"])
    altered = stored + 1e-6
    daily.loc[row, "net"] = altered

    with pytest.raises(scan.ScanError) as caught:
        _rebuild(reloaded, record_id, daily=daily)

    message = str(caught.value)
    assert record_id in message and symbol in message and scan._day_iso(day) in message
    assert "daily.parquet" in message and "net" in message
    # Neither the rebuilt value (the stored one before the change) nor the altered one is in the message.
    for value in (stored, altered):
        assert repr(value) not in message and str(value) not in message
    _assert_no_figure(message)


def _assert_no_figure(message: str) -> None:
    """A message may hold names, counts and dates, never a decimal number or a numpy scalar."""
    dateless = re.sub(r"\d{4}-\d{2}-\d{2}", "", message)
    assert re.search(r"\d\.\d|\de[-+]?\d|np\.float|nan|inf\b", dateless) is None, message


@pytest.mark.parametrize("name", ["bars", "gross", "cost", "net"])
def test_a_a_daily_mismatch_of_each_figure_names_the_figure_and_prints_no_value(reloaded: Reloaded, name: str) -> None:
    record_id = _busy(reloaded)
    daily = reloaded.daily[reloaded.daily["recordId"] == record_id].copy()
    daily[name] = daily[name].astype("float64")
    row = daily.index[3]
    symbol, day = daily.loc[row, "symbol"], int(daily.loc[row, "day"])
    stored = float(daily.loc[row, name])
    daily.loc[row, name] = stored + 0.123456

    with pytest.raises(scan.ScanError) as caught:
        _rebuild(reloaded, record_id, daily=daily)

    message = str(caught.value)
    assert f"{symbol} day {scan._day_iso(day)} {name} " in message
    assert "0.123456" not in message and repr(stored) not in message and repr(stored + 0.123456) not in message
    _assert_no_figure(message)


@pytest.mark.parametrize("name", ["gross", "cost"])
def test_a_a_bar_level_mismatch_names_the_bar_and_the_figure_and_prints_no_value(
    reloaded: Reloaded, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    record_id = _busy(reloaded)
    seen: list[float] = []

    def shifted(rows: pd.DataFrame, bars: pd.DataFrame, cost: float) -> pd.DataFrame:
        out = bar_returns(rows, bars, cost)
        seen.extend(out[name].tolist())
        return out.assign(**{name: out[name] + 0.123456})

    monkeypatch.setattr(scan, "bar_returns", shifted)

    with pytest.raises(scan.ScanError) as caught:
        _rebuild(reloaded, record_id)

    message = str(caught.value)
    assert record_id in message and " bar 0 " in message and f"{name} rebuilt differs from atlas.bar_returns" in message
    assert "0.123456" not in message and all(repr(value) not in message for value in set(seen) if value != 0.0)
    _assert_no_figure(message)


def test_a_a_funding_sum_mismatch_names_the_trade_and_prints_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    funding = _funding_frame([DAY0 + k * H8 + 1 for k in range(0, 8)], [0.001] * 8)
    rows = _trade_rows([(1, DAY0 + H8, DAY0 + 4 * H8)], funding)
    real = scan.settlement_charges

    def doubled(trades: pd.DataFrame, frame: pd.DataFrame) -> scan._Charges:
        charges = real(trades, frame)
        return scan._Charges(charges.trade, charges.time, charges.charge * 2.0)

    monkeypatch.setattr(scan, "settlement_charges", doubled)

    with pytest.raises(scan.ScanError) as caught:
        scan._funding_matches(rows, funding, "rec", "X")

    message = str(caught.value)
    assert "trade 0 of rec X" in message and "`fundingPaid`" in message
    assert "0.003" not in message and "0.006" not in message
    _assert_no_figure(message)


def test_a_a_failing_study_check_inside_the_rebuild_shows_only_its_kind(
    reloaded: Reloaded, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(rows: pd.DataFrame, bars: pd.DataFrame, cost: float) -> pd.DataFrame:
        raise ValueError(f"cost_per_side must be finite and >= 0, got {cost} and 0.123456")

    monkeypatch.setattr(scan, "bar_returns", failing)

    with pytest.raises(scan.ScanError, match="reconstruction") as caught:
        _rebuild(reloaded, _busy(reloaded))

    message = str(caught.value)
    assert "ValueError" in message and "0.123456" not in message and "cost_per_side" not in message
    _assert_no_figure(message)


def test_a_a_dropped_trade_row_fails_loudly(reloaded: Reloaded) -> None:
    record_id = _busy(reloaded)
    trades = reloaded.trades[reloaded.trades["recordId"] == record_id]
    assert len(trades) > 1

    with pytest.raises(scan.ScanError, match="reconstruction") as caught:
        _rebuild(reloaded, record_id, trades=trades.iloc[1:])

    assert record_id in str(caught.value)


def test_a_an_altered_bar_of_the_loaded_data_fails_in_the_consistency_check(reloaded: Reloaded) -> None:
    record_id = _busy(reloaded)
    timeframe = record_id.split("-")[-2]
    trades = reloaded.trades[reloaded.trades["recordId"] == record_id]
    symbol = str(trades.iloc[0]["symbol"])
    bar = int(trades.iloc[0]["entryIdx"])
    bars = {name: frame.copy() for name, frame in reloaded.market.bars[timeframe].items()}
    bars[symbol].loc[bar, "open"] *= 1.05

    with pytest.raises(scan.ScanError, match="reconstruction") as caught:
        _rebuild(reloaded, record_id, bars=bars)

    assert record_id in str(caught.value) and symbol in str(caught.value)


def _own_data(monkeypatch: pytest.MonkeyPatch, loaded: Reloaded, tmp_path: Path) -> dict[str, Path]:
    """Copy the run's export and pulls to `tmp_path` and point the scan's config reader at the copies."""
    paths: dict[str, Path] = {}
    config = json.loads(json.dumps(loaded.config))
    for entry in config["datasets"]:
        copy = tmp_path / "data" / entry["id"]
        shutil.copytree(entry["path"], copy)
        entry["path"] = str(copy)
        paths[entry["id"]] = copy
    spec = dataclasses.replace(scan.STUDIES[STUDY], config_of=lambda run_dir: config)
    monkeypatch.setattr(scan, "STUDIES", {STUDY: spec})
    return paths


def test_a_an_altered_export_file_is_caught_by_the_fingerprint(
    reloaded: Reloaded, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _own_data(monkeypatch, reloaded, tmp_path)
    victim = paths["p3c"] / "perp" / "BTCUSDT" / "1d.jsonl.gz"
    import gzip

    lines = gzip.decompress(victim.read_bytes()).decode("utf-8").splitlines()
    row = json.loads(lines[5])
    row["c"] *= 1.5
    lines[5] = json.dumps(row)
    victim.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode("utf-8")))

    with pytest.raises(scan.ScanError, match="dataset fingerprint"):
        scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    assert not (root / "scans").exists()


def test_a_an_altered_funding_pull_is_caught_by_the_funding_check_not_the_fingerprint(
    reloaded: Reloaded, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast: None
) -> None:
    import zipfile

    paths = _own_data(monkeypatch, reloaded, tmp_path)
    for archive in sorted((paths["um-funding"] / "zips").rglob("BTCUSDT-fundingRate-*.zip")):
        with zipfile.ZipFile(archive) as handle:
            name = handle.namelist()[0]
            text = handle.read(name).decode("utf-8")
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr(name, text.replace("0.0001", "0.0002"))
    # The pulled folders are fingerprinted by their SHA256SUMS file alone, so this change passes that check.
    assert runner.fingerprint([e for e in scan.STUDIES[STUDY].config_of(Path("."))["datasets"]]) == [
        dict(entry) for entry in reloaded.pick.rows[0]["datasets"]
    ]

    with pytest.raises(scan.ScanError, match="funding"):
        scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    assert not (root / "scans" / STUDY / scan.SCAN_JSON).exists()


# (b) Funding by settlement.


def _funding_frame(times: list[int], rates: list[float], hours: float | list[float] = 8.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": np.array(times, dtype=np.int64),
            "rate": np.array(rates, dtype=np.float64),
            "intervalHours": np.full(len(times), hours, dtype=np.float64)
            if isinstance(hours, float)
            else np.array(hours, dtype=np.float64),
        }
    )


def _trade_rows(trades: list[tuple[int, int, int]], funding: pd.DataFrame) -> pd.DataFrame:
    """Trade rows with the funding columns that `trade_funding` gives them: (sign, entryTime, exitTime) each."""
    frame = pd.DataFrame(trades, columns=["sign", "entryTime", "exitTime"]).astype("int64")
    return pd.concat([frame, trade_funding(frame, funding)], axis=1)


H8 = 8 * 3_600_000
DAY0 = 1_612_137_600_000  # 2021-02-01 00:00 UTC


def test_b_per_trade_settlements_sum_to_funding_paid_and_coverage_matches(reloaded: Reloaded) -> None:
    covered_seen = uncovered_seen = 0
    for record_id in _record_ids(reloaded):
        for symbol, funding in reloaded.market.funding.items():
            rows = reloaded.trades[(reloaded.trades["recordId"] == record_id) & (reloaded.trades["symbol"] == symbol)]
            rows = rows.reset_index(drop=True)
            charges = scan._funding_matches(rows, funding, record_id, symbol)
            fresh = trade_funding(rows[["sign", "entryTime", "exitTime"]], funding)
            covered = rows["covered"].to_numpy(dtype=bool)
            assert np.array_equal(fresh["covered"].to_numpy(dtype=bool), covered)
            for k in np.flatnonzero(covered):
                total = math.fsum(charges.charge[charges.trade == k].tolist())
                assert total == pytest.approx(rows.loc[k, "fundingPaid"], rel=1e-12, abs=1e-15)
            # Every trade is charged the settlements in (entryTime, exitTime], whatever its `covered` flag.
            rounded = np.sort((funding["time"].to_numpy(dtype=np.int64) + 1_800_000) // 3_600_000 * 3_600_000)
            expected = np.searchsorted(rounded, rows["exitTime"], side="right") - np.searchsorted(
                rounded, rows["entryTime"], side="right"
            )
            assert np.bincount(charges.trade, minlength=len(rows)).tolist() == expected.tolist()
            covered_seen += int(covered.sum())
            uncovered_seen += int((~covered).sum())
    assert covered_seen > 0 and uncovered_seen > 0  # the trades marked open at the end are uncovered


def test_b_a_settlement_at_entry_is_not_charged_and_one_at_exit_is() -> None:
    entry, leave = DAY0 + H8, DAY0 + 4 * H8
    times = [DAY0 + k * H8 + 1 for k in range(0, 8)]  # the archive's times, a millisecond past the hour
    rates = [0.001 * (k + 1) for k in range(8)]
    funding = _funding_frame(times, rates)
    rows = _trade_rows([(1, entry, leave), (-1, entry, leave)], funding)

    charges = scan._funding_matches(rows, funding, "r", "X")

    long_times = charges.time[charges.trade == 0]
    assert long_times.tolist() == [DAY0 + k * H8 for k in (2, 3, 4)]  # not the one at entry (k = 1), the one at exit
    assert charges.charge[charges.trade == 0].tolist() == pytest.approx([0.003, 0.004, 0.005])
    assert charges.charge[charges.trade == 1].tolist() == pytest.approx([-0.003, -0.004, -0.005])
    assert rows["fundingPaid"].tolist() == pytest.approx([0.012, -0.012])


def test_b_a_settlement_just_before_midnight_rounds_to_the_next_day_and_is_charged_there() -> None:
    day = DAY0 + 3 * 86_400_000
    # The 00:00 settlement of the next day arrives at 23:59:59.900.
    times = [day - H8 + 1, day + 1, day + H8 + 1, day + 2 * H8 + 1, day + 3 * H8 - 100, day + 4 * H8 + 1]
    funding = _funding_frame(times, [0.001, 0.002, 0.003, 0.004, 0.005, 0.006])
    rows = _trade_rows([(1, day + H8, day + 4 * H8)], funding)

    charges = scan._funding_matches(rows, funding, "r", "X")

    next_midnight = day + 86_400_000
    assert next_midnight in charges.time.tolist()
    at = charges.time.tolist().index(next_midnight)
    assert charges.charge[at] == pytest.approx(0.005)
    assert next_midnight // 86_400_000 * 86_400_000 == next_midnight  # charged on the next UTC day
    assert (charges.time // 86_400_000 * 86_400_000).tolist().count(next_midnight) == 2  # 00:00 and 08:00 of that day


def test_b_a_trade_the_study_flags_uncovered_is_still_charged_the_settlements_that_exist() -> None:
    # Changed from "takes no settlement" by Amendment 1: every trade pays the settlements that exist, whatever its flag.
    funding = _funding_frame([DAY0 + k * H8 + 1 for k in range(4, 9)], [0.001] * 5)  # nothing before the entry
    rows = _trade_rows([(1, DAY0 + 3 * H8, DAY0 + 6 * H8)], funding)

    charges = scan._funding_matches(rows, funding, "r", "X")

    assert rows["covered"].tolist() == [False]  # the per-trade equality is asserted only where `covered` is true
    assert charges.time.tolist() == [DAY0 + k * H8 for k in (4, 5, 6)]
    assert charges.charge.tolist() == pytest.approx([0.001] * 3)


def test_b_funding_that_disagrees_with_the_trades_file_fails() -> None:
    funding = _funding_frame([DAY0 + k * H8 + 1 for k in range(0, 8)], [0.001] * 8)
    rows = _trade_rows([(1, DAY0 + H8, DAY0 + 4 * H8)], funding)
    other = funding.assign(rate=funding["rate"] * 2.0)

    with pytest.raises(scan.ScanError, match="fundingPaid"):
        scan._funding_matches(rows, other, "r", "X")


# (c) The series by hand.


def _hand_bars(opens: list[float], closes: list[float]) -> pd.DataFrame:
    count = len(opens)
    return pd.DataFrame(
        {
            "openTime": DAY0 + np.arange(count, dtype=np.int64) * 86_400_000,
            "open": opens,
            "high": np.maximum(opens, closes) * 1.01,
            "low": np.minimum(opens, closes) * 0.99,
            "close": closes,
            "volume": np.full(count, 100.0),
            "quoteVolume": np.full(count, 1000.0),
            "trades": np.full(count, 10.0),
            "takerBuyVolume": np.full(count, 50.0),
        }
    )


def _hand_trade(
    sign: int, entry: int, leave: int, bars: pd.DataFrame, marked: bool, step: int = 86_400_000
) -> dict[str, Any]:
    times = bars["openTime"].tolist()
    entry_price = float(bars["open"].iloc[entry])
    exit_price = float(bars["close"].iloc[leave]) if marked else float(bars["open"].iloc[leave])
    return {
        "sign": sign,
        "signalIdx": entry - 1,
        "exitSignalIdx": leave - 1,
        "entryIdx": entry,
        "exitIdx": leave,
        "entryTime": times[entry],
        "exitTime": times[leave] + step if marked else times[leave],
        "entryPrice": entry_price,
        "exitPrice": exit_price,
        "gross": sign * math.log(exit_price / entry_price),
        "markedOpen": marked,
        "year": 2021,
    }


def test_c_a_tiny_segment_by_hand() -> None:
    cost = 0.001
    opens = {"AAAUSDT": [100.0, 110.0, 99.0, 108.0, 120.0, 90.0], "BBBUSDT": [50.0, 55.0, 60.0, 57.0, 51.0, 54.0]}
    closes = {"AAAUSDT": [105.0, 100.0, 104.0, 115.0, 95.0, 92.0], "BBBUSDT": [54.0, 58.0, 59.0, 52.0, 50.0, 56.0]}
    opens["CCCUSDT"] = [10.0, 10.5, 10.2, 10.8, 11.0, 11.5]
    closes["CCCUSDT"] = [10.4, 10.3, 10.6, 10.9, 11.2, 11.3]
    bars = {symbol: _hand_bars(opens[symbol], closes[symbol]) for symbol in opens}
    empty = pd.DataFrame(columns=[field.name for field in m1_atlas.TRADE_SOURCE_SCHEMA]).astype(
        {field.name: field.type.to_pandas_dtype() for field in m1_atlas.TRADE_SOURCE_SCHEMA}
    )
    trades = {
        "AAAUSDT": pd.DataFrame([_hand_trade(1, 1, 3, bars["AAAUSDT"], False)]),
        "BBBUSDT": pd.DataFrame([_hand_trade(-1, 2, 5, bars["BBBUSDT"], True)]),
        "CCCUSDT": empty,
    }
    rates = [0.0001 * (1 + k % 3) for k in range(40)]
    funding = _funding_frame([DAY0 + (k - 1) * H8 + 1 for k in range(40)], rates)  # from the day before, past day 6
    costs = dict.fromkeys(bars, cost)
    settled = {symbol: trade_funding(frame, funding) for symbol, frame in trades.items()}
    returns = {symbol: bar_returns(trades[symbol], bars[symbol], cost) for symbol in bars}
    record = "m1-d2-20-1d-lag0"
    daily = m1_atlas._daily_table(record, "perp", "1d", returns).to_pandas()
    rows = m1_atlas._trades_table(record, "perp", "1d", trades, settled, costs).to_pandas()
    assert set(rows["symbol"]) == {"AAAUSDT", "BBBUSDT"}  # CCCUSDT has no trade and is absent

    span = dict.fromkeys(bars, (DAY0, DAY0 + 6 * 86_400_000))
    built = scan.build_series(record, bars, costs, dict.fromkeys(bars, funding), rows, daily, 86_400_000, span)

    def rate_at(settlement_ms: int) -> float:
        return rates[(settlement_ms - DAY0) // H8 + 1]

    def hand(symbol: str, sign: int, entry: int, leave: int, marked: bool, free: bool) -> dict[int, float]:
        o, c = opens[symbol], closes[symbol]
        simple = [math.exp(math.log(o[i + 1] / o[i])) - 1.0 for i in range(5)] + [math.exp(math.log(c[5] / o[5])) - 1.0]
        drift = sum(simple) / len(simple)
        out: dict[int, float] = {}
        last_held = leave if marked else leave - 1
        for i in range(entry, last_held + 1):
            out[i] = out.get(i, 0.0) + sign * (simple[i] - (drift if free else 0.0))
        out[entry] = out.get(entry, 0.0) - cost
        out[leave] = out.get(leave, 0.0) - cost
        exit_ms = DAY0 + leave * 86_400_000 + (86_400_000 if marked else 0)
        # The settlements in (entry, exit]: the one at the entry time is not charged, the one at the exit time is.
        for settlement in range(DAY0 + entry * 86_400_000 + H8, exit_ms + 1, H8):
            day = (settlement - DAY0) // 86_400_000
            out[day] = out.get(day, 0.0) - sign * rate_at(settlement)
        return out

    for free, found in ((False, built.values), (True, built.drift_free)):
        a = hand("AAAUSDT", 1, 1, 3, False, free)
        b = hand("BBBUSDT", -1, 2, 5, True, free)
        expected = [(a.get(d, 0.0) + b.get(d, 0.0)) / 3.0 for d in range(7)]
        assert (built.days - DAY0).tolist() == [d * 86_400_000 for d in range(7)]  # day 6 holds funding only
        np.testing.assert_allclose(found, expected, rtol=1e-12, atol=1e-15)
    assert built.coins == ("AAAUSDT", "BBBUSDT", "CCCUSDT") and built.n_coins == 3
    assert (built.held_coin_days, built.uncovered_coin_days) == (2 + 4, 0)
    assert built.has_series


def test_c_an_uncovered_share_over_one_percent_means_no_series() -> None:
    days = np.arange(3, dtype=np.int64) * 86_400_000
    zeros = np.zeros(3)

    def build(held: int, uncovered: int) -> scan.SeriesBuild:
        return scan.SeriesBuild(("A",), days, zeros, zeros, held, uncovered)

    assert build(100, 1).has_series  # exactly 1% is allowed
    assert not build(100, 2).has_series
    assert not build(199, 2).has_series
    assert build(200, 2).has_series
    assert build(0, 0).has_series


# (d) Each item, with a case that passes and one that fails at the boundary.


def _stamp(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()) * 1000


def _days(start: str, count: int) -> np.ndarray:
    return _stamp(start) + np.arange(count, dtype=np.int64) * DAY_MS


def _built(values: np.ndarray, days: np.ndarray | None = None, held: int = 0, uncovered: int = 0) -> scan.SeriesBuild:
    when = days if days is not None else _days("2021-01-01", len(values))
    return scan.SeriesBuild(("A", "B"), when, values, values, held, uncovered)


def test_d_item_1_p_exactly_at_the_limit_passes() -> None:
    assert scan.item_1(0.01).outcome == "pass"
    assert scan.item_1(float(np.nextafter(0.01, 1.0))).outcome == "fail"
    assert scan.item_1(2 / 201).outcome == "pass"  # one draw at or above the observed figure out of 200
    assert scan.item_1(3 / 201).outcome == "fail"
    assert scan.item_1(None).outcome == "fail"


def test_d_item_2_a_probability_of_exactly_point_95_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    series = np.random.default_rng(1).normal(0.001, 0.01, 300)
    for probability, outcome in ((0.95, "pass"), (float(np.nextafter(0.95, 0.0)), "fail"), (math.nan, "fail")):
        monkeypatch.setattr(scan.r4_stats, "deflated_sharpe", lambda _p=probability, **_kw: (0.2, _p))
        item, excess = scan.item_2(series, 52, 1000)
        assert item.outcome == outcome
        assert excess == pytest.approx(r4_stats.per_period_sharpe(series) - 0.2)
    assert scan.probability_qualifies(0.95) and not scan.probability_qualifies(math.nan)
    assert "not a number" in scan.item_2(series, 52, 1000)[0].note


def test_d_item_2_calls_deflated_sharpe_as_clause_c1_says(monkeypatch: pytest.MonkeyPatch) -> None:
    series = np.random.default_rng(2).normal(0.0005, 0.01, 400)
    calls: list[dict[str, Any]] = []

    def spy(**kwargs: Any) -> tuple[float, float]:
        calls.append(kwargs)
        return (0.1, 0.5)

    monkeypatch.setattr(scan.r4_stats, "deflated_sharpe", spy)

    scan.item_2(series, 52, 1000)

    lam = r4_stats.long_run_variance_factor(series)
    expected = {
        "observed_sharpe": r4_stats.per_period_sharpe(series),
        "n_observations": 400,
        "skewness": r4_stats.sample_skewness(series),
        "kurtosis": r4_stats.sample_kurtosis(series),
        "lam": lam,
        "variance_of_trial_sharpes": lam / 399,
    }
    assert [call["num_trials"] for call in calls] == [52, 1052]
    for call in calls:
        assert {key: call[key] for key in expected} == expected


def test_d_item_2_a_series_under_two_days_fails() -> None:
    item, excess = scan.item_2(np.array([0.01]), 52, 0)
    assert item.outcome == "fail" and excess is None


def test_d_item_3_the_cell_and_its_delay_arm_must_share_a_nonzero_sign() -> None:
    up, down = np.full(30, 0.001), np.full(30, -0.001)
    assert scan.item_3(up, _built(up * 2)).outcome == "pass"
    assert scan.item_3(down, _built(down)).outcome == "pass"
    assert scan.item_3(up, _built(down)).outcome == "fail"
    assert scan.item_3(np.zeros(30), _built(np.zeros(30))).outcome == "fail"
    assert scan.item_3(up, None).outcome == "fail"
    no_series = _built(up, held=100, uncovered=2)
    assert "no series" in scan.item_3(up, no_series).note


def _signed_years(start: str, count: int, by_year: dict[int, float]) -> tuple[np.ndarray, np.ndarray]:
    days = _days(start, count)
    years = scan._years(days)
    return days, np.array([by_year[int(y)] for y in years])


@pytest.mark.parametrize(
    ("start", "count", "by_year", "outcome", "agreeing"),
    [
        # Three years, the sign holds in two of three: two thirds, passes.
        ("2019-01-01", 1096, {2019: 0.001, 2020: 0.001, 2021: -0.0005}, "pass", 2),
        # Three years, it holds in one of three: fails.
        ("2019-01-01", 1096, {2019: 0.01, 2020: -0.0005, 2021: -0.0005}, "fail", 1),
        # Four years need three: two of four fails, three of four passes (8 / 3 rounded up).
        ("2018-01-01", 1461, {2018: 0.01, 2019: 0.01, 2020: -0.0005, 2021: -0.0005}, "fail", 2),
        ("2018-01-01", 1461, {2018: 0.01, 2019: 0.01, 2020: 0.01, 2021: -0.0005}, "pass", 3),
        # Two years only: fewer than three, fails.
        ("2020-01-01", 731, {2020: 0.001, 2021: 0.001}, "fail", 2),
    ],
)
def test_d_item_4_the_sign_holds_in_two_thirds_of_three_years_or_more(
    start: str, count: int, by_year: dict[int, float], outcome: str, agreeing: int
) -> None:
    days, values = _signed_years(start, count, by_year)

    item = scan.item_4(days, values)

    assert item.outcome == outcome
    assert item.figure["yearsAgreeing"] == agreeing


def test_d_item_4_a_year_needs_180_days_to_count() -> None:
    full = {2018: 0.001, 2019: 0.001, 2020: 0.001}
    days, values = _signed_years("2018-07-05", 911, full)  # 180 days of 2018, then 2019 and 2020
    assert (scan._years(days) == 2018).sum() == 180
    assert scan.item_4(days, values).outcome == "pass"

    days, values = _signed_years("2018-07-06", 910, full)  # 179 days of 2018: that year does not count
    assert (scan._years(days) == 2018).sum() == 179
    item = scan.item_4(days, values)
    assert item.outcome == "fail" and item.figure["yearsHeld"] == 2


def test_d_item_5_p_sign_at_the_limit_passes_and_a_missing_figure_is_not_applicable() -> None:
    assert scan.item_5(0.05).outcome == "pass"
    assert scan.item_5(float(np.nextafter(0.05, 1.0))).outcome == "fail"
    assert scan.item_5(None).outcome == "n/a"


def test_d_item_6_a_steady_gain_over_the_baseline_passes_and_noise_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "RESAMPLES", 400)
    rng = np.random.default_rng(3)
    baseline = _built(rng.normal(0.0, 0.01, 250))
    gain = _built(baseline.values + 0.01 + rng.normal(0.0, 0.001, 250))
    noise = _built(baseline.values + rng.normal(0.0, 0.01, 250) - 0.0)

    passed, failed = scan.item_6(gain, baseline), scan.item_6(noise, baseline)

    assert passed.outcome == "pass" and passed.figure["p"] == pytest.approx(1 / 401)
    assert failed.outcome == "fail" and failed.figure["p"] > scan.BASELINE_P_MAX
    assert passed.figure["commonDays"] == 250 and passed.figure["resamples"] == 400
    assert scan.item_6(gain, None).outcome == "fail"
    assert "no series" in scan.item_6(gain, _built(baseline.values, held=50, uncovered=1 + 1)).note


def test_d_item_6_p_exactly_point_05_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    values = _built(np.arange(30, dtype=np.float64))
    for p, outcome in ((0.05, "pass"), (float(np.nextafter(0.05, 1.0)), "fail")):
        monkeypatch.setattr(scan, "bootstrap_p", lambda _difference, _p=p: (_p, 0.1))
        assert scan.item_6(values, values).outcome == outcome


def test_d_item_6_only_the_common_days_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "RESAMPLES", 50)
    rng = np.random.default_rng(4)
    cell = _built(rng.normal(0.01, 0.01, 100), _days("2021-01-01", 100))
    baseline = _built(rng.normal(0.0, 0.01, 100), _days("2021-01-21", 100))

    item = scan.item_6(cell, baseline)

    assert item.figure["commonDays"] == 80
    lone = _built(np.zeros(1), _days("2021-01-01", 1))
    assert scan.item_6(lone, lone).outcome == "fail"


def test_d_item_7_is_not_applicable_to_a_study_that_fits_no_model_and_checks_the_keys_of_one() -> None:
    plain = scan.STUDIES[STUDY]
    assert scan.item_7(plain, {}).outcome == "n/a" and "not a fitted model" in scan.item_7(plain, {}).note
    fitted = dataclasses.replace(plain, fitted=True, fitted_keys=("refit", "penalties", "window"))
    assert scan.item_7(fitted, {"refit": 1, "penalties": [0.1], "window": 100}).outcome == "pass"
    missing = scan.item_7(fitted, {"refit": 1})
    assert missing.outcome == "fail" and missing.figure["missing"] == ["penalties", "window"]


# (e) N for item 2.


def _intent(run_id: str, time: str, records: list[tuple[str, str, int]]) -> dict[str, Any]:
    return {
        "mark": runlog.MARK,
        "runId": run_id,
        "time": time,
        "study": LOGGED,
        "configHash": "c" * 64,
        "commit": "a" * 40,
        "datasets": [{"id": "d", "sha256": "e" * 64}],
        "include_holdout_a": True,
        "include_lockbox": True,
        "planned": [{"recordId": rid, "kind": kind, "configurations": n} for rid, kind, n in records],
    }


def test_e_n_is_the_larger_of_the_planned_and_the_logged_counts(tmp_path: Path) -> None:
    # An empty log: the planned cells decide, 52 of M1, 3,370 of X1, 675 of T1, 1,272 of C1m, 329 of XS2 and 53 of
    # K1, all registered, and the one count kept in the briefs, the 8 that K1's charged count of 53 leaves under its
    # held 61 (`k1_combinations_unrun`, K1 ruling 319), 5,759 so far, and the 195 of AB1, registered since
    # (`ab1_absorption_retest`), 5,954, and the held 4 of DR1 (`dr1_depth_rank`, no scan reads it), 5,958, and the
    # 2,177 that older drafts planned and never ran (owner 2026-12-13, "Count all of them"), 8,135, and the held 4
    # of DR2 (`dr2_depth_fade_banded`, owner 2026-12-14, "Yes, draft it", no scan reads it), 8,139, and the held 287
    # of SH1 (`sh1_short_holds`, owner 2026-12-15, "Approve (Recommended)", counted at approval), 8,426, and the held
    # 6 of PZ1 (`pz1_positioning_fade_banded`, owner 2026-12-15, "Approve draft 5 (Recommended)"), 8,432, and the held
    # 25 of PM1 (`pm1_positioning_module` 13 and `pm1_positioning_module_unrun` 12, owner 2026-12-16, "Run
    # all-accounts half as diagnostic"), 8,457, and the held 425 of AS1 (`as1_activity_states`, owner 2026-12-19,
    # "Approve draft 7 (Recommended)"), 8,882, and the held 7 and 1 of TF1 (`tf1_taker_flow_checks`,
    # `tf1_charged_sharpe_extra`) and the 14,527 scores of other sessions (`edge_audit_scores`, owner 2026-12-24,
    # "Count all 14,527 (Recommended)"), 23,417, and the held 3 of TF2 (`tf2_taker_flow_spot`) and one more score of
    # another session, which makes `edge_audit_scores` 14,528, 23,421 in all. SH1's 287 moved to the registry by brief
    # 57e2 (2026-12-16) and AS1's 425 by brief 62g (2026-12-22), so the briefs hold 16,763 and the registry 6,658.
    assert scan.PLANNED_BRIEFS == {
        "k1_combinations_unrun": 8,
        "dr1_depth_rank": 4,
        "t1_time_series_drafts": 867,
        "c1m_carry_positioning_drafts": 144,
        "xs2_flow_activity_drafts": 416,
        "k1_combinations_drafts": 32,
        "m2_formation": 78,
        "m3_reaction": 380,
        "m4_models": 260,
        "dr2_depth_fade_banded": 4,
        "pz1_positioning_fade_banded": 6,
        "pm1_positioning_module": 13,
        "pm1_positioning_module_unrun": 12,
        "tf1_taker_flow_checks": 7,
        "tf1_charged_sharpe_extra": 1,
        "tf2_taker_flow_spot": 3,
        "edge_audit_scores": 14_528,
    }
    assert 867 + 144 + 416 + 32 + 78 + 380 + 260 == 2_177
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 0)

    small = [(f"t{k}", "trial", 1) for k in range(30)]
    runlog.append_jsonl(tmp_path / runlog.INTENTS_FILE, [_intent("r1", "2026-12-02T10:00:00Z", small)])
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 30)

    # 24,000 more in another month: the log counts 24,030 over both months, which is more than the planned 23,421.
    more = [("u", "control", 24_000)]
    runlog.append_jsonl(tmp_path / runlog.INTENTS_FILE, [_intent("r2", "2027-01-05T10:00:00Z", more)])
    assert scan.trials_of(tmp_path) == (24_030, 23_421, 24_030)


def test_e_without_a_brief_beyond_the_registry_n_is_the_52_of_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "STUDIES", {STUDY: scan.STUDIES[STUDY]})

    assert scan.trials_of(tmp_path) == (52, 52, 0)
    assert scan.planned_parts() == ({STUDY: 52}, {})


def test_e_the_parts_of_the_planned_count_are_named() -> None:
    assert scan.planned_parts() == (
        {
            STUDY: 52,
            "x1_cross_section": 3_370,
            "t1_time_series": 675,
            "c1m_carry_positioning": 1_272,
            "xs2_flow_activity": 329,
            "k1_combinations": 53,
            "ab1_absorption_retest": 195,
            "sh1_short_holds": 287,
            "as1_activity_states": 425,
        },
        {
            "k1_combinations_unrun": 8,
            "dr1_depth_rank": 4,
            "t1_time_series_drafts": 867,
            "c1m_carry_positioning_drafts": 144,
            "xs2_flow_activity_drafts": 416,
            "k1_combinations_drafts": 32,
            "m2_formation": 78,
            "m3_reaction": 380,
            "m4_models": 260,
            "dr2_depth_fade_banded": 4,
            "pz1_positioning_fade_banded": 6,
            "pm1_positioning_module": 13,
            "pm1_positioning_module_unrun": 12,
            "tf1_taker_flow_checks": 7,
            "tf1_charged_sharpe_extra": 1,
            "tf2_taker_flow_spot": 3,
            "edge_audit_scores": 14_528,
        },
    )


def test_e_a_brief_whose_study_is_registered_is_not_counted_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {"x1_cross_section": 3_370, STUDY: 52})

    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.trials_of(tmp_path)
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.planned_parts()
    with pytest.raises(scan.ScanError, match=STUDY):
        scan.check_briefs_not_registered({STUDY: 1}, scan.STUDIES)
    scan.check_briefs_not_registered({"x2_time_series": 1}, scan.STUDIES)  # a brief of its own is fine


def test_e_charged_ids_of_the_shipped_study_hold_every_cell_arm_and_baseline() -> None:
    spec = scan.STUDIES[STUDY]

    ids = spec.charged_ids

    assert isinstance(ids, frozenset) and len(ids) == 52 == spec.planned_cells
    for cell in spec.cells:
        assert {cell.record_id, cell.arm_id, cell.baseline_id} <= ids
    assert len(spec.cells) == 24 and len({c.arm_id for c in spec.cells}) == 24
    assert {c.baseline_id for c in spec.cells} == {f"m1-baseline-{tf}" for tf in m1_atlas.TIMEFRAMES}
    scan.check_registry_counts(scan.STUDIES)  # the shipped registry passes


def test_e_the_records_a_full_m1_run_charges_are_exactly_the_charged_ids_of_the_registry() -> None:
    # `m1_atlas.plan` charges one record per rule and timeframe (`rule.record_id(timeframe)`), every rule being a
    # trial or the baseline control. A full run plans every timeframe, so the scan must not refuse it for its ids.
    charged_by_the_study = {rule.record_id(timeframe) for rule in m1_atlas.RULES for timeframe in m1_atlas.TIMEFRAMES}

    assert charged_by_the_study == scan.STUDIES[STUDY].charged_ids
    assert len(charged_by_the_study) == len(m1_atlas.RULES) * len(m1_atlas.TIMEFRAMES) == 52


def test_e_a_registry_count_that_differs_from_its_charged_ids_raises_naming_the_study_and_both_counts() -> None:
    faulty = dataclasses.replace(scan.STUDIES[STUDY], planned_cells=51)

    with pytest.raises(scan.ScanError) as caught:
        scan.check_registry_counts({STUDY: faulty})

    message = str(caught.value)
    assert STUDY in message and "51" in message and "52" in message


def test_e_the_program_count_figure_is_beside_the_deciding_one_and_differs() -> None:
    series = np.random.default_rng(5).normal(0.002, 0.01, 800)

    item, _ = scan.item_2(series, 52, 4_500)

    figure = item.figure
    assert figure["numTrials"] == 52 and figure["programCount"] == 4_500
    assert figure["benchmarkAtProgramCount"] > figure["benchmark"]
    assert figure["probabilityAtProgramCount"] < figure["probability"]
    assert scan.DOES_NOT_DECIDE in figure["programCountNote"]


# (f) Item 6: one generator, made once, advanced by every call.


def test_f_the_same_seed_gives_the_same_p_twice_and_the_generator_is_made_once(monkeypatch: pytest.MonkeyPatch) -> None:
    difference = np.random.default_rng(6).normal(0.001, 0.01, 90)
    seen: list[tuple[Any, np.ndarray]] = []
    real = r4_stats.stationary_bootstrap_indices

    def spy(n: int, mean_block_len: float, rng: Any = None) -> np.ndarray:
        indices = real(n, mean_block_len, rng)
        seen.append((rng, indices.copy()))
        return indices

    monkeypatch.setattr(scan.r4_stats, "stationary_bootstrap_indices", spy)

    first = scan.bootstrap_p(difference, resamples=200)
    count_first = len(seen)
    second = scan.bootstrap_p(difference, resamples=200)

    assert first == second
    assert count_first == 200 and len(seen) == 400
    generators = {id(rng) for rng, _ in seen[:200]}
    assert len(generators) == 1 and isinstance(seen[0][0], np.random.Generator)
    assert len({id(rng) for rng, _ in seen[:400]}) == 2  # a new generator for the second cell, never an integer seed
    distinct = {tuple(indices) for _, indices in seen[:5]}
    assert len(distinct) >= 2
    fresh = np.random.default_rng(scan.SEED)
    assert seen[0][1].tolist() == real(90, scan.MEAN_BLOCK_DAYS, fresh).tolist()
    assert all(call[0] is not scan.SEED for call in seen)


def test_f_a_generator_passed_to_the_resampler_advances_and_an_integer_seed_would_repeat() -> None:
    rng = np.random.default_rng(scan.SEED)
    assert np.random.default_rng(rng) is rng
    advanced = [r4_stats.stationary_bootstrap_indices(50, 20, rng) for _ in range(3)]
    repeated = [r4_stats.stationary_bootstrap_indices(50, 20, scan.SEED) for _ in range(3)]
    assert len({tuple(a) for a in advanced}) == 3
    assert len({tuple(a) for a in repeated}) == 1


def test_f_p_counts_resampled_means_at_or_above_the_observed_mean() -> None:
    constant = np.full(40, 0.01)  # centred values are 0, every resampled mean is 0 and the observed mean is 0.01
    p, observed = scan.bootstrap_p(constant, resamples=100)
    assert (p, observed) == (1 / 101, 0.01)
    zero = np.zeros(40)  # every resampled mean equals the observed mean: all 100 count
    assert scan.bootstrap_p(zero, resamples=100)[0] == 101 / 101


# (g) Order and nominee.


def _eligible(record_id: str, excess: float, *, fail: int | None = None, blocked: str = "") -> scan.CellOutcome:
    spec = scan.CellSpec(record_id, "D2", 20, "1d", record_id.replace("lag0", "lag1"), "m1-baseline-1d")
    items = {number: scan.Item("pass") for number in scan.ITEMS}
    items[5] = scan.Item("n/a")
    if fail is not None:
        items[fail] = scan.Item("fail", {}, "failed on purpose")
    return scan.CellOutcome(spec, "eligible", items=items, excess=excess, sharpe=excess, blocked=blocked)


def test_g_qualifying_cells_are_ordered_by_sharpe_minus_benchmark_with_ties_by_id() -> None:
    cells = {
        "m1-d4-50-1d-lag0": _eligible("m1-d4-50-1d-lag0", 1.0),
        "m1-d2-100-1d-lag0": _eligible("m1-d2-100-1d-lag0", 3.0),
        "m1-d2-20-1d-lag0": _eligible("m1-d2-20-1d-lag0", 1.0),
        "m1-d4-20-1d-lag0": _eligible("m1-d4-20-1d-lag0", 9.0, fail=3),
        "m1-d4-200-1d-lag0": _eligible("m1-d4-200-1d-lag0", 5.0, blocked="not in the first run"),
        "m1-d2-55-1d-lag0": dataclasses.replace(_eligible("m1-d2-55-1d-lag0", 7.0), status="ineligible"),
    }

    order = scan.ordered_qualifying(cells)

    assert [cell.spec.record_id for cell in order] == [
        "m1-d2-100-1d-lag0",
        "m1-d2-20-1d-lag0",  # ties at 1.0 go by record id, ascending
        "m1-d4-50-1d-lag0",
    ]
    assert cells["m1-d4-20-1d-lag0"].first_failed == 3
    assert not cells["m1-d4-200-1d-lag0"].qualifies


def test_g_no_qualifying_cell_gives_no_candidate_and_a_null_nominee(root: Path, fast: None) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert record["nominee"] is None and record["qualifying"] == []
    assert scan.NO_CANDIDATE in text
    assert record["statement"] == scan.NO_CANDIDATE
    eligible = [cell for cell in record["cells"] if cell["status"] == "eligible"]
    assert eligible and all(not cell["qualifies"] for cell in eligible)
    assert all(cell["items"]["4"]["outcome"] == "fail" for cell in eligible)  # one calendar year, not three
    # N lists its two parts by name: the registered study and the module brief that is written but not registered.
    assert record["trials"]["plannedInRegistry"] == {STUDY: FIXTURE_CELLS}
    assert record["trials"]["plannedInBriefsNotRegistered"] == {"x1_cross_section": 3_370}
    assert (
        record["trials"]["planned"] == FIXTURE_CELLS + 3_370 and record["trials"]["deciding"] == FIXTURE_CELLS + 3_370
    )
    assert "x1_cross_section 3370" in text and f"{STUDY} {FIXTURE_CELLS}" in text


@pytest.fixture
def forced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every cell with a series pass items 1 to 6, so that a run has qualifying cells with real figures."""

    def force(real: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            out = real(*args, **kwargs)
            if isinstance(out, tuple):
                return dataclasses.replace(out[0], outcome="pass"), out[1]
            return dataclasses.replace(out, outcome="pass")

        return wrapper

    for name in ("item_1", "item_2", "item_3", "item_4", "item_5", "item_6"):
        monkeypatch.setattr(scan, name, force(getattr(scan, name)))
    monkeypatch.setattr(scan.SeriesBuild, "has_series", property(lambda self: True))


def test_g_one_nominee_with_its_power_at_its_sharpe_and_at_half(root: Path, fast: None, forced: None) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    qualifying = record["qualifying"]
    assert len(qualifying) == 12  # every 1d and 4h cell of the run: six rules on each timeframe
    excess = [entry["sharpeMinusBenchmark"] for entry in qualifying]
    assert excess == sorted(excess, reverse=True)
    nominee = record["nominee"]
    assert nominee["recordId"] == qualifying[0]["recordId"] and nominee["wording"] == "nominated for a sealed read"
    series = next(c for c in record["cells"] if c["recordId"] == nominee["recordId"])["series"]
    sharpe = series["dailySharpe"]
    assert nominee["power"]["sharpe"] == pytest.approx(sharpe)
    for key, value in (("power", sharpe), ("halfPower", sharpe / 2)):
        expected = 0.5 * (1 + math.erf((value * math.sqrt(669) - 2.3263) / math.sqrt(2)))
        assert nominee["power"][key] == pytest.approx(expected, abs=1e-12)
    assert nominee["power"]["days"] == 669 and "informs the owner, does not decide" in nominee["power"]["note"]
    text = paths[1].read_text(encoding="utf-8")
    assert f"Nominated for a sealed read: {nominee['recordId']}" in text
    assert "informs the owner, does not decide" in text and scan.NO_CANDIDATE not in text


# (h) Exclusions.


def test_h_the_floor_comes_from_the_constants_and_drops_1w() -> None:
    def hand(step: int, offset: int) -> int:
        first = -((offset - EXPLORE_END_MS) // step) * step + offset
        return (HISTORY_END_MS - first) // step

    assert scan.complete_bars_in_sealed_span("1d") == (HISTORY_END_MS - EXPLORE_END_MS) // DAY_MS == 669
    assert scan.complete_bars_in_sealed_span("1h") == 669 * 24
    assert scan.complete_bars_in_sealed_span("4h") == 669 * 6
    assert scan.complete_bars_in_sealed_span("1w") == hand(7 * DAY_MS, 4 * DAY_MS) == 94
    assert scan.STUDIES[STUDY].timeframes == ("1h", "4h", "1d")
    assert scan.SEALED_BARS_FLOOR == 250 and scan.SEALED_DAYS == 669
    assert scan.complete_bars_in_sealed_span("1w") < scan.SEALED_BARS_FLOOR <= scan.complete_bars_in_sealed_span("1d")


def test_h_a_cell_is_a_charged_trial_with_no_delay_and_its_arm_and_baseline_are_never_cells() -> None:
    spec = scan.STUDIES[STUDY]
    ids = {cell.record_id for cell in spec.cells}
    assert len(spec.cells) == 24 and all(cell_id.endswith("-lag0") for cell_id in ids)
    assert not any("baseline" in cell_id for cell_id in ids)
    assert not ({cell.arm_id for cell in spec.cells} & ids)
    assert not ({cell.baseline_id for cell in spec.cells} & ids)
    assert all(cell.arm_id == cell.record_id.replace("lag0", "lag1") for cell in spec.cells)
    assert {cell.baseline_id for cell in spec.cells} == {f"m1-baseline-{tf}" for tf in m1_atlas.TIMEFRAMES}


def _judge(cell_id: str, *, kind: str = "trial", listed: set[str] | None = None, closed: list[str] | None = None):
    spec = scan.STUDIES[STUDY]
    cell = next(c for c in spec.cells if c.record_id == cell_id)

    def never(_record: str, _timeframe: str) -> scan.SeriesBuild:
        raise AssertionError("an excluded cell builds no series")

    return scan._judge_cell(
        cell,
        spec,
        {cell_id: {"kind": kind, "figures": []}},
        {},
        never,
        scan.Market({}, {}, {}, {}),
        52,
        0,
        listed or set(),
        closed or [],
    )


def test_h_1w_is_never_eligible() -> None:
    outcome = _judge("m1-d2-20-1w-lag0")

    assert outcome.status == "excluded" and not outcome.qualifies
    assert "94 complete bars" in outcome.reason and "floor of 250" in outcome.reason


def test_h_a_record_that_is_not_a_trial_a_listed_cell_and_a_closed_pattern_are_excluded() -> None:
    assert "not a record of kind trial" in _judge("m1-d2-20-1d-lag0", kind="control").reason
    assert "earlier scan" in _judge("m1-d2-20-1d-lag0", listed={"m1-d2-20-1d-lag0"}).reason
    closed = _judge("m1-d4-50-4h-lag0", closed=["m1-d4-*-4h-lag0"])
    assert closed.status == "excluded" and "closed.json" in closed.reason
    assert _judge("m1-d4-50-4h-lag0", closed=["m1-d4-*-1d-lag0"]).status == "ineligible"  # not matched, goes on


def _scan_record(folder: Path, study: str, qualifying: list[str]) -> None:
    folder.mkdir(parents=True)
    payload = {"study": study, "qualifying": [{"recordId": rid, "rank": k} for k, rid in enumerate(qualifying, 1)]}
    (folder / scan.SCAN_JSON).write_text(json.dumps(payload), encoding="utf-8")


def test_h_a_cell_listed_by_an_earlier_scan_record_and_a_closed_pattern_are_excluded_in_a_run(
    root: Path, fast: None
) -> None:
    _scan_record(root / "scans" / "other_study", "other_study", ["m1-d2-55-1d-lag0", "m1-d4-200-4h-lag0"])
    (root / "scans" / STUDY).mkdir(parents=True)
    (root / "scans" / STUDY / scan.CLOSED_FILE).write_text(json.dumps(["m1-d2-100-*"]), encoding="utf-8")

    paths = scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    cells = {c["recordId"]: c for c in json.loads(paths[0].read_text(encoding="utf-8"))["cells"]}
    assert cells["m1-d2-55-1d-lag0"]["status"] == "excluded" and "earlier scan" in cells["m1-d2-55-1d-lag0"]["reason"]
    assert cells["m1-d4-200-4h-lag0"]["status"] == "excluded"
    for name in ("m1-d2-100-1d-lag0", "m1-d2-100-4h-lag0"):
        assert cells[name]["status"] == "excluded" and "closed.json" in cells[name]["reason"]
    assert "lag1" not in " ".join(cells) and "baseline" not in " ".join(cells)


def test_h_a_malformed_closed_file_is_refused(root: Path) -> None:
    (root / "scans" / STUDY).mkdir(parents=True)
    (root / "scans" / STUDY / scan.CLOSED_FILE).write_text('{"a": 1}', encoding="utf-8")

    with pytest.raises(scan.ScanError, match="closed.json"):
        scan.run_scan(root, STUDY, 0)


# (i) Which run.


def _log(root: Path, run_id: str, time: str, statuses: dict[str, str], *, commit: str = "a" * 40, planned=None) -> None:
    records = planned or [("rec-a", "trial", 1), ("rec-b", "control", 1), ("rec-desc", "descriptive", 0)]
    runlog.append_jsonl(root / runlog.INTENTS_FILE, [_intent(run_id, time, records)])
    rows = [
        {"runId": run_id, "study": LOGGED, "recordId": rid, "status": status, "commit": commit}
        for rid, status in statuses.items()
    ]
    runlog.append_jsonl(root / runlog.RUNS_FILE, rows)


def test_i_the_first_complete_ok_run_is_taken_and_failed_or_incomplete_ones_are_skipped(tmp_path: Path) -> None:
    ok = {"rec-a": "ok", "rec-b": "ok", "rec-desc": "ok"}
    _log(tmp_path, "r1", "2026-12-02T01:00:00Z", dict.fromkeys(ok, "failed"))
    _log(tmp_path, "r2", "2026-12-02T02:00:00Z", {"rec-a": "ok"})  # rec-b was planned and has no row
    _log(tmp_path, "r3", "2026-12-02T03:00:00Z", {**ok, "rec-b": "failed"})
    _log(tmp_path, "r4", "2026-12-02T04:00:00Z", ok)
    _log(tmp_path, "r5", "2026-12-02T05:00:00Z", ok)
    runlog.append_jsonl(
        tmp_path / runlog.RUNS_FILE,
        [{"runId": "r5", "study": LOGGED, "recordId": "extra", "status": "ok", "commit": "b" * 40}],
    )  # r5 holds two commits
    _log(tmp_path, "r6", "2026-12-02T06:00:00Z", ok)
    other = {"runId": "r0", "study": "sandbox.studies.smoke", "recordId": "rec-a", "status": "ok", "commit": "a" * 40}
    runlog.append_jsonl(tmp_path / runlog.RUNS_FILE, [other])

    picks = scan.complete_runs(tmp_path, LOGGED)

    assert [pick.run_id for pick in picks] == ["r4", "r6"]
    assert picks[0].commit == "a" * 40


def test_i_a_later_complete_run_is_ignored_without_the_replacement_option(root: Path, fast: None) -> None:
    second = _duplicate_run(root, "20261202T100000Z-feedbeef")

    paths = scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    assert record["runId"] != second and record["replacement"] is None
    assert record["artifactHashes"]["replacement"] is None


def _duplicate_run(root: Path, new_id: str) -> str:
    """Add a second complete run to the output root: a copy of the first with its own run id."""
    first = scan.complete_runs(root, LOGGED)[0]
    source = root / "runs" / LOGGED / first.run_id
    target = root / "runs" / LOGGED / new_id
    shutil.copytree(source, target)
    rows = [dict(row, runId=new_id, time="2026-12-02T10:00:00Z") for row in first.rows]
    payload = json.loads((source / scan.RESULT_FILE).read_text(encoding="utf-8"))
    payload.update(runId=new_id, rows=rows)
    (target / scan.RESULT_FILE).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    intents, _ = runlog.read_jsonl(root / runlog.INTENTS_FILE)
    intent = next(line for line in intents if line["runId"] == first.run_id)
    runlog.append_jsonl(root / runlog.INTENTS_FILE, [dict(intent, runId=new_id, time="2026-12-02T10:00:00Z")])
    runlog.append_jsonl(root / runlog.RUNS_FILE, rows)
    return new_id


def test_i_with_the_replacement_option_the_later_run_is_read_and_its_note_is_recorded(root: Path, fast: None) -> None:
    second = _duplicate_run(root, "20261202T100000Z-feedbeef")

    paths = scan.run_scan(
        root, STUDY, 0, replacement=second, defect_note="a defect fixed before the run", now=lambda: SCAN_NOW
    )

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    assert record["runId"] == second and record["replacement"]["runId"] == second
    assert record["replacement"]["defectNote"] == "a defect fixed before the run"
    assert record["firstRun"]["runId"] != second
    assert record["artifactHashes"]["replacement"] and record["artifactHashes"]["firstRun"]
    assert "a defect fixed before the run" in paths[1].read_text(encoding="utf-8")
    assert all("qualifiesInFirstRun" in cell for cell in record["cells"])


def test_i_a_replacement_must_be_a_later_complete_run_with_a_note(root: Path) -> None:
    second = _duplicate_run(root, "20261202T100000Z-feedbeef")
    first = scan.complete_runs(root, LOGGED)[0].run_id
    for options, message in (
        ({"replacement": second}, "go together"),
        ({"defect_note": "text"}, "go together"),
        ({"replacement": second, "defect_note": "  "}, "go together"),
        ({"replacement": "nope", "defect_note": "x"}, "not a complete run"),
        ({"replacement": first, "defect_note": "x"}, "not a later complete run"),
    ):
        with pytest.raises(scan.ScanError, match=message):
            scan.run_scan(root, STUDY, 0, **options)
    assert not (root / "scans" / STUDY / scan.SCAN_JSON).exists()


def _valid_lines(
    run_id: str, time: str, plan: list[tuple[str, str, int]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """An intent line and the ok run lines of a run, each valid for the whole run-log reader."""
    intent = _intent(run_id, time, plan)
    context = {field: intent[field] for field in runlog.CONTEXT_FIELDS}
    rows = [
        dict(context, runId=run_id, time=time, recordId=rid, kind=kind, configurations=n, status="ok")
        for rid, kind, n in plan
    ]
    return intent, rows


def _valid_log(root: Path, run_id: str, time: str, plan: list[tuple[str, str, int]]) -> None:
    intent, rows = _valid_lines(run_id, time, plan)
    runlog.append_jsonl(root / runlog.INTENTS_FILE, [intent])
    runlog.append_jsonl(root / runlog.RUNS_FILE, rows)


def _complete_log(root: Path) -> None:
    _valid_log(
        root,
        "r1",
        "2026-12-02T01:00:00Z",
        [("rec-a", "trial", 1), ("rec-b", "control", 1), ("rec-desc", "descriptive", 0)],
    )


def _truncated_line(path: Path) -> None:
    with open(path, "ab") as handle:
        handle.write(b'{"runId": "r9", "study": "sandbox.stud\n')


@pytest.mark.parametrize("name", [runlog.INTENTS_FILE, runlog.RUNS_FILE])
def test_i_a_log_file_with_an_unreadable_line_refuses_the_scan_and_names_the_file(tmp_path: Path, name: str) -> None:
    _complete_log(tmp_path)
    assert [pick.run_id for pick in scan.complete_runs(tmp_path, LOGGED)] == ["r1"]  # the clean log passes
    assert scan.charged_in_logs(tmp_path) == 2
    _truncated_line(tmp_path / name)

    for call in (
        lambda: scan.complete_runs(tmp_path, LOGGED),
        lambda: scan.charged_in_logs(tmp_path),
        lambda: scan.trials_of(tmp_path),
    ):
        with pytest.raises(scan.ScanError, match="unreadable") as caught:
            call()
        assert name in str(caught.value) and "1 unreadable" in str(caught.value)


def test_i_an_intents_file_with_a_valid_line_and_a_truncated_one_is_refused_in_a_scan(root: Path) -> None:
    _truncated_line(root / runlog.INTENTS_FILE)

    with pytest.raises(scan.ScanError, match=r"intents\.jsonl holds 1 unreadable") as caught:
        scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    assert not (root / "scans").exists()
    assert str(root / runlog.INTENTS_FILE) in str(caught.value)


def _prepend_reduced_run(root: Path, records: int) -> str:
    """Put a complete run of `records` one-configuration trials in front of the existing runs in both log files."""
    run_id = "20261201T000000Z-0ddba11"
    intent, rows = _valid_lines(run_id, "2026-12-01T00:00:00Z", [(f"reduced-{k}", "trial", 1) for k in range(records)])
    for name, extra in ((runlog.INTENTS_FILE, [intent]), (runlog.RUNS_FILE, rows)):
        path = root / name
        old = path.read_bytes()
        path.write_bytes(b"".join(json.dumps(row, sort_keys=True).encode() + b"\n" for row in extra) + old)
    return run_id


def test_i_a_reduced_earlier_run_is_refused_and_not_taken_as_the_first_pick(root: Path) -> None:
    reduced = _prepend_reduced_run(root, 1)

    assert scan.complete_runs(root, LOGGED)[0].run_id == reduced  # it is complete as its own plan says
    with pytest.raises(scan.ScanError, match="charged configurations") as caught:
        scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    message = str(caught.value)
    assert reduced in message and "planned 1 " in message and f"the registry says {FIXTURE_CELLS}" in message
    assert not (root / "scans").exists()


def _registry_plan(*, rename: dict[str, str] | None = None) -> list[tuple[str, str, int]]:
    """The intent plan of a full M1 run: one configuration per charged record of the registry, and a descriptive one."""
    spec = scan.STUDIES[STUDY]
    controls = {cell.baseline_id for cell in spec.cells}
    renamed = rename or {}
    plan = [(renamed.get(rid, rid), "control" if rid in controls else "trial", 1) for rid in sorted(spec.charged_ids)]
    return [*plan, ("m1-descriptive", "descriptive", 0)]


def test_i_a_picked_run_with_the_registry_ids_passes_the_check(tmp_path: Path) -> None:
    _valid_log(tmp_path, "r1", "2026-12-02T01:00:00Z", _registry_plan())

    pick = scan.complete_runs(tmp_path, LOGGED)[0]
    assert pick.planned_configurations == 52 == scan.STUDIES[STUDY].planned_cells
    assert pick.planned_ids == scan.STUDIES[STUDY].charged_ids
    # The checks of the plan pass: the scan goes on to read the run's folder, which a hand-made log does not have.
    with pytest.raises(scan.ScanError) as caught:
        scan.run_scan(tmp_path, STUDY, 0)
    assert "charged" not in str(caught.value) and "result.json" in str(caught.value)


def test_i_a_picked_run_with_52_charged_records_and_one_other_id_is_refused_naming_it(tmp_path: Path) -> None:
    spec = scan.STUDIES[STUDY]
    held = "m1-d2-20-1d-lag0"
    assert held in spec.charged_ids
    _valid_log(tmp_path, "r1", "2026-12-02T01:00:00Z", _registry_plan(rename={held: "m1-d2-21-1d-lag0"}))

    pick = scan.complete_runs(tmp_path, LOGGED)[0]
    assert pick.planned_configurations == spec.planned_cells  # the count check alone would pass it
    with pytest.raises(scan.ScanError, match="registry does not hold") as caught:
        scan.run_scan(tmp_path, STUDY, 0)

    message = str(caught.value)
    assert "run r1" in message and "m1-d2-21-1d-lag0" in message and held in message
    assert "planned 1 charged record(s)" in message and "did not plan 1 " in message
    assert not (tmp_path / "scans").exists()


def test_i_the_message_of_an_id_mismatch_lists_at_most_three_ids_of_each_side_in_order(tmp_path: Path) -> None:
    spec = scan.STUDIES[STUDY]
    renames = {rid: f"zz-other-{k}" for k, rid in enumerate(sorted(spec.charged_ids)[:5])}
    _valid_log(tmp_path, "r1", "2026-12-02T01:00:00Z", _registry_plan(rename=renames))

    with pytest.raises(scan.ScanError, match="registry does not hold") as caught:
        scan.run_scan(tmp_path, STUDY, 0)

    message = str(caught.value)
    assert "planned 5 charged record(s)" in message and "did not plan 5 " in message
    assert "zz-other-0, zz-other-1, zz-other-2" in message and "zz-other-3" not in message
    first_three = ", ".join(sorted(renames)[:3])
    assert first_three in message and sorted(renames)[3] not in message


def test_i_complete_runs_fills_the_planned_ids_with_the_charged_ids_of_the_intent_line(tmp_path: Path) -> None:
    _log(tmp_path, "r1", "2026-12-02T01:00:00Z", {"rec-a": "ok", "rec-b": "ok", "rec-desc": "ok"})

    pick = scan.complete_runs(tmp_path, LOGGED)[0]

    assert pick.planned_ids == frozenset({"rec-a", "rec-b"})  # the descriptive record is left out
    assert scan.RunPick("r", ({"commit": "a" * 40},)).planned_ids == frozenset()


def test_i_a_reduced_replacement_run_is_refused_too(root: Path, fast: None) -> None:
    second = _duplicate_run(root, "20261202T100000Z-feedbeef")
    intents, _ = runlog.read_jsonl(root / runlog.INTENTS_FILE)
    reduced = [dict(line, planned=line["planned"][:5]) if line["runId"] == second else line for line in intents]
    (root / runlog.INTENTS_FILE).write_text(
        "".join(json.dumps(line, sort_keys=True) + "\n" for line in reduced), encoding="utf-8"
    )

    with pytest.raises(scan.ScanError, match="charged configurations") as caught:
        scan.run_scan(root, STUDY, 0, replacement=second, defect_note="a defect", now=lambda: SCAN_NOW)

    assert second in str(caught.value)


def test_i_a_cell_that_qualifies_in_only_one_of_the_two_runs_does_not_qualify() -> None:
    def evaluation(outcomes: dict[str, scan.CellOutcome]) -> scan.RunEvaluation:
        pick = scan.RunPick("r", ({"commit": "a" * 40, "configHash": "c"},))
        return scan.RunEvaluation(pick, [], [], outcomes)

    first = evaluation(
        {
            "m1-d2-20-1d-lag0": _eligible("m1-d2-20-1d-lag0", 2.0),
            "m1-d2-55-1d-lag0": _eligible("m1-d2-55-1d-lag0", 2.0),
            "m1-d2-100-1d-lag0": _eligible("m1-d2-100-1d-lag0", 2.0, fail=1),
        }
    )
    second = evaluation(
        {
            "m1-d2-20-1d-lag0": _eligible("m1-d2-20-1d-lag0", 4.0),  # in both: kept, with the second run's figure
            "m1-d2-55-1d-lag0": _eligible("m1-d2-55-1d-lag0", 3.0, fail=6),  # only in the first
            "m1-d2-100-1d-lag0": _eligible("m1-d2-100-1d-lag0", 5.0),  # only in the second
        }
    )

    combined = scan.combine(first, second)

    assert [cell.spec.record_id for cell in scan.ordered_qualifying(combined)] == ["m1-d2-20-1d-lag0"]
    assert combined["m1-d2-20-1d-lag0"].excess == 4.0
    assert combined["m1-d2-100-1d-lag0"].blocked and not combined["m1-d2-100-1d-lag0"].qualifies
    assert combined["m1-d2-55-1d-lag0"].first_run_qualifies is True
    assert scan._first_failure(combined["m1-d2-100-1d-lag0"])[0] == "replacement run"


# (j) Once only.


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_j_a_second_scan_of_the_same_study_is_refused_and_changes_no_file(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)
    before = _tree_hashes(root)
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    with pytest.raises(scan.ScanError, match="runs once per module"):
        scan.run_scan(root, STUDY, 7, now=lambda: SCAN_NOW)
    capsys.readouterr()
    code = scan.main(["--out-root", str(root), "--study", STUDY, "--program-count", "7", "--briefs-dir", str(briefs)])

    assert code == 2 and _tree_hashes(root) == before
    captured = capsys.readouterr()
    assert captured.out == "" and len(captured.err.strip().splitlines()) == 1


def test_j_a_registry_miss_is_refused_by_name_and_so_is_a_bad_program_count(root: Path) -> None:
    with pytest.raises(scan.ScanError, match="not-a-study"):
        scan.run_scan(root, "not-a-study", 0)
    for bad in (-1, True, 1.5):
        with pytest.raises(scan.ScanError, match="program-count"):
            scan.run_scan(root, STUDY, bad)  # type: ignore[arg-type]
    with pytest.raises(scan.ScanError, match="scored every charged cell"):
        scan.run_scan(root / "elsewhere", STUDY, 0)
    assert not (root / "scans").exists()


# (k) Artifacts.


@pytest.mark.parametrize("name", ["trades.parquet", "daily.parquet", "records.csv"])
def test_k_a_changed_byte_in_an_artifact_is_caught_before_anything_is_computed(
    name: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pick = scan.complete_runs(root, LOGGED)[0]
    target = root / "runs" / LOGGED / pick.run_id / name
    data = bytearray(target.read_bytes())
    data[len(data) // 2] ^= 0x01
    target.write_bytes(bytes(data))
    calls: list[str] = []

    def spy(_config: dict[str, Any], _row: Any) -> scan.Market:
        calls.append("load")
        raise AssertionError("nothing is loaded before the artifacts are verified")

    monkeypatch.setattr(scan, "STUDIES", {STUDY: dataclasses.replace(scan.STUDIES[STUDY], load=spy)})

    with pytest.raises(scan.ScanError, match=name):
        scan.run_scan(root, STUDY, 0)

    assert calls == [] and not (root / "scans").exists()


def test_k_a_run_without_the_row_of_a_registry_cell_is_refused_naming_it_and_writes_nothing(root: Path) -> None:
    pick = scan.complete_runs(root, LOGGED)[0]
    spec = scan.STUDIES[STUDY]
    template = spec.cells[0]
    # The run's rows are checked against result.json first, so the registry gets the cells that the run lacks.
    extra = tuple(
        dataclasses.replace(template, record_id=f"m1-zz-extra-{k}-1d-lag0", arm_id=f"m1-zz-extra-{k}-1d-lag1")
        for k in (3, 1, 2, 0)
    )
    wider = dataclasses.replace(spec, cells=(*spec.cells, *extra))
    before = _tree_hashes(root)

    with pytest.raises(scan.ScanError, match="no row for 4 cell") as caught:
        scan.evaluate_run(root, wider, pick, trials=52, program_count=0, listed_before=set(), closed=[])

    message = str(caught.value)
    assert pick.run_id in message
    assert "m1-zz-extra-0-1d-lag0, m1-zz-extra-1-1d-lag0, m1-zz-extra-2-1d-lag0" in message
    assert "m1-zz-extra-3-1d-lag0" not in message
    assert _tree_hashes(root) == before and not (root / "scans").exists()


def test_k_a_result_file_that_disagrees_with_the_run_log_is_refused(root: Path) -> None:
    pick = scan.complete_runs(root, LOGGED)[0]
    path = root / "runs" / LOGGED / pick.run_id / scan.RESULT_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["rows"][1]["notes"] = "changed"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(scan.ScanError, match="disagrees"):
        scan.run_scan(root, STUDY, 0)


def test_k_a_report_whose_config_does_not_give_the_config_hash_is_refused(root: Path) -> None:
    pick = scan.complete_runs(root, LOGGED)[0]
    report = root / "runs" / LOGGED / pick.run_id / "report.md"
    report.write_text(report.read_text(encoding="utf-8").replace('"draws": 100', '"draws": 101'), encoding="utf-8")

    with pytest.raises(scan.ScanError, match="configHash"):
        scan.run_scan(root, STUDY, 0)


# (l) Wording and the terminal.


def _assert_clean(root: Path) -> None:
    for name in (scan.SCAN_MD, scan.SCAN_JSON):
        text = (root / "scans" / STUDY / name).read_text(encoding="utf-8")
        lowered = text.lower()
        assert [word for word in scan.FORBIDDEN_WORDS if word in lowered] == [], name
        assert "confirm" not in lowered and "valid" not in lowered.replace("invalid", ""), name
    markdown = (root / "scans" / STUDY / scan.SCAN_MD).read_text(encoding="utf-8")
    assert markdown.splitlines()[0] == runlog.MARK
    record = json.loads((root / "scans" / STUDY / scan.SCAN_JSON).read_text(encoding="utf-8"))
    assert next(iter(record)) == "mark" and record["mark"] == runlog.MARK


def test_l_the_records_of_a_no_candidate_case_use_no_forbidden_word(root: Path, fast: None) -> None:
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    _assert_clean(root)
    assert scan.NO_CANDIDATE in (root / "scans" / STUDY / scan.SCAN_MD).read_text(encoding="utf-8")


def test_l_the_records_of_a_nominee_case_use_no_forbidden_word(root: Path, fast: None, forced: None) -> None:
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    _assert_clean(root)
    text = (root / "scans" / STUDY / scan.SCAN_MD).read_text(encoding="utf-8")
    assert "Nominated for a sealed read" in text and "does not decide" in text and scan.NO_CANDIDATE not in text


def test_l_the_terminal_shows_only_the_three_paths_and_one_line(
    root: Path, fast: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(
        ["--out-root", str(root), "--study", STUDY, "--program-count", "4500", "--briefs-dir", str(briefs)]
    )

    out = capsys.readouterr()
    lines = out.out.splitlines()
    folder = root / "scans" / STUDY
    assert code == 0 and out.err == ""
    assert lines == [
        str(folder / scan.SCAN_JSON),
        str(folder / scan.SCAN_MD),
        str(folder / "brief-count.json"),
        "scan written",
    ]
    remainder = out.out
    for name in (scan.SCAN_JSON, scan.SCAN_MD, "brief-count.json"):
        remainder = remainder.replace(str(folder / name), "")
    assert not any(char.isdigit() for char in remainder)


@pytest.mark.parametrize("target", ["run_scan", "trials_of"])
def test_l_an_unexpected_exception_shows_only_its_class_name_and_no_traceback(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str, tmp_path: Path
) -> None:
    def failing(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    monkeypatch.setattr(scan, target, failing)
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(["--out-root", str(root), "--study", STUDY, "--program-count", "0", "--briefs-dir", str(briefs)])

    out = capsys.readouterr()
    assert code == 2
    assert out.err == "scan failed: ValueError\n"
    assert out.out == ""
    assert "0.123456" not in out.err + out.out and "Traceback" not in out.err
    assert not (root / "scans").exists()


def test_l_a_scan_error_still_prints_its_message(
    root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(
        ["--out-root", str(root / "elsewhere"), "--study", STUDY, "--program-count", "0", "--briefs-dir", str(briefs)]
    )

    out = capsys.readouterr()
    assert code == 2 and out.out == ""
    assert out.err.startswith("scan refused: no run of m1_atlas")


# (m) The sealed span.


def test_m_the_source_never_loads_with_the_history_end_and_reads_no_environment() -> None:
    source = Path(scan.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert "os.environ" not in source and "getenv" not in source and "import os" not in source
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "HISTORY_END" not in names and "HISTORY_END" not in {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    # HISTORY_END_MS only counts the bars of the sealed span: its two uses are the day count and the bar count.
    users = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.Assign)):
            inside = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            if "HISTORY_END_MS" in inside:
                users.append(node.name if isinstance(node, ast.FunctionDef) else "SEALED_DAYS")
    assert sorted(users) == ["SEALED_DAYS", "complete_bars_in_sealed_span"]
    loaders = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in {"read_table", "load_bars", "load_funding"}
    ]
    assert all(call.func.attr == "read_table" for call in loaders)  # only the run's own parquet files are read


def test_m_bars_planted_after_2025_never_reach_a_series(tmp_path: Path, fast: None) -> None:
    start = EXPLORE_END_MS - 90 * DAY_MS
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m1t, "START_MS", start)
        patch.setattr(m1t, "PERP_START_MS", start)
        patch.setattr(m1t, "SPOT_ONLY_DAYS", 0)
        patch.setattr(scan, "STUDIES", {STUDY: _registry_of(("1d",))})
        planted = m1t._hourly(101, 100.0)
        assert int(planted["openTime"].iloc[-1]) > EXPLORE_END_MS + 20 * DAY_MS  # 30 days of bars after 2025-01-01
        export = m1t._build_export(tmp_path / "export")
        pulls = m1t._build_pulls(tmp_path / "pulls")
        record = _run_m1(tmp_path / "run", export, pulls, ["1d"])
        paths = scan.run_scan(tmp_path / "run" / "out", STUDY, 0, now=lambda: SCAN_NOW)

    result = json.loads(paths[0].read_text(encoding="utf-8"))
    last_days = [cell["series"]["lastDay"] for cell in result["cells"] if cell["series"]]
    assert last_days and all(day < "2025-01-01" for day in last_days)
    assert max(last_days) == "2024-12-31"
    for row in record.rows:
        assert all(fig["label"] == "perp" or fig["label"] == "spot" for fig in row["figures"])
        assert row["span"][1] <= EXPLORE_END_MS


# (n) Amendment 1: funding in the series and coverage judged by gaps of the funding data.

HOUR = 3_600_000
WEEK = 7 * DAY_MS
RULE = "m1-d2-20-{}-lag0"
LABELS = {HOUR: "1h", 4 * HOUR: "4h", DAY_MS: "1d", WEEK: "1w"}


def _stepped_bars(start: int, step: int, count: int) -> pd.DataFrame:
    opens = [100.0 + (i % 7) + 0.1 * (i % 3) for i in range(count)]
    frame = _hand_bars(opens, [value + 0.5 for value in opens])
    frame["openTime"] = start + np.arange(count, dtype=np.int64) * step
    return frame


def _settlements(first: int, stop: int, step: int) -> list[int]:
    return list(range(first, stop, step))


def _hand_series(
    start: int,
    step: int,
    count: int,
    funding: pd.DataFrame,
    trades: list[tuple[int, int, bool]],
    span: tuple[int, int] | None = None,
    missing_bars: Sequence[int] = (),
) -> tuple[scan.SeriesBuild, pd.DataFrame]:
    """One coin, `count` bars of `step` from `start`, long trades given as (entry bar, exit bar, marked open).

    `missing_bars` are positions of the regular grid whose bars are absent, and the trades count the bars that remain.
    """
    symbol, cost = "AAAUSDT", 0.0005
    bars = _stepped_bars(start, step, count)
    if missing_bars:
        bars = bars.drop(index=list(missing_bars)).reset_index(drop=True)
    rows = pd.DataFrame([_hand_trade(1, entry, leave, bars, marked, step) for entry, leave, marked in trades])
    label = LABELS[step]
    record = RULE.format(label)
    returns = {symbol: bar_returns(rows, bars, cost)}
    daily = m1_atlas._daily_table(record, "perp", label, returns).to_pandas()
    settled = {symbol: trade_funding(rows, funding)}
    table = m1_atlas._trades_table(record, "perp", label, {symbol: rows}, settled, {symbol: cost}).to_pandas()
    built = scan.build_series(
        record,
        {symbol: bars},
        {symbol: cost},
        {symbol: funding},
        table,
        daily,
        step,
        {symbol: span if span is not None else (start, start + count * step)},
    )
    return built, table


@pytest.mark.parametrize("step", [HOUR, 4 * HOUR, DAY_MS])
@pytest.mark.parametrize("hours", [8.0, 4.0])
def test_n_a_trade_marked_open_at_the_end_leaves_no_uncovered_day(step: int, hours: float) -> None:
    interval = int(hours * HOUR)
    start = EXPLORE_END_MS - 20 * DAY_MS
    count = 20 * DAY_MS // step
    # The sandbox reads no settlement from 2025-01-01 00:00 on: the last one it holds is one interval before.
    times = _settlements(start - interval, EXPLORE_END_MS - interval + 1, interval)
    funding = _funding_frame(times, [0.0001] * len(times), hours)

    built, table = _hand_series(start, step, count, funding, [(2, count - 1, True)])

    assert table["markedOpen"].tolist() == [True]
    assert table["covered"].tolist() == [False]  # the study's own flag, which the scan no longer uses for coverage
    assert built.held_coin_days > 0
    assert built.uncovered_coin_days == 0 and built.uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
    assert built.has_series


def test_n_the_fixture_baseline_has_a_series_once_the_fixture_ends_where_exploration_ends(
    reloaded: Reloaded, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inverted from the old test that showed the opposite: under the per-trade flag the baseline was 7.7% uncovered
    at 1d and 41.9% at 4h, so it had no series. The fixture's data does not end at 2025-01-01, so its funding, which
    stops one interval before the last close, would be a one-instant gap of kind (c). The test sets the end of
    exploration to the fixture's last close, as it is in real data, where that settlement is sealed."""
    ends = {last for _, last in reloaded.market.hour_span.values()}
    assert len(ends) == 1
    monkeypatch.setattr(scan, "EXPLORE_END_MS", ends.pop())
    for timeframe in ("1d", "4h"):
        built = _rebuild(reloaded, f"m1-baseline-{timeframe}")
        rows = reloaded.trades[reloaded.trades["recordId"] == f"m1-baseline-{timeframe}"]
        marked = rows[rows["markedOpen"]]
        assert len(marked) == 2 and not marked["covered"].any()
        assert built.held_coin_days > 0 and built.uncovered_coin_days == 0
        assert built.uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
        assert built.has_series


def test_n_the_fixture_baseline_is_a_one_instant_gap_when_the_data_ends_before_exploration_does(
    reloaded: Reloaded,
) -> None:
    """The fixture's data ends a day or so before 2025-01-01 with its last settlement one interval before: the
    settlement at the last close is missing, so the last held bar of each coin meets a one-instant gap of kind (c)."""
    built = _rebuild(reloaded, "m1-baseline-1d")
    assert built.uncovered_by_kind == {"a": 0, "b": 0, "c": 2}  # one day for each of the two coins
    assert not built.has_series


def test_n_1w_the_last_bar_closes_before_the_end_and_the_settlement_at_that_close_is_charged() -> None:
    last_close = _stamp("2024-12-30")  # a Monday, 36 hours before the end of exploration
    start = last_close - 20 * WEEK
    times = _settlements(start - 8 * HOUR, EXPLORE_END_MS - 8 * HOUR + 1, 8 * HOUR)
    funding = _funding_frame(times, [0.0002] * len(times))

    built, table = _hand_series(start, WEEK, 20, funding, [(2, 19, True)], (start, EXPLORE_END_MS))

    assert table["covered"].tolist() == [True]  # settlements exist after the exit
    assert table["exitTime"].tolist() == [last_close]
    charges = scan.settlement_charges(table, funding)
    assert int(charges.time.max()) == last_close  # the settlement at the close of the last weekly bar is charged
    assert last_close in built.days.tolist()  # a funding-only day of the series
    assert built.uncovered_coin_days == 0 and built.held_coin_days == 18
    assert built.has_series


@pytest.mark.parametrize(
    ("missing", "days"),
    [
        (10 * DAY_MS + 8 * HOUR, [10]),  # the gap [08:00, 16:00) lies inside the bar of day 10
        (10 * DAY_MS, [9, 10]),  # the gap starts at midnight, the close of day 9 and the open of day 10
    ],
)
def test_n_one_missing_settlement_uncovers_the_days_it_touches_and_the_rest_is_charged(
    missing: int, days: list[int]
) -> None:
    start = _stamp("2021-03-01")
    times = [t for t in _settlements(start - 8 * HOUR, start + 130 * DAY_MS, 8 * HOUR) if t != start + missing]
    funding = _funding_frame(times, [0.0001] * len(times))

    built, table = _hand_series(start, DAY_MS, 120, funding, [(2, 110, False)], (start, start + 120 * DAY_MS))

    assert table["covered"].tolist() == [False]  # the study flags the whole trade
    assert built.uncovered_by_kind == {"a": len(days), "b": 0, "c": 0}
    assert built.uncovered_coin_days == len(days) and built.held_coin_days == 108
    charges = scan.settlement_charges(table, funding)
    expected = [t for t in times if start + 2 * DAY_MS < t <= start + 110 * DAY_MS]
    assert charges.time.tolist() == expected  # every settlement that exists is charged
    assert start + missing not in charges.time.tolist()
    opens = start + np.arange(120, dtype=np.int64) * DAY_MS
    held = (np.arange(120) >= 2) & (np.arange(120) < 110)
    found = scan._gap_days(scan.funding_gaps(funding, start, start + 120 * DAY_MS), opens, opens + DAY_MS, held)
    assert found["a"].tolist() == [start + day * DAY_MS for day in days]  # exactly these days and no other
    assert not found["b"].size and not found["c"].size


@pytest.mark.parametrize(
    "missing_bars",
    [(), tuple(range(21, 32))],  # none, and the 1h bars from day 0 21:00 to day 1 07:00
    ids=["no missing bar", "bars missing before the gap"],
)
def test_n_a_bar_is_open_to_open_plus_step_so_missing_bars_do_not_stretch_it_over_a_gap(
    missing_bars: tuple[int, ...],
) -> None:
    start = _stamp("2021-03-01")
    gap_start = start + DAY_MS + 8 * HOUR  # the settlement at 08:00 of day 1 is missing: gap [08:00, 16:00)
    times = [t for t in _settlements(start - 8 * HOUR, start + 10 * DAY_MS, 8 * HOUR) if t != gap_start]
    funding = _funding_frame(times, [0.0001] * len(times))
    count = 72
    last = count - len(missing_bars) - 2

    built, _ = _hand_series(start, HOUR, count, funding, [(2, last, False)], missing_bars=missing_bars)

    # Three days are held. Only day 1 meets the gap: bar 20:00 of day 0 is (20:00, 21:00] when bars are missing after
    # it, not (20:00, 08:00], so the missing bars never carry day 0 into the gap.
    assert built.held_coin_days == 3
    assert built.uncovered_by_kind == {"a": 1, "b": 0, "c": 0} and built.uncovered_coin_days == 1


def test_n_a_trade_ending_at_a_missing_settlement_is_uncovered_and_one_ending_a_bar_earlier_is_covered() -> None:
    start = _stamp("2021-03-01")
    missing = start + 10 * DAY_MS  # the settlement at midnight of day 10
    times = [t for t in _settlements(start - 8 * HOUR, start + 40 * DAY_MS, 8 * HOUR) if t != missing]
    funding = _funding_frame(times, [0.0001] * len(times))

    ends_at, _ = _hand_series(start, DAY_MS, 30, funding, [(2, 10, False)])  # last held bar closes at the missing hour
    one_before, _ = _hand_series(start, DAY_MS, 30, funding, [(2, 9, False)])

    assert ends_at.uncovered_by_kind == {"a": 1, "b": 0, "c": 0} and ends_at.held_coin_days == 8
    assert one_before.uncovered_coin_days == 0 and one_before.held_coin_days == 7


@pytest.mark.parametrize(("early", "late"), [(8.0, 4.0), (4.0, 8.0)])
def test_n_a_change_of_schedule_with_no_missing_row_is_no_gap(early: float, late: float) -> None:
    start = _stamp("2021-03-01")
    change = start + 20 * DAY_MS
    first = _settlements(start - int(early * HOUR), change, int(early * HOUR))
    second = _settlements(change, start + 60 * DAY_MS, int(late * HOUR))
    times = first + second
    hours = [early] * len(first) + [late] * len(second)
    funding = _funding_frame(times, [0.0001] * len(times), hours)

    assert scan.funding_gaps(funding, start, start + 50 * DAY_MS) == []
    built, _ = _hand_series(start, DAY_MS, 50, funding, [(2, 45, False)])
    assert built.uncovered_coin_days == 0 and built.has_series


def test_n_the_gap_rules_at_their_edges() -> None:
    start = _stamp("2021-03-01")
    close = start + 30 * DAY_MS

    def gaps(times: list[int], hours: float | list[float] = 8.0) -> list[tuple[str, int, int]]:
        frame = _funding_frame(times, [0.0001] * len(times), hours)
        return [(g.kind, g.first, g.last) for g in scan.funding_gaps(frame, start, close)]

    full = _settlements(start - 8 * HOUR, close + 1, 8 * HOUR)
    assert gaps(full) == []
    # (a) a distance of exactly the longer interval is no gap, one hour more is a gap [s1 + L, s2).
    cut = [t for t in full if t != start + 10 * DAY_MS + 8 * HOUR]  # 16 hours between two rows
    assert gaps(cut) == [("a", start + 10 * DAY_MS + 8 * HOUR, start + 10 * DAY_MS + 16 * HOUR - 1)]
    # (b) the first settlement exactly one interval after the first bar is no gap, one hour more is (B, f - I].
    assert gaps(_settlements(start + 8 * HOUR, close + 1, 8 * HOUR)) == []
    assert gaps(_settlements(start + 9 * HOUR, close + 1, 8 * HOUR)) == [("b", start + 1, start + HOUR)]
    # (c) the last close exactly one interval after the last settlement is a one-instant gap [C, C].
    assert gaps(_settlements(start - 8 * HOUR, close - 8 * HOUR + 1, 8 * HOUR)) == [("c", close, close)]
    assert gaps(_settlements(start - 8 * HOUR, close - 16 * HOUR + 1, 8 * HOUR)) == [("c", close - 8 * HOUR, close)]
    # An interval that is not stated is 8 hours.
    assert gaps(full, [float("nan")] * len(full)) == []


def test_n_first_settlement_six_hours_after_the_first_1h_bar_is_no_gap_whatever_the_cell_timeframe() -> None:
    day = _stamp("2021-03-01")
    listed = day + 10 * HOUR  # the coin is listed at 10:00: its first 1h bar opens then, its first 1d bar at 00:00
    times = _settlements(day + 16 * HOUR, day + 60 * DAY_MS, 8 * HOUR)  # the first settlement is at 16:00
    funding = _funding_frame(times, [0.0001] * len(times))

    assert scan.funding_gaps(funding, listed, day + 40 * DAY_MS) == []
    assert [g.kind for g in scan.funding_gaps(funding, day, day + 40 * DAY_MS)] == ["b"]  # the 1d open would say gap

    built, _ = _hand_series(day, DAY_MS, 40, funding, [(1, 30, False)], (listed, day + 40 * DAY_MS))
    assert built.uncovered_coin_days == 0 and built.has_series


def test_n_funding_that_starts_40_days_after_the_bars_is_a_gap_of_kind_b() -> None:
    start = _stamp("2021-03-01")
    times = _settlements(start + 40 * DAY_MS, start + 90 * DAY_MS, 8 * HOUR)
    funding = _funding_frame(times, [0.0001] * len(times))

    built, table = _hand_series(start, DAY_MS, 80, funding, [(1, 70, False)], (start, start + 80 * DAY_MS))

    assert table["covered"].tolist() == [False]
    # (B, f - I] runs to day 39 at 16:00, so the bars of days 1 to 39 meet it and no other kind appears.
    assert built.uncovered_by_kind == {"a": 0, "b": 39, "c": 0}
    assert built.held_coin_days == 69 and not built.has_series
    charges = scan.settlement_charges(table, funding)
    assert charges.time.tolist() == [t for t in times if start + DAY_MS < t <= start + 70 * DAY_MS]


def test_n_funding_that_stops_30_days_before_the_bars_end_is_a_gap_of_kind_c() -> None:
    start = _stamp("2024-01-01")
    count = (EXPLORE_END_MS - start) // DAY_MS
    stop = EXPLORE_END_MS - 30 * DAY_MS
    times = _settlements(start - 8 * HOUR, stop + 1, 8 * HOUR)  # the last settlement is 30 days before the end
    funding = _funding_frame(times, [0.0001] * len(times))

    built, _ = _hand_series(start, DAY_MS, count, funding, [(2, count - 1, True)], (start, EXPLORE_END_MS))

    assert built.uncovered_by_kind == {"a": 0, "b": 0, "c": 30}
    assert built.held_coin_days == count - 2 and not built.has_series


def test_n_the_last_close_at_the_end_of_exploration_is_no_gap_and_a_delisted_coin_gets_an_instant_gap() -> None:
    start = EXPLORE_END_MS - 30 * DAY_MS
    kept = _settlements(start - 8 * HOUR, EXPLORE_END_MS - 8 * HOUR + 1, 8 * HOUR)
    assert scan.funding_gaps(_funding_frame(kept, [0.0001] * len(kept)), start, EXPLORE_END_MS) == []
    # One settlement fewer: the last close is 16 hours after the last one, so [s + I, C) is a gap without C.
    short = kept[:-1]
    assert [
        (g.kind, g.first, g.last)
        for g in scan.funding_gaps(_funding_frame(short, [0.0001] * len(short)), start, EXPLORE_END_MS)
    ] == [("c", EXPLORE_END_MS - 8 * HOUR, EXPLORE_END_MS - 1)]

    # A delisted coin: the last bar closes at 16:00 + 8h = midnight of a day that is not the end of exploration.
    close = _stamp("2022-03-01")
    first = close - 30 * DAY_MS
    times = _settlements(first - 8 * HOUR, close - 8 * HOUR + 1, 8 * HOUR)  # the settlement at `close` is missing
    funding = _funding_frame(times, [0.0001] * len(times))
    assert [(g.kind, g.first, g.last) for g in scan.funding_gaps(funding, first, close)] == [("c", close, close)]

    ending_at, _ = _hand_series(first, DAY_MS, 30, funding, [(2, 29, True)], (first, close))
    one_before, _ = _hand_series(first, DAY_MS, 30, funding, [(2, 28, False)], (first, close))
    assert ending_at.uncovered_by_kind == {"a": 0, "b": 0, "c": 1}  # its last held bar closes at the missing hour
    assert one_before.uncovered_coin_days == 0


def test_n_a_coin_with_no_funding_rows_is_one_gap_of_kind_b_over_its_bars() -> None:
    start = _stamp("2021-03-01")
    empty = _funding_frame([], [])

    assert [(g.kind, g.first, g.last) for g in scan.funding_gaps(empty, start, start + 30 * DAY_MS)] == [
        ("b", start + 1, start + 30 * DAY_MS)
    ]
    built, table = _hand_series(start, DAY_MS, 30, empty, [(2, 25, False)])
    assert table["covered"].tolist() == [False]
    assert built.uncovered_by_kind == {"a": 0, "b": 23, "c": 0} and built.held_coin_days == 23
    assert not built.has_series
    assert scan.settlement_charges(table, empty).time.size == 0


@pytest.mark.parametrize(
    ("held", "uncovered", "passes"), [(100, 1, True), (99, 1, False), (200, 2, True), (199, 2, False)]
)
def test_n_the_one_percent_boundary_on_a_rebuilt_series(held: int, uncovered: int, passes: bool) -> None:
    start = _stamp("2021-03-01")
    times = _settlements(start - 8 * HOUR, start + 400 * DAY_MS, 8 * HOUR)
    # One missing 08:00 settlement at day 10, and a second one at day 40 when two days are wanted.
    drop = {start + 10 * DAY_MS + 8 * HOUR, start + 40 * DAY_MS + 8 * HOUR}
    if uncovered == 1:
        drop.discard(start + 40 * DAY_MS + 8 * HOUR)
    times = [t for t in times if t not in drop]
    funding = _funding_frame(times, [0.0001] * len(times))

    built, _ = _hand_series(start, DAY_MS, held + 6, funding, [(2, held + 2, False)])

    assert (built.held_coin_days, built.uncovered_coin_days) == (held, uncovered)
    assert built.has_series is passes


def test_n_rows_without_an_interval_and_rows_closer_than_their_interval_are_counted_and_listed_with_the_series() -> (
    None
):
    start = _stamp("2021-03-01")
    times = _settlements(start - 8 * HOUR, start + 40 * DAY_MS, 8 * HOUR)
    hours = [8.0] * len(times)
    hours[5] = float("nan")
    hours[9] = float("nan")
    times[20] += 4 * HOUR  # a row 4 hours after the previous one although it states 8 hours
    times[21] += 4 * HOUR
    funding = _funding_frame(times, [0.0001] * len(times), hours)

    assert scan.funding_flags(funding) == {"noInterval": 2, "tooClose": 1}
    assert scan.funding_flags(_funding_frame([], [])) == {"noInterval": 0, "tooClose": 0}
    built, _ = _hand_series(start, DAY_MS, 30, funding, [(2, 25, False)])
    assert built.funding_flags == {"AAAUSDT": {"noInterval": 2, "tooClose": 1}}
    clean, _ = _hand_series(
        start,
        DAY_MS,
        30,
        _funding_frame(times[:5] + times[22:], [0.0001] * len(times[:5] + times[22:])),
        [(2, 25, False)],
    )
    assert clean.funding_flags == {}


def test_n_the_records_carry_the_held_and_uncovered_days_by_kind_for_cell_arm_and_baseline(
    root: Path, fast: None
) -> None:
    paths = scan.run_scan(root, STUDY, 0, now=lambda: SCAN_NOW)

    result = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert result["fundingFrame"] in text and "belongs to the pull whose fingerprint the run logged" in text
    assert set(result["fundingRowChecks"]) == {"BTCUSDT", "ETHUSDT"}
    shown = 0
    for cell in result["cells"]:
        if cell["status"] == "excluded":
            continue
        for key in ("series", "delayArmSeries", "baselineSeries"):
            figures = cell[key]
            assert set(figures["uncoveredCoinDaysByKind"]) == {"a", "b", "c"}
            assert figures["heldCoinDays"] >= figures["uncoveredCoinDays"] >= 0
            assert figures["fundingRowFlags"] == {}
            shown += 1
        assert cell["delayArm"] and cell["baseline"]
    assert shown > 0
    assert "Kind a" in text and "Kind b" in text and "Kind c" in text
    for cell in result["cells"]:
        if cell["status"] != "excluded":
            assert cell["delayArm"] in text and cell["baseline"] in text
