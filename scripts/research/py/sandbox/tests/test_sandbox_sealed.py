"""Tests for the sealed span: the sandbox explores history that ends before 2025-01-01 00:00 UTC.

The span from `EXPLORE_END` to `HISTORY_END` is sealed (owner, 2026-12-02). No reader returns a row from it, and
the rows and files cut there are counted apart from the rows at or after `HISTORY_END`.
"""

from __future__ import annotations

import gzip
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import sandbox
from sandbox import EXPLORE_END, EXPLORE_END_MS, HISTORY_END_MS, bars, runlog, runner
from sandbox.bars import (
    DAY_MS,
    WEEK_MS,
    load_export_bars,
    load_export_funding,
    load_export_metrics,
    read_funding_file,
    read_kline_file,
    read_metrics_file,
)
from sandbox.measures import trade_funding
from sandbox.pulls import daily_panel, load_bars, load_funding, load_metrics, open_pull
from sandbox.runner import Context, Planned, Result, StudyOutput, run_study, validate_plan

HOUR_MS = 3_600_000
FIVE_MIN_MS = 300_000
COMMIT_HEX = "a" * 40
FIXED_NOW = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
PACKAGE = Path(sandbox.__file__).resolve().parent


@pytest.fixture(autouse=True)
def _fresh_counts() -> None:
    bars.reset_refused_rows()


