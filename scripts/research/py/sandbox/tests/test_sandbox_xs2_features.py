"""Tests for sandbox.xs2_features: the market loader, the usable days, the two scores and the two return-free commands.

Synthetic and hand-made data only, built under `tmp_path` or in memory: no real pull, no network, no file dated
2025-01-01 or later. The seeds are small literals outside `xs2_declaration.SEEDS_IN_USE`. Each test carries the number
of build brief 32c (draft 3) in its name, and the tests of the addendum are named A1, A2 and A3 after its sections 2, 3
and 4. The direct computations are plain loops over rows, independent of the vectorised code under test.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_x1_universe as ut
import test_sandbox_xs2_declaration as dt

from sandbox import EXPLORE_END_MS, book, pulls, x1_preflight
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.checks import xs2_flow_coverage as stage0
from sandbox.x1_universe import (
    REQUIRED_COINS,
    ReaderError,
    UniverseError,
    included_symbols,
    iso_day,
    load_classes,
    load_universe,
    universe_from_frames,
)

DAY = 86_400_000
D0_2020 = 1_577_836_800_000  # 2020-01-01 00:00 UTC
D0_2024 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64
IDS = {"classes_sha256": HEX_A, "exchange_info_sha256": HEX_B}
SOURCE = Path(feat.__file__)
NAN = math.nan
PRICE_MARK = 12345.678
VOLUME_MARK = 987654.321


# Helpers: frames, markets, panels


def symbol_names(n: int) -> list[str]:
    names = ["BTCUSDT", *(s for s in REQUIRED_COINS if s != "BTCUSDT")]
    names += [f"C{i:02d}USDT" for i in range(max(0, n - len(names)))]
    return names[:n]


def make_frame(seed: int, index: int, start_ms: int, n_days: int, *, taker_share: float | None = None) -> pd.DataFrame:
    """Daily bars with lo <= min(open, close), max(open, close) <= high and 0 < takerBuyVolume < volume."""
    rng = np.random.default_rng([seed, index])
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, n_days)))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.001, 0.02, n_days))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.001, 0.02, n_days))
    volume = rng.uniform(100.0, 200.0, n_days) * (1.0 + 0.05 * index)
    share = rng.uniform(0.3, 0.7, n_days) if taker_share is None else np.full(n_days, taker_share)
    return pd.DataFrame(
        {
            "openTime": start_ms + np.arange(n_days, dtype=np.int64) * DAY,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(n_days, 10.0),
            "takerBuyVolume": volume * share,
        }
    )


def make_frames(
    seed: int, n_coins: int, n_days: int, start_ms: int, *, taker_share: float | None = None
) -> dict[str, pd.DataFrame]:
    return {
        name: make_frame(seed, i, start_ms, n_days, taker_share=taker_share)
        for i, name in enumerate(symbol_names(n_coins))
    }


def funding_of(frames: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    out = {}
    for symbol, frame in frames.items():
        if len(frame) == 0:
            continue
        first = int(frame["openTime"].iloc[0])
        n = 3 * len(frame)
        out[symbol] = pd.DataFrame(
            {
                "time": first + np.arange(n, dtype=np.int64) * 8 * 3_600_000,
                "rate": np.full(n, 0.0001),
                "intervalHours": np.full(n, 8.0),
            }
        )
    return out


def market_of(frames: dict[str, pd.DataFrame]) -> feat.FlowMarket:
    return feat.market_from_frames(frames, funding_of(frames), **IDS)


def edit(frames: dict[str, pd.DataFrame], symbol: str, day: int, **columns: float) -> None:
    for name, value in columns.items():
        frames[symbol].loc[day, name] = value


def hand_panel(
    rows: list[tuple[float, float, float, float, float, float]], *, start_ms: int = D0_2024, symbol: str = "AAAUSDT"
) -> tuple[book.Panel, np.ndarray]:
    """One coin. Each row is (open, high, low, close, volume, taker_buy); an all-NaN row is a day without a bar."""
    data = np.array(rows, dtype=np.float64)
    n = len(rows)
    panel = book.Panel(
        days=start_ms + np.arange(n, dtype=np.int64) * DAY,
        symbols=(symbol,),
        open=data[:, [0]].copy(),
        high=data[:, [1]].copy(),
        low=data[:, [2]].copy(),
        close=data[:, [3]].copy(),
        volume=data[:, [4]].copy(),
        quote_volume=data[:, [4]].copy(),
    )
    return panel, data[:, [5]].copy()


def random_inputs(seed: int, n_days: int, n_coins: int) -> tuple[book.Panel, np.ndarray]:
    rng = np.random.default_rng(seed)
    close = 100.0 * rng.uniform(0.8, 1.2, (n_days, n_coins))
    open_ = 100.0 * rng.uniform(0.8, 1.2, (n_days, n_coins))
    high = np.maximum(open_, close) * 1.02
    low = np.minimum(open_, close) * 0.98
    volume = rng.uniform(10.0, 20.0, (n_days, n_coins))
    taker = volume * rng.uniform(0.2, 0.8, (n_days, n_coins))
    panel = book.Panel(
        days=D0_2024 + np.arange(n_days, dtype=np.int64) * DAY,
        symbols=tuple(f"S{i:02d}USDT" for i in range(n_coins)),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        quote_volume=volume * close,
    )
    return panel, taker


def grid_panel(n_days: int, symbols: list[str], *, start_ms: int) -> dict[str, np.ndarray]:
    """Clean arrays (T, N): open 10, high 12, low 8, close 10, volume 100."""
    shape = (n_days, len(symbols))
    return {
        "open": np.full(shape, 10.0),
        "high": np.full(shape, 12.0),
        "low": np.full(shape, 8.0),
        "close": np.full(shape, 10.0),
        "volume": np.full(shape, 100.0),
    }


def to_panel(arrays: dict[str, np.ndarray], symbols: list[str], *, start_ms: int) -> book.Panel:
    n_days = arrays["open"].shape[0]
    return book.Panel(
        days=start_ms + np.arange(n_days, dtype=np.int64) * DAY,
        symbols=tuple(symbols),
        open=arrays["open"],
        high=arrays["high"],
        low=arrays["low"],
        close=arrays["close"],
        volume=arrays["volume"],
        quote_volume=arrays["volume"].copy(),
    )


def blank(arrays: dict[str, np.ndarray], day: int, coin: int) -> None:
    """A day without a bar: all six fields NaN."""
    for key in arrays:
        arrays[key][day, coin] = np.nan


# Helpers: pulls (copied from tests/test_sandbox_x1_universe.py)


def taker_share(i: int, d: int) -> float:
    return 0.30 + 0.02 * ((i + d) % 9)


# CHOICE: the four pull helpers are copies of `kline_line` (test_sandbox_x1_universe.py:380), `write_zip` (:385),
# `write_pull` (:391) and `make_pulls` (:405), changed in exactly two ways (ruling A50). One: `kline_line` takes a
# `taker_buy` argument and writes it in field 9 and `taker_buy * close` in field 10, and `make_pulls` passes
# `volume * taker_share(i, d)`, so that the column varies by coin and day. Two: `write_pull` writes a `SHA256SUMS`
# file with one line `<sha256 of the zip bytes>  <key>` per zip, in key order.
def kline_line(t_ms: int, close: float, volume: float, taker_buy: float) -> str:
    close_ms = t_ms + DAY - 1
    return (
        f"{t_ms},{close - 0.5},{close + 1},{close - 1},{close},{volume},{close_ms},{volume * close},10,"
        f"{taker_buy},{taker_buy * close},0"
    )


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
    sums = ""
    for key in sorted(zips):
        path = root.joinpath("zips", *key.split("/"))
        write_zip(path, zips[key])
        sums += f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {key}\n"
    (root / "SHA256SUMS").write_text(sums, encoding="utf-8")
    return root


def make_pulls(
    tmp_path: Path, symbols: list[str], *, n_days: int = 31, funding_for: list[str] | None = None
) -> tuple[Path, Path]:
    """A um-1d pull with one monthly file (2024-01) per symbol and a um-funding pull with one file per symbol."""
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-2024-01.zip"
        rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        volume = 100.0 + i
        zips[key] = "\n".join(
            kline_line(D0_2024 + d * DAY, 10.0 + i + 0.01 * d, volume, volume * taker_share(i, d))
            for d in range(n_days)
        )
    bars_dir = write_pull(tmp_path / "bars", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in funding_for if funding_for is not None else symbols:
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-2024-01.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": "2024-01"})
        lines = ["calc_time,funding_interval_hours,last_funding_rate"]
        lines += [f"{D0_2024 + k * 8 * 3_600_000},8,0.0001" for k in range(3 * n_days + 1)]
        f_zips[key] = "\n".join(lines)
    fund_dir = write_pull(tmp_path / "fund", "um-funding", symbols, f_rows, f_zips)
    return bars_dir, fund_dir


def add_unseen_folder(bars_dir: Path, symbol: str, period: str) -> None:
    """A folder in the bars manifest that the classes file never saw, with one file of `period`."""
    key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{period}.zip"
    write_zip(bars_dir.joinpath("zips", *key.split("/")), kline_line(D0_2024, 10.0, 100.0, 40.0))
    with (bars_dir / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"key": key, "symbol": symbol, "period": period}) + "\n")


@dataclass
class Env:
    bars_dir: Path
    fund_dir: Path
    classes_path: Path
    bars_fp: str
    fund_fp: str
    included: int


def make_env(tmp_path: Path, market_symbols: tuple[str, ...] = ()) -> Env:
    """Two pulls (for their `SHA256SUMS`) and a classes file that includes every given market symbol."""
    present = [*REQUIRED_COINS, "ETCUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path / "pulls", present)
    extra = {s: True for s in market_symbols if s not in REQUIRED_COINS}
    extra["ETCUSDT"] = True
    classes_path = ut.write_json(tmp_path / "classes.json", ut.classes_body(extra))
    return Env(
        bars_dir,
        fund_dir,
        classes_path,
        feat.pull_fingerprint(bars_dir, dataset="um-1d"),
        feat.pull_fingerprint(fund_dir, dataset="um-funding"),
        len(included_symbols(load_classes(classes_path))),
    )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return make_env(tmp_path)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = feat.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def price_argv(e: Env, out: Path, *, fingerprint: str | None = None) -> list[str]:
    return [
        "price-test",
        "--bars-pull",
        str(e.bars_dir),
        "--funding-pull",
        str(e.fund_dir),
        "--classes",
        str(e.classes_path),
        "--bars-fingerprint",
        e.bars_fp if fingerprint is None else fingerprint,
        "--out",
        str(out),
    ]


@pytest.fixture(scope="module")
def long_market() -> feat.FlowMarket:
    """55 coins with a bar every day of 2020-01 to 2024-12, with one bar that carries the marked price and volume."""
    frames = make_frames(2, 55, 1827, D0_2020)
    assert int(frames["BTCUSDT"]["openTime"].iloc[-1]) + DAY == EXPLORE_END_MS
    edit(
        frames,
        "C00USDT",
        100,
        open=PRICE_MARK,
        high=PRICE_MARK + 1.0,
        low=PRICE_MARK - 1.0,
        close=PRICE_MARK,
        volume=VOLUME_MARK,
        quoteVolume=VOLUME_MARK * PRICE_MARK,
        takerBuyVolume=VOLUME_MARK / 2,
    )
    return market_of(frames)


def assert_same_panel(a: book.Panel, b: book.Panel) -> None:
    np.testing.assert_array_equal(a.days, b.days)
    assert a.symbols == b.symbols
    for name in ("open", "high", "low", "close", "volume", "quote_volume"):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name))


# 1 to 5. The loader


def test_01_the_market_ties_to_the_x1_universe() -> None:
    frames = make_frames(3, 12, 40, D0_2024)
    funding = funding_of(frames)
    market = feat.market_from_frames(frames, funding, **IDS)
    universe = universe_from_frames(frames, funding, **IDS)
    assert_same_panel(market.panel, universe.panel)
    assert market.universe.summary() == universe.summary()
    assert market.panel is market.universe.panel


def test_02_the_taker_buy_array() -> None:
    frames = make_frames(3, 3, 12, D0_2024)
    btc, avax, ada = (frames[s] for s in ("BTCUSDT", "AVAXUSDT", "ADAUSDT"))
    # BTC has a gap on day 3 and a flat zero-volume row on day 5, AVAX starts on day 2, ADA has no row at all.
    btc = btc.drop(index=3).reset_index(drop=True)
    flat_row = btc.index[btc["openTime"] == D0_2024 + 5 * DAY][0]
    for name in ("open", "high", "low", "close"):
        btc.loc[flat_row, name] = 10.0
    btc.loc[flat_row, ["volume", "quoteVolume", "takerBuyVolume"]] = 0.0
    avax = avax.iloc[2:].reset_index(drop=True)
    ada = ada.iloc[0:0]
    market = feat.market_from_frames({"BTCUSDT": btc, "AVAXUSDT": avax, "ADAUSDT": ada}, {}, **IDS)
    panel, taker = market.panel, market.taker_buy
    assert panel.symbols == ("AVAXUSDT", "BTCUSDT")
    assert taker.shape == panel.open.shape
    assert taker.dtype == np.float64
    assert market.universe.no_rows_count == 1
    expected = np.full(panel.open.shape, np.nan)
    for j, frame in enumerate((avax, btc)):
        rows = (frame["openTime"].to_numpy() - int(panel.days[0])) // DAY
        expected[rows, j] = frame["takerBuyVolume"].to_numpy()
    flat_day = (D0_2024 + 5 * DAY - int(panel.days[0])) // DAY
    expected[flat_day, 1] = np.nan
    np.testing.assert_array_equal(taker, expected)
    assert np.isnan(panel.open[flat_day, 1])
    assert np.isnan(taker[flat_day, 1])
    assert np.isnan(taker[3, 1])
    assert np.isnan(taker[:2, 0]).all()
    assert np.isfinite(taker[2:, 0]).all()
    assert not np.isfinite(taker[~book.has_bar(panel)]).any()


def test_02_a_flow_market_refuses_a_wrong_array() -> None:
    market = market_of(make_frames(3, 3, 12, D0_2024))
    universe, taker = market.universe, market.taker_buy
    feat.FlowMarket(universe, taker.copy())
    for bad in (taker[:5], taker.astype(np.float32), taker[:, :2], taker.tolist()):
        with pytest.raises(ValueError):
            feat.FlowMarket(universe, bad)  # type: ignore[arg-type]
    gap = market_of({**make_frames(3, 3, 12, D0_2024), "BTCUSDT": make_frame(3, 0, D0_2024, 12).drop(index=3)})
    stray = gap.taker_buy.copy()
    column = gap.panel.symbols.index("BTCUSDT")
    stray[3, column] = 1.0  # a taker-buy value on a day without a bar
    with pytest.raises(ValueError, match="1 days without a bar"):
        feat.FlowMarket(gap.universe, stray)


def test_03_load_market_ties_to_load_universe(tmp_path: Path) -> None:
    symbols = [*REQUIRED_COINS, "ETCUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, symbols)
    classes = load_classes(ut.write_json(tmp_path / "c.json", ut.classes_body({"ETCUSDT": True, "LTCUSDT": True})))
    market = feat.load_market(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
    universe = load_universe(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
    assert_same_panel(market.panel, universe.panel)
    assert market.universe.summary() == universe.summary()
    assert set(market.universe.funding) == set(universe.funding)
    assert market.universe.missing_bars == universe.missing_bars == ("LTCUSDT",)
    assert market.panel.symbols == tuple(sorted(symbols))
    for j, name in enumerate(market.panel.symbols):
        i = symbols.index(name)
        volume = 100.0 + i
        want = np.array([volume * taker_share(i, d) for d in range(31)])
        np.testing.assert_allclose(market.taker_buy[:, j], want, rtol=1e-12)
    with pytest.raises(UniverseError):
        feat.load_market(pulls.open_pull(fund_dir), pulls.open_pull(bars_dir), classes)
    opened = feat.open_market(bars_dir, fund_dir, classes)
    assert_same_panel(opened.panel, market.panel)
    np.testing.assert_array_equal(opened.taker_buy, market.taker_buy)


def test_04_the_end_of_exploration() -> None:
    late = make_frames(3, 2, 8, D0_2024 + 360 * DAY)  # 2024-12-26 to 2025-01-02
    assert int(late["BTCUSDT"]["openTime"].iloc[-1]) == EXPLORE_END_MS + DAY
    with pytest.raises(UniverseError) as info:
        market_of(late)
    message = str(info.value)
    assert "BTCUSDT" not in message
    assert "2025" not in message
    assert "ETHUSDT" not in message
    only_sealed_row = make_frames(3, 2, 8, EXPLORE_END_MS - 7 * DAY)  # the last row opens on 2025-01-01
    with pytest.raises(UniverseError, match="bar frames hold a bar beyond the end of exploration"):
        market_of(only_sealed_row)
    ok = make_frames(3, 2, 7, EXPLORE_END_MS - 7 * DAY)  # the last bar opens on 2024-12-31 and is valid
    assert int(ok["BTCUSDT"]["openTime"].iloc[-1]) == EXPLORE_END_MS - DAY
    assert market_of(ok).panel.days[-1] == EXPLORE_END_MS - DAY


def test_05_a_missing_column_is_refused() -> None:
    frames = make_frames(3, 3, 5, D0_2024)
    frames["AVAXUSDT"] = frames["AVAXUSDT"].drop(columns=["takerBuyVolume"])
    with pytest.raises(UniverseError, match="1 bar frames lack") as info:
        market_of(frames)
    assert "AVAXUSDT" not in str(info.value)


# 6 to 9. Usable days


def test_06_usable_days_of_tbi_by_hand() -> None:
    normal = (10.0, 11.0, 9.0, 10.0)
    rows = [
        (*normal, 10.0, 6.0),
        (*normal, 10.0, NAN),
        (*normal, 10.0, 0.0),
        (*normal, 10.0, -1.0),
        (*normal, 10.0, 10.0),
        (*normal, 10.0, 11.0),
        (*normal, 0.0, 0.0),  # zero volume, not flat: a bar for the book, no bar here
        (NAN, NAN, NAN, NAN, NAN, NAN),  # flat zero-volume bar: no bar in the panel
    ]
    panel, taker = hand_panel(rows)
    usable = feat.usable_days(panel, taker)
    assert usable["tbi"][:, 0].tolist() == [True, False, False, False, False, False, False, False]


def test_07_usable_days_of_clv_by_hand() -> None:
    rows = [
        (10.0, 12.0, 8.0, 10.0, 10.0, 5.0),  # inside
        (10.0, 12.0, 8.0, 12.0, 10.0, 5.0),  # close at the high
        (10.0, 12.0, 8.0, 8.0, 10.0, 5.0),  # close at the low
        (10.0, 12.0, 8.0, 13.0, 10.0, 5.0),  # close above the high
        (10.0, 12.0, 8.0, 7.0, 10.0, 5.0),  # close below the low
        (10.0, 10.0, 10.0, 10.0, 10.0, 5.0),  # high equal to low equal to close
        (10.0, 12.0, 8.0, 11.0, 0.0, 0.0),  # zero volume, not flat
    ]
    panel, taker = hand_panel(rows)
    assert feat.usable_days(panel, taker)["clv"][:, 0].tolist() == [True, True, True, False, False, True, False]


def test_08_masks_by_month() -> None:
    market = market_of(make_frames(3, 3, 40, D0_2024))
    panel, taker = market.panel, market.taker_buy
    plain = feat.usable_days(panel, taker)
    assert plain["tbi"].all()
    assert plain["clv"].all()
    masked = feat.usable_days(panel, taker, {"tbi": ["2024-01"]})
    labels = feat.day_month_labels(panel.days)
    assert labels[0] == "2024-01"
    assert labels[-1] == "2024-02"
    np.testing.assert_array_equal(masked["tbi"], (labels != "2024-01")[:, None] & plain["tbi"])
    np.testing.assert_array_equal(masked["clv"], plain["clv"])
    both = feat.usable_days(panel, taker, {"tbi": ["2024-01"], "clv": ["2024-02"]})
    np.testing.assert_array_equal(both["tbi"], (labels != "2024-01")[:, None] & plain["tbi"])
    np.testing.assert_array_equal(both["clv"], (labels != "2024-02")[:, None] & plain["clv"])
    for bad in ({"x": ["2024-01"]}, {"tbi": ["2024-13"]}, {"tbi": ["2024-1"]}, {"tbi": "2024-01"}, {"tbi": [202401]}):
        with pytest.raises(ValueError):
            feat.usable_days(panel, taker, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        feat.usable_days(panel, taker, ["2024-01"])  # type: ignore[arg-type]


def test_09_the_tie_to_stage_0() -> None:
    volume = np.array([10.0, 10.0, 10.0, 10.0, 10.0, 10.0, 0.0, 0.0, 5.0, 5.0])
    taker = np.array([6.0, NAN, 0.0, -1.0, 10.0, 11.0, 0.0, 0.0, 2.5, 4.9])
    n = len(volume)
    flat = np.zeros(n, dtype=bool)
    flat[7] = True  # volume zero and all four prices equal: no bar in the panel
    frame = pd.DataFrame(
        {
            "openTime": D0_2024 + np.arange(n, dtype=np.int64) * DAY,
            "open": np.full(n, 10.0),
            "high": np.where(flat, 10.0, 11.0),
            "low": np.where(flat, 10.0, 9.0),
            "close": np.full(n, 10.0),
            "volume": volume,
            "quoteVolume": volume * 10.0,
            "trades": np.full(n, 10.0),
            "takerBuyVolume": taker,
        }
    )
    market = feat.market_from_frames({"BTCUSDT": frame}, {}, **IDS)
    has_bar = book.has_bar(market.panel)[:, 0]
    assert has_bar.tolist() == [True] * 7 + [False, True, True]
    classified = stage0.classify_rows(
        volume,
        volume * 10.0,
        taker,
        np.where(taker > 0, taker * 10.0, 1.0),
        np.zeros(n, dtype=bool),
    )
    mine = feat.usable_days(market.panel, market.taker_buy)["tbi"][:, 0]
    np.testing.assert_array_equal(mine[has_bar], classified.usable[has_bar])
    assert mine.tolist() == [True, False, False, False, False, False, False, False, True, True]


# 10 to 17. The scores


def test_10_tbi_by_hand() -> None:
    rows = [(10.0, 11.0, 9.0, 10.0, 10.0, b) for b in (6.0, 5.0, 4.0)]
    panel, taker = hand_panel(rows)
    scores = feat.scores_from_flow(panel, taker, lookbacks=(1, 2, 3))
    one = feat.signal_matrix(scores, "tbi", 1)[:, 0]
    np.testing.assert_allclose(one, [0.1, 0.0, -0.1], atol=1e-15)
    two = feat.signal_matrix(scores, "tbi", 2)[:, 0]
    assert math.isnan(two[0])
    assert two[1] == pytest.approx(11 / 20 - 0.5)
    assert two[1] == pytest.approx(0.05)
    three = feat.signal_matrix(scores, "tbi", 3)[:, 0]
    assert np.isnan(three[:2]).all()
    assert three[2] == pytest.approx(15 / 30 - 0.5)
    assert three[2] == pytest.approx(0.0)


def test_10_tbi_is_volume_weighted() -> None:
    rows = [(10.0, 11.0, 9.0, 10.0, 10.0, 9.0), (10.0, 11.0, 9.0, 10.0, 30.0, 3.0)]
    panel, taker = hand_panel(rows)
    two = feat.signal_matrix(feat.scores_from_flow(panel, taker, lookbacks=(2,)), "tbi", 2)[:, 0]
    assert two[1] == pytest.approx(12 / 40 - 0.5)  # not the mean of 0.4 and -0.4, which is zero


def test_11_clv_by_hand() -> None:
    rows = [
        (10.0, 12.0, 8.0, 11.0, 10.0, 5.0),
        (10.0, 12.0, 8.0, 12.0, 10.0, 5.0),
        (10.0, 12.0, 8.0, 8.0, 10.0, 5.0),
        (10.0, 10.0, 10.0, 10.0, 10.0, 5.0),
    ]
    panel, taker = hand_panel(rows)
    scores = feat.scores_from_flow(panel, taker, lookbacks=(1, 3))
    one = feat.signal_matrix(scores, "clv", 1)[:, 0]
    np.testing.assert_allclose(one, [0.25, 0.5, -0.5, 0.0], atol=1e-15)
    three = feat.signal_matrix(scores, "clv", 3)[:, 0]
    assert np.isnan(three[:2]).all()
    assert three[2] == pytest.approx((0.25 + 0.5 - 0.5) / 3)
    assert three[3] == pytest.approx(0.0)


def test_12_no_fabricated_value() -> None:
    def row(t: int) -> tuple[float, float, float, float, float, float]:
        return (10.0, 12.0, 8.0, 10.0 + (t % 3) * 0.5, 10.0, 4.0 + (t % 3))

    base = [row(t) for t in range(10)]
    nan_row = (NAN,) * 6
    for L in (1, 3):
        # An unusable day: tbi B = 0 and clv close above the high, both on day 5.
        defect = list(base)
        defect[5] = (10.0, 12.0, 8.0, 13.0, 10.0, 0.0)
        panel, taker = hand_panel(defect)
        scores = feat.scores_from_flow(panel, taker, lookbacks=(L,))
        for name in ("tbi", "clv"):
            col = feat.signal_matrix(scores, name, L)[:, 0]
            assert np.isnan(col[: L - 1]).all()
            assert np.isnan(col[5 : 5 + L]).all()
            finite = [t for t in range(L - 1, 10) if not 5 <= t < 5 + L]
            assert np.isfinite(col[finite]).all()
        # A missing bar on day 5.
        gap = list(base)
        gap[5] = nan_row
        panel, taker = hand_panel(gap)
        scores = feat.scores_from_flow(panel, taker, lookbacks=(L,))
        for name in ("tbi", "clv"):
            col = feat.signal_matrix(scores, name, L)[:, 0]
            assert np.isnan(col[5 : 5 + L]).all()
            assert np.isfinite(col[L - 1 : 5]).all()
    # A masked month: the window of day t holds a day of January 2024 for t before 2024-02-03.
    panel, taker = hand_panel(base, start_ms=D0_2024 + 28 * DAY)  # 2024-01-29 to 2024-02-07
    masks = {"tbi": ["2024-01"], "clv": ["2024-01"]}
    scores = feat.scores_from_flow(panel, taker, masked_months=masks, lookbacks=(3,))
    for name in ("tbi", "clv"):
        col = feat.signal_matrix(scores, name, 3)[:, 0]
        assert np.isnan(col[:5]).all()  # the window of day 5 is 2024-02-01 to 2024-02-03
        assert np.isfinite(col[5:]).all()


def test_13_causality() -> None:
    panel, taker = random_inputs(3, 20, 4)
    other, other_taker = random_inputs(5, 20, 4)
    t = 11
    mixed = book.Panel(
        days=panel.days,
        symbols=panel.symbols,
        **{
            name: np.vstack([getattr(panel, name)[: t + 1], getattr(other, name)[t + 1 :]])
            for name in ("open", "high", "low", "close", "volume", "quote_volume")
        },
    )
    mixed_taker = np.vstack([taker[: t + 1], other_taker[t + 1 :]])
    before = feat.scores_from_flow(panel, taker)
    after = feat.scores_from_flow(mixed, mixed_taker)
    for key, matrix in before.matrices.items():
        np.testing.assert_array_equal(matrix[: t + 1], after.matrices[key][: t + 1])
    assert any(
        not np.array_equal(matrix[t + 1 :], after.matrices[key][t + 1 :], equal_nan=True)
        for key, matrix in before.matrices.items()
    )


def test_14_the_window_helper_agrees_with_the_book() -> None:
    arrays = grid_panel(40, ["AAAUSDT", "BBBUSDT"], start_ms=D0_2024)
    rng = np.random.default_rng(3)
    arrays["close"] = arrays["open"] * np.exp(rng.normal(0.0, 0.02, (40, 2)))
    arrays["high"] = np.maximum(arrays["open"], arrays["close"]) * 1.01
    arrays["low"] = np.minimum(arrays["open"], arrays["close"]) * 0.99
    for day, coin in ((7, 0), (8, 0), (20, 1), (33, 0)):
        blank(arrays, day, coin)
    panel = to_panel(arrays, ["AAAUSDT", "BBBUSDT"], start_ms=D0_2024)
    has_bar = book.has_bar(panel)
    with np.errstate(invalid="ignore"):
        daily = np.where(has_bar, np.log(panel.close / panel.open), np.nan)
    for L in (1, 3, 7):
        mine = feat.window_sum(daily, L)
        theirs = book.signal(panel, "ret", L, 0)
        np.testing.assert_array_equal(np.isnan(mine), np.isnan(theirs))
        np.testing.assert_allclose(mine, theirs, rtol=1e-12, atol=1e-12, equal_nan=True)
    shifted = feat.shift_rows(daily, 2)
    assert np.isnan(shifted[:2]).all()
    np.testing.assert_array_equal(shifted[2:], daily[:-2])


def loop_scores(panel: book.Panel, taker: np.ndarray, L: int) -> tuple[np.ndarray, np.ndarray]:
    """Both scores by plain loops over days and coins."""
    n_days, n_coins = panel.open.shape
    tbi = np.full((n_days, n_coins), np.nan)
    clv = np.full((n_days, n_coins), np.nan)
    for i in range(n_coins):
        for t in range(L - 1, n_days):
            ok_tbi = ok_clv = True
            sum_b = sum_v = sum_term = 0.0
            for k in range(t - L + 1, t + 1):
                o, h, lo, c = (float(getattr(panel, n)[k, i]) for n in ("open", "high", "low", "close"))
                v, b = float(panel.volume[k, i]), float(taker[k, i])
                bar = (not math.isnan(o)) and v > 0
                if not (bar and b > 0 and b < v):
                    ok_tbi = False
                else:
                    sum_b += b
                    sum_v += v
                if not (bar and lo <= c <= h):
                    ok_clv = False
                else:
                    sum_term += ((c - lo) / (h - lo) - 0.5) if h > lo else 0.0
            if ok_tbi:
                tbi[t, i] = sum_b / sum_v - 0.5
            if ok_clv:
                clv[t, i] = sum_term / L
    return tbi, clv


def test_15_independent_loop() -> None:
    panel, taker = random_inputs(3, 12, 4)
    arrays = {n: getattr(panel, n).copy() for n in ("open", "high", "low", "close", "volume", "quote_volume")}
    taker = taker.copy()
    taker[2, 0] = 0.0
    taker[6, 1] = arrays["volume"][6, 1]
    taker[7, 2] = np.nan
    arrays["close"][4, 3] = arrays["high"][4, 3] * 1.1
    arrays["close"][9, 0] = arrays["low"][9, 0] * 0.9
    arrays["high"][5, 1] = arrays["low"][5, 1] = arrays["close"][5, 1]  # a flat range
    arrays["volume"][8, 2] = 0.0
    for name in arrays:
        arrays[name][10, 1] = np.nan
    taker[10, 1] = np.nan
    broken = book.Panel(days=panel.days, symbols=panel.symbols, **arrays)
    scores = feat.scores_from_flow(broken, taker, lookbacks=(1, 3, 7))
    for L in (1, 3, 7):
        tbi, clv = loop_scores(broken, taker, L)
        np.testing.assert_allclose(feat.signal_matrix(scores, "tbi", L), tbi, rtol=1e-12, equal_nan=True)
        np.testing.assert_allclose(feat.signal_matrix(scores, "clv", L), clv, rtol=1e-12, atol=1e-15, equal_nan=True)
        assert np.isfinite(tbi).sum() > 0
        assert np.isnan(tbi).sum() > 0


def test_16_arguments_and_shapes() -> None:
    panel, taker = random_inputs(3, 10, 3)
    before = ({n: getattr(panel, n).copy() for n in ("open", "high", "low", "close", "volume")}, taker.copy())
    for kwargs in (
        {"signals": ("x",)},
        {"signals": "tbi"},
        {"lookbacks": (0,)},
        {"lookbacks": (-3,)},
        {"lookbacks": (True,)},
        {"lookbacks": (2.5,)},
        {"lookbacks": ("3",)},
    ):
        with pytest.raises(ValueError):
            feat.scores_from_flow(panel, taker, **kwargs)  # type: ignore[arg-type]
    for bad in (taker[:5], taker.astype(np.float32), taker[:, :2], taker.tolist(), taker.astype(np.int64)):
        with pytest.raises(ValueError):
            feat.scores_from_flow(panel, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        feat.scores_from_flow(None, taker)  # type: ignore[arg-type]
    scores = feat.scores_from_flow(panel, taker, lookbacks=(1, 4, 31))
    for (name, L), matrix in scores.matrices.items():
        assert name in decl.SIGNALS
        assert matrix.dtype == np.float64
        assert matrix.shape == panel.open.shape
        assert feat.signal_matrix(scores, name, L) is matrix
    assert set(scores.matrices) == {(s, L) for s in decl.SIGNALS for L in (1, 4, 31)}
    assert np.isnan(feat.signal_matrix(scores, "tbi", 31)).all()  # a lookback longer than the panel
    with pytest.raises(ValueError):
        feat.signal_matrix(scores, "x", 1)
    with pytest.raises(ValueError):
        feat.signal_matrix(scores, "tbi", 7)
    assert all(np.array_equal(getattr(panel, n), before[0][n]) for n in ("open", "high", "low", "close", "volume"))
    np.testing.assert_array_equal(taker, before[1])
    only = feat.scores_from_flow(panel, taker, signals=("clv",), lookbacks=(3,))
    assert set(only.matrices) == {("clv", 3)}
    default = feat.scores_from_flow(panel, taker)
    assert set(default.matrices) == {(s, L) for s in decl.SIGNALS for L in decl.LOOKBACKS}


def test_17_determinism() -> None:
    frames = make_frames(3, 6, 30, D0_2024)
    first = feat.scores_from_flow(market_of(frames).panel, market_of(frames).taker_buy)
    second = feat.scores_from_flow(market_of(frames).panel, market_of(frames).taker_buy)
    reversed_market = market_of(dict(reversed(list(frames.items()))))
    third = feat.scores_from_flow(reversed_market.panel, reversed_market.taker_buy)
    assert set(first.matrices) == set(second.matrices) == set(third.matrices)
    for key, matrix in first.matrices.items():
        np.testing.assert_array_equal(matrix, second.matrices[key])
        np.testing.assert_array_equal(matrix, third.matrices[key])


# 18 to 26. The price test


def clean_panel(symbols: list[str], n_days: int, start_ms: int) -> dict[str, np.ndarray]:
    return grid_panel(n_days, symbols, start_ms=start_ms)


def test_18_price_test_counts_by_hand() -> None:
    symbols = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    arrays = clean_panel(symbols, 60, D0_2020)  # 2020-01-01 to 2020-02-29
    # A: a bar every day, three outside days in January and two flat-range days in February.
    for day in (3, 4, 5):
        arrays["close"][day, 0] = 13.0
    for day in (40, 41):
        for key in ("open", "high", "low", "close"):
            arrays[key][day, 0] = 10.0
    # B: bars on the first ten days only.
    for day in range(10, 60):
        blank(arrays, day, 1)
    # B2: a flat range with the close outside it on day 2 counts as outside, never as a flat-range day.
    for key in ("open", "high", "low"):
        arrays[key][2, 1] = 10.0
    arrays["close"][2, 1] = 11.0
    # C: four missing bars in February, one zero-volume day that is not flat in January, one flat-range day in January.
    for day in (35, 36, 37, 38):
        blank(arrays, day, 2)
    arrays["volume"][7, 2] = 0.0
    for key in ("open", "high", "low", "close"):
        arrays[key][9, 2] = 10.0
    panel = to_panel(arrays, symbols, start_ms=D0_2020)
    doc = feat.clv_price_test(panel, included_count=5, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    assert doc["counts"] == {
        "includedSymbols": 5,
        "symbolsWithAnyBar": 3,
        "barDays": 60 + 10 + 55,
        "closeOutsideRange": 4,
        "flatRangeDays": 3,
        "symbolsWithAnyOutside": 2,
    }
    monthly = doc["monthly"]
    assert len(monthly) == 60
    # January: A (31 bar days, 28 usable, so not an input), C (30 bar days, all usable). B has 10 bar days only.
    assert monthly[0] == {"month": "2020-01", "symbolsWithBars": 2, "clvInput": 1}
    assert monthly[1] == {"month": "2020-02", "symbolsWithBars": 2, "clvInput": 2}
    assert all(m["symbolsWithBars"] == 0 and m["clvInput"] == 0 for m in monthly[2:])
    assert doc["verdict"]["enters"] is False
    for key, value in doc["counts"].items():
        assert type(value) is int, key
    for row in monthly:
        assert type(row["symbolsWithBars"]) is int
        assert type(row["clvInput"]) is int


def test_18_price_test_refuses_an_included_count_below_the_symbols_with_a_bar() -> None:
    panel = entering_panel(2)  # two coins with a bar in the 60 months
    doc = feat.clv_price_test(panel, included_count=2, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    assert doc["counts"]["symbolsWithAnyBar"] == doc["counts"]["includedSymbols"] == 2
    with pytest.raises(ValueError, match="included_count is below the number of symbols with a bar") as info:
        feat.clv_price_test(panel, included_count=1, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    assert str(info.value) == "included_count is below the number of symbols with a bar in the 60 months"  # no value


def entering_panel(n_coins: int = 60) -> book.Panel:
    """Every coin has a bar every day of 2020-01 to 2024-12. Before 2020-09 each month has 3 days with close > high."""
    days = np.arange(D0_2020, EXPLORE_END_MS, DAY, dtype=np.int64)
    symbols = [f"C{i:02d}USDT" for i in range(n_coins)]
    arrays = clean_panel(symbols, len(days), D0_2020)
    labels = feat.day_month_labels(days)
    for month in stage0.MONTHS[:8]:
        rows = np.flatnonzero(labels == month)[:3]
        arrays["close"][rows, :] = 13.0
    return to_panel(arrays, symbols, start_ms=D0_2020)


def test_19_price_test_verdict_ties_to_stage_0() -> None:
    panel = entering_panel()
    doc = feat.clv_price_test(panel, included_count=60, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    clv_input = [int(m["clvInput"]) for m in doc["monthly"]]
    assert clv_input == [0] * 8 + [60] * 52
    assert all(m["symbolsWithBars"] == 60 for m in doc["monthly"])
    assert doc["verdict"] == {
        "enters": True,
        "reason": None,
        "firstMonth": "2020-09",
        "masked": list(stage0.MONTHS[:8]),
    }
    # The same verdict from counts that the test builds by its own loop over the panel.
    labels = feat.day_month_labels(panel.days)
    counts = []
    for month in stage0.MONTHS:
        selected = labels == month
        bar_days = int(selected.sum())
        low, close, high = (getattr(panel, n)[selected] for n in ("low", "close", "high"))
        inside = ((low <= close) & (close <= high)).sum(axis=0)
        with_input = sum(
            1 for ok in inside if bar_days >= stage0.BAR_DAYS_MIN and bar_days - int(ok) <= stage0.MAX_UNUSABLE_DAYS
        )
        counts.append(stage0.MonthCounts(month, len(panel.symbols), {"tbi": with_input, "clv": with_input}))
    rule = stage0.apply_input_rule(counts, 0, 1)["clv"]
    assert (rule.enters, rule.first_month, rule.masked) == (True, "2020-09", list(stage0.MONTHS[:8]))
    assert doc["verdict"]["firstMonth"] == rule.first_month
    assert doc["verdict"]["masked"] == rule.masked


def test_20_price_test_leaves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    market = market_of(make_frames(3, 40, 60, D0_2020))
    e = make_env(tmp_path, tuple(market.panel.symbols))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: market)
    out = tmp_path / "price.json"
    code, stdout, err = run(capsys, *price_argv(e, out))
    assert code == 0, err
    lines = stdout.splitlines()
    assert lines[2] == f"clv leaves reason {stage0.REASON_NO_MONTH}"
    assert len(lines) == 8
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["verdict"] == {"enters": False, "reason": stage0.REASON_NO_MONTH, "firstMonth": None, "masked": []}
    loaded = decl.load_price_test(out, hashlib.sha256(out.read_bytes()).hexdigest())
    assert loaded.verdict.enters is False


def test_21_price_test_interface(tmp_path: Path) -> None:
    doc = feat.clv_price_test(entering_panel(), included_count=60, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    path = tmp_path / "price.json"
    digest = dt.write_text(path, feat.price_test_json(doc))
    loaded = decl.load_price_test(path, digest)
    assert loaded.verdict.enters is True
    assert loaded.verdict.first_month == doc["verdict"]["firstMonth"]
    assert list(loaded.verdict.masked) == doc["verdict"]["masked"]
    assert loaded.bars_fingerprint == HEX_A
    assert loaded.classes_sha256 == HEX_B
    assert dict(loaded.counts) == doc["counts"]
    # The producer's serialisation is the one the Stage 0 verdict file uses.
    assert feat.price_test_json(doc) == json.dumps(doc, sort_keys=True, indent=1, allow_nan=False) + "\n"
    # A verdict edited by hand is refused although its own hash is right.
    edited = json.loads(path.read_text(encoding="utf-8"))
    edited["verdict"]["firstMonth"] = "2020-10"
    other = tmp_path / "edited.json"
    other_digest = dt.write_text(other, feat.price_test_json(edited))
    with pytest.raises(decl.DeclarationError, match="differs from its own monthly table"):
        decl.load_price_test(other, other_digest)


def test_22_the_schema_constant_is_imported() -> None:
    assert not re.search(r"xs2-clv-price-test", SOURCE.read_text(encoding="utf-8"))
    doc = feat.clv_price_test(entering_panel(2), included_count=2, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    assert doc["schema"] == decl.PRICE_TEST_SCHEMA
    assert doc["marking"] == stage0.MARKING
    assert list(doc) == ["marking", "schema", "inputs", "counts", "monthly", "verdict"]


def test_23_only_the_span_2020_01_to_2024_12() -> None:
    symbols = ["AAAUSDT", "BBBUSDT"]
    start = D0_2020 - 61 * DAY  # 2019-11-01
    arrays = clean_panel(symbols, 100, start)
    labels = feat.day_month_labels(start + np.arange(100, dtype=np.int64) * DAY)
    in_2019 = np.array([label.startswith("2019") for label in labels])
    assert in_2019.sum() == 61
    arrays["close"][in_2019, :] = 13.0  # every day of 2019 is outside its range
    panel = to_panel(arrays, symbols, start_ms=start)
    doc = feat.clv_price_test(panel, included_count=2, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
    assert doc["counts"]["closeOutsideRange"] == 0
    assert doc["counts"]["symbolsWithAnyOutside"] == 0
    assert doc["counts"]["barDays"] == 2 * 39
    assert doc["counts"]["symbolsWithAnyBar"] == 2
    assert [m["month"] for m in doc["monthly"]] == list(stage0.MONTHS)
    assert len(doc["monthly"]) == 60


LINE_PATTERNS = (
    r"^out .+$",
    r"^sha256 [0-9a-f]{64}$",
    r"^clv (enters first_month \d{4}-\d{2} masked_months \d+|leaves reason .+)$",
    r"^months 60$",
    r"^symbols_with_any_bar \d+$",
    r"^bar_days \d+$",
    r"^close_outside_range \d+$",
    r"^flat_range_days \d+$",
)


def test_24_price_test_printed_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, long_market: feat.FlowMarket
) -> None:
    e = make_env(tmp_path, tuple(long_market.panel.symbols))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: long_market)
    out = tmp_path / "price.json"
    code, stdout, err = run(capsys, *price_argv(e, out))
    assert code == 0, err
    assert err == ""
    lines = stdout.splitlines()
    assert len(lines) == len(LINE_PATTERNS)
    for line, pattern in zip(lines, LINE_PATTERNS, strict=True):
        assert re.fullmatch(pattern, line), line
    assert lines[0] == f"out {out}"
    assert lines[1] == f"sha256 {hashlib.sha256(out.read_bytes()).hexdigest()}"
    assert lines[2] == "clv enters first_month 2020-01 masked_months 0"
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert lines[4] == f"symbols_with_any_bar {doc['counts']['symbolsWithAnyBar']}"
    assert doc["counts"]["symbolsWithAnyBar"] == 55
    assert doc["counts"]["includedSymbols"] == e.included
    assert lines[5] == f"bar_days {doc['counts']['barDays']}"
    assert lines[6] == f"close_outside_range {doc['counts']['closeOutsideRange']}"
    assert lines[7] == f"flat_range_days {doc['counts']['flatRangeDays']}"
    everything = stdout + err + out.read_text(encoding="utf-8")
    for needle in ("12345.678", "987654.321", *long_market.panel.symbols):
        assert needle not in everything
    assert decl.load_price_test(out, hashlib.sha256(out.read_bytes()).hexdigest()).verdict.enters is True
    assert doc["inputs"] == {"barsFingerprint": e.bars_fp, "classesSha256": load_classes(e.classes_path).file_sha256}


@pytest.mark.parametrize(
    "exc",
    [
        ReaderError("ValueError somewhere 12345.678"),
        UniverseError("2 um-1d folders are not in the classes file"),
        ValueError("bad row 12345.678"),
        zipfile.BadZipFile("bad zip 12345.678"),
    ],
    ids=["reader", "universe", "value", "zip"],
)
def test_25_price_test_failures(
    exc: Exception, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    def refuse(*_a: object, **_k: object) -> feat.FlowMarket:
        raise exc

    monkeypatch.setattr(feat, "open_market", refuse)
    out = tmp_path / "price.json"
    code, stdout, err = run(capsys, *price_argv(env, out))
    assert code == 2
    assert stdout == ""
    assert not out.exists()
    assert err.count("\n") == 1
    assert "12345.678" not in err
    if isinstance(exc, UniverseError) and not isinstance(exc, ReaderError):
        assert err == "2 um-1d folders are not in the classes file\n"
    else:
        assert err == f"{type(exc).__name__} {env.bars_dir} {env.fund_dir}\n"


def test_25_a_bad_classes_file_and_an_os_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    out = tmp_path / "price.json"
    argv = price_argv(env, out)
    argv[argv.index("--classes") + 1] = str(tmp_path / "missing.json")
    code, stdout, _ = run(capsys, *argv)
    assert (code, stdout) == (2, "")

    def refuse(*_a: object, **_k: object) -> feat.FlowMarket:
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(feat, "open_market", refuse)
    code, stdout, err = run(capsys, *price_argv(env, out))
    assert (code, stdout, err) == (2, "", "no such file\n")
    assert not out.exists()


def test_25_a_corrupt_file_is_a_failure_line_for_both_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    def corrupt(*_a: object, **_k: object) -> feat.FlowMarket:
        raise zlib.error("Error -3 while decompressing data: invalid block type 12345.678")

    monkeypatch.setattr(feat, "open_market", corrupt)
    expected = f"{zlib.error.__name__} {env.bars_dir} {env.fund_dir}\n"
    out = tmp_path / "price.json"
    code, stdout, err = run(capsys, *price_argv(env, out))
    assert (code, stdout, err) == (2, "", expected)
    assert not out.exists()
    world, path, digest = declaration_for(tmp_path / "decl", env.bars_fp, env.fund_fp)
    out2 = tmp_path / "preflight.json"
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path, digest, out2))
    assert (code, stdout, err) == (2, "", expected)
    assert not out2.exists()
    assert "12345.678" not in err


def test_26_an_existing_output_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    market = market_of(make_frames(3, 10, 60, D0_2020))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: market)
    out = tmp_path / "price.json"
    code, _, _ = run(capsys, *price_argv(env, out))
    assert code == 0
    first = out.read_bytes()
    assert stat.S_IMODE(out.stat().st_mode) == 0o444
    code, stdout, err = run(capsys, *price_argv(env, out))
    assert code == 2
    assert stdout == ""
    assert err != ""
    assert out.read_bytes() == first


# 27 to 31. The preflight


def defect_frames() -> dict[str, pd.DataFrame]:
    """12 coins over 2024-01 to 2024-03 (91 days), with the defects of test 27 written in."""
    frames = make_frames(3, 12, 91, D0_2024)
    btc, eth = "BTCUSDT", "ETHUSDT"
    edit(frames, btc, 40, takerBuyVolume=np.nan)
    edit(frames, btc, 41, takerBuyVolume=-1.0)
    edit(frames, btc, 42, takerBuyVolume=0.0)
    edit(frames, btc, 43, takerBuyVolume=float(frames[btc].loc[43, "volume"]))
    edit(frames, btc, 44, takerBuyVolume=2.0 * float(frames[btc].loc[44, "volume"]))
    edit(frames, btc, 45, close=1.5 * float(frames[btc].loc[45, "high"]))
    edit(frames, btc, 46, close=0.5 * float(frames[btc].loc[46, "low"]))
    edit(frames, btc, 47, open=100.0, high=100.0, low=100.0, close=100.0)  # a flat range with volume
    edit(frames, btc, 48, volume=0.0, quoteVolume=0.0, takerBuyVolume=0.0)  # zero volume, not flat
    edit(frames, eth, 3, takerBuyVolume=0.0)  # January: masked month
    edit(frames, eth, 4, close=1.5 * float(frames[eth].loc[4, "high"]))
    edit(frames, eth, 5, open=100.0, high=100.0, low=100.0, close=100.0)
    return frames


WINDOWS = {"tbi": ("2024-02", ("2024-01",)), "clv": ("2024-02", ("2024-01",))}
NO_MASK = {"tbi": ("2024-01", ()), "clv": ("2024-01", ())}


def test_27_preflight_identities() -> None:
    market = market_of(defect_frames())
    result = feat.preflight_xs2(market, WINDOWS, ("tbi", "clv"))["xs2"]
    bar_days = 12 * 91 - 1
    for signal in ("tbi", "clv"):
        u = result["usable"][signal]
        assert u["barDays"] == bar_days
        assert u["usableDays"] == u["barDays"] - u["defectDays"] - u["maskedDays"]
    tbi, clv = result["defects"]["tbi"], result["defects"]["clv"]
    assert tbi == {
        "takerBuyMissing": 1,
        "takerBuyNegative": 1,
        "takerBuyZero": 2,
        "takerBuyEqualVolume": 1,
        "takerBuyAboveVolume": 1,
    }
    assert sum(tbi.values()) == result["usable"]["tbi"]["defectDays"] == 6
    assert clv["closeAboveHigh"] == 2
    assert clv["closeBelowLow"] == 1
    assert clv["closeAboveHigh"] + clv["closeBelowLow"] == result["usable"]["clv"]["defectDays"] == 3
    assert clv["flatRangeDays"] == 1  # the January flat range is masked, the one of 2024-02-17 is not
    # 12 coins times 31 January days, none of them a defect but ETH's on days 3 (tbi) and 4 (clv).
    assert result["usable"]["tbi"]["maskedDays"] == 372 - 1
    assert result["usable"]["clv"]["maskedDays"] == 372 - 1
    assert result["usable"]["tbi"]["usableDays"] == bar_days - 6 - 371
    assert result["usable"]["clv"]["usableDays"] == bar_days - 3 - 371
    per_coin = result["perCoin"]
    assert per_coin["BTCUSDT"] == {"tbiDefectDays": 5, "clvOutsideDays": 2, "clvFlatRangeDays": 1}
    assert per_coin["ETHUSDT"] == {"tbiDefectDays": 1, "clvOutsideDays": 1, "clvFlatRangeDays": 0}
    assert sum(c["tbiDefectDays"] for c in per_coin.values()) == result["usable"]["tbi"]["defectDays"]
    assert sum(c["clvOutsideDays"] for c in per_coin.values()) == result["usable"]["clv"]["defectDays"]
    assert sum(c["clvFlatRangeDays"] for c in per_coin.values()) == clv["flatRangeDays"]
    assert result["windows"]["clv"] == {"firstMonth": "2024-02", "maskedMonths": ["2024-01"]}
    assert result["keptSignals"] == ["tbi", "clv"]


def test_27_an_infinite_taker_buy_is_classified_by_the_order_and_not_as_missing() -> None:
    frames = make_frames(3, 12, 91, D0_2024)
    btc = "BTCUSDT"
    edit(frames, btc, 50, takerBuyVolume=np.inf)  # B > V: takerBuyAboveVolume
    edit(frames, btc, 51, takerBuyVolume=-np.inf)  # B < 0: takerBuyNegative
    edit(frames, btc, 52, takerBuyVolume=np.nan)  # the only missing one
    market = market_of(frames)
    column = market.panel.symbols.index(btc)
    assert np.isposinf(market.taker_buy[50, column])
    assert not feat.usable_days(market.panel, market.taker_buy)["tbi"][50:53, column].any()
    result = feat.preflight_xs2(market, NO_MASK, ("tbi",))["xs2"]
    assert result["defects"]["tbi"] == {
        "takerBuyMissing": 1,
        "takerBuyNegative": 1,
        "takerBuyZero": 0,
        "takerBuyEqualVolume": 0,
        "takerBuyAboveVolume": 1,
    }
    assert result["usable"]["tbi"]["defectDays"] == 3
    assert result["usable"]["tbi"]["usableDays"] == 12 * 91 - 3
    assert result["perCoin"][btc] == {"tbiDefectDays": 3}


def blocked_frames(*, defect: bool) -> dict[str, pd.DataFrame]:
    frames = make_frames(3, 4, 20, D0_2024)  # BTC, ETH, ADA and a fourth coin
    if defect:
        edit(frames, "BTCUSDT", 8, takerBuyVolume=0.0, close=1.5 * float(frames["BTCUSDT"].loc[8, "high"]))
    frames["ADAUSDT"] = frames["ADAUSDT"].drop(index=8).reset_index(drop=True)  # a missing bar, not a defect
    fourth = [s for s in frames if s not in ("BTCUSDT", "ADAUSDT")][-1]
    edit(frames, fourth, 8, volume=0.0, quoteVolume=0.0, takerBuyVolume=0.0)  # a book bar, no section 6 bar
    return frames


def test_28_preflight_blocked_windows() -> None:
    result = feat.preflight_xs2(market_of(blocked_frames(defect=True)), NO_MASK, ("tbi", "clv"))["xs2"]
    for signal in ("tbi", "clv"):
        # Windows ending on day 8 and after that hold the defect day: L, then none once the panel is shorter than L.
        assert result["blockedWindows"][signal] == {"1": 1, "3": 3, "7": 7, "14": 7, "30": 0}
    clean = feat.preflight_xs2(market_of(blocked_frames(defect=False)), NO_MASK, ("tbi", "clv"))["xs2"]
    for signal in ("tbi", "clv"):
        assert clean["blockedWindows"][signal] == {"1": 0, "3": 0, "7": 0, "14": 0, "30": 0}


def independent_availability(
    market: feat.FlowMarket, signal: str, L: int, masked: tuple[str, ...]
) -> tuple[dict[str, int], dict[str, str | None]]:
    """Month-end counts and the first day with ten fresh coins, by plain loops over rows (the ranks are the book's)."""
    panel, taker = market.panel, market.taker_buy
    rank = book.decision_ranks(panel)
    n_days, n_coins = panel.open.shape
    labels = feat.day_month_labels(panel.days).tolist()
    fresh = np.zeros((n_days, n_coins), dtype=bool)
    for i in range(n_coins):
        for t in range(L - 1, n_days):
            fresh[t, i] = True
            for k in range(t - L + 1, t + 1):
                v, b = float(panel.volume[k, i]), float(taker[k, i])
                lo, c, h = (float(getattr(panel, n)[k, i]) for n in ("low", "close", "high"))
                bar = (not math.isnan(float(panel.open[k, i]))) and v > 0
                ok = (bar and 0 < b < v) if signal == "tbi" else (bar and lo <= c <= h)
                if not ok or labels[k] in masked:
                    fresh[t, i] = False
    month_end: dict[str, int] = {}
    for t in range(n_days):
        if t == n_days - 1 or labels[t + 1] != labels[t]:
            month_end[labels[t]] = int(fresh[t].sum())
    first: dict[str, str | None] = {}
    for U in decl.UNIVERSES:
        first[str(U)] = None
        for t in range(n_days):
            if sum(1 for i in range(n_coins) if fresh[t, i] and rank[t, i] <= U) >= book.MIN_CANDIDATES:
                first[str(U)] = iso_day(int(panel.days[t]))
                break
    return month_end, first


def test_29_preflight_availability() -> None:
    frames = make_frames(5, 10, 120, D0_2024)
    late = "XRPUSDT"  # the tenth coin
    frames[late] = frames[late].iloc[45:].reset_index(drop=True)  # it starts on 2024-02-15
    edit(frames, "ETHUSDT", 70, takerBuyVolume=0.0)
    market = market_of(frames)
    result = feat.preflight_xs2(market, WINDOWS, ("tbi", "clv"))["xs2"]
    dates = []
    for signal in ("tbi", "clv"):
        for L in decl.LOOKBACKS[:3]:
            entry = result["availability"][signal][str(L)]
            assert set(entry) == {"monthEnd", "firstDayWith10Fresh"}
            assert "firstDayWith10" not in entry
            month_end, first = independent_availability(market, signal, L, ("2024-01",))
            assert entry["monthEnd"] == month_end
            assert entry["firstDayWith10Fresh"] == first
            dates += [d for d in first.values() if d is not None]
    # The tenth coin has no rank until the rank read on the last day of March (the first month with 20 of its bars).
    assert dates
    assert set(dates) == {"2024-03-31"}
    # Never reaching ten coins gives null for every universe.
    nine = {s: f for s, f in frames.items() if s != late}
    short = feat.preflight_xs2(market_of(nine), WINDOWS, ("tbi",))["xs2"]
    assert all(v is None for v in short["availability"]["tbi"]["1"]["firstDayWith10Fresh"].values())
    # The note is the exact text, and its two figures are the longest stale lags of the grid.
    d0 = max(max(decl.stale_lags(c)) for c in decl.trial_lines() if c.delay == 0)
    d1 = max(max(decl.stale_lags(c)) for c in decl.trial_lines() if c.delay == 1)
    assert (d0, d1) == (119, 120)
    assert result["availabilityNote"] == (
        "firstDayWith10Fresh counts coins with a fresh score only. A candidate of the engine also needs its three "
        "stale scores, so the engine's first day with ten candidates is later by up to the longest stale lag of the "
        f"line ({d0} days at delay 0 and {d1} days at delay 1 for L = 30 and H = 28)."
    )


def test_29_a_universe_that_binds_includes_the_coin_of_rank_u() -> None:
    names = symbol_names(36)
    frames = make_frames(5, 36, 70, D0_2024)  # 2024-01-01 to 2024-03-10
    fresh = {*names[:9], names[29]}  # nine coins of rank 1 to 9 and the coin of rank 30 have a taker-buy volume
    for i, name in enumerate(names):
        frames[name]["quoteVolume"] = 1000.0 - 10.0 * i  # the volume rank of coin i is i + 1 on every day with a rank
        if name not in fresh:
            frames[name]["takerBuyVolume"] = np.nan
    market = market_of(frames)
    rank = book.decision_ranks(market.panel)
    day = 30  # 2024-01-31, the first decision that reads a rank (the January close)
    assert iso_day(int(market.panel.days[day])) == "2024-01-31"
    by_name = {name: float(rank[day, j]) for j, name in enumerate(market.panel.symbols)}
    assert by_name[names[29]] == 30.0
    assert sorted(by_name[name] for name in fresh) == [*map(float, range(1, 10)), 30.0]
    assert np.isnan(rank[day - 1]).all()
    result = feat.preflight_xs2(market, NO_MASK, ("tbi",))["xs2"]
    # Ten coins have a fresh score on every day, and from 2024-01-31 on all ten have a rank. With U = 30 the coin of
    # rank 30 is a member (`rank <= U`), which gives ten members and a first day. Without it there would be nine, and
    # no first day.
    for L in decl.LOOKBACKS:
        entry = result["availability"]["tbi"][str(L)]
        assert entry["firstDayWith10Fresh"] == {"30": "2024-01-31", "50": "2024-01-31", "100": "2024-01-31"}, L
        assert set(entry["monthEnd"].values()) == {10}
        month_end, first = independent_availability(market, "tbi", L, ())
        assert entry["monthEnd"] == month_end
        assert entry["firstDayWith10Fresh"] == first


def test_30_preflight_tie_to_x1() -> None:
    market = market_of(make_frames(3, 12, 91, D0_2024))
    result = feat.preflight_xs2(market, WINDOWS, ("tbi", "clv"))
    x1 = x1_preflight.preflight(market.universe)
    assert result["base"] == {k: v for k, v in x1.items() if k not in ("label", "notes", "signalAvailability")}
    assert "signalAvailability" not in result["base"]
    assert set(result["base"]) == {"summary", "months", "universeDiffMonth", "missingBars", "fundingGaps", "reader"}
    assert set(result) == {"base", "xs2"}
    assert json.loads(feat.preflight_json(result)) == result


def test_31_preflight_kept_signals() -> None:
    market = market_of(make_frames(3, 12, 60, D0_2024))
    result = feat.preflight_xs2(market, {"clv": ("2024-02", ())}, ("clv",))["xs2"]
    assert result["keptSignals"] == ["clv"]
    for block in ("usable", "defects", "blockedWindows", "availability", "windows"):
        assert set(result[block]) == {"clv"}, block
    assert all(set(c) == {"clvOutsideDays", "clvFlatRangeDays"} for c in result["perCoin"].values())
    only_tbi = feat.preflight_xs2(market, {"tbi": ("2024-02", ())}, ("tbi",))["xs2"]
    assert all(set(c) == {"tbiDefectDays"} for c in only_tbi["perCoin"].values())
    assert set(only_tbi["defects"]) == {"tbi"}
    with pytest.raises(ValueError):
        feat.preflight_xs2(market, {"tbi": ("2024-02", ())}, ("clv",))
    with pytest.raises(ValueError):
        feat.preflight_xs2(market, {}, ())


# 32. The preflight command


def declaration_for(
    folder: Path, bars_fp: str, fund_fp: str, *, exchange_info: str = dt.HEX_C
) -> tuple[dt.World, Path, str]:
    """A declaration whose `fingerprints` are the given values, built with the helpers of the declaration tests."""
    folder.mkdir(parents=True, exist_ok=True)
    world = dt.build_world(folder, exchange_info=exchange_info, price_kwargs={"fingerprint": bars_fp})
    declaration = dt.build(world, fingerprints={"um-1d": bars_fp, "um-funding": fund_fp})
    path = folder / "declaration.json"
    return world, path, dt.write_text(path, decl.declaration_json(declaration))


def preflight_argv(e: Env, classes: Path, declaration: Path, digest: str, out: Path) -> list[str]:
    return [
        "preflight",
        "--bars-pull",
        str(e.bars_dir),
        "--funding-pull",
        str(e.fund_dir),
        "--classes",
        str(classes),
        "--declaration",
        str(declaration),
        "--declaration-sha256",
        digest,
        "--out",
        str(out),
    ]


def test_32_preflight_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    market = market_of(make_frames(3, 10, 91, D0_2024))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: market)
    world, path, digest = declaration_for(tmp_path / "decl", env.bars_fp, env.fund_fp)
    out = tmp_path / "preflight.json"
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path, digest, out))
    assert code == 0, err
    lines = stdout.splitlines()
    result = json.loads(out.read_text(encoding="utf-8"))
    assert lines == [
        f"out {out}",
        f"sha256 {hashlib.sha256(out.read_bytes()).hexdigest()}",
        f"months {len(result['base']['months'])}",
        f"coins {result['base']['summary']['symbolsWithBars']}",
        f"symbols {len(REQUIRED_COINS)}",
        "kept tbi,clv",
    ]
    assert lines[2] == "months 3"
    assert lines[3] == "coins 10"
    assert result["xs2"]["keptSignals"] == ["tbi", "clv"]
    assert result["xs2"]["windows"]["clv"]["firstMonth"] == "2020-09"
    assert out.read_text(encoding="utf-8") == feat.preflight_json(result)
    # A wrong declaration hash, and an existing output.
    out2 = tmp_path / "preflight2.json"
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path, HEX_A, out2))
    assert (code, stdout) == (2, "")
    assert err != ""
    assert not out2.exists()
    code, stdout, _ = run(capsys, *preflight_argv(env, world.classes_path, path, digest, out))
    assert (code, stdout) == (2, "")
    # A declaration made with another classes file.
    other_world, other_path, other_digest = declaration_for(
        tmp_path / "other", env.bars_fp, env.fund_fp, exchange_info=dt.HEX_E
    )
    assert other_world.classes.file_sha256 != world.classes.file_sha256
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, other_path, other_digest, out2))
    assert (code, stdout) == (2, "")
    assert "classes file" in err
    assert not out2.exists()


