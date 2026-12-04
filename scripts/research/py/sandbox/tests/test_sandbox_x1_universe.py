"""Tests for sandbox.x1_universe: the classes file, the included symbols and the point-in-time loader."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, book
from sandbox.pulls import open_pull
from sandbox.x1_universe import (
    HAND_EXCLUDED,
    REQUIRED_COINS,
    ReaderError,
    included_symbols,
    load_classes,
    load_universe,
    universe_from_frames,
)

DAY_MS = 86_400_000
D0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64
SOURCE = "scripts/research/universe-source.ts"


PERP = "exchange:perpetual-coin-usdt"


def entry(include: bool, reason: str, excluded: bool) -> dict[str, Any]:
    return {"include": include, "reason": reason, "excluded": excluded}


def classes_body(extra: dict[str, bool] | None = None, *, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    """`extra` maps a symbol to kept (True: `excluded` false) under the neutral reason "x"."""
    folders: dict[str, Any] = {s: entry(True, PERP, False) for s in REQUIRED_COINS if s not in drop}
    # The two hand names are kept by the classes file and removed by hand, whatever it says about them.
    folders["BTCDOMUSDT"] = entry(False, "unclassified-absent", False)
    folders["DEFIUSDT"] = entry(False, "unclassified-absent", False)
    folders["USDCUSDT"] = entry(False, "exchange:stable-or-gold", True)
    for symbol, kept in (extra or {}).items():
        folders[symbol] = entry(kept, "x", not kept)
    return {
        "exchangeInfoSha256": HEX_A,
        "constantsSource": SOURCE,
        "constantsSourceSha256": HEX_B,
        "folders": folders,
    }


def write_json(path: Path, body: object) -> Path:
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


# 1. The classes file


def test_load_classes_reads_and_hashes_the_bytes(tmp_path: Path) -> None:
    path = write_json(tmp_path / "c.json", classes_body({"ETCUSDT": True}))
    classes = load_classes(path)
    assert classes.file_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert classes.exchange_info_sha256 == HEX_A
    assert classes.constants_source == SOURCE
    assert classes.constants_source_sha256 == HEX_B
    assert classes.folders["ETCUSDT"].include is True
    assert classes.folders["ETCUSDT"].excluded is False
    assert classes.folders["USDCUSDT"].include is False
    assert classes.folders["USDCUSDT"].excluded is True
    assert classes.folders["USDCUSDT"].reason == "exchange:stable-or-gold"


def _mutations() -> list[tuple[str, Any]]:
    def with_key(**changes: Any) -> dict[str, Any]:
        body = classes_body()
        body.update(changes)
        return body

    def drop_key(key: str) -> dict[str, Any]:
        body = classes_body()
        del body[key]
        return body

    def with_folder(name: str, entry: Any) -> dict[str, Any]:
        body = classes_body()
        body["folders"][name] = entry
        return body

    return [
        ("not an object", ["x"]),
        ("unknown top key", with_key(extra=1)),
        ("missing folders", drop_key("folders")),
        ("missing hash", drop_key("exchangeInfoSha256")),
        ("short hash", with_key(exchangeInfoSha256="abc")),
        ("non-hex hash", with_key(constantsSourceSha256="g" * 64)),
        ("upper hex hash", with_key(exchangeInfoSha256="A" * 64)),
        ("hash not a string", with_key(exchangeInfoSha256=5)),
        ("wrong source", with_key(constantsSource="other.ts")),
        ("folders not an object", with_key(folders=[])),
        ("folders empty", with_key(folders={})),
        ("empty symbol", with_folder("", entry(True, "x", False))),
        ("padded symbol", with_folder(" ETCUSDT", entry(True, "x", False))),
        ("entry not an object", with_folder("ETCUSDT", True)),
        ("include as int", with_folder("ETCUSDT", {"include": 1, "reason": "x", "excluded": False})),
        ("include as string", with_folder("ETCUSDT", {"include": "true", "reason": "x", "excluded": False})),
        ("include missing", with_folder("ETCUSDT", {"reason": "x", "excluded": False})),
        ("reason not a string", with_folder("ETCUSDT", {"include": True, "reason": 3, "excluded": False})),
        ("excluded missing", with_folder("ETCUSDT", {"include": True, "reason": "x"})),
        ("excluded as int", with_folder("ETCUSDT", {"include": True, "reason": "x", "excluded": 0})),
        ("excluded as string", with_folder("ETCUSDT", {"include": True, "reason": "x", "excluded": "false"})),
        ("excluded null", with_folder("ETCUSDT", {"include": True, "reason": "x", "excluded": None})),
        ("unknown entry key", with_folder("ETCUSDT", {**entry(True, "x", False), "more": 1})),
    ]


@pytest.mark.parametrize(("label", "body"), _mutations(), ids=[m[0] for m in _mutations()])
def test_load_classes_refuses_each_bad_shape(tmp_path: Path, label: str, body: Any) -> None:
    with pytest.raises(ValueError):
        load_classes(write_json(tmp_path / "c.json", body))


def test_load_classes_refuses_duplicate_symbols_and_bad_json(tmp_path: Path) -> None:
    text = json.dumps(classes_body())
    duplicate = text.replace(
        '"USDCUSDT": {"include": false, "reason": "exchange:stable-or-gold", "excluded": true}',
        '"USDCUSDT": {"include": false, "reason": "a", "excluded": true}, "USDCUSDT": {"include": true, "reason": "b", '
        '"excluded": false}',
    )
    assert duplicate != text
    path = tmp_path / "dup.json"
    path.write_text(duplicate, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_classes(path)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_classes(path)
    path.write_text('{"folders": NaN}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_classes(path)
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError):
        load_classes(path)


def test_included_symbols_drop_the_hand_names_and_sort(tmp_path: Path) -> None:
    classes = load_classes(write_json(tmp_path / "c.json", classes_body({"ETCUSDT": True, "AAVEUSDT": True})))
    symbols = included_symbols(classes)
    assert symbols == tuple(sorted(symbols))
    for name in HAND_EXCLUDED:
        assert name in classes.folders and not classes.folders[name].excluded
        assert name not in symbols
    assert "USDCUSDT" not in symbols
    assert {"ETCUSDT", "AAVEUSDT", *REQUIRED_COINS} == set(symbols)


@pytest.mark.parametrize("missing", ["BTCUSDT", "ADAUSDT", "LINKUSDT"])
def test_included_symbols_refuse_a_missing_signal_coin(tmp_path: Path, missing: str) -> None:
    classes = load_classes(write_json(tmp_path / "c.json", classes_body(drop=(missing,))))
    with pytest.raises(ValueError, match=missing):
        included_symbols(classes)
    body = classes_body()
    body["folders"][missing]["excluded"] = True
    body["folders"][missing]["reason"] = "x"
    classes = load_classes(write_json(tmp_path / "d.json", body))
    with pytest.raises(ValueError, match=missing):
        included_symbols(classes)


MUST_EXCLUDE = [
    "exchange:tradfi",
    "exchange:premarket",
    "exchange:index",
    "exchange:stable-or-gold",
    "absent:index",
    "exchange:underlying-equity",
    "exchange:underlying-commodity",
]
MUST_KEEP = ["exchange:perpetual-coin-usdt", "absent:crypto"]
FREE = ["unclassified-absent", "exchange:contract-type-delivery", "exchange:quote-usdc", "shape:odd", "x"]


@pytest.mark.parametrize("reason", MUST_EXCLUDE)
def test_an_exclusion_reason_must_carry_excluded_true(tmp_path: Path, reason: str) -> None:
    body = classes_body()
    body["folders"]["ETCUSDT"] = entry(False, reason, True)
    assert load_classes(write_json(tmp_path / "ok.json", body)).folders["ETCUSDT"].excluded
    body["folders"]["ETCUSDT"] = entry(False, reason, False)
    with pytest.raises(ValueError, match="must be excluded"):
        load_classes(write_json(tmp_path / "bad.json", body))
    # `include` true does not rescue it: only `excluded` counts.
    body["folders"]["ETCUSDT"] = entry(True, reason, False)
    with pytest.raises(ValueError, match="must be excluded"):
        load_classes(write_json(tmp_path / "bad2.json", body))


@pytest.mark.parametrize("reason", MUST_KEEP)
def test_a_crypto_reason_must_carry_excluded_false(tmp_path: Path, reason: str) -> None:
    body = classes_body()
    body["folders"]["ETCUSDT"] = entry(True, reason, False)
    assert not load_classes(write_json(tmp_path / "ok.json", body)).folders["ETCUSDT"].excluded
    body["folders"]["ETCUSDT"] = entry(True, reason, True)
    with pytest.raises(ValueError, match="must not be excluded"):
        load_classes(write_json(tmp_path / "bad.json", body))
    body["folders"]["ETCUSDT"] = entry(False, reason, True)
    with pytest.raises(ValueError, match="must not be excluded"):
        load_classes(write_json(tmp_path / "bad2.json", body))


@pytest.mark.parametrize("reason", FREE)
@pytest.mark.parametrize("excluded", [True, False])
def test_any_other_reason_may_carry_either_value(tmp_path: Path, reason: str, excluded: bool) -> None:
    body = classes_body()
    body["folders"]["ETCUSDT"] = entry(False, reason, excluded)
    assert load_classes(write_json(tmp_path / "c.json", body)).folders["ETCUSDT"].excluded is excluded


def test_the_universe_follows_excluded_and_never_include(tmp_path: Path) -> None:
    body = classes_body()
    # Include false and excluded false (a coin the classifier dropped for what happened to it later) is KEPT.
    body["folders"]["LATEUSDT"] = entry(False, "unclassified-absent", False)
    body["folders"]["CONTRACTUSDT"] = entry(False, "exchange:contract-type-delivery", False)
    body["folders"]["QUOTEUSDT"] = entry(False, "exchange:quote-usdc", False)
    body["folders"]["SHAPEUSDT"] = entry(False, "shape:odd", False)
    # Include true and excluded true is dropped.
    body["folders"]["STABLEUSDT"] = entry(True, "unclassified-absent", True)
    classes = load_classes(write_json(tmp_path / "c.json", body))
    symbols = included_symbols(classes)
    for kept in ("LATEUSDT", "CONTRACTUSDT", "QUOTEUSDT", "SHAPEUSDT"):
        assert kept in symbols
    assert "STABLEUSDT" not in symbols
    assert "USDCUSDT" not in symbols
    assert not set(HAND_EXCLUDED) & set(symbols)


def test_the_ten_signal_coins_are_the_slippage_table() -> None:
    assert set(REQUIRED_COINS) == set(book.COIN_SLIPPAGE_BPS)
    assert len(REQUIRED_COINS) == 10
    assert "BTCUSDT" in REQUIRED_COINS


# 2. Frames, with the helpers of a synthetic pull


def bar_frame(first_day: int, n_days: int, *, price: float = 10.0, volume: float = 100.0) -> pd.DataFrame:
    times = D0 + (first_day + np.arange(n_days, dtype=np.int64)) * DAY_MS
    close = price + np.arange(n_days, dtype=np.float64) * 0.01
    return pd.DataFrame(
        {
            "openTime": times,
            "open": close - 0.005,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": np.full(n_days, volume),
            "quoteVolume": np.full(n_days, volume * price),
            "trades": np.full(n_days, 10.0),
            "takerBuyVolume": np.full(n_days, volume / 2),
        }
    )


def funding_frame(first_ms: int, n: int, *, interval: float = 8.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": first_ms + np.arange(n, dtype=np.int64) * int(interval * 3_600_000),
            "rate": np.full(n, 0.0001),
            "intervalHours": np.full(n, interval),
        }
    )


def test_universe_from_frames_keeps_spans_counters_and_hides_prices() -> None:
    btc = bar_frame(0, 40, price=123456.789)
    btc.attrs.update({"dropped_rows": 2, "duplicate_rows": 3, "conflicts": 1, "sealed_rows": 4, "sealed_files": 5})
    eth = bar_frame(10, 20, price=7654.321)
    gone = bar_frame(0, 0)
    fund = funding_frame(D0, 6)
    fund.attrs.update({"dropped_rows": 7, "duplicate_rows": 8, "sealed_rows": 9, "sealed_files": 10})
    universe = universe_from_frames(
        {"BTCUSDT": btc, "ETHUSDT": eth, "GONEUSDT": gone},
        {"BTCUSDT": fund},
        classes_sha256=HEX_A,
        exchange_info_sha256=HEX_B,
        missing_bars=["ZZZUSDT", "AAAUSDT"],
    )
    assert universe.panel.symbols == ("BTCUSDT", "ETHUSDT")
    assert universe.no_rows_count == 1
    assert not hasattr(universe, "no_rows")
    assert universe.missing_bars == ("AAAUSDT", "ZZZUSDT")
    info = universe.coins["BTCUSDT"]
    assert (info.first_open_ms, info.last_open_ms, info.n_bars) == (D0, D0 + 39 * DAY_MS, 40)
    assert (info.dropped_rows, info.duplicate_rows, info.conflicts) == (2, 3, 1)
    assert info.has_funding_file
    assert (info.funding_dropped_rows, info.funding_duplicate_rows) == (7, 8)
    # Per-coin counts of sealed files are never kept: only totals exist.
    kept_fields = {f.name for f in dataclasses.fields(info)}
    assert not {n for n in kept_fields if "sealed" in n or "after_end" in n}
    assert universe.reader_totals == {
        "bars_sealed_rows": 4,
        "bars_sealed_files": 5,
        "bars_after_end_rows": 0,
        "funding_sealed_rows": 9,
        "funding_sealed_files": 10,
        "funding_after_end_rows": 0,
    }
    eth_info = universe.coins["ETHUSDT"]
    assert (eth_info.first_open_ms, eth_info.n_bars) == (D0 + 10 * DAY_MS, 20)
    assert not eth_info.has_funding_file
    assert eth_info.dropped_rows == 0
    summary = universe.summary()
    assert summary["symbolsNoRows"] == 1
    assert summary["unclassifiedSealedOnly"] == 0
    assert summary["symbolsInPanel"] == 2
    assert summary["symbolsWithFundingFile"] == 1
    assert summary["symbolsMissingBars"] == 2
    assert summary["firstDay"] == "2024-01-01"
    assert summary["lastDay"] == "2024-02-09"
    assert summary["classesSha256"] == HEX_A
    shown = repr(universe) + json.dumps(summary)
    for price in ("123456", "7654.3"):
        assert price not in shown


def test_a_flat_zero_volume_bar_is_a_missing_bar() -> None:
    frame = bar_frame(0, 5)
    frame.loc[2, ["open", "high", "low", "close", "volume"]] = [10.0, 10.0, 10.0, 10.0, 0.0]
    universe = universe_from_frames({"BTCUSDT": frame}, {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    assert universe.coins["BTCUSDT"].n_bars == 4
    assert not book.has_bar(universe.panel)[2, 0]


def test_a_bar_on_or_after_2025_is_refused() -> None:
    frame = bar_frame(0, 3)
    late = bar_frame(0, 2)
    late["openTime"] = [EXPLORE_END_MS - DAY_MS, EXPLORE_END_MS]
    with pytest.raises(ValueError, match="2025-01-01"):
        universe_from_frames({"BTCUSDT": frame, "ETHUSDT": late}, {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    ok = bar_frame(0, 2)
    ok["openTime"] = [EXPLORE_END_MS - 2 * DAY_MS, EXPLORE_END_MS - DAY_MS]
    universe = universe_from_frames({"BTCUSDT": ok}, {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    assert int(universe.panel.days[-1]) == EXPLORE_END_MS - DAY_MS


def test_a_funding_settlement_at_2025_is_refused() -> None:
    bars = {"BTCUSDT": bar_frame(0, 3)}
    fund = funding_frame(EXPLORE_END_MS - 8 * 3_600_000, 2)
    with pytest.raises(ValueError, match="funding settlement"):
        universe_from_frames(bars, {"BTCUSDT": fund}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    # A settlement 20 minutes before midnight rounds to midnight, which is sealed.
    near = funding_frame(EXPLORE_END_MS - 20 * 60_000, 1)
    with pytest.raises(ValueError, match="funding settlement"):
        universe_from_frames(bars, {"BTCUSDT": near}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    inside = funding_frame(EXPLORE_END_MS - 8 * 3_600_000, 1)
    universe_from_frames(bars, {"BTCUSDT": inside}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)


def test_funding_without_bars_and_empty_input_are_refused() -> None:
    with pytest.raises(ValueError, match="no bar frame"):
        universe_from_frames(
            {"BTCUSDT": bar_frame(0, 3)},
            {"ETHUSDT": funding_frame(D0, 2)},
            classes_sha256=HEX_A,
            exchange_info_sha256=HEX_B,
        )
    with pytest.raises(ValueError, match="no symbol"):
        universe_from_frames({"BTCUSDT": bar_frame(0, 0)}, {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)


# 3. The loader on synthetic pulls


def kline_line(t_ms: int, close: float, volume: float) -> str:
    close_ms = t_ms + DAY_MS - 1
    return f"{t_ms},{close - 0.5},{close + 1},{close - 1},{close},{volume},{close_ms},{volume * close},10,5.0,500.0,0"


def write_zip(path: Path, csv_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(path.with_suffix(".csv").name, csv_text)


def write_pull(root: Path, dataset: str, symbols: list[str], rows: list[dict[str, str]], zips: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    plan = {
        "dataset": dataset,
        "historyEnd": "2026-11-01T00:00:00Z",
        "symbols": [{"symbol": s, "flags": []} for s in symbols],
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    for key, text in zips.items():
        write_zip(root.joinpath("zips", *key.split("/")), text)
    return root


def make_pulls(
    tmp_path: Path, symbols: list[str], *, n_days: int = 31, funding_for: list[str] | None = None
) -> tuple[Path, Path]:
    """A um-1d pull with one monthly file (2024-01) per symbol and a um-funding pull with one file per symbol."""
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2024-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        zips[key] = "\n".join(kline_line(D0 + d * DAY_MS, 10.0 + i + 0.01 * d, 100.0 + i) for d in range(n_days))
    bars_dir = write_pull(tmp_path / "bars", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in funding_for if funding_for is not None else symbols:
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2024-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        lines = ["calc_time,funding_interval_hours,last_funding_rate"]
        lines += [f"{D0 + k * 8 * 3_600_000},8,0.0001" for k in range(3 * n_days + 1)]
        f_zips[key] = "\n".join(lines)
    fund_dir = write_pull(tmp_path / "fund", "um-funding", symbols, f_rows, f_zips)
    return bars_dir, fund_dir


def test_load_universe_filters_by_classes_and_records_what_is_absent(tmp_path: Path) -> None:
    present = [*REQUIRED_COINS, "ETCUSDT", "BTCDOMUSDT", "USDCUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, present, funding_for=[*REQUIRED_COINS])
    body = classes_body({"ETCUSDT": True, "GHOSTUSDT": True})
    classes = load_classes(write_json(tmp_path / "c.json", body))
    universe = load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert set(universe.panel.symbols) == {*REQUIRED_COINS, "ETCUSDT"}
    assert "BTCDOMUSDT" not in universe.panel.symbols
    assert "USDCUSDT" not in universe.panel.symbols
    assert universe.missing_bars == ("GHOSTUSDT",)
    assert universe.no_rows_count == 0
    assert not universe.coins["ETCUSDT"].has_funding_file
    assert universe.coins["BTCUSDT"].has_funding_file
    assert universe.classes_sha256 == classes.file_sha256
    assert universe.exchange_info_sha256 == HEX_A
    assert universe.coins["BTCUSDT"].n_bars == 31
    assert set(universe.funding) == set(REQUIRED_COINS)


def test_load_universe_refuses_an_unclassified_folder_naming_only_the_count(tmp_path: Path) -> None:
    present = [*REQUIRED_COINS, "NEWUSDT", "OTHERUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, present)
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    with pytest.raises(ValueError, match="2 um-1d folders") as info:
        load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert "NEWUSDT" not in str(info.value)
    assert "OTHERUSDT" not in str(info.value)


def test_a_hand_excluded_folder_needs_no_classification(tmp_path: Path) -> None:
    present = [*REQUIRED_COINS, "DEFIUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, present)
    body = classes_body()
    del body["folders"]["DEFIUSDT"]
    classes = load_classes(write_json(tmp_path / "c.json", body))
    universe = load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert "DEFIUSDT" not in universe.panel.symbols


def test_load_universe_refuses_when_a_signal_coin_has_no_folder(tmp_path: Path) -> None:
    present = [s for s in REQUIRED_COINS if s != "DOGEUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, present)
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    with pytest.raises(ValueError, match="DOGEUSDT"):
        load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)


def test_load_universe_refuses_the_wrong_kind_of_pull(tmp_path: Path) -> None:
    bars_dir, fund_dir = make_pulls(tmp_path, list(REQUIRED_COINS))
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    with pytest.raises(ValueError, match="um-1d"):
        load_universe(open_pull(fund_dir), open_pull(fund_dir), classes)
    with pytest.raises(ValueError, match="um-funding"):
        load_universe(open_pull(bars_dir), open_pull(bars_dir), classes)


def test_the_reader_overlap_is_counted_and_a_2025_row_never_reaches_the_panel(tmp_path: Path) -> None:
    symbols = list(REQUIRED_COINS)
    rows, zips = [], {}
    for symbol in symbols:
        monthly = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2024-12.zip"
        daily = f"data/futures/um/daily/klines/{symbol}/1d/{symbol}-1d-2024-12-31.zip"
        sealed = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2025-01.zip"
        dec = D0 + 365 * DAY_MS
        rows += [
            {"key": monthly, "symbol": symbol, "period": "2024-12"},
            {"key": daily, "symbol": symbol, "period": "2024-12-31"},
            {"key": sealed, "symbol": symbol, "period": "2025-01"},
        ]
        zips[monthly] = "\n".join(kline_line(dec - d * DAY_MS, 10.0, 100.0) for d in (1, 0))
        # The daily file repeats 2024-12-31 with another close (a conflict) and holds the 2025-01-01 bar.
        zips[daily] = "\n".join([kline_line(dec, 11.0, 100.0), kline_line(EXPLORE_END_MS, 12.0, 100.0)])
        zips[sealed] = kline_line(EXPLORE_END_MS, 12.0, 100.0)
    bars_dir = write_pull(tmp_path / "bars", "um-1d", symbols, rows, zips)
    fund_dir = write_pull(tmp_path / "fund", "um-funding", symbols, [], {})
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    universe = load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert int(universe.panel.days[-1]) == EXPLORE_END_MS - DAY_MS
    info = universe.coins["BTCUSDT"]
    assert info.n_bars == 2
    assert info.duplicate_rows == 1
    assert info.conflicts == 1
    n = len(symbols)
    assert universe.reader_totals["bars_sealed_rows"] == n
    assert universe.reader_totals["bars_sealed_files"] == n
    assert universe.reader_totals["bars_after_end_rows"] == 0


# 4. A folder the classes file never saw


def add_folder(bars_dir: Path, symbol: str, periods: list[str]) -> None:
    """Add a folder to a written um-1d pull. Each file is garbage bytes: a reader that opened one would fail."""
    manifest = bars_dir / "manifest.jsonl"
    lines = []
    for period in periods:
        shape = "monthly" if len(period) == 7 else "daily"
        key = f"data/futures/um/{shape}/klines/{symbol}/1d/{symbol}-1d-{period}.zip"
        lines.append(json.dumps({"key": key, "symbol": symbol, "period": period}) + "\n")
        path = bars_dir.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not a zip file")
    manifest.write_text(manifest.read_text(encoding="utf-8") + "".join(lines), encoding="utf-8")


def test_an_unclassified_folder_with_only_sealed_periods_is_counted_and_ignored(tmp_path: Path) -> None:
    bars_dir, fund_dir = make_pulls(tmp_path, list(REQUIRED_COINS))
    add_folder(bars_dir, "LATEUSDT", ["2025-02", "2025-03"])
    add_folder(bars_dir, "LATERUSDT", ["2025-01-05"])
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    universe = load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert universe.summary()["unclassifiedSealedOnly"] == 2
    assert universe.unclassified_sealed_only == 2
    assert "LATEUSDT" not in universe.panel.symbols
    assert set(universe.panel.symbols) == set(REQUIRED_COINS)


@pytest.mark.parametrize("periods", [["2024-12"], ["2024-12-31"], ["2025-02", "2024-06"], ["2019-09", "2025-04"]])
def test_an_unclassified_folder_with_a_period_before_2025_is_refused(tmp_path: Path, periods: list[str]) -> None:
    bars_dir, fund_dir = make_pulls(tmp_path, list(REQUIRED_COINS))
    add_folder(bars_dir, "NEWUSDT", periods)
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    with pytest.raises(ValueError, match="1 um-1d folders") as info:
        load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert "NEWUSDT" not in str(info.value)


def test_a_classified_folder_with_only_sealed_periods_is_not_an_unclassified_one(tmp_path: Path) -> None:
    bars_dir, fund_dir = make_pulls(tmp_path, list(REQUIRED_COINS))
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))
    universe = load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert universe.unclassified_sealed_only == 0


# 5. A failing reader


@pytest.mark.parametrize("error", [zipfile.BadZipFile("secret 123456.789"), ValueError("secret 123456.789")])
def test_a_failing_reader_raises_a_reader_error_with_the_class_and_the_path_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    bars_dir, fund_dir = make_pulls(tmp_path, list(REQUIRED_COINS))
    classes = load_classes(write_json(tmp_path / "c.json", classes_body()))

    def boom(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr("sandbox.x1_universe.pulls.load_bars", boom)
    with pytest.raises(ReaderError) as info:
        load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert str(info.value) == f"{type(error).__name__} {bars_dir}"
    assert "secret" not in str(info.value)
    monkeypatch.undo()
    monkeypatch.setattr("sandbox.x1_universe.pulls.load_funding", boom)
    with pytest.raises(ReaderError) as info:
        load_universe(open_pull(bars_dir), open_pull(fund_dir), classes)
    assert str(info.value) == f"{type(error).__name__} {fund_dir}"
