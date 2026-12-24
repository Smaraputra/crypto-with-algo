"""Tests for sandbox.pulls archive readers and sandbox.top30 monthly volume union."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import HISTORY_END, HISTORY_END_MS
from sandbox.bars import BAR_COLUMNS, DAY_MS
from sandbox.pulls import daily_panel, load_bars, load_funding, load_metrics, open_pull
from sandbox.top30 import main, top_union

HOUR_MS = 3_600_000
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def _utc_ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    dt = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    return int((dt - _EPOCH_UTC) // timedelta(milliseconds=1))


def _kline_csv_line(
    t_ms: int,
    o: str,
    h: str,
    l: str,
    c: str,
    v: str,
    qv: str,
    n: str = "10",
    tbv: str = "5.0",
    close_ms: int | None = None,
) -> str:
    c_ms = t_ms if close_ms is None else close_ms
    return f"{t_ms},{o},{h},{l},{c},{v},{c_ms},{qv},{n},{tbv},500.0,0"


def _write_zip(path: Path, csv_name: str, csv_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(csv_name, csv_text)


def _write_pull(
    root: Path,
    dataset: str,
    symbols: list[dict[str, Any]],
    manifest_rows: list[dict[str, Any]],
    zip_contents: dict[str, str],
    *,
    history_end: str = HISTORY_END,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    plan = {"dataset": dataset, "historyEnd": history_end, "symbols": symbols}
    (root / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    manifest_text = "".join(json.dumps(row) + "\n" for row in manifest_rows)
    (root / "manifest.jsonl").write_text(manifest_text, encoding="utf-8")
    for key, csv_text in zip_contents.items():
        csv_name = Path(key).with_suffix(".csv").name
        _write_zip(root.joinpath("zips", *key.split("/")), csv_name, csv_text)
    return root


def test_1_open_pull_order_flags_and_refusals(tmp_path: Path) -> None:
    k_m1 = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-01.zip"
    k_m2 = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-02.zip"
    k_d1 = "data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2024-01-15.zip"
    k_d2 = "data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2024-02-02.zip"
    k_usdc = "data/spot/monthly/klines/USDCUSDT/1d/USDCUSDT-1d-2024-01.zip"

    line = _kline_csv_line(_utc_ms(2024, 1, 1), "10", "11", "9", "10.5", "100", "1050")
    pull_dir = _write_pull(
        tmp_path / "valid",
        "spot-1d",
        symbols=[
            {"symbol": "BTCUSDT", "flags": [], "files": 4},
            {"symbol": "USDCUSDT", "flags": ["stableOrFiat"], "files": 1},
            {"symbol": "EMPTYUSDT", "flags": ["leveraged"], "files": 0},
        ],
        # Listed intentionally out of chronological and monthly-before-daily order.
        manifest_rows=[
            {"key": k_d2, "symbol": "BTCUSDT", "period": "2024-02-02"},
            {"key": k_m2, "symbol": "BTCUSDT", "period": "2024-02"},
            {"key": k_d1, "symbol": "BTCUSDT", "period": "2024-01-15"},
            {"key": k_m1, "symbol": "BTCUSDT", "period": "2024-01"},
            {"key": k_usdc, "symbol": "USDCUSDT", "period": "2024-01"},
        ],
        zip_contents={k: line + "\n" for k in (k_m1, k_m2, k_d1, k_d2, k_usdc)},
    )

    pull = open_pull(pull_dir)
    assert pull.directory == pull_dir
    assert pull.dataset == "spot-1d"
    assert pull.flags == {
        "BTCUSDT": (),
        "USDCUSDT": ("stableOrFiat",),
        "EMPTYUSDT": ("leveraged",),
    }
    assert pull.files == {
        "BTCUSDT": (
            ("2024-01", k_m1),
            ("2024-02", k_m2),
            ("2024-01-15", k_d1),
            ("2024-02-02", k_d2),
        ),
        "USDCUSDT": (("2024-01", k_usdc),),
    }

    no_plan = tmp_path / "no_plan"
    no_plan.mkdir()
    (no_plan / "manifest.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        open_pull(no_plan)

    no_manifest = tmp_path / "no_manifest"
    no_manifest.mkdir()
    (no_manifest / "plan.json").write_text(
        json.dumps({"dataset": "spot-1d", "historyEnd": HISTORY_END, "symbols": []}),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError):
        open_pull(no_manifest)

    bad_end = _write_pull(
        tmp_path / "bad_end",
        "spot-1d",
        symbols=[],
        manifest_rows=[],
        zip_contents={},
        history_end="2026-12-01T00:00:00Z",
    )
    with pytest.raises(ValueError, match="historyEnd"):
        open_pull(bad_end)

    bad_ds = _write_pull(
        tmp_path / "bad_ds",
        "spot-4h",
        symbols=[],
        manifest_rows=[],
        zip_contents={},
    )
    with pytest.raises(ValueError, match="dataset"):
        open_pull(bad_ds)

    for missing_field in ("key", "symbol", "period"):
        row = {"key": k_usdc, "symbol": "USDCUSDT", "period": "2024-01"}
        del row[missing_field]
        bad_line = _write_pull(
            tmp_path / f"missing_{missing_field}",
            "spot-1d",
            symbols=[{"symbol": "USDCUSDT", "flags": [], "files": 1}],
            manifest_rows=[row],
            zip_contents={k_usdc: line + "\n"},
        )
        with pytest.raises(ValueError, match=missing_field):
            open_pull(bad_line)

    for bad_period in ("2024", "2024-13", "2024-02-30", "202401"):
        bad_p_dir = _write_pull(
            tmp_path / f"bad_period_{bad_period}",
            "spot-1d",
            symbols=[{"symbol": "USDCUSDT", "flags": [], "files": 1}],
            manifest_rows=[{"key": k_usdc, "symbol": "USDCUSDT", "period": bad_period}],
            zip_contents={k_usdc: line + "\n"},
        )
        with pytest.raises(ValueError, match="period"):
            open_pull(bad_p_dir)

    for idx, bad_key in enumerate(["/abs/path.zip", "../escape.zip", "data/../escape.zip"]):
        bad_k_dir = _write_pull(
            tmp_path / f"bad_key_{idx}",
            "spot-1d",
            symbols=[{"symbol": "USDCUSDT", "flags": [], "files": 1}],
            manifest_rows=[{"key": bad_key, "symbol": "USDCUSDT", "period": "2024-01"}],
            zip_contents={},
        )
        with pytest.raises(ValueError, match="key"):
            open_pull(bad_k_dir)

    missing_zip_dir = _write_pull(
        tmp_path / "missing_zip",
        "spot-1d",
        symbols=[{"symbol": "USDCUSDT", "flags": [], "files": 1}],
        manifest_rows=[{"key": k_usdc, "symbol": "USDCUSDT", "period": "2024-01"}],
        zip_contents={},
    )
    with pytest.raises(ValueError, match="missing zip"):
        open_pull(missing_zip_dir)


def test_2_load_bars_um_1h_monthly_wins_hole_fill_and_history_end(tmp_path: Path) -> None:
    t0 = _utc_ms(2024, 1, 1, 0)
    t1 = t0 + HOUR_MS
    t2 = t0 + 2 * HOUR_MS
    t3 = t0 + 3 * HOUR_MS
    t4 = t0 + 4 * HOUR_MS

    k_m = "data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-01.zip"
    k_d1 = "data/futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2024-01-01.zip"
    k_d2 = "data/futures/um/daily/klines/BTCUSDT/1h/BTCUSDT-1h-2024-01-02.zip"

    # Monthly has t0, t2 (NaN takerBuyVolume), t3; t1 is a hole.
    monthly_csv = "\n".join(
        [
            "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,tbqv,ignore",
            _kline_csv_line(t0, "10.0", "12.0", "9.0", "11.0", "100.0", "1100.0", "10", "50.0"),
            _kline_csv_line(t2, "20.0", "22.0", "19.0", "21.0", "200.0", "4200.0", "20", ""),
            _kline_csv_line(t3, "30.0", "32.0", "29.0", "31.0", "300.0", "9300.0", "30", "150.0"),
        ]
    )
    # Daily 1 fills hole t1.
    daily1_csv = _kline_csv_line(t1, "14.0", "16.0", "13.0", "15.0", "150.0", "2250.0", "15", "75.0")
    # Daily 2 overlaps t2 identically (empty takerBuyVolume), conflicts at t3, adds t4 and an after-end row.
    daily2_csv = "\n".join(
        [
            _kline_csv_line(t2, "20.0", "22.0", "19.0", "21.0", "200.0", "4200.0", "20", ""),
            _kline_csv_line(t3, "30.0", "32.0", "29.0", "999.0", "300.0", "9300.0", "30", "150.0"),
            _kline_csv_line(t4, "40.0", "42.0", "39.0", "41.0", "400.0", "16400.0", "40", "200.0"),
            _kline_csv_line(HISTORY_END_MS, "50.0", "52.0", "49.0", "51.0", "500.0", "25500.0", "50", "250.0"),
        ]
    )

    pull_dir = _write_pull(
        tmp_path / "um1h",
        "um-1h",
        symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 3}],
        manifest_rows=[
            {"key": k_d2, "symbol": "BTCUSDT", "period": "2024-01-02"},
            {"key": k_d1, "symbol": "BTCUSDT", "period": "2024-01-01"},
            {"key": k_m, "symbol": "BTCUSDT", "period": "2024-01"},
        ],
        zip_contents={k_m: monthly_csv, k_d1: daily1_csv, k_d2: daily2_csv},
    )

    pull = open_pull(pull_dir)
    df = load_bars(pull, "BTCUSDT")

    assert tuple(df.columns) == BAR_COLUMNS
    assert df["openTime"].dtype == np.dtype("int64")
    for col in BAR_COLUMNS[1:]:
        assert df[col].dtype == np.dtype("float64")
    assert df["openTime"].tolist() == [t0, t1, t2, t3, t4]
    assert df["close"].tolist() == [11.0, 15.0, 21.0, 31.0, 41.0]
    assert np.isnan(df.loc[2, "takerBuyVolume"])
    assert df.attrs["conflicts"] == 1
    assert df.attrs["duplicate_rows"] == 2
    assert df.attrs["after_end_rows"] == 1
    assert df.attrs["dropped_rows"] == 0


def test_3_load_funding_sorted_and_duplicate_rules(tmp_path: Path) -> None:
    t0 = _utc_ms(2024, 1, 1, 0)
    t1 = t0 + 8 * HOUR_MS
    t2 = t1 + 8 * HOUR_MS
    t3 = t2 + 8 * HOUR_MS

    k_m1 = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-01.zip"
    k_m2 = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-02.zip"

    csv_1 = "\n".join(
        [
            "calc_time,funding_interval_hours,last_funding_rate",
            f"{t1},,0.0002",
            f"{t0},8,0.0001",
        ]
    )
    csv_2 = "\n".join(
        [
            "calc_time,funding_interval_hours,last_funding_rate",
            f"{t1},,0.0002",
            f"{t2},4,0.0003",
            f"{t3},8,",
            f"{HISTORY_END_MS},8,0.0004",
        ]
    )

    pull = open_pull(
        _write_pull(
            tmp_path / "fund_ok",
            "um-funding",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 2}],
            manifest_rows=[
                {"key": k_m2, "symbol": "BTCUSDT", "period": "2024-02"},
                {"key": k_m1, "symbol": "BTCUSDT", "period": "2024-01"},
            ],
            zip_contents={k_m1: csv_1, k_m2: csv_2},
        )
    )
    df = load_funding(pull, "BTCUSDT")
    assert list(df.columns) == ["time", "rate", "intervalHours"]
    assert df["time"].tolist() == [t0, t1, t2]
    assert df["rate"].tolist() == [0.0001, 0.0002, 0.0003]
    assert df.loc[0, "intervalHours"] == 8.0
    assert np.isnan(df.loc[1, "intervalHours"])
    assert df.loc[2, "intervalHours"] == 4.0
    assert df.attrs["duplicate_rows"] == 1
    assert df.attrs["after_end_rows"] == 1
    assert df.attrs["dropped_rows"] == 1

    bad_pull = open_pull(
        _write_pull(
            tmp_path / "fund_conflict",
            "um-funding",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 2}],
            manifest_rows=[
                {"key": k_m1, "symbol": "BTCUSDT", "period": "2024-01"},
                {"key": k_m2, "symbol": "BTCUSDT", "period": "2024-02"},
            ],
            zip_contents={
                k_m1: csv_1,
                k_m2: f"calc_time,funding_interval_hours,last_funding_rate\n{t1},8,0.0002\n",
            },
        )
    )
    with pytest.raises(ValueError, match="funding"):
        load_funding(bad_pull, "BTCUSDT")


def test_4_load_metrics_sorted_quoted_empty_and_conflicts(tmp_path: Path) -> None:
    k_d1 = "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2024-01-01.zip"
    k_d2 = "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2024-01-02.zip"
    hdr = (
        "create_time,symbol,sum_open_interest,sum_open_interest_value,"
        "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
        "count_long_short_ratio,sum_taker_long_short_vol_ratio"
    )
    row_early = '2024-01-01 00:05:00,BTCUSDT,1000.5,50000000.0,"",1.4,1.1,0.95'
    row_late = "2024-01-01 00:10:00,BTCUSDT,1010.0,50500000.0,1.3,1.5,1.05,0.90"
    row_after = "2026-11-01 00:00:00,BTCUSDT,1020.0,51000000.0,1.2,1.4,1.0,0.85"

    pull = open_pull(
        _write_pull(
            tmp_path / "metrics_ok",
            "um-metrics",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 2}],
            manifest_rows=[
                {"key": k_d1, "symbol": "BTCUSDT", "period": "2024-01-01"},
                {"key": k_d2, "symbol": "BTCUSDT", "period": "2024-01-02"},
            ],
            zip_contents={
                k_d1: "\n".join([hdr, row_late, row_early, row_after]),
                k_d2: "\n".join([hdr, row_early]),
            },
        )
    )
    df = load_metrics(pull, "BTCUSDT")
    assert df["time"].tolist() == [_utc_ms(2024, 1, 1, 0, 5), _utc_ms(2024, 1, 1, 0, 10)]
    assert np.isnan(df.loc[0, "topTraderAccountRatio"])
    assert df.loc[0, "openInterest"] == 1000.5
    assert df.loc[1, "openInterest"] == 1010.0
    assert df.attrs["duplicate_rows"] == 1
    assert df.attrs["after_end_rows"] == 1

    bad_pull = open_pull(
        _write_pull(
            tmp_path / "metrics_conflict",
            "um-metrics",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 2}],
            manifest_rows=[
                {"key": k_d1, "symbol": "BTCUSDT", "period": "2024-01-01"},
                {"key": k_d2, "symbol": "BTCUSDT", "period": "2024-01-02"},
            ],
            zip_contents={
                k_d1: "\n".join([hdr, row_early]),
                k_d2: "\n".join([hdr, '2024-01-01 00:05:00,BTCUSDT,1000.5,50000000.0,"",1.4,1.1,0.99']),
            },
        )
    )
    with pytest.raises(ValueError, match="metrics"):
        load_metrics(bad_pull, "BTCUSDT")


def test_5_wrong_kind_and_unknown_symbol_raise(tmp_path: Path) -> None:
    k_k = "data/futures/um/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-2024-01.zip"
    k_f = "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2024-01.zip"
    k_m = "data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2024-01-01.zip"

    kline_pull = open_pull(
        _write_pull(
            tmp_path / "kline",
            "um-1h",
            symbols=[
                {"symbol": "BTCUSDT", "flags": [], "files": 1},
                {"symbol": "NOFILESUSDT", "flags": [], "files": 0},
            ],
            manifest_rows=[{"key": k_k, "symbol": "BTCUSDT", "period": "2024-01"}],
            zip_contents={k_k: _kline_csv_line(_utc_ms(2024, 1, 1), "10", "11", "9", "10", "1", "10")},
        )
    )
    with pytest.raises(ValueError):
        load_funding(kline_pull, "BTCUSDT")
    with pytest.raises(ValueError):
        load_metrics(kline_pull, "BTCUSDT")
    with pytest.raises(ValueError):
        daily_panel(kline_pull)
    with pytest.raises(KeyError):
        load_bars(kline_pull, "UNKNOWNUSDT")
    with pytest.raises(KeyError):
        load_bars(kline_pull, "NOFILESUSDT")

    fund_pull = open_pull(
        _write_pull(
            tmp_path / "fund",
            "um-funding",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 1}],
            manifest_rows=[{"key": k_f, "symbol": "BTCUSDT", "period": "2024-01"}],
            zip_contents={k_f: f"{_utc_ms(2024, 1, 1)},8,0.0001\n"},
        )
    )
    with pytest.raises(ValueError):
        load_bars(fund_pull, "BTCUSDT")
    with pytest.raises(ValueError):
        load_metrics(fund_pull, "BTCUSDT")
    with pytest.raises(KeyError):
        load_funding(fund_pull, "UNKNOWNUSDT")

    metrics_pull = open_pull(
        _write_pull(
            tmp_path / "metrics",
            "um-metrics",
            symbols=[{"symbol": "BTCUSDT", "flags": [], "files": 1}],
            manifest_rows=[{"key": k_m, "symbol": "BTCUSDT", "period": "2024-01-01"}],
            zip_contents={k_m: "2024-01-01 00:05:00,BTCUSDT,1,2,3,4,5,6\n"},
        )
    )
    with pytest.raises(ValueError):
        load_bars(metrics_pull, "BTCUSDT")
    with pytest.raises(ValueError):
        load_funding(metrics_pull, "BTCUSDT")
    with pytest.raises(KeyError):
        load_metrics(metrics_pull, "UNKNOWNUSDT")


def test_6_daily_panel_two_symbols_and_empty(tmp_path: Path) -> None:
    d0 = _utc_ms(2024, 1, 1)
    d1 = d0 + DAY_MS
    k_btc_m = "data/spot/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2024-01.zip"
    k_btc_d = "data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2024-01-01.zip"
    k_eth_m = "data/spot/monthly/klines/ETHUSDT/1d/ETHUSDT-1d-2024-01.zip"

    pull = open_pull(
        _write_pull(
            tmp_path / "panel",
            "spot-1d",
            symbols=[
                {"symbol": "ETHUSDT", "flags": [], "files": 1},
                {"symbol": "BTCUSDT", "flags": [], "files": 2},
            ],
            manifest_rows=[
                {"key": k_eth_m, "symbol": "ETHUSDT", "period": "2024-01"},
                {"key": k_btc_d, "symbol": "BTCUSDT", "period": "2024-01-01"},
                {"key": k_btc_m, "symbol": "BTCUSDT", "period": "2024-01"},
            ],
            zip_contents={
                k_eth_m: "\n".join(
                    [
                        _kline_csv_line(d1, "20", "21", "19", "20", "30.0", "600.0"),
                        _kline_csv_line(d0, "10", "11", "9", "10", "20.0", "200.0"),
                        _kline_csv_line(HISTORY_END_MS, "30", "31", "29", "30", "40.0", "1200.0"),
                    ]
                ),
                k_btc_m: "\n".join(
                    [
                        _kline_csv_line(d0, "100", "110", "90", "105", "5.0", "500.0"),
                        _kline_csv_line(d1, "105", "115", "95", "110", "6.0", "600.0"),
                    ]
                ),
                k_btc_d: "\n".join(
                    [
                        _kline_csv_line(d0, "100", "110", "90", "105", "5.0", "999.0"),
                        _kline_csv_line(HISTORY_END_MS, "120", "125", "115", "122", "7.0", "800.0"),
                    ]
                ),
            },
        )
    )
    panel = daily_panel(pull)
    assert list(panel.columns) == ["symbol", "openTime", "volume", "quoteVolume"]
    assert pd.api.types.is_string_dtype(panel["symbol"])
    assert panel["openTime"].dtype == np.dtype("int64")
    assert panel["volume"].dtype == np.dtype("float64")
    assert panel["quoteVolume"].dtype == np.dtype("float64")
    assert panel["symbol"].tolist() == ["BTCUSDT", "BTCUSDT", "ETHUSDT", "ETHUSDT"]
    assert panel["openTime"].tolist() == [d0, d1, d0, d1]
    assert panel["volume"].tolist() == [5.0, 6.0, 20.0, 30.0]
    assert panel["quoteVolume"].tolist() == [500.0, 600.0, 200.0, 600.0]
    assert panel.attrs["conflicts"] == 1
    assert panel.attrs["after_end_rows"] == 2

    empty_dir = _write_pull(tmp_path / "empty_panel", "spot-1d", symbols=[], manifest_rows=[], zip_contents={})
    empty_pull = open_pull(empty_dir)
    empty_panel = daily_panel(empty_pull)
    assert len(empty_panel) == 0
    assert list(empty_panel.columns) == ["symbol", "openTime", "volume", "quoteVolume"]
    assert pd.api.types.is_string_dtype(empty_panel["symbol"])
    assert empty_panel["openTime"].dtype == np.dtype("int64")
    assert empty_panel["volume"].dtype == np.dtype("float64")
    assert empty_panel["quoteVolume"].dtype == np.dtype("float64")
    assert empty_panel.attrs["conflicts"] == 0
    assert empty_panel.attrs["after_end_rows"] == 0


def test_7_top_union_hand_made_ranks() -> None:
    c1 = _utc_ms(2024, 2, 1)
    c2 = _utc_ms(2024, 3, 1)
    ranks = pd.DataFrame(
        {
            "closeMs": [c1, c1, c1, c2, c2, c2],
            "symbol": ["BTCUSDT", "ETHUSDT", "ADAUSDT", "ZECUSDT", "BTCUSDT", "ETHUSDT"],
            "rank": [1, 2, 3, 1, 2, 3],
            "medianQuoteVolume": [300.0, 200.0, 100.0, 400.0, 300.0, 200.0],
        }
    )
    assert top_union(ranks, 2) == ["BTCUSDT", "ETHUSDT", "ZECUSDT"]
    assert top_union(ranks.iloc[0:0], 2) == []

    bad_tops: list[Any] = [0, -1, True, False, 2.5, "2"]
    for bad_top in bad_tops:
        with pytest.raises(ValueError):
            top_union(ranks, bad_top)


def test_8_top30_main_70_days_swap_and_refuse_overwrite(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 70 daily bars starting 2024-01-01 span 2024-01-01 through 2024-03-10 (31 in Jan + 29 in leap Feb + 10 in Mar).
    # Per costs.monthly_volume_ranks: lo = 2024-01-02, hi = 2024-03-11, so the expected monthly closes are
    # 2024-02-01T00:00:00Z and 2024-03-01T00:00:00Z.
    # At 2024-02-01 (window 2024-01-02..2024-01-31): AAAUSDT=1000, BBBUSDT=500, CCCUSDT=100,
    # so top 2 are AAAUSDT and BBBUSDT.
    # At 2024-03-01 (window 2024-01-31..2024-02-29): days 35..59 (25 of 30 bars) are swapped, so
    # medians are AAAUSDT=1000, CCCUSDT=500, BBBUSDT=100 -> top 2 are AAAUSDT, CCCUSDT.
    # The top-2 union across both closes is ["AAAUSDT", "BBBUSDT", "CCCUSDT"].
    start_ms = _utc_ms(2024, 1, 1)
    manifest_rows: list[dict[str, Any]] = []
    zip_contents: dict[str, str] = {}
    symbols_meta: list[dict[str, Any]] = []

    for sym in ("AAAUSDT", "BBBUSDT", "CCCUSDT"):
        lines: list[str] = []
        for day in range(70):
            t_ms = start_ms + day * DAY_MS
            if sym == "AAAUSDT":
                qv = 1000.0
            elif sym == "BBBUSDT":
                qv = 500.0 if day < 35 else 100.0
            else:
                qv = 100.0 if day < 35 else 500.0
            lines.append(_kline_csv_line(t_ms, "10.0", "11.0", "9.0", "10.0", "10.0", f"{qv:.1f}"))
        key = f"data/futures/um/daily/klines/{sym}/1d/{sym}-1d-2024-01-01.zip"
        symbols_meta.append({"symbol": sym, "flags": [], "files": 1})
        manifest_rows.append({"key": key, "symbol": sym, "period": "2024-01-01"})
        zip_contents[key] = "\n".join(lines)

    pull_dir = _write_pull(
        tmp_path / "um1d_70d",
        "um-1d",
        symbols=symbols_meta,
        manifest_rows=manifest_rows,
        zip_contents=zip_contents,
    )
    out_file = tmp_path / "out" / "top2.json"

    rc1 = main(["--pull", str(pull_dir), "--out", str(out_file), "--top", "2"])
    assert rc1 == 0
    expected_text = json.dumps(["AAAUSDT", "BBBUSDT", "CCCUSDT"], indent=2, ensure_ascii=False) + "\n"
    assert out_file.read_text(encoding="utf-8") == expected_text

    stdout1 = capsys.readouterr().out
    assert "SANDBOX, exploration, no claim" in stdout1
    assert "um-1d" in stdout1
    assert "monthly closes: 2" in stdout1
    assert "symbols ranked at least once: 3" in stdout1
    assert "top 2 union size: 3" in stdout1
    assert "rows at or after the history end: 0" in stdout1
    assert "conflicting monthly and daily rows: 0" in stdout1
    assert "PULL DEFECT" not in stdout1

    rc2 = main(["--pull", str(pull_dir), "--out", str(out_file), "--top", "2"])
    assert rc2 == 2
    assert out_file.read_text(encoding="utf-8") == expected_text
    capsys.readouterr()

    # Empty union returns 2 without creating --out.
    empty_pull = _write_pull(tmp_path / "empty_um1d", "um-1d", symbols=[], manifest_rows=[], zip_contents={})
    empty_out = tmp_path / "empty.json"
    assert main(["--pull", str(empty_pull), "--out", str(empty_out), "--top", "2"]) == 2
    assert not empty_out.exists()
    capsys.readouterr()

    # Bad pull folder returns 2 without creating --out.
    bad_out = tmp_path / "bad.json"
    assert main(["--pull", str(tmp_path / "missing_dir"), "--out", str(bad_out), "--top", "2"]) == 2
    assert not bad_out.exists()
    capsys.readouterr()

    # Pull with an after-end row emits PULL DEFECT line.
    defect_key = "data/futures/um/daily/klines/AAAUSDT/1d/AAAUSDT-1d-2024-01-01.zip"
    defect_lines = [
        _kline_csv_line(start_ms + day * DAY_MS, "10.0", "11.0", "9.0", "10.0", "10.0", "1000.0") for day in range(70)
    ]
    defect_lines.append(_kline_csv_line(HISTORY_END_MS, "10.0", "11.0", "9.0", "10.0", "10.0", "1000.0"))
    defect_pull = _write_pull(
        tmp_path / "defect_um1d",
        "um-1d",
        symbols=[{"symbol": "AAAUSDT", "flags": [], "files": 1}],
        manifest_rows=[{"key": defect_key, "symbol": "AAAUSDT", "period": "2024-01-01"}],
        zip_contents={defect_key: "\n".join(defect_lines)},
    )
    defect_out = tmp_path / "defect.json"
    assert main(["--pull", str(defect_pull), "--out", str(defect_out), "--top", "2"]) == 0
    defect_stdout = capsys.readouterr().out
    assert "rows at or after the history end: 1" in defect_stdout
    assert f"PULL DEFECT: 1 rows at or after {HISTORY_END}" in defect_stdout


def test_9_spot_1d_btc_pull_opens_and_an_unknown_dataset_is_refused(tmp_path: Path) -> None:
    d0 = _utc_ms(2018, 1, 1)
    key = "data/spot/monthly/klines/ETHBTC/1d/ETHBTC-1d-2018-01.zip"

    def write(name: str, dataset: str) -> Path:
        return _write_pull(
            tmp_path / name,
            dataset,
            symbols=[{"symbol": "ETHBTC", "flags": [], "files": 1}],
            manifest_rows=[{"key": key, "symbol": "ETHBTC", "period": "2018-01"}],
            zip_contents={key: _kline_csv_line(d0, "10", "11", "9", "10.5", "100", "1050") + "\n"},
        )

    pull = open_pull(write("btc", "spot-1d-btc"))
    assert pull.dataset == "spot-1d-btc"
    assert load_bars(pull, "ETHBTC")["openTime"].tolist() == [d0]
    assert daily_panel(pull)["symbol"].tolist() == ["ETHBTC"]

    with pytest.raises(ValueError, match="unknown dataset"):
        open_pull(write("unknown", "spot-1d-eth"))