# 33 and 34. The source


def module_tree() -> ast.Module:
    return ast.parse(SOURCE.read_text(encoding="utf-8"))


def test_33_nothing_from_2025_and_no_unsealed_option() -> None:
    tree = module_tree()
    forbidden = {"sandbox.studies", "sandbox.c1m_features", "sandbox.c1m_cells"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module not in forbidden
            assert not module.startswith("sandbox.studies")
            for alias in node.names:
                assert f"{module}.{alias.name}" not in forbidden
                assert not alias.name.startswith("_"), alias.name
    text = SOURCE.read_text(encoding="utf-8")
    assert not re.search(r"\btrades\b", text)
    assert "quoteVolume" not in text
    for line in text.splitlines():
        if "EXPLORE_END" in line:
            assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line), line
    assert "add_argument" in text
    assert not re.search(r"add_argument\([^)]*(explore|seal)", text, flags=re.IGNORECASE)


def test_34_no_second_id_function_and_no_carrier_key() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    assert not re.search(r"(?<!book\.)cell_id", text)
    assert "book.cell_id" not in text
    assert "x1-placebo" not in text
    assert "line_id" not in text


# 35 to 38. The fingerprints and the handover rule


def test_35_pull_fingerprint(tmp_path: Path) -> None:
    folder = tmp_path / "pull"
    folder.mkdir()
    payload = b"abc  zips/a.zip\ndef  zips/b.zip\n"
    (folder / "SHA256SUMS").write_bytes(payload)
    assert feat.pull_fingerprint(folder) == hashlib.sha256(payload).hexdigest()
    assert feat.pull_fingerprint(str(folder), dataset="um-1d") == hashlib.sha256(payload).hexdigest()
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UniverseError) as info:
        feat.pull_fingerprint(empty, dataset="um-funding")
    assert "um-funding" in str(info.value)
    assert str(tmp_path) not in str(info.value)
    assert "empty" not in str(info.value)
    trap = tmp_path / "trap"
    (trap / "SHA256SUMS").mkdir(parents=True)
    with pytest.raises(UniverseError):
        feat.pull_fingerprint(trap, dataset="um-1d")


