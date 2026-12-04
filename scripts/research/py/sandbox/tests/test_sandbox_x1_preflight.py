"""Tests for sandbox.x1_preflight: counts of what the data supports, with no return and no price."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, book, scan, x1_preflight
from sandbox.x1_declaration import LOOKBACKS, SIGNALS, skip_values
from sandbox.x1_universe import REQUIRED_COINS, UniverseData, universe_from_frames

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
D0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64


def bar_frame(
    first_day: int,
    n_days: int,
    *,
    quote: float,
    price_seed: int = 0,
    skip: tuple[int, ...] = (),
) -> pd.DataFrame:
    """Daily bars from day `first_day` for `n_days` days with a fixed quote volume and a seeded random-walk price."""
    days = np.array([d for d in range(first_day, first_day + n_days) if d not in skip], dtype=np.int64)
    rng = np.random.default_rng(price_seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, len(days))))
    open_ = close * np.exp(rng.normal(0.0, 0.01, len(days)))
    return pd.DataFrame(
        {
            "openTime": D0 + days * DAY_MS,
            "open": open_,
            "high": np.maximum(open_, close) * 1.01,
            "low": np.minimum(open_, close) * 0.99,
            "close": close,
            "volume": np.full(len(days), quote / 50.0),
            "quoteVolume": np.full(len(days), quote),
        }
    )


def make_universe(bars: dict[str, pd.DataFrame], funding: dict[str, pd.DataFrame] | None = None) -> UniverseData:
    return universe_from_frames(bars, funding or {}, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)


def clean_bars(n_coins: int, n_days: int, *, price_seed: int = 0) -> dict[str, pd.DataFrame]:
    bars = {"BTCUSDT": bar_frame(0, n_days, quote=1e9, price_seed=price_seed)}
    for i in range(1, n_coins):
        bars[f"C{i:02d}USDT"] = bar_frame(0, n_days, quote=1e9 - i * 1e6, price_seed=price_seed + i)
    return bars


def funding_frame(hours: list[int], *, interval: float = 8.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": D0 + np.array(hours, dtype=np.int64) * HOUR_MS,
            "rate": np.full(len(hours), 0.0001),
            "intervalHours": np.full(len(hours), interval),
        }
    )


# 1. Months and universes


def test_months_count_ranked_coins_per_universe() -> None:
    bars = clean_bars(12, 91)
    result = x1_preflight.preflight(make_universe(bars))
    assert list(result["months"]) == ["2024-01", "2024-02", "2024-03"]
    jan = result["months"]["2024-01"]
    assert jan == {"day": "2024-01-31", "ranked": 12, "U30": 12, "U50": 12, "U100": 12}
    assert result["months"]["2024-03"]["day"] == "2024-03-31"
    assert result["universeDiffMonth"] == {"U50": None, "U100": None}


def test_universe_diff_month_is_the_first_month_with_a_coin_beyond_rank_30() -> None:
    bars = {"BTCUSDT": bar_frame(0, 101, quote=1e9, price_seed=1)}
    for i in range(1, 30):
        bars[f"C{i:02d}USDT"] = bar_frame(0, 101, quote=1e9 - i * 1e6, price_seed=10 + i)
    for i in range(30, 35):
        bars[f"C{i:02d}USDT"] = bar_frame(60, 41, quote=1e6 - i * 1e3, price_seed=10 + i)
    result = x1_preflight.preflight(make_universe(bars))
    months = result["months"]
    assert list(months) == ["2024-01", "2024-02", "2024-03", "2024-04"]
    assert months["2024-02"] == {"day": "2024-02-29", "ranked": 30, "U30": 30, "U50": 30, "U100": 30}
    assert months["2024-03"] == {"day": "2024-03-31", "ranked": 35, "U30": 30, "U50": 35, "U100": 35}
    assert result["universeDiffMonth"] == {"U50": "2024-03", "U100": "2024-03"}


def test_a_dead_coin_keeps_its_rank_but_not_a_bar_in_the_month_count() -> None:
    bars = clean_bars(11, 91)
    bars["C10USDT"] = bar_frame(0, 86, quote=5e8, price_seed=99)
    universe = make_universe(bars)
    ranks = book.decision_ranks(universe.panel)
    assert np.isfinite(ranks[90, universe.panel.symbols.index("C10USDT")])
    result = x1_preflight.preflight(universe)
    mar = result["months"]["2024-03"]
    assert mar["day"] == "2024-03-31"
    assert mar["U30"] == 10
    assert mar["ranked"] == 10


# 2. Signal availability


def test_first_day_with_ten_coins_and_month_end_counts() -> None:
    result = x1_preflight.preflight(make_universe(clean_bars(12, 91)))
    avail = result["signalAvailability"]
    assert len(avail) == len(SIGNALS) * sum(len(skip_values(L)) for L in LOOKBACKS) == 48
    ret7 = avail["ret-L7-S0"]
    assert ret7["monthEnd"] == {"2024-01": 12, "2024-02": 12, "2024-03": 12}
    # The first rank is read on 2024-01-31 (the decision at the close of that month), later than every short need.
    assert ret7["firstDayWith10"] == {"30": "2024-01-31", "50": "2024-01-31", "100": "2024-01-31"}
    ret60 = avail["ret-L60-S0"]
    assert ret60["monthEnd"] == {"2024-01": 0, "2024-02": 12, "2024-03": 12}
    assert ret60["firstDayWith10"]["30"] == "2024-02-29"
    # `res` needs 60 more days and has no signal for BTC, so 11 coins remain.
    res1 = avail["res-L1-S0"]
    assert res1["monthEnd"] == {"2024-01": 0, "2024-02": 0, "2024-03": 11}
    assert res1["firstDayWith10"]["30"] == "2024-03-01"
    assert avail["res-L3-S1"]["firstDayWith10"]["30"] == "2024-03-04"
    assert avail["ret-L90-S0"]["firstDayWith10"]["30"] == "2024-03-30"
    assert avail["high-L90-S7"]["firstDayWith10"] == {"30": None, "50": None, "100": None}


def test_availability_equals_the_finite_scores_of_the_signal_on_a_ragged_panel() -> None:
    bars = clean_bars(12, 91)
    bars["C03USDT"] = bar_frame(0, 91, quote=1e9 - 3e6, price_seed=3, skip=(40, 41, 42))
    bars["C05USDT"] = bar_frame(20, 71, quote=1e9 - 5e6, price_seed=5)
    bars["C07USDT"] = bar_frame(0, 71, quote=1e9 - 7e6, price_seed=7)
    universe = make_universe(bars)
    result = x1_preflight.preflight(universe)
    panel = universe.panel
    months = list(result["months"])
    last = [30, 59, 90]
    checked = 0
    for kind in SIGNALS:
        for L in LOOKBACKS:
            for S in skip_values(L):
                score = book.signal(panel, kind, L, S)
                expected = {m: int(np.isfinite(score[i]).sum()) for m, i in zip(months, last, strict=True)}
                assert result["signalAvailability"][f"{kind}-L{L}-S{S}"]["monthEnd"] == expected, (kind, L, S)
                checked += 1
    assert checked == 48


# 3. Missing bars and the reader


def test_missing_bars_count_only_days_between_the_first_and_last_bar() -> None:
    bars = clean_bars(11, 40)
    bars["C10USDT"] = bar_frame(3, 30, quote=5e8, price_seed=4, skip=(10, 11, 12, 13, 14))
    bars["C09USDT"] = bar_frame(5, 20, quote=5e8, price_seed=5)
    result = x1_preflight.preflight(make_universe(bars))
    missing = result["missingBars"]
    assert missing["perCoin"]["C10USDT"] == 5
    assert missing["perCoin"]["C09USDT"] == 0
    assert missing["perCoin"]["BTCUSDT"] == 0
    assert missing["total"] == 5
    assert set(missing["perCoin"]) == set(bars)


def test_reader_totals_add_the_counters_of_every_coin() -> None:
    bars = clean_bars(3, 40)
    bars["BTCUSDT"].attrs.update(
        {"dropped_rows": 1, "duplicate_rows": 2, "conflicts": 3, "sealed_rows": 4, "sealed_files": 5}
    )
    bars["C01USDT"].attrs.update(
        {"dropped_rows": 10, "duplicate_rows": 20, "conflicts": 30, "sealed_rows": 40, "sealed_files": 50}
    )
    fund = funding_frame([0, 8])
    fund.attrs.update({"dropped_rows": 6, "duplicate_rows": 7, "sealed_rows": 8, "sealed_files": 9})
    other = funding_frame([0])
    other.attrs.update({"dropped_rows": 1, "sealed_rows": 1})
    result = x1_preflight.preflight(make_universe(bars, {"BTCUSDT": fund, "C02USDT": other}))
    assert result["reader"]["bars"] == {
        "droppedRows": 11,
        "duplicateRows": 22,
        "conflicts": 33,
        "sealedRows": 44,
        "sealedFiles": 55,
        "afterEndRows": 0,
    }
    assert result["reader"]["funding"] == {
        "droppedRows": 7,
        "duplicateRows": 7,
        "sealedRows": 9,
        "sealedFiles": 9,
        "afterEndRows": 0,
    }


# 4. Funding gaps


def test_funding_gaps_by_kind_on_tiny_coins_with_known_gaps() -> None:
    bars = {
        "AAAUSDT": bar_frame(0, 20, quote=5e8, price_seed=1),
        "BTCUSDT": bar_frame(0, 20, quote=1e9, price_seed=2),
        "CCCUSDT": bar_frame(0, 20, quote=4e8, price_seed=3),
        "DDDUSDT": bar_frame(0, 20, quote=3e8, price_seed=4),
        "FFFUSDT": bar_frame(0, 20, quote=2e8, price_seed=5),
    }
    # AAA: first settlement a day after the first open (b), a 48 hour hole (a), then nothing for 10 days (c).
    aaa = list(range(24, 97, 8)) + list(range(144, 233, 8))
    funding = {
        "AAAUSDT": funding_frame(aaa),
        "BTCUSDT": funding_frame(list(range(0, 481, 8))),
        "DDDUSDT": funding_frame([]),
        "FFFUSDT": funding_frame([0, 8, 56, 64, 120, 128, *range(136, 481, 8)]),
    }
    result = x1_preflight.preflight(make_universe(bars, funding))
    gaps = result["fundingGaps"]
    assert gaps["perCoin"]["AAAUSDT"] == {"a": 1, "b": 1, "c": 1}
    assert gaps["perCoin"]["BTCUSDT"] == {"a": 0, "b": 0, "c": 0}
    assert gaps["perCoin"]["FFFUSDT"] == {"a": 2, "b": 0, "c": 0}
    # No settlement at all is one gap of kind b, whether the file is absent or empty.
    assert gaps["perCoin"]["CCCUSDT"] == {"a": 0, "b": 1, "c": 0}
    assert gaps["perCoin"]["DDDUSDT"] == {"a": 0, "b": 1, "c": 0}
    assert gaps["noFundingFile"] == ["CCCUSDT"]
    assert gaps["totals"] == {"a": 3, "b": 3, "c": 1}
    assert gaps["coinsWithGaps"] == 4


def test_funding_gaps_use_the_scan_function_with_the_daily_reference_bars() -> None:
    bars = {"BTCUSDT": bar_frame(2, 10, quote=1e9, price_seed=1)}
    frame = funding_frame([60, 68, 76])
    first_open = D0 + 2 * DAY_MS
    last_close = D0 + 12 * DAY_MS
    expected = scan.funding_gaps(frame, first_open, last_close)
    result = x1_preflight.preflight(make_universe(bars, {"BTCUSDT": frame}))
    counts = {k: sum(g.kind == k for g in expected) for k in scan.GAP_KINDS}
    assert result["fundingGaps"]["perCoin"]["BTCUSDT"] == counts
    assert counts == {"a": 0, "b": 1, "c": 1}


def test_a_coin_that_runs_to_the_end_of_exploration_has_no_closing_gap_at_the_end_instant() -> None:
    first_day = (EXPLORE_END_MS - D0) // DAY_MS - 4
    bars = {"BTCUSDT": bar_frame(first_day, 4, quote=1e9, price_seed=1)}
    start = EXPLORE_END_MS - 4 * DAY_MS
    hours = [(start - D0) // HOUR_MS + h for h in range(0, 4 * 24, 8)]
    result = x1_preflight.preflight(make_universe(bars, {"BTCUSDT": funding_frame(hours)}))
    assert result["fundingGaps"]["perCoin"]["BTCUSDT"] == {"a": 0, "b": 0, "c": 0}


# 5. No prices, no signal


def test_the_preflight_does_not_depend_on_prices() -> None:
    funding = {"BTCUSDT": funding_frame(list(range(0, 721, 8))), "C03USDT": funding_frame([24, 32])}
    first = make_universe(clean_bars(12, 91, price_seed=0), funding)
    second = make_universe(clean_bars(12, 91, price_seed=1000), funding)
    assert not np.array_equal(first.panel.close, second.panel.close)
    assert not np.array_equal(first.panel.open, second.panel.open)
    assert not np.array_equal(first.panel.high, second.panel.high)
    assert not np.array_equal(first.panel.low, second.panel.low)
    assert np.array_equal(first.panel.volume, second.panel.volume)
    one = json.dumps(x1_preflight.preflight(first), sort_keys=True)
    two = json.dumps(x1_preflight.preflight(second), sort_keys=True)
    assert one == two


def test_the_preflight_does_not_call_the_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the preflight must not compute a score")

    monkeypatch.setattr(book, "signal", boom)
    monkeypatch.setattr(book, "residual_returns", boom)
    monkeypatch.setattr(book, "run_book", boom)
    result = x1_preflight.preflight(make_universe(clean_bars(12, 91)))
    assert result["signalAvailability"]["ret-L7-S0"]["monthEnd"]["2024-03"] == 12


def test_the_output_holds_only_ints_strings_and_dates() -> None:
    result = x1_preflight.preflight(make_universe(clean_bars(12, 91), {"BTCUSDT": funding_frame([0, 8])}))

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                assert isinstance(key, str)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        else:
            assert node is None or (isinstance(node, (int, str)) and not isinstance(node, bool)), node

    walk(result)
    assert result["label"] == "SANDBOX, exploration, no claim"
    assert json.loads(x1_preflight.preflight_json(result)) == result


def test_the_preflight_needs_btc() -> None:
    bars = clean_bars(12, 40)
    del bars["BTCUSDT"]
    with pytest.raises(ValueError, match="BTCUSDT"):
        x1_preflight.preflight(make_universe(bars))


# 6. Command line on synthetic pulls


def kline_line(t_ms: int, close: float, volume: float) -> str:
    close_ms = t_ms + DAY_MS - 1
    return f"{t_ms},{close - 0.5},{close + 1},{close - 1},{close},{volume},{close_ms},{volume * close},10,5.0,500.0,0"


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
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(path.with_suffix(".csv").name, text)
    return root


def write_pulls(tmp_path: Path, symbols: list[str], n_days: int = 31) -> tuple[Path, Path]:
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2024-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        zips[key] = "\n".join(kline_line(D0 + d * DAY_MS, 10.0 + i + 0.01 * d, 100.0 + i) for d in range(n_days))
    bars_dir = write_pull(tmp_path / "bars", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in symbols:
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2024-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        lines = ["calc_time,funding_interval_hours,last_funding_rate"]
        lines += [f"{D0 + k * 8 * HOUR_MS},8,0.0001" for k in range(3 * n_days + 1)]
        f_zips[key] = "\n".join(lines)
    fund_dir = write_pull(tmp_path / "fund", "um-funding", symbols, f_rows, f_zips)
    return bars_dir, fund_dir


def write_classes(path: Path, extra: dict[str, bool]) -> Path:
    perp = {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
    folders: dict[str, Any] = {s: dict(perp) for s in REQUIRED_COINS}
    folders["BTCDOMUSDT"] = {"include": False, "reason": "unclassified-absent", "excluded": False}
    for symbol, kept in extra.items():
        folders[symbol] = {"include": kept, "reason": "x", "excluded": not kept}
    body = {
        "exchangeInfoSha256": HEX_A,
        "constantsSource": "scripts/research/universe-source.ts",
        "constantsSourceSha256": HEX_B,
        "folders": folders,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_cli_end_to_end_on_a_synthetic_pull(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    present = [*REQUIRED_COINS, "ETCUSDT", "BTCDOMUSDT"]
    bars_dir, fund_dir = write_pulls(tmp_path, present)
    classes = write_classes(tmp_path / "classes.json", {"ETCUSDT": True, "GHOSTUSDT": True})
    out = tmp_path / "preflight.json"
    args = ["--bars-pull", str(bars_dir), "--funding-pull", str(fund_dir), "--classes", str(classes), "--out", str(out)]
    assert x1_preflight.main(args) == 0
    captured = capsys.readouterr()
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    assert captured.out.splitlines() == [f"out {out}", f"sha256 {digest}", "months 1", "coins 11", "symbols 12"]
    assert captured.err == ""
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["summary"]["symbolsMissingBars"] == 1
    assert body["months"]["2024-01"]["ranked"] == 11
    assert body["fundingGaps"]["noFundingFile"] == []
    assert body["missingBars"]["total"] == 0
    # The file is not overwritten, and a failure prints nothing on stdout.
    assert x1_preflight.main(args) == 2
    again = capsys.readouterr()
    assert again.out == ""
    assert again.err != ""


def test_cli_refuses_an_unclassified_folder_without_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bars_dir, fund_dir = write_pulls(tmp_path, [*REQUIRED_COINS, "NEWUSDT"])
    classes = write_classes(tmp_path / "classes.json", {})
    out = tmp_path / "preflight.json"
    args = ["--bars-pull", str(bars_dir), "--funding-pull", str(fund_dir), "--classes", str(classes), "--out", str(out)]
    assert x1_preflight.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "1 um-1d folders" in captured.err
    assert not out.exists()


def test_cli_notes_the_one_funding_gap_of_a_listing_or_delisting_day(tmp_path: Path) -> None:
    bars_dir, fund_dir = write_pulls(tmp_path, list(REQUIRED_COINS))
    classes = write_classes(tmp_path / "classes.json", {})
    out = tmp_path / "preflight.json"
    args = ["--bars-pull", str(bars_dir), "--funding-pull", str(fund_dir), "--classes", str(classes), "--out", str(out)]
    assert x1_preflight.main(args) == 0
    body = json.loads(out.read_text(encoding="utf-8"))
    assert body["notes"] == [
        "A coin listed or delisted during a day shows one funding gap of kind b or c against the daily reference "
        "bars. This is expected and is not a data defect."
    ]
    assert x1_preflight.preflight(make_universe(clean_bars(12, 40)))["notes"] == body["notes"]


def test_the_docstring_of_the_diff_month_names_the_window_and_the_next_month() -> None:
    doc = " ".join((x1_preflight.preflight.__doc__ or "").split())
    assert "universeDiffMonth" in doc
    assert "month whose volume window formed the rank" in doc
    assert "differently from the NEXT month" in doc


# 7. A failing reader


@pytest.mark.parametrize("error", [zipfile.BadZipFile("secret 123456.789"), ValueError("secret 123456.789")])
def test_cli_prints_one_line_with_the_class_and_the_path_when_a_reader_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    bars_dir, fund_dir = write_pulls(tmp_path, list(REQUIRED_COINS))
    classes = write_classes(tmp_path / "classes.json", {})
    out = tmp_path / "preflight.json"
    args = ["--bars-pull", str(bars_dir), "--funding-pull", str(fund_dir), "--classes", str(classes), "--out", str(out)]

    def boom(*a: Any, **k: Any) -> None:
        raise error

    for target, path in (("load_bars", bars_dir), ("load_funding", fund_dir)):
        monkeypatch.setattr(f"sandbox.x1_universe.pulls.{target}", boom)
        assert x1_preflight.main(args) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"{type(error).__name__} {path}\n"
        assert "secret" not in captured.err
        assert not out.exists()
        monkeypatch.undo()
    # The same for a failure while the pull is opened (the pull's own validation).
    monkeypatch.setattr("sandbox.x1_preflight.pulls.open_pull", boom)
    assert x1_preflight.main(args) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{type(error).__name__} {bars_dir} {fund_dir}\n"
    assert not out.exists()
