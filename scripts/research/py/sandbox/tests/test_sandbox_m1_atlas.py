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
from sandbox import HISTORY_END, causality, runner
from sandbox.atlas import against_band, bar_returns, outside_share_consistent, pooled_per_bar
from sandbox.bars import DAY_MS, load_export_bars, resample
from sandbox.costs import BINANCE_FUTURES_TAKER_FEE, cost_per_side
from sandbox.episodes import EPISODE_COLUMNS, channel_breakout
from sandbox.measures import rule_trades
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
}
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


def _build_export(directory: Path, *, without_spot: tuple[str, ...] = ()) -> Path:
    """An export whose spot files cover all 120 days and whose perp files start on day 40."""
    files: list[dict[str, str]] = []
    for position, symbol in enumerate(SYMBOLS):
        spot = _hourly(100 + position, 100.0 / (position + 1))
        perp = spot[spot["openTime"] >= PERP_START_MS].reset_index(drop=True)
        perp[["open", "high", "low", "close"]] = perp[["open", "high", "low", "close"]] * 1.001
        for folder, hourly in (("candles", spot), ("perp", perp)):
            if folder == "candles" and symbol in without_spot:
                continue
            for timeframe in ("1h", "4h", "1d"):
                frame = hourly if timeframe == "1h" else resample(hourly, "1h", timeframe)[0]
                rows = frame.rename(columns=_EXPORT_NAMES).to_dict("records")
                files.append(_write_rows(directory, f"{folder}/{symbol}/{timeframe}.jsonl.gz", rows))

    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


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
                month = datetime.fromtimestamp(time_ms / 1000, tz=UTC).strftime("%Y-%m")
                rate = 0.0001 * (1 if k % 5 else -1)
                by_month.setdefault(month, []).append(f"{time_ms + 1},8,{rate}")
        else:
            by_month["2021-02"] = []
        entries.append({"symbol": symbol, "flags": [], "files": len(by_month)})
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            path = directory.joinpath("zips", *key.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(f"{symbol}-fundingRate-{month}.csv", "\n".join([header, *lines]) + "\n")
            manifest.append({"key": key, "symbol": symbol, "period": month})
            sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
    plan = {"dataset": "um-funding", "historyEnd": HISTORY_END, "symbols": entries, "toMonth": "2026-10"}
    (directory / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


def _config(export: Path, funding: Path, timeframes: list[str], **changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": 20261202,
        "datasets": [
            {"id": "p3c", "path": str(export), "kind": "export"},
            {"id": "um-funding", "path": str(funding), "kind": "sums"},
        ],
        "symbols": list(SYMBOLS),
        "timeframes": list(timeframes),
        "draws": 100,
        "d3_draws_1h": 100,
        "nulls": list(NULLS),
    }
    config.update(changes)
    return config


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


def _loaded(export: Path, funding: Path, run_dir: Path, timeframes: list[str], **changes: Any):
    """Settings, coins and surrogate inputs, as `run` builds them."""
    context = _context(_config(export, funding, timeframes, **changes), run_dir)
    settings = m1_atlas.parse_config(context.config)
    data = m1_atlas.load_market(context, settings)
    return settings, data, m1_atlas.draw_inputs(data, settings)


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_export(tmp_path_factory.mktemp("m1-export"))


@pytest.fixture(scope="module")
def funding_pull(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_funding_pull(tmp_path_factory.mktemp("m1-funding"))


@pytest.fixture(scope="module")
def full_run(
    export: Path, funding_pull: Path, tmp_path_factory: pytest.TempPathFactory
) -> tuple[runner.RunRecord, Path]:
    root = tmp_path_factory.mktemp("m1-full")
    revision = root / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(m1_atlas.WORKERS_ENV, raising=False)
        record = runner.run_study(
            m1_atlas,
            STUDY,
            _config(export, funding_pull, ["4h", "1d"]),
            root / "out",
            revision_file=revision,
            now=lambda: FIXED_NOW,
        )
    return record, root / "out"


# 1. The plan.


def test_1_plan_over_all_timeframes_charges_52(
    export: Path, funding_pull: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    context = _context(_config(export, funding_pull, ALL_TIMEFRAMES), tmp_path / "run")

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


def test_1_a_coin_without_a_spot_file_has_no_spot_era(funding_pull: Path, tmp_path: Path) -> None:
    directory = _build_export(tmp_path / "ds", without_spot=("ETHUSDT",))

    settings, data, inputs = _loaded(directory, funding_pull, tmp_path / "run", ALL_TIMEFRAMES)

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
    config = _config(Path("/p3c"), Path("/um-funding"), ["4h"])
    config[key] = value

    with pytest.raises(ValueError, match=key):
        m1_atlas.parse_config(config)


def test_2_missing_and_unknown_keys_are_refused() -> None:
    config = _config(Path("/p3c"), Path("/um-funding"), ["1d", "4h"], d3_draws_1h=0)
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
    config = _config(Path("/p3c"), Path("/um-funding"), ["4h"])
    del config["nulls"]

    with pytest.raises(ValueError, match="missing.*nulls"):
        m1_atlas.parse_config(config)


def test_2_the_refusal_of_the_nulls_names_the_clarification() -> None:
    config = _config(Path("/p3c"), Path("/um-funding"), ["4h"], nulls=["joint-block-shuffle"])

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
    for heading in ("## Catalogue", "## BTCUSDT lateness at 1h and 1d", "## What this cannot show"):
        assert heading in report
    assert "A p value over 26 rows and two eras" in report
    assert "Two nulls, 100 draws of each for every segment" in report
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
def test_4_observed_net_per_bar_recomputes_from_the_bars(
    export: Path, full_run: tuple[runner.RunRecord, Path], era: str
) -> None:
    record, _ = full_run
    row = next(row for row in record.rows if row["recordId"] == "m1-d2-20-4h-lag0")
    figure = next(figure for figure in row["figures"] if figure["label"] == era)

    frames: list[pd.DataFrame] = []
    trade_count = 0
    net_of_trades = 0.0
    for symbol in SYMBOLS:
        bars = load_export_bars(export, symbol, "4h", market=era, include_holdout_a=True, include_lockbox=True).frame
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
    files = {name: (run_dir / name).read_bytes() for name in output.artifacts if name.endswith(".csv")}
    return nulls, files, pq.read_table(run_dir / "catalogue.parquet").to_pandas(), output.sections


def _null_rows(files: dict[str, bytes], null: str) -> pd.DataFrame:
    """The rows of one null in a run's nulls.csv."""
    frame = pd.read_csv(io.BytesIO(files["nulls.csv"]))
    return frame[frame["null"] == null].reset_index(drop=True)


def test_5_same_config_same_draws_for_any_number_of_workers(
    export: Path, funding_pull: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(export, funding_pull, ["1d"], symbols=["BTCUSDT"])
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


def test_5_a_draw_without_d3_holds_no_d3_row(export: Path, funding_pull: Path, tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, funding_pull, tmp_path / "run", ["1h"], d3_draws_1h=10)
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


def test_5_eras_and_draws_use_their_own_random_numbers(export: Path, funding_pull: Path, tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, funding_pull, tmp_path / "run", ["4h"])

    first = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 0, True))
    second = m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 1, True))
    other_seed = m1_atlas.surrogate_draw(inputs, settings.seed + 1, m1_atlas.DrawTask("perp", "4h", 0, True))

    assert first.nets != second.nets
    assert first.nets != other_seed.nets


def test_5_each_null_has_its_own_seed_and_the_block_shuffle_seed_is_unchanged(
    export: Path, funding_pull: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _, inputs = _loaded(export, funding_pull, tmp_path / "run", ["4h"])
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


def test_5_an_unknown_null_is_refused(export: Path, funding_pull: Path, tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, funding_pull, tmp_path / "run", ["4h"])

    with pytest.raises(ValueError, match="unknown null"):
        m1_atlas.surrogate_draw(inputs, settings.seed, m1_atlas.DrawTask("perp", "4h", 0, True, "joint-nothing"))


def test_5_the_draws_come_back_by_null_era_and_timeframe(export: Path, funding_pull: Path, tmp_path: Path) -> None:
    settings, _, inputs = _loaded(export, funding_pull, tmp_path / "run", ["1d"], symbols=["BTCUSDT"])

    outcomes = m1_atlas._run_draws(inputs, settings, 1)

    assert list(outcomes) == [(null, era, "1d") for null in NULLS for era in ("perp", "spot")]
    assert all(len(draws) == 100 for draws in outcomes.values())
    assert all(draw.skipped == {} for draw in outcomes[(NULLS[1], "perp", "1d")])
    assert all(set(draw.skipped) == {"BTCUSDT"} for draw in outcomes[(NULLS[0], "perp", "1d")])


def test_5_weekly_segments_without_episodes_still_make_the_tables(
    export: Path, funding_pull: Path, tmp_path: Path
) -> None:
    settings, data, inputs = _loaded(export, funding_pull, tmp_path / "run", ["1w"])

    tables = m1_atlas._describe(data, inputs)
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
    funding_pull: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, funding_pull, ["1h", "1d"], d3_draws_1h=10)), encoding="utf-8")
    working = tmp_path / "cwd"
    working.mkdir()
    monkeypatch.chdir(working)
    before = _files(tmp_path, export, funding_pull)

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines[:-1]] == ["perp 1h", "perp 1d", "spot 1h", "spot 1d"]
    assert lines[0].endswith("D3 in 10") and lines[1].endswith("D3 in 100")
    assert all(f"{null} one draw " in line for line in lines[:-1] for null in NULLS)
    assert lines[-1].startswith("total: ") and "hours" in lines[-1]
    assert _files(tmp_path, export, funding_pull) == before