def test_36_price_test_fingerprint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    market = market_of(make_frames(3, 10, 60, D0_2020))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: market)
    out = tmp_path / "ok.json"
    code, _, err = run(capsys, *price_argv(env, out))
    assert code == 0, err
    assert json.loads(out.read_text(encoding="utf-8"))["inputs"]["barsFingerprint"] == env.bars_fp
    assert env.bars_fp == hashlib.sha256((env.bars_dir / "SHA256SUMS").read_bytes()).hexdigest()
    # A different fingerprint, a value that is not 64 lowercase hex characters, and a folder without sums.
    bad = tmp_path / "bad.json"
    for given in ("f" * 64, "F" * 64, "abc"):
        code, stdout, err = run(capsys, *price_argv(env, bad, fingerprint=given))
        assert code == 2
        assert stdout == ""
        assert err.count("\n") == 1
        assert not bad.exists()
        assert not re.search(r"[0-9a-f]{64}", err)
    code, _, err = run(capsys, *price_argv(env, bad, fingerprint="f" * 64))
    assert "um-1d" in err
    nosums = tmp_path / "nosums"
    nosums.mkdir()
    argv = price_argv(env, bad)
    argv[argv.index("--bars-pull") + 1] = str(nosums)
    code, stdout, err = run(capsys, *argv)
    assert (code, stdout) == (2, "")
    assert "um-1d" in err
    assert str(nosums) not in err
    assert not bad.exists()
    # A missing option is an argparse usage error.
    argv = price_argv(env, bad)
    del argv[argv.index("--bars-fingerprint") : argv.index("--bars-fingerprint") + 2]
    with pytest.raises(SystemExit) as info:
        feat.main(argv)
    assert info.value.code == 2
    capsys.readouterr()