def _utc_ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def _write_jsonl_gz(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _export(tmp_path: Path) -> Path:
    directory = tmp_path / "export"
    directory.mkdir()
    (directory / "manifest.json").write_text(json.dumps({"datasetHash": "x", "files": []}), encoding="utf-8")
    return directory


def _bar_row(t_ms: int) -> dict[str, Any]:
    return {"t": t_ms, "o": 10.0, "h": 12.0, "l": 9.0, "c": 11.0, "v": 5.0, "qv": 50.0, "n": 3, "tbv": 2.0}


def _count_for(counts: dict[str, int], path: Path) -> int:
    return counts.get(str(path.resolve()), 0)


# (a) The two constants.


def test_a_the_end_of_exploration_is_2025_01_01_and_lies_before_the_end_of_history() -> None:
    assert EXPLORE_END == "2025-01-01T00:00:00Z"
    assert EXPLORE_END_MS == _utc_ms("2025-01-01T00:00:00Z") == 1_735_689_600_000
    assert EXPLORE_END_MS < HISTORY_END_MS
    assert sandbox.HISTORY_END == "2026-11-01T00:00:00Z"


# (b) Every reader: rows before, exactly at and after the end of exploration, and at or after the history end.


def test_b_export_bars_keep_only_bars_that_close_at_or_before_the_end(tmp_path: Path) -> None:
    export = _export(tmp_path)
    hourly = [
        EXPLORE_END_MS - 2 * HOUR_MS,
        EXPLORE_END_MS - HOUR_MS,  # closes exactly at the end: kept
        EXPLORE_END_MS,
        EXPLORE_END_MS + HOUR_MS,
        HISTORY_END_MS - HOUR_MS,  # closes exactly at the history end: sealed, not refused
        HISTORY_END_MS,
        HISTORY_END_MS + HOUR_MS,
    ]
    _write_jsonl_gz(export / "perp/BTCUSDT/1h.jsonl.gz", [_bar_row(t) for t in hourly])
    # A week that opens before the end and closes after it is cut.
    monday = EXPLORE_END_MS - 2 * DAY_MS
    assert monday % WEEK_MS == 4 * DAY_MS
    _write_jsonl_gz(
        export / "candles/BTCUSDT/1w.jsonl.gz",
        [_bar_row(monday - WEEK_MS), _bar_row(monday), _bar_row(HISTORY_END_MS - 6 * DAY_MS)],
    )

    perp = load_export_bars(export, "BTCUSDT", "1h", market="perp", include_holdout_a=True, include_lockbox=True)
    assert perp.frame["openTime"].tolist() == hourly[:2]
    assert perp.sealed_rows == 3
    assert perp.after_end_rows == 2
    path = export / "perp/BTCUSDT/1h.jsonl.gz"
    assert _count_for(bars.sealed_rows(), path) == 3
    assert _count_for(bars.refused_rows(), path) == 2

    weekly = load_export_bars(export, "BTCUSDT", "1w", market="spot", include_holdout_a=True, include_lockbox=True)
    assert weekly.frame["openTime"].tolist() == [monday - WEEK_MS]
    assert weekly.sealed_rows == 1
    assert weekly.after_end_rows == 1


def test_b_export_funding_and_metrics_keep_only_rows_before_the_end(tmp_path: Path) -> None:
    export = _export(tmp_path)
    funding_times = [EXPLORE_END_MS - HOUR_MS + 5, EXPLORE_END_MS, HISTORY_END_MS - 1, HISTORY_END_MS]
    _write_jsonl_gz(
        export / "funding/BTCUSDT/settlements.jsonl.gz",
        [{"t": t, "rate": 0.0001, "intervalHours": 8} for t in funding_times],
    )
    funding = load_export_funding(export, "BTCUSDT", include_lockbox=True)
    assert funding.frame["time"].tolist() == [EXPLORE_END_MS - HOUR_MS + 5]
    assert funding.sealed_rows == 2
    assert funding.after_end_rows == 1

    metric_times = [EXPLORE_END_MS - FIVE_MIN_MS, EXPLORE_END_MS, HISTORY_END_MS - FIVE_MIN_MS, HISTORY_END_MS]
    _write_jsonl_gz(
        export / "metrics/BTCUSDT/5m.jsonl.gz",
        [{"t": t, "openInterest": 1.0} for t in metric_times],
    )
    metrics = load_export_metrics(export, "BTCUSDT", include_lockbox=True)
    assert metrics.frame["time"].tolist() == [EXPLORE_END_MS - FIVE_MIN_MS]
    assert metrics.sealed_rows == 2
    assert metrics.after_end_rows == 1

    assert _count_for(bars.sealed_rows(), export / "funding/BTCUSDT/settlements.jsonl.gz") == 2
    assert _count_for(bars.refused_rows(), export / "funding/BTCUSDT/settlements.jsonl.gz") == 1
    assert _count_for(bars.sealed_rows(), export / "metrics/BTCUSDT/5m.jsonl.gz") == 2
    assert _count_for(bars.refused_rows(), export / "metrics/BTCUSDT/5m.jsonl.gz") == 1


def _settles_before_the_end(t_ms: int) -> bool:
    """Whether `measures.trade_funding` puts a settlement stamped `t_ms` at or before one hour before the end.

    Two rows, an anchor eight hours before the end and the row under test, and one trade that exits one hour before
    the end: the trade pays the row exactly when the row's time rounded to the hour is at or before that exit.
    """
    anchor = EXPLORE_END_MS - 8 * HOUR_MS
    funding = pd.DataFrame(
        {
            "time": np.array([anchor, t_ms], dtype=np.int64),
            "rate": np.array([0.0002, 0.0001], dtype=np.float64),
            "intervalHours": np.array([8.0, 8.0]),
        }
    )
    trades = pd.DataFrame({"sign": [1], "entryTime": [anchor], "exitTime": [EXPLORE_END_MS - HOUR_MS]})
    paid = trade_funding(trades, funding)
    assert paid["covered"].tolist() == [True]
    return float(paid["fundingPaid"].iloc[0]) != 0.0


FUNDING_CUT_CASES = [
    EXPLORE_END_MS - 100,
    EXPLORE_END_MS + 3,
    EXPLORE_END_MS - HOUR_MS + 5,
    EXPLORE_END_MS - HOUR_MS // 2,  # exactly 30 minutes before the end: rounds up to the end
    EXPLORE_END_MS - HOUR_MS // 2 - 1,  # one millisecond earlier: rounds down to one hour before the end
    EXPLORE_END_MS - HOUR_MS // 2 + 1,
    EXPLORE_END_MS - HOUR_MS,
]


@pytest.mark.parametrize("t_ms", FUNDING_CUT_CASES)
def test_b_an_export_funding_row_is_cut_on_the_rounded_hour_as_trade_funding_rounds_it(
    tmp_path: Path, t_ms: int
) -> None:
    export = _export(tmp_path)
    _write_jsonl_gz(export / "funding/BTCUSDT/settlements.jsonl.gz", [{"t": t_ms, "rate": 0.0001, "intervalHours": 8}])

    funding = load_export_funding(export, "BTCUSDT", include_lockbox=True)

    kept = _settles_before_the_end(t_ms)
    assert funding.frame["time"].tolist() == ([t_ms] if kept else [])
    assert funding.sealed_rows == (0 if kept else 1)
    assert funding.after_end_rows == 0


@pytest.mark.parametrize("t_ms", FUNDING_CUT_CASES)
def test_b_an_archive_funding_row_is_cut_on_the_rounded_hour_as_trade_funding_rounds_it(
    tmp_path: Path, t_ms: int
) -> None:
    csv = tmp_path / "funding.csv"
    csv.write_text(f"{t_ms},8,0.0001\n", encoding="utf-8")

    funding = read_funding_file(csv)

    kept = _settles_before_the_end(t_ms)
    assert funding["time"].tolist() == ([t_ms] if kept else [])
    assert funding.attrs["sealed_rows"] == (0 if kept else 1)
    assert _count_for(bars.sealed_rows(), csv) == (0 if kept else 1)


def test_b_funding_rows_just_before_and_after_the_end_are_sealed_and_their_values_are_never_parsed(
    tmp_path: Path,
) -> None:
    just_before, just_after, kept = EXPLORE_END_MS - 100, EXPLORE_END_MS + 3, EXPLORE_END_MS - HOUR_MS + 5
    export = _export(tmp_path)
    _write_jsonl_gz(
        export / "funding/BTCUSDT/settlements.jsonl.gz",
        [
            {"t": just_before, "rate": "not a number", "intervalHours": "not a number"},
            {"t": just_after, "rate": "not a number", "intervalHours": "not a number"},
            {"t": kept, "rate": 0.0001, "intervalHours": 8},
        ],
    )
    csv = tmp_path / "funding.csv"
    csv.write_text(f"{just_before},x,y\n{just_after},x,y\n{kept},8,0.0001\n", encoding="utf-8")

    from_export = load_export_funding(export, "BTCUSDT", include_lockbox=True)
    from_archive = read_funding_file(csv)

    assert from_export.frame["time"].tolist() == [kept] and from_export.sealed_rows == 2
    assert from_archive["time"].tolist() == [kept] and from_archive.attrs["sealed_rows"] == 2
    assert _count_for(bars.sealed_rows(), export / "funding/BTCUSDT/settlements.jsonl.gz") == 2
    assert _count_for(bars.sealed_rows(), csv) == 2
    assert _count_for(bars.refused_rows(), csv) == 0


def test_b_the_rounding_the_funding_readers_use_is_the_one_of_trade_funding() -> None:
    for t_ms in FUNDING_CUT_CASES:
        assert (bars.funding_settlement_hour(t_ms) < EXPLORE_END_MS) == _settles_before_the_end(t_ms)


def _kline_line(open_ms: int, close_ms: int) -> str:
    return f"{open_ms},10.0,12.0,9.0,11.0,50.0,{close_ms},550.0,12,5.0,500.0,0"


def test_b_archive_kline_file_cuts_a_bar_that_closes_after_the_end(tmp_path: Path) -> None:
    csv = tmp_path / "klines.csv"
    csv.write_text(
        "\n".join(
            [
                _kline_line(EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS - 1),  # closes exactly at the end: kept
                _kline_line(EXPLORE_END_MS, EXPLORE_END_MS + DAY_MS - 1),
                _kline_line(EXPLORE_END_MS - 2 * DAY_MS, EXPLORE_END_MS + 5 * DAY_MS - 1),  # straddles the end
                _kline_line(HISTORY_END_MS - DAY_MS, HISTORY_END_MS - 1),
                _kline_line(HISTORY_END_MS, HISTORY_END_MS + DAY_MS - 1),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    frame = read_kline_file(csv)

    assert frame["openTime"].tolist() == [EXPLORE_END_MS - DAY_MS]
    assert frame.attrs["sealed_rows"] == 3
    assert frame.attrs["after_end_rows"] == 1
    assert _count_for(bars.sealed_rows(), csv) == 3
    assert _count_for(bars.refused_rows(), csv) == 1


def test_b_archive_funding_and_metrics_files_cut_rows_from_the_end(tmp_path: Path) -> None:
    funding_csv = tmp_path / "funding.csv"
    funding_csv.write_text(
        "\n".join(
            f"{t},8,0.0001" for t in (EXPLORE_END_MS - HOUR_MS + 5, EXPLORE_END_MS, HISTORY_END_MS - 1, HISTORY_END_MS)
        )
        + "\n",
        encoding="utf-8",
    )
    funding = read_funding_file(funding_csv)
    assert funding["time"].tolist() == [EXPLORE_END_MS - HOUR_MS + 5]
    assert funding.attrs["sealed_rows"] == 2
    assert funding.attrs["after_end_rows"] == 1

    metrics_csv = tmp_path / "metrics.csv"
    metrics_csv.write_text(
        "\n".join(
            f"{stamp},BTCUSDT,1,2,3,4,5,6"
            for stamp in (
                "2024-12-31 23:55:00",
                "2025-01-01 00:00:00",
                "2026-10-31 23:55:00",
                "2026-11-01 00:00:00",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    metrics = read_metrics_file(metrics_csv)
    assert metrics["time"].tolist() == [EXPLORE_END_MS - FIVE_MIN_MS]
    assert metrics.attrs["sealed_rows"] == 2
    assert metrics.attrs["after_end_rows"] == 1

    assert _count_for(bars.sealed_rows(), funding_csv) == 2
    assert _count_for(bars.refused_rows(), funding_csv) == 1
    assert _count_for(bars.sealed_rows(), metrics_csv) == 2
    assert _count_for(bars.refused_rows(), metrics_csv) == 1


def _write_pull(
    root: Path,
    dataset: str,
    manifest: list[tuple[str, str, str, str | bytes]],
    *,
    history_end: str = sandbox.HISTORY_END,
) -> Path:
    """A pull folder. Each manifest entry is (symbol, period, key, zip content), bytes being written as they are."""
    root.mkdir(parents=True, exist_ok=True)
    symbols = sorted({symbol for symbol, _period, _key, _content in manifest})
    plan = {"dataset": dataset, "historyEnd": history_end, "symbols": [{"symbol": s, "flags": []} for s in symbols]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    lines = []
    for symbol, period, key, content in manifest:
        lines.append(json.dumps({"key": key, "symbol": symbol, "period": period}))
        target = root.joinpath("zips", *key.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr(Path(key).with_suffix(".csv").name, content)
    (root / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def _kline_text(*pairs: tuple[int, int]) -> str:
    return "\n".join(_kline_line(open_ms, close_ms) for open_ms, close_ms in pairs) + "\n"


def test_b_load_bars_and_daily_panel_cut_each_file_and_keep_the_counts_apart(tmp_path: Path) -> None:
    key = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-12.zip"
    text = _kline_text(
        (EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS - 1),  # closes exactly at the end: kept
        (EXPLORE_END_MS, EXPLORE_END_MS + DAY_MS - 1),
        (HISTORY_END_MS - DAY_MS, HISTORY_END_MS - 1),
        (HISTORY_END_MS, HISTORY_END_MS + DAY_MS - 1),
    )
    pull = open_pull(_write_pull(tmp_path / "spot-1d", "spot-1d", [("BTCUSDT", "2024-12", key, text)]))

    frame = load_bars(pull, "BTCUSDT")
    assert frame["openTime"].tolist() == [EXPLORE_END_MS - DAY_MS]
    assert frame.attrs["sealed_rows"] == 2
    assert frame.attrs["after_end_rows"] == 1
    assert frame.attrs["sealed_files"] == 0

    panel = daily_panel(pull)
    assert panel["openTime"].tolist() == [EXPLORE_END_MS - DAY_MS]
    assert panel.attrs["sealed_rows"] == 2
    assert panel.attrs["after_end_rows"] == 1
    assert panel.attrs["sealed_files"] == 0

    path = pull.directory / "zips" / key
    assert _count_for(bars.sealed_rows(), path) == 2
    assert _count_for(bars.refused_rows(), path) == 1


def test_b_load_funding_and_load_metrics_cut_each_file_and_keep_the_counts_apart(tmp_path: Path) -> None:
    funding_key = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-12.zip"
    funding_text = "calc_time,funding_interval_hours,last_funding_rate\n" + "".join(
        f"{t},8,0.0001\n" for t in (EXPLORE_END_MS - HOUR_MS + 5, EXPLORE_END_MS, HISTORY_END_MS - 1, HISTORY_END_MS)
    )
    funding_pull = open_pull(
        _write_pull(tmp_path / "um-funding", "um-funding", [("BTCUSDT", "2024-12", funding_key, funding_text)])
    )
    funding = load_funding(funding_pull, "BTCUSDT")
    assert funding["time"].tolist() == [EXPLORE_END_MS - HOUR_MS + 5]
    assert funding.attrs["sealed_rows"] == 2
    assert funding.attrs["after_end_rows"] == 1

    metrics_key = "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2024-12-31.zip"
    header = (
        "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
        "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
    )
    metrics_text = (
        "\n".join(
            [
                header,
                *(
                    f"{stamp},BTCUSDT,1,2,3,4,5,6"
                    for stamp in (
                        "2024-12-31 23:55:00",
                        "2025-01-01 00:00:00",
                        "2026-10-31 23:55:00",
                        "2026-11-01 00:00:00",
                    )
                ),
            ]
        )
        + "\n"
    )
    metrics_pull = open_pull(
        _write_pull(tmp_path / "um-metrics", "um-metrics", [("BTCUSDT", "2024-12-31", metrics_key, metrics_text)])
    )
    metrics = load_metrics(metrics_pull, "BTCUSDT")
    assert metrics["time"].tolist() == [EXPLORE_END_MS - FIVE_MIN_MS]
    assert metrics.attrs["sealed_rows"] == 2
    assert metrics.attrs["after_end_rows"] == 1


# (c) A file whose period lies wholly in the sealed span is never opened.


def test_c_a_pull_file_of_a_sealed_period_is_not_opened(tmp_path: Path) -> None:
    sealed_month = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2025-01.zip"
    sealed_day = "data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2025-02-03.zip"
    last_month = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-12.zip"
    last_day = "data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2024-12-31.zip"
    late_month = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2026-11.zip"
    pull = open_pull(
        _write_pull(
            tmp_path / "spot-1d",
            "spot-1d",
            [
                ("BTCUSDT", "2025-01", sealed_month, b"not a zip"),
                ("BTCUSDT", "2025-02-03", sealed_day, b"not a zip either"),
                (
                    "BTCUSDT",
                    "2024-12",
                    last_month,
                    _kline_text((EXPLORE_END_MS - 2 * DAY_MS, EXPLORE_END_MS - DAY_MS - 1)),
                ),
                ("BTCUSDT", "2024-12-31", last_day, _kline_text((EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS - 1))),
                # A period at or after the history end keeps today's treatment: opened, and its rows refused.
                ("BTCUSDT", "2026-11", late_month, _kline_text((HISTORY_END_MS, HISTORY_END_MS + DAY_MS - 1))),
            ],
        )
    )

    frame = load_bars(pull, "BTCUSDT")

    assert frame["openTime"].tolist() == [EXPLORE_END_MS - 2 * DAY_MS, EXPLORE_END_MS - DAY_MS]
    assert frame.attrs["sealed_files"] == 2
    assert frame.attrs["sealed_rows"] == 0
    assert frame.attrs["after_end_rows"] == 1
    sealed_paths = {str((pull.directory / "zips" / key).resolve()) for key in (sealed_month, sealed_day)}
    assert set(bars.sealed_files()) == sealed_paths
    assert set(bars.sealed_rows()) == set()
    assert list(bars.refused_rows().values()) == [1]

    panel = daily_panel(pull)
    assert panel.attrs["sealed_files"] == 2


def test_c_a_sealed_file_is_skipped_by_the_funding_and_metrics_loaders_too(tmp_path: Path) -> None:
    funding_key = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2025-01.zip"
    funding_pull = open_pull(
        _write_pull(tmp_path / "um-funding", "um-funding", [("BTCUSDT", "2025-01", funding_key, b"corrupt")])
    )
    funding = load_funding(funding_pull, "BTCUSDT")
    assert funding.empty
    assert funding.attrs["sealed_files"] == 1

    metrics_key = "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2025-01-01.zip"
    metrics_pull = open_pull(
        _write_pull(tmp_path / "um-metrics", "um-metrics", [("BTCUSDT", "2025-01-01", metrics_key, b"corrupt")])
    )
    metrics = load_metrics(metrics_pull, "BTCUSDT")
    assert metrics.empty
    assert metrics.attrs["sealed_files"] == 1


def test_c_a_pull_still_names_the_history_end_in_its_plan(tmp_path: Path) -> None:
    key = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-12.zip"
    root = _write_pull(
        tmp_path / "spot-1d",
        "spot-1d",
        [("BTCUSDT", "2024-12", key, _kline_text((EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS - 1)))],
        history_end=EXPLORE_END,
    )
    with pytest.raises(ValueError, match="historyEnd"):
        open_pull(root)


# (d) The runner.


def _inputs(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT_HEX}\n", encoding="utf-8")
    pulled = tmp_path / "pulled"
    key = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-12.zip"
    sealed_key = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2025-01.zip"
    text = "calc_time,funding_interval_hours,last_funding_rate\n" + "".join(
        f"{t},8,0.0001\n" for t in (EXPLORE_END_MS - HOUR_MS + 5, EXPLORE_END_MS, HISTORY_END_MS - 1)
    )
    _write_pull(
        pulled,
        "um-funding",
        [("BTCUSDT", "2024-12", key, text), ("BTCUSDT", "2025-01", sealed_key, b"never opened")],
    )
    (pulled / "SHA256SUMS").write_text("0  x\n", encoding="utf-8")
    config = {
        "include_holdout_a": True,
        "include_lockbox": False,
        "seed": 7,
        "datasets": [{"id": "pulls", "path": str(pulled), "kind": "sums"}],
    }
    return revision, config


def _planned(span: tuple[int, int]) -> Planned:
    return Planned(
        record_id="trial-1",
        kind="descriptive",
        universe="BTCUSDT",
        span=span,
        input="price-ohlcv",
        horizon="1h",
        target="direction",
        configurations=0,
    )


def test_d_the_runner_refuses_a_span_after_the_end_of_exploration() -> None:
    validate_plan([_planned((EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS))])
    with pytest.raises(runner.RunnerError, match=r"EXPLORE_END.*sealed"):
        validate_plan([_planned((EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS + 1))])
    with pytest.raises(runner.RunnerError, match=r"EXPLORE_END.*sealed"):
        validate_plan([_planned((EXPLORE_END_MS, HISTORY_END_MS))])


def test_d_the_runner_writes_the_end_into_the_rows_and_reports_the_sealed_counts(tmp_path: Path) -> None:
    revision, config = _inputs(tmp_path)

    def run_fn(context: Context, _planned: list[Planned]) -> StudyOutput:
        frame = load_funding(open_pull(context.paths["pulls"]), "BTCUSDT")
        assert frame["time"].tolist() == [EXPLORE_END_MS - HOUR_MS + 5]
        return StudyOutput(results=[Result(record_id="trial-1")])

    class Study:
        def plan(self, _context: Context) -> list[Planned]:
            return [_planned((EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS))]

        def causal_cases(self, _context: Context) -> list[Any]:
            return []

        def run(self, context: Context, planned: list[Planned]) -> StudyOutput:
            return run_fn(context, planned)

    out = tmp_path / "out"
    record = run_study(Study(), "sandbox.studies.demo", config, out, revision_file=revision, now=lambda: FIXED_NOW)

    assert [row["exploreEnd"] for row in record.rows] == [EXPLORE_END]
    assert [row["historyEnd"] for row in record.rows] == [sandbox.HISTORY_END]
    logged = [json.loads(line) for line in (out / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    assert [row["exploreEnd"] for row in logged] == [EXPLORE_END]
    result = json.loads((record.run_dir / "result.json").read_text(encoding="utf-8"))
    assert [row["exploreEnd"] for row in result["rows"]] == [EXPLORE_END]
    intents = [json.loads(line) for line in (out / runlog.INTENTS_FILE).read_text(encoding="utf-8").splitlines()]
    assert [row["exploreEnd"] for row in intents] == [EXPLORE_END]

    report = (record.run_dir / "report.md").read_text(encoding="utf-8").splitlines()
    assert f"| explore end (exclusive) | {EXPLORE_END} |" in report
    assert f"| history end (exclusive) | {sandbox.HISTORY_END} |" in report
    sealed = [line for line in report if line.startswith("SEALED:")]
    assert sealed == [
        f"SEALED: dataset pulls holds 1 files and 2 rows from {EXPLORE_END} onward, not read (owner, 2026-12-02)."
    ]
    assert not any(line.startswith("PULL DEFECT") for line in report)
    assert "| rows refused at the history end: pulls | 0 |" in report


def test_d_no_environment_variable_or_config_key_sets_the_end() -> None:
    sources = {path: path.read_text(encoding="utf-8") for path in PACKAGE.rglob("*.py") if "tests" not in path.parts}
    assert sources, "the package sources were not found"
    for path, text in sources.items():
        for number, line in enumerate(text.splitlines(), start=1):
            if re.search(r"EXPLORE_END|explore_end|exploreEnd", line):
                assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line), (
                    f"{path.name}:{number} lets something other than the code set the end: {line.strip()}"
                )
    # The constants are defined once, in the package's own module, as plain literals.
    defined = [
        path.name for path, text in sources.items() if re.search(r"^EXPLORE_END(_MS)?\s*=", text, flags=re.MULTILINE)
    ]
    assert defined == ["__init__.py"]
    init_text = sources[PACKAGE / "__init__.py"]
    assert 'EXPLORE_END = "2025-01-01T00:00:00Z"' in init_text
    assert "EXPLORE_END_MS = 1_735_689_600_000" in init_text
    # No config key or flag of the runner or of M1 names the end, and every environment variable is known.
    for path, text in sources.items():
        for name in re.findall(r"environ(?:\.get)?\(\s*\"([A-Z0-9_]+)\"|getenv\(\s*\"([A-Z0-9_]+)\"", text):
            assert not any("EXPLORE" in part or "SEAL" in part for part in name), (path.name, name)
    assert not re.search(r"add_argument\([^)]*(explore|seal)", "\n".join(sources.values()), flags=re.IGNORECASE)
