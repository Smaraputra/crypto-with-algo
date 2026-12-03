"""Tests for sandbox.bars export readers, raw Binance archive readers, and resampling."""

from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import data as r4_data
from r4.data import PERP_INTRADAY_END, SPOT_DAILY_END
from sandbox import HISTORY_END, HISTORY_END_MS
from sandbox import bars as bars_module
from sandbox.bars import (
    BAR_COLUMNS,
    DAY_MS,
    WEEK_MS,
    load_export_bars,
    load_export_funding,
    load_export_metrics,
    parse_archive_time,
    read_funding_file,
    read_kline_file,
    read_kline_files,
    read_metrics_file,
    resample,
)

HOUR_MS = 3_600_000
JAN_01_2024_MS = 1_704_067_200_000
# The real lockbox of r4 starts in the sealed span, so these tests move it to 2024-07-01 to keep the flag in play.
TEST_LOCKBOX_START = 1_719_792_000_000


@pytest.fixture
def history_end_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Move the end of exploration onto the history end, for the two tests of the history-end refusal.

    Those tests plant rows just before `HISTORY_END_MS` and expect them back. Since the seal such rows are sealed,
    which `test_sandbox_sealed.py` covers. With both ends on one instant no row is sealed, so the refusal at the
    history end is tested on its own and every assertion keeps its meaning.
    """
    monkeypatch.setattr(bars_module, "EXPLORE_END_MS", HISTORY_END_MS)


def _write_manifest(ds_dir: Path) -> None:
    ds_dir.mkdir(parents=True, exist_ok=True)
    with open(ds_dir / "manifest.json", "w", encoding="utf-8") as f:
        json.dump({"datasetHash": "x", "files": []}, f)


def _write_jsonl_gz(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def _write_zip(path: Path, entries: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in entries.items():
            zf.writestr(name, text)
    return path


def _bar_row(t_ms: int, base: float, *, include_extra: bool = True) -> dict[str, Any]:
    row: dict[str, Any] = {
        "t": t_ms,
        "o": base,
        "h": base + 2.0,
        "l": base - 1.0,
        "c": base + 1.0,
        "v": 10.0 * base,
    }
    if include_extra:
        row["qv"] = 100.0 * base
        row["n"] = int(5 * base)
        row["tbv"] = 4.0 * base
    return row


def _kline_csv_line(
    t_text: str,
    o: str,
    h: str,
    l: str,
    c: str,
    v: str,
    qv: str = "1000.0",
    n: str = "25",
    tbv: str = "5.0",
) -> str:
    return f"{t_text},{o},{h},{l},{c},{v},{t_text},{qv},{n},{tbv},500.0,0"


def test_1_export_spot_1d_holdout_a_boundary(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    t_oct30 = SPOT_DAILY_END - DAY_MS
    t_oct31 = SPOT_DAILY_END
    t_nov01 = SPOT_DAILY_END + DAY_MS
    rows = [_bar_row(t_oct30, 10.0), _bar_row(t_oct31, 20.0), _bar_row(t_nov01, 30.0)]
    _write_jsonl_gz(ds_dir / "candles/BTCUSDT/1d.jsonl.gz", rows)

    res_no = load_export_bars(ds_dir, "BTCUSDT", "1d", market="spot", include_holdout_a=False, include_lockbox=False)
    assert res_no.path == "candles/BTCUSDT/1d.jsonl.gz"
    assert res_no.holdout_a_rows == 0
    assert res_no.lockbox_rows == 0
    assert tuple(res_no.frame.columns) == BAR_COLUMNS
    assert res_no.frame["openTime"].dtype == np.dtype("int64")
    for col in BAR_COLUMNS[1:]:
        assert res_no.frame[col].dtype == np.dtype("float64")
    assert res_no.frame["openTime"].tolist() == [t_oct31, t_nov01]
    assert res_no.frame["close"].tolist() == [21.0, 31.0]

    res_yes = load_export_bars(ds_dir, "BTCUSDT", "1d", market="spot", include_holdout_a=True, include_lockbox=False)
    assert res_yes.path == "candles/BTCUSDT/1d.jsonl.gz"
    assert res_yes.holdout_a_rows == 1
    assert res_yes.lockbox_rows == 0
    assert res_yes.frame["openTime"].tolist() == [t_oct30, t_oct31, t_nov01]
    assert res_yes.frame["open"].tolist() == [10.0, 20.0, 30.0]


def test_2_export_perp_1h_four_flag_combinations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r4_data, "LOCKBOX_START", TEST_LOCKBOX_START)
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    t_holdout = PERP_INTRADAY_END - HOUR_MS
    t_main = PERP_INTRADAY_END + HOUR_MS
    t_lockbox = TEST_LOCKBOX_START
    rows = [_bar_row(t_main, 20.0), _bar_row(t_lockbox, 30.0), _bar_row(t_holdout, 10.0)]
    _write_jsonl_gz(ds_dir / "perp/ETHUSDT/1h.jsonl.gz", rows)

    cases = [
        (False, False, [t_main], 0, 0),
        (False, True, [t_main, t_lockbox], 0, 1),
        (True, False, [t_holdout, t_main], 1, 0),
        (True, True, [t_holdout, t_main, t_lockbox], 1, 1),
    ]
    for inc_ha, inc_lb, expected_times, exp_ha, exp_lb in cases:
        res = load_export_bars(
            ds_dir,
            "ETHUSDT",
            "1h",
            market="perp",
            include_holdout_a=inc_ha,
            include_lockbox=inc_lb,
        )
        assert res.path == "perp/ETHUSDT/1h.jsonl.gz"
        assert res.frame["openTime"].tolist() == expected_times
        assert res.holdout_a_rows == exp_ha
        assert res.lockbox_rows == exp_lb

    _write_jsonl_gz(ds_dir / "perp/ETHUSDT/1h.markPrice.jsonl.gz", [_bar_row(t_main, 25.0)])
    mark_res = load_export_bars(
        ds_dir,
        "ETHUSDT",
        "1h",
        market="perp",
        include_holdout_a=False,
        include_lockbox=False,
        series="markPrice",
    )
    assert mark_res.path == "perp/ETHUSDT/1h.markPrice.jsonl.gz"
    assert mark_res.frame["close"].tolist() == [26.0]


def test_3_spot_missing_optional_fields_and_null_tbv_become_nan(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    t0 = SPOT_DAILY_END + DAY_MS
    row = {"t": t0, "o": 100.0, "h": 105.0, "l": 99.0, "c": 102.0, "v": 50.0, "tbv": None}
    _write_jsonl_gz(ds_dir / "candles/BTCUSDT/1d.jsonl.gz", [row])

    res = load_export_bars(ds_dir, "BTCUSDT", "1d", market="spot", include_holdout_a=True, include_lockbox=False)
    assert len(res.frame) == 1
    assert res.frame["openTime"].dtype == np.dtype("int64")
    assert res.frame.loc[0, "openTime"] == t0
    assert res.frame.loc[0, "volume"] == 50.0
    for col in ("quoteVolume", "trades", "takerBuyVolume"):
        assert res.frame[col].dtype == np.dtype("float64")
        assert np.isnan(res.frame.loc[0, col])

    _write_jsonl_gz(ds_dir / "candles/EMPTYUSDT/1d.jsonl.gz", [])
    empty_res = load_export_bars(
        ds_dir, "EMPTYUSDT", "1d", market="spot", include_holdout_a=True, include_lockbox=False
    )
    assert len(empty_res.frame) == 0
    assert tuple(empty_res.frame.columns) == BAR_COLUMNS
    assert empty_res.frame["openTime"].dtype == np.dtype("int64")
    for col in BAR_COLUMNS[1:]:
        assert empty_res.frame[col].dtype == np.dtype("float64")


def test_4_export_bars_refusals(tmp_path: Path) -> None:
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    t0 = SPOT_DAILY_END + DAY_MS
    _write_jsonl_gz(ds_dir / "candles/BTCUSDT/1d.jsonl.gz", [_bar_row(t0, 1.0), _bar_row(t0, 2.0)])

    with pytest.raises(ValueError, match="market"):
        load_export_bars(ds_dir, "BTCUSDT", "1d", market="futures", include_holdout_a=True, include_lockbox=False)

    with pytest.raises(ValueError, match="series"):
        load_export_bars(
            ds_dir,
            "BTCUSDT",
            "1d",
            market="spot",
            include_holdout_a=True,
            include_lockbox=False,
            series="markPrice",
        )

    with pytest.raises(ValueError, match="interval"):
        load_export_bars(ds_dir, "BTCUSDT", "7m", market="spot", include_holdout_a=True, include_lockbox=False)

    bad_true: Any = 1
    with pytest.raises(TypeError, match="include_holdout_a"):
        load_export_bars(
            ds_dir,
            "BTCUSDT",
            "1d",
            market="spot",
            include_holdout_a=bad_true,
            include_lockbox=False,
        )

    bad_false: Any = 0
    with pytest.raises(TypeError, match="include_lockbox"):
        load_export_bars(
            ds_dir,
            "BTCUSDT",
            "1d",
            market="spot",
            include_holdout_a=False,
            include_lockbox=bad_false,
        )

    with pytest.raises(FileNotFoundError):
        load_export_bars(ds_dir, "MISSING", "1d", market="spot", include_holdout_a=True, include_lockbox=False)

    with pytest.raises(ValueError, match="duplicate"):
        load_export_bars(ds_dir, "BTCUSDT", "1d", market="spot", include_holdout_a=True, include_lockbox=False)


def test_5_export_funding_and_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(r4_data, "LOCKBOX_START", TEST_LOCKBOX_START)
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    t_pre = 1_700_000_000_000
    t_lb = TEST_LOCKBOX_START
    _write_jsonl_gz(
        ds_dir / "funding/BTCUSDT/settlements.jsonl.gz",
        [
            {"t": t_lb, "rate": -0.0002, "intervalHours": None},
            {"t": t_pre, "rate": 0.0001, "intervalHours": 8},
        ],
    )
    _write_jsonl_gz(
        ds_dir / "metrics/BTCUSDT/5m.jsonl.gz",
        [
            {
                "t": t_lb,
                "openInterest": 200.0,
                "openInterestValue": 2000.0,
                "topTraderAccountRatio": 1.1,
                "topTraderPositionRatio": 1.2,
                "globalAccountRatio": 1.0,
                "takerLongShortRatio": 0.9,
            },
            {
                "t": t_pre,
                "openInterest": 100.0,
                "openInterestValue": 1000.0,
                "topTraderAccountRatio": 1.3,
                "topTraderPositionRatio": 1.4,
                "globalAccountRatio": 1.2,
                "takerLongShortRatio": 0.8,
                "depthImbalance1": 0.1,
                "depthImbalance2": 0.2,
                "depthImbalance5": 0.3,
                "depthNotional1": 50.0,
                "depthNotional5": 100.0,
            },
        ],
    )

    f_no_lb = load_export_funding(ds_dir, "BTCUSDT", include_lockbox=False)
    assert f_no_lb.path == "funding/BTCUSDT/settlements.jsonl.gz"
    assert f_no_lb.holdout_a_rows == 0
    assert f_no_lb.lockbox_rows == 0
    assert list(f_no_lb.frame.columns) == ["time", "rate", "intervalHours"]
    assert f_no_lb.frame["time"].dtype == np.dtype("int64")
    assert f_no_lb.frame["rate"].dtype == np.dtype("float64")
    assert f_no_lb.frame["intervalHours"].dtype == np.dtype("float64")
    assert f_no_lb.frame["time"].tolist() == [t_pre]
    assert f_no_lb.frame["rate"].tolist() == [0.0001]
    assert f_no_lb.frame["intervalHours"].tolist() == [8.0]

    f_lb = load_export_funding(ds_dir, "BTCUSDT", include_lockbox=True)
    assert f_lb.lockbox_rows == 1
    assert f_lb.frame["time"].tolist() == [t_pre, t_lb]
    assert np.isnan(f_lb.frame.loc[1, "intervalHours"])

    m_cols = [
        "time",
        "openInterest",
        "openInterestValue",
        "topTraderAccountRatio",
        "topTraderPositionRatio",
        "globalAccountRatio",
        "takerLongShortRatio",
        "depthImbalance1",
        "depthImbalance2",
        "depthImbalance5",
        "depthNotional1",
        "depthNotional5",
    ]
    m_no_lb = load_export_metrics(ds_dir, "BTCUSDT", include_lockbox=False)
    assert m_no_lb.path == "metrics/BTCUSDT/5m.jsonl.gz"
    assert m_no_lb.holdout_a_rows == 0
    assert m_no_lb.lockbox_rows == 0
    assert list(m_no_lb.frame.columns) == m_cols
    assert m_no_lb.frame["time"].dtype == np.dtype("int64")
    for col in m_cols[1:]:
        assert m_no_lb.frame[col].dtype == np.dtype("float64")
    assert m_no_lb.frame.loc[0, "openInterest"] == 100.0
    assert m_no_lb.frame.loc[0, "depthNotional5"] == 100.0

    m_lb = load_export_metrics(ds_dir, "BTCUSDT", include_lockbox=True)
    assert m_lb.lockbox_rows == 1
    assert m_lb.frame["time"].tolist() == [t_pre, t_lb]
    assert np.isnan(m_lb.frame.loc[1, "depthImbalance1"])


def test_6_parse_archive_time() -> None:
    expected = 1_704_164_645_000
    assert parse_archive_time("1704164645000") == expected
    assert parse_archive_time(" 1704164645000999 ") == expected
    assert parse_archive_time("2024-01-02 03:04:05") == expected
    assert parse_archive_time("2024-01-02T03:04:05") == expected

    with pytest.raises(ValueError, match="1704164645"):
        parse_archive_time("1704164645")
    with pytest.raises(ValueError, match="abc"):
        parse_archive_time("abc")


def test_7_read_kline_file_header_and_nan_handling(tmp_path: Path) -> None:
    header = (
        "open_time,open,high,low,close,volume,close_time,quote_volume,"
        "count,taker_buy_volume,taker_buy_quote_volume,ignore"
    )
    row1 = _kline_csv_line("1704067200000", "10.0", "12.0", "9.0", "11.0", "50.0", "550.0", "12", "")
    row_bad = _kline_csv_line("1704070800000", "11.0", "13.0", "10.0", "", "10.0", "100.0", "3", "4.0")
    row2 = _kline_csv_line("1704074400000000", "11.0", "14.0", "10.5", "13.0", "60.0", "720.0", "15", "25.0")

    zip_no_hdr = _write_zip(tmp_path / "no_hdr.zip", {"a.csv": "\n".join([row1, row_bad, row2]) + "\n"})
    zip_hdr = _write_zip(tmp_path / "hdr.zip", {"a.csv": "\n".join([header, row1, row_bad, row2]) + "\n"})

    df_no_hdr = read_kline_file(zip_no_hdr)
    df_hdr = read_kline_file(zip_hdr)
    pd.testing.assert_frame_equal(df_no_hdr, df_hdr)

    assert tuple(df_hdr.columns) == BAR_COLUMNS
    assert df_hdr.attrs["dropped_rows"] == 1
    assert df_hdr["openTime"].tolist() == [1_704_067_200_000, 1_704_074_400_000]
    assert np.isnan(df_hdr.loc[0, "takerBuyVolume"])
    assert df_hdr.loc[1, "takerBuyVolume"] == 25.0

    bad_zip = _write_zip(tmp_path / "two.zip", {"a.csv": row1, "b.csv": row2})
    with pytest.raises(ValueError, match="exactly one entry"):
        read_kline_file(bad_zip)

    empty_zip = _write_zip(tmp_path / "empty.zip", {})
    with pytest.raises(ValueError, match="exactly one entry"):
        read_kline_file(empty_zip)

    short_csv = tmp_path / "short.csv"
    short_csv.write_text(f"{header}\n1704067200000,1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"short\.csv.*2"):
        read_kline_file(short_csv)


def test_8_read_kline_files_merge_dedup_and_conflicts(tmp_path: Path) -> None:
    empty = read_kline_files([])
    assert len(empty) == 0
    assert tuple(empty.columns) == BAR_COLUMNS
    assert empty["openTime"].dtype == np.dtype("int64")
    for col in BAR_COLUMNS[1:]:
        assert empty[col].dtype == np.dtype("float64")
    assert empty.attrs["dropped_rows"] == 0
    assert empty.attrs["duplicate_rows"] == 0

    t1 = 1_704_067_200_000
    t2 = t1 + HOUR_MS
    t3 = t2 + HOUR_MS

    r1 = _kline_csv_line(str(t1), "10", "12", "9", "11", "100", "1000", "10", "")
    r2 = _kline_csv_line(str(t2), "11", "13", "10", "12", "200", "2000", "20", "80")
    r_bad = _kline_csv_line(str(t2), "11", "13", "10", "nan", "200", "2000", "20", "80")
    r3 = _kline_csv_line(str(t3), "12", "14", "11", "13", "300", "3000", "30", "120")

    f_later = _write_zip(tmp_path / "later.zip", {"d.csv": "\n".join([r2, r3])})
    f_earlier = _write_zip(tmp_path / "earlier.zip", {"m.csv": "\n".join([r1, r_bad, r2])})

    merged = read_kline_files([f_later, f_earlier])
    assert merged["openTime"].tolist() == [t1, t2, t3]
    assert merged["close"].tolist() == [11.0, 12.0, 13.0]
    assert merged.attrs["dropped_rows"] == 1
    assert merged.attrs["duplicate_rows"] == 1

    # Identical NaN in takerBuyVolume also counts as identical overlap.
    f_dup_nan = _write_zip(tmp_path / "dup_nan.zip", {"n.csv": r1})
    merged_nan = read_kline_files([f_earlier, f_dup_nan])
    assert merged_nan["openTime"].tolist() == [t1, t2]
    assert merged_nan.attrs["duplicate_rows"] == 1

    r2_conflict = _kline_csv_line(str(t2), "11", "13", "10", "99", "200", "2000", "20", "80")
    f_conflict = _write_zip(tmp_path / "conflict.zip", {"c.csv": r2_conflict})
    with pytest.raises(ValueError, match=str(t2)):
        read_kline_files([f_earlier, f_conflict])


def test_9_read_funding_and_metrics_archive_files(tmp_path: Path) -> None:
    fund_text = "\n".join(
        [
            "calc_time,funding_interval_hours,last_funding_rate",
            "1704067200005,8,0.00015",
            "1704096000012,,0.00025",
            "1704124800003,8,",
        ]
    )
    fund_zip = _write_zip(tmp_path / "fund.zip", {"fund.csv": fund_text})
    fdf = read_funding_file(fund_zip)
    assert list(fdf.columns) == ["time", "rate", "intervalHours"]
    assert fdf["time"].dtype == np.dtype("int64")
    assert fdf["rate"].dtype == np.dtype("float64")
    assert fdf["intervalHours"].dtype == np.dtype("float64")
    assert fdf["time"].tolist() == [1_704_067_200_005, 1_704_096_000_012]
    assert fdf["rate"].tolist() == [0.00015, 0.00025]
    assert fdf.loc[0, "intervalHours"] == 8.0
    assert np.isnan(fdf.loc[1, "intervalHours"])
    assert fdf.attrs["dropped_rows"] == 1

    metrics_text = "\n".join(
        [
            "create_time,symbol,sum_open_interest,sum_open_interest_value,"
            "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
            "count_long_short_ratio,sum_taker_long_short_vol_ratio",
            "2024-01-01 00:05:00,BTCUSDT,1000.5,50000000.0,1.2,1.4,1.1,0.95",
            "2024-01-01 00:10:00,BTCUSDT,1010.0,,1.3,inf,1.05,0.90",
        ]
    )
    metrics_csv = tmp_path / "metrics.csv"
    metrics_csv.write_text(metrics_text, encoding="utf-8")
    mdf = read_metrics_file(metrics_csv)
    expected_cols = [
        "time",
        "openInterest",
        "openInterestValue",
        "topTraderAccountRatio",
        "topTraderPositionRatio",
        "globalAccountRatio",
        "takerLongShortRatio",
    ]
    assert list(mdf.columns) == expected_cols
    assert mdf["time"].dtype == np.dtype("int64")
    for col in expected_cols[1:]:
        assert mdf[col].dtype == np.dtype("float64")
    assert mdf["time"].tolist() == [JAN_01_2024_MS + 300_000, JAN_01_2024_MS + 600_000]
    assert mdf.loc[0, "openInterest"] == 1000.5
    assert mdf.loc[0, "takerLongShortRatio"] == 0.95
    assert np.isnan(mdf.loc[1, "openInterestValue"])
    assert np.isnan(mdf.loc[1, "topTraderPositionRatio"])


def test_10_resample_1h_to_4h_with_nan_sum() -> None:
    t0 = JAN_01_2024_MS
    records = []
    for i in range(9):
        tbv = np.nan if i == 5 else float(i + 1)
        records.append(
            {
                "openTime": t0 + i * HOUR_MS,
                "open": 100.0 + i,
                "high": 110.0 + (20.0 if i == 2 else float(i)),
                "low": 90.0 - (15.0 if i == 6 else float(i)),
                "close": 101.0 + i,
                "volume": 10.0 + i,
                "quoteVolume": 1000.0 + 10.0 * i,
                "trades": 5.0 + i,
                "takerBuyVolume": tbv,
            }
        )
    # Shuffle input order and confirm input is not mutated.
    shuffled = pd.DataFrame(list(reversed(records)))
    snapshot = shuffled.copy(deep=True)

    out, dropped = resample(shuffled, "1h", "4h")
    pd.testing.assert_frame_equal(shuffled, snapshot)
    assert dropped == 1
    assert tuple(out.columns) == BAR_COLUMNS
    assert out["openTime"].tolist() == [t0, t0 + 4 * HOUR_MS]

    # First 4h bucket (hours 0..3)
    assert out.loc[0, "open"] == 100.0
    assert out.loc[0, "high"] == 130.0
    assert out.loc[0, "low"] == 87.0
    assert out.loc[0, "close"] == 104.0
    assert out.loc[0, "volume"] == 10.0 + 11.0 + 12.0 + 13.0
    assert out.loc[0, "quoteVolume"] == 1000.0 + 1010.0 + 1020.0 + 1030.0
    assert out.loc[0, "trades"] == 5.0 + 6.0 + 7.0 + 8.0
    assert out.loc[0, "takerBuyVolume"] == 1.0 + 2.0 + 3.0 + 4.0

    # Second 4h bucket (hours 4..7); hour 5 has NaN takerBuyVolume -> sum is NaN
    assert out.loc[1, "open"] == 104.0
    assert out.loc[1, "high"] == 117.0
    assert out.loc[1, "low"] == 75.0
    assert out.loc[1, "close"] == 108.0
    assert out.loc[1, "volume"] == 14.0 + 15.0 + 16.0 + 17.0
    assert np.isnan(out.loc[1, "takerBuyVolume"])


def test_11_resample_1d_to_1w_monday_aligned() -> None:
    t_thu = JAN_01_2024_MS - 4 * DAY_MS  # 2023-12-28 (Thu)
    rows = []
    for k in range(18):  # Thu 2023-12-28 through Sun 2024-01-14
        rows.append(
            {
                "openTime": t_thu + k * DAY_MS,
                "open": float(k),
                "high": float(k) + 10.0,
                "low": float(k) - 5.0,
                "close": float(k) + 1.0,
                "volume": 100.0,
                "quoteVolume": 1000.0,
                "trades": 10.0,
                "takerBuyVolume": 50.0,
            }
        )
    df = pd.DataFrame(rows)

    out, dropped = resample(df, "1d", "1w")
    assert dropped == 1
    assert out["openTime"].tolist() == [JAN_01_2024_MS, JAN_01_2024_MS + WEEK_MS]

    # Week 1: indices k=4..10 (2024-01-01..2024-01-07)
    assert out.loc[0, "open"] == 4.0
    assert out.loc[0, "high"] == 20.0
    assert out.loc[0, "low"] == -1.0
    assert out.loc[0, "close"] == 11.0
    assert out.loc[0, "volume"] == 700.0

    # Week 2: indices k=11..17 (2024-01-08..2024-01-14)
    assert out.loc[1, "open"] == 11.0
    assert out.loc[1, "high"] == 27.0
    assert out.loc[1, "low"] == 6.0
    assert out.loc[1, "close"] == 18.0
    assert out.loc[1, "volume"] == 700.0


def test_12_resample_refusals() -> None:
    t0 = JAN_01_2024_MS
    base = pd.DataFrame(
        [
            {
                "openTime": t0,
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.5,
                "volume": 10.0,
                "quoteVolume": 15.0,
                "trades": 2.0,
                "takerBuyVolume": 5.0,
            }
        ]
    )

    with pytest.raises(ValueError):
        resample(base, "1h", "15m")

    with pytest.raises(ValueError):
        resample(base, "4h", "6h")

    with pytest.raises(ValueError):
        resample(base, "1w", "1w")

    misaligned = base.copy()
    misaligned.loc[0, "openTime"] = t0 + 60_000
    with pytest.raises(ValueError, match="aligned"):
        resample(misaligned, "1h", "4h")

    dup = pd.concat([base, base], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        resample(dup, "1h", "4h")


def test_13_export_readers_refuse_rows_past_the_history_end(tmp_path: Path, history_end_alone: None) -> None:
    assert HISTORY_END == "2026-11-01T00:00:00Z"
    assert HISTORY_END_MS == 1_793_491_200_000
    ds_dir = tmp_path / "ds"
    _write_manifest(ds_dir)
    last_day = HISTORY_END_MS - DAY_MS
    last_hour = HISTORY_END_MS - HOUR_MS
    monday_of_the_last_week = HISTORY_END_MS - 6 * DAY_MS  # 2026-10-26, closes 2026-11-02
    _write_jsonl_gz(ds_dir / "candles/BTCUSDT/1d.jsonl.gz", [_bar_row(last_day, 10.0), _bar_row(HISTORY_END_MS, 20.0)])
    _write_jsonl_gz(ds_dir / "perp/BTCUSDT/1h.jsonl.gz", [_bar_row(last_hour, 10.0), _bar_row(HISTORY_END_MS, 20.0)])
    _write_jsonl_gz(ds_dir / "candles/BTCUSDT/1w.jsonl.gz", [_bar_row(monday_of_the_last_week, 10.0)])

    # Both flags open everything else, and the end of history still holds.
    for market, interval, expected in (("spot", "1d", last_day), ("perp", "1h", last_hour)):
        for include_holdout_a in (False, True):
            res = load_export_bars(
                ds_dir,
                "BTCUSDT",
                interval,
                market=market,
                include_holdout_a=include_holdout_a,
                include_lockbox=True,
            )
            assert res.frame["openTime"].tolist() == [expected]
            assert res.after_end_rows == 1

    weekly = load_export_bars(ds_dir, "BTCUSDT", "1w", market="spot", include_holdout_a=True, include_lockbox=True)
    assert len(weekly.frame) == 0
    assert tuple(weekly.frame.columns) == BAR_COLUMNS
    assert weekly.after_end_rows == 1

    _write_jsonl_gz(
        ds_dir / "funding/BTCUSDT/settlements.jsonl.gz",
        [
            {"t": HISTORY_END_MS - 3_600_000 + 5, "rate": 0.0001, "intervalHours": 8},
            {"t": HISTORY_END_MS, "rate": 0.0002, "intervalHours": 8},
        ],
    )
    # A funding row is cut on its time rounded to the hour: a row at HISTORY_END_MS - 1 would round to the end.
    funding = load_export_funding(ds_dir, "BTCUSDT", include_lockbox=True)
    assert funding.frame["time"].tolist() == [HISTORY_END_MS - 3_600_000 + 5]
    assert funding.after_end_rows == 1

    _write_jsonl_gz(
        ds_dir / "metrics/BTCUSDT/5m.jsonl.gz",
        [{"t": HISTORY_END_MS - 300_000, "openInterest": 1.0}, {"t": HISTORY_END_MS, "openInterest": 2.0}],
    )
    metrics = load_export_metrics(ds_dir, "BTCUSDT", include_lockbox=True)
    assert metrics.frame["time"].tolist() == [HISTORY_END_MS - 300_000]
    assert metrics.after_end_rows == 1


def test_14_archive_readers_refuse_rows_past_the_history_end(tmp_path: Path, history_end_alone: None) -> None:
    def line(open_text: str, close_text: str, close: str = "11.0") -> str:
        return f"{open_text},10.0,12.0,9.0,{close},50.0,{close_text},550.0,12,5.0,500.0,0"

    last_day = HISTORY_END_MS - DAY_MS
    monday = HISTORY_END_MS - 6 * DAY_MS
    csv = tmp_path / "klines.csv"
    csv.write_text(
        "\n".join(
            [
                line(str(last_day), str(HISTORY_END_MS - 1)),
                line(str(HISTORY_END_MS), str(HISTORY_END_MS + DAY_MS - 1)),
                # Microsecond stamps, and a price that is not read because the time is refused first.
                line(f"{HISTORY_END_MS}000", f"{HISTORY_END_MS + DAY_MS - 1}999", close=""),
                line(str(monday), str(monday + 7 * DAY_MS - 1)),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    bars = read_kline_file(csv)
    assert bars["openTime"].tolist() == [last_day]
    assert bars.attrs["after_end_rows"] == 3
    assert bars.attrs["dropped_rows"] == 0
    merged = read_kline_files([csv, csv])
    assert merged["openTime"].tolist() == [last_day]
    assert merged.attrs["after_end_rows"] == 6

    funding_csv = tmp_path / "funding.csv"
    funding_csv.write_text(
        f"{HISTORY_END_MS - 3_600_000 + 5},8,0.0001\n{HISTORY_END_MS + 5},8,0.0002\n", encoding="utf-8"
    )
    funding = read_funding_file(funding_csv)
    assert funding["time"].tolist() == [HISTORY_END_MS - 3_600_000 + 5]
    assert funding.attrs["after_end_rows"] == 1

    metrics_csv = tmp_path / "metrics.csv"
    metrics_csv.write_text(
        "2026-10-31 23:55:00,BTCUSDT,1,2,3,4,5,6\n2026-11-01 00:00:00,BTCUSDT,1,2,3,4,5,6\n", encoding="utf-8"
    )
    metrics = read_metrics_file(metrics_csv)
    assert metrics["time"].tolist() == [HISTORY_END_MS - 300_000]
    assert metrics.attrs["after_end_rows"] == 1


def test_15_archive_readers_sort_rows_by_time(tmp_path: Path) -> None:
    metrics_csv = tmp_path / "metrics.csv"
    metrics_csv.write_text(
        "2024-06-01 00:10:00,BTCUSDT,3,2,3,4,5,6\n2024-06-01 00:00:00,BTCUSDT,1,2,3,4,5,6\n"
        "2024-06-01 00:05:00,BTCUSDT,2,2,3,4,5,6\n",
        encoding="utf-8",
    )
    metrics = read_metrics_file(metrics_csv)
    assert metrics["openInterest"].tolist() == [1.0, 2.0, 3.0]
    assert metrics["time"].is_monotonic_increasing
    assert metrics.index.tolist() == [0, 1, 2]

    funding_csv = tmp_path / "funding.csv"
    funding_csv.write_text("1704096000000,8,0.0002\n1704067200000,8,0.0001\n", encoding="utf-8")
    funding = read_funding_file(funding_csv)
    assert funding["time"].tolist() == [1_704_067_200_000, 1_704_096_000_000]
    assert funding["rate"].tolist() == [0.0001, 0.0002]