def test_37_preflight_fingerprints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, env: Env
) -> None:
    market = market_of(make_frames(3, 10, 91, D0_2024))
    monkeypatch.setattr(feat, "open_market", lambda *a, **k: market)
    world, path, digest = declaration_for(tmp_path / "decl", env.bars_fp, env.fund_fp)
    code, _, err = run(capsys, *preflight_argv(env, world.classes_path, path, digest, tmp_path / "a.json"))
    assert code == 0, err
    # The um-1d value of the declaration differs (its price test is rebuilt with the same value so the file is sound).
    _, path_b, digest_b = declaration_for(tmp_path / "b", "f" * 64, env.fund_fp)
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path_b, digest_b, tmp_path / "b.json"))
    assert (code, stdout) == (2, "")
    assert "um-1d" in err
    assert "um-funding" not in err
    assert not re.search(r"[0-9a-f]{64}", err)
    assert err.count("\n") == 1
    # The um-funding value differs.
    _, path_c, digest_c = declaration_for(tmp_path / "c", env.bars_fp, "e" * 64)
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path_c, digest_c, tmp_path / "c.json"))
    assert (code, stdout) == (2, "")
    assert "um-funding" in err
    assert not re.search(r"[0-9a-f]{64}", err)
    assert not (tmp_path / "b.json").exists()
    assert not (tmp_path / "c.json").exists()
    # A funding folder without SHA256SUMS.
    (env.fund_dir / "SHA256SUMS").unlink()
    code, stdout, err = run(capsys, *preflight_argv(env, world.classes_path, path, digest, tmp_path / "d.json"))
    assert (code, stdout) == (2, "")
    assert "um-funding" in err
    assert not (tmp_path / "d.json").exists()