def test_6_timing_tool_exits_2_for_a_bad_config(
    export: Path, funding_pull: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, funding_pull, ["1d"], draws=5)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 2
    assert capsys.readouterr().err.startswith("bad config: ")
    assert m1_atlas.main(["time", "--config", str(tmp_path / "absent.json")]) == 2


def test_6_timing_tool_exits_0_on_the_pulled_funding(
    export: Path,
    funding_pull: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, funding_pull, ["1d"], draws=100)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines()[-1].startswith("total: ")
    data = m1_atlas.load_market(
        _context(_config(export, funding_pull, ["1d"]), tmp_path / "run"),
        m1_atlas.parse_config(_config(export, funding_pull, ["1d"])),
    )
    for coin in data.values():
        assert list(coin.funding.columns) == ["time", "rate", "intervalHours"]
        assert list(coin.funding.index) == list(range(len(coin.funding)))
        assert len(coin.funding) == (TOTAL_DAYS - SPOT_ONLY_DAYS) * 3
        # The pull keeps the archive's millisecond past the hour, the rounding is the funding measure's.
        assert (coin.funding["time"] % HOUR_MS == 1).all()


@pytest.mark.parametrize("empty", [(), ("ETHUSDT",)])
def test_6_a_coin_without_funding_in_the_pull_exits_2_and_is_named(
    export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], empty: tuple[str, ...]
) -> None:
    # Without ETHUSDT in the pull at all, or with an ETHUSDT file that holds only the header.
    pull = _build_funding_pull(
        tmp_path / "funding", symbols=("BTCUSDT", "ETHUSDT") if empty else ("BTCUSDT",), empty=empty
    )
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(_config(export, pull, ["1d"], draws=100)), encoding="utf-8")

    assert m1_atlas.main(["time", "--config", str(config_file)]) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("bad config: ETHUSDT: no funding rows in the pull ")
    assert str(pull) in lines[0]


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