def test_38_the_handover_rule_is_not_code() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    assert "__file__" not in text
    assert "getsource" not in text
    tree = module_tree()
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert "inspect" not in imported
    hashed = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "sha256"
    ]
    # `sha256` is called on bytes that the caller names (a sums file, the written output), never on a module source.
    assert 1 <= len(hashed) <= 6


# 39. The copied period check


@pytest.mark.parametrize(
    ("period", "refused"),
    [("2024-12", True), ("2024-12-31", True), ("2025-01", False), ("2025-01-01", False)],
)
def test_39_the_copied_period_check(period: str, refused: bool, tmp_path: Path) -> None:
    symbols = [*REQUIRED_COINS, "ETCUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, symbols)
    add_unseen_folder(bars_dir, "NEWUSDT", period)
    classes = load_classes(ut.write_json(tmp_path / "c.json", ut.classes_body({"ETCUSDT": True})))
    original = feat._has_exploration_period([(period, "k")])  # the copy itself
    assert original is refused
    if refused:
        with pytest.raises(UniverseError, match="1 um-1d folders are not in the classes file") as mine:
            feat.load_market(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
        with pytest.raises(UniverseError) as theirs:
            load_universe(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
        assert str(mine.value) == str(theirs.value)
        assert "NEWUSDT" not in str(mine.value)
    else:
        market = feat.load_market(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
        universe = load_universe(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
        assert market.universe.unclassified_sealed_only == universe.unclassified_sealed_only == 1
        assert market.universe.summary() == universe.summary()


def test_39_the_module_defines_no_sealed_period_constant() -> None:
    for node in ast.walk(module_tree()):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            assert not (isinstance(target, ast.Name) and target.id == "SEALED_FROM_PERIOD")


# Addendum 1


def test_A1_every_count_is_over_the_60_months_only() -> None:
    symbols = ["AAAUSDT", "BBBUSDT"]
    n_days = 100
    start = D0_2020 - 61 * DAY  # 2019-11-01 to 2020-02-08
    labels = feat.day_month_labels(start + np.arange(n_days, dtype=np.int64) * DAY)
    in_2020 = np.array([label.startswith("2020") for label in labels])
    arrays = clean_panel(symbols, n_days, start)
    # A has bars in 2020 only. B has bars in 2019 only, one outside day and one flat-range day, all in 2019.
    for day in np.flatnonzero(~in_2020):
        blank(arrays, int(day), 0)
    for day in np.flatnonzero(in_2020):
        blank(arrays, int(day), 1)
    arrays["close"][5, 1] = 13.0
    for key in ("open", "high", "low", "close"):
        arrays[key][6, 1] = 10.0
    both = feat.clv_price_test(
        to_panel(arrays, symbols, start_ms=start), included_count=2, bars_fingerprint=HEX_A, classes_sha256=HEX_B
    )
    alone = {key: value[:, :1].copy() for key, value in arrays.items()}
    only = feat.clv_price_test(
        to_panel(alone, symbols[:1], start_ms=start), included_count=2, bars_fingerprint=HEX_A, classes_sha256=HEX_B
    )
    assert both["counts"] == {
        "includedSymbols": 2,
        "symbolsWithAnyBar": 1,
        "barDays": int(in_2020.sum()),
        "closeOutsideRange": 0,
        "flatRangeDays": 0,
        "symbolsWithAnyOutside": 0,
    }
    assert both["counts"] == only["counts"]
    assert both["monthly"] == only["monthly"]
    assert [m["month"] for m in both["monthly"]] == list(stage0.MONTHS)


def test_A2_every_count_is_a_python_int(tmp_path: Path) -> None:
    doc = feat.clv_price_test(
        entering_panel(60), included_count=np.int64(60), bars_fingerprint=HEX_A, classes_sha256=HEX_B
    )
    for key, value in doc["counts"].items():
        assert type(value) is int, key
    for row in doc["monthly"]:
        assert type(row["symbolsWithBars"]) is int
        assert type(row["clvInput"]) is int
    json.dumps(doc, allow_nan=False)
    market = market_of(defect_frames())
    result = feat.preflight_xs2(market, WINDOWS, ("tbi", "clv"))

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                assert type(key) is str
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)
        else:
            assert value is None or type(value) in (int, str, bool), (type(value), value)

    walk(result)
    json.dumps(result, allow_nan=False)
    with pytest.raises(ValueError):
        feat.clv_price_test(entering_panel(2), included_count=True, bars_fingerprint=HEX_A, classes_sha256=HEX_B)


def test_A3_round_trip_through_the_loader_of_part_32b(tmp_path: Path) -> None:
    # One panel with no outside day, one with outside days, one with coins that have bars only before 2020 or none.
    clean = clean_panel(["AAAUSDT", "BBBUSDT"], 400, D0_2020)
    outside = clean_panel(["AAAUSDT", "BBBUSDT"], 400, D0_2020)
    outside["close"][10:14, 0] = 13.0
    outside["close"][50, 1] = 7.0
    early_start = D0_2020 - 100 * DAY
    early = clean_panel(["AAAUSDT", "BBBUSDT", "CCCUSDT"], 120, early_start)
    for day in range(120):
        blank(early, day, 2)  # CCC has no bar at all
    for day in range(100, 120):
        blank(early, day, 1)  # BBB has bars before 2020 only
    panels = {
        "clean": (to_panel(clean, ["AAAUSDT", "BBBUSDT"], start_ms=D0_2020), 2),
        "outside": (to_panel(outside, ["AAAUSDT", "BBBUSDT"], start_ms=D0_2020), 3),
        "early": (to_panel(early, ["AAAUSDT", "BBBUSDT", "CCCUSDT"], start_ms=early_start), 3),
    }
    for name, (panel, included) in panels.items():
        doc = feat.clv_price_test(panel, included_count=included, bars_fingerprint=HEX_A, classes_sha256=HEX_B)
        path = tmp_path / f"{name}.json"
        digest = dt.write_text(path, feat.price_test_json(doc))
        loaded = decl.load_price_test(path, digest)
        want = doc["verdict"]
        got = loaded.verdict
        assert (got.enters, got.reason, got.first_month, list(got.masked)) == (
            want["enters"],
            want["reason"],
            want["firstMonth"],
            want["masked"],
        )
        assert dict(loaded.counts) == doc["counts"]
    counts = feat.clv_price_test(panels["outside"][0], included_count=3, bars_fingerprint=HEX_A, classes_sha256=HEX_B)[
        "counts"
    ]
    assert counts["closeOutsideRange"] == 5
    assert counts["symbolsWithAnyOutside"] == 2
    early_counts = feat.clv_price_test(
        panels["early"][0], included_count=3, bars_fingerprint=HEX_A, classes_sha256=HEX_B
    )["counts"]
    assert early_counts["symbolsWithAnyBar"] == 1
    assert early_counts["symbolsWithAnyOutside"] == 0
