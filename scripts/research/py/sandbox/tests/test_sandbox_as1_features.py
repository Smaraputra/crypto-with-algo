"""Tests for sandbox.as1_features: the market loader, the usable days and the three scores of study AS1.

Every file and every array here is synthetic: frames and arrays are built in memory or under `tmp_path`, no real pull,
no network and no file dated 2025-01-01 or later is read, and no test asserts any count or value of the real data. The
test seeds are literals of at least `decl.TEST_SEED_FLOOR`, none of them reserved (`SEEDS`, test 26). Each test carries
its number of build brief 62d (draft 3) in its name. The direct computations are plain loops over rows, independent of
the vectorised code under test.
"""

from __future__ import annotations

import ast
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_x1_universe as ut

from sandbox import EXPLORE_END_MS, book, pulls
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.checks import as1_activity_coverage as stage0
from sandbox.x1_universe import (
    REQUIRED_COINS,
    UniverseError,
    load_classes,
    load_universe,
    universe_from_frames,
)

DAY = book.DAY_MS
D0_2020 = 1_577_836_800_000  # 2020-01-01 00:00 UTC
D0_2024 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64
IDS = {"classes_sha256": HEX_A, "exchange_info_sha256": HEX_B}
SOURCE = Path(feat.__file__)
THIS_FILE = Path(__file__)
NAN = math.nan
SEEDS = (49101, 49102, 49103, 49104)
SEED_RANDOM, SEED_OTHER, SEED_FRAMES, SEED_ORDER = SEEDS
FIELDS = ("open", "high", "low", "close", "volume", "quote_volume")


# Helpers: frames, markets, panels


def symbol_names(n: int) -> list[str]:
    names = ["BTCUSDT", *(s for s in REQUIRED_COINS if s != "BTCUSDT")]
    names += [f"C{i:02d}USDT" for i in range(max(0, n - len(names)))]
    return names[:n]


def trade_count(index: int, d: int) -> int:
    """The trade count of coin `index` on day `d` of the synthetic frames: it varies by coin and by day."""
    return 40 + 3 * ((index + 2 * d) % 11)


def make_frame(seed: int, index: int, start_ms: int, n_days: int) -> pd.DataFrame:
    """Daily bars with lo <= min(open, close), max(open, close) <= high, positive volumes and a varying trade count."""
    rng = np.random.default_rng([seed, index])
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, n_days)))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.001, 0.02, n_days))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.001, 0.02, n_days))
    volume = rng.uniform(100.0, 200.0, n_days) * (1.0 + 0.05 * index)
    return pd.DataFrame(
        {
            "openTime": start_ms + np.arange(n_days, dtype=np.int64) * DAY,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.array([float(trade_count(index, d)) for d in range(n_days)]),
            "takerBuyVolume": np.full(n_days, 50.0),
        }
    )


def make_frames(seed: int, n_coins: int, n_days: int, start_ms: int) -> dict[str, pd.DataFrame]:
    return {name: make_frame(seed, i, start_ms, n_days) for i, name in enumerate(symbol_names(n_coins))}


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


def market_of(frames: dict[str, pd.DataFrame]) -> feat.ActivityMarket:
    return feat.market_from_frames(frames, funding_of(frames), **IDS)


def edit(frames: dict[str, pd.DataFrame], symbol: str, day: int, **columns: float) -> None:
    for name, value in columns.items():
        frames[symbol].loc[day, name] = value


def hand_panel(
    rows: list[tuple[float, float, float, float, float, float, float]],
    *,
    start_ms: int = D0_2024,
    symbol: str = "AAAUSDT",
) -> tuple[book.Panel, np.ndarray]:
    """One coin. Each row is (open, high, low, close, volume, quote_volume, trades); an all-NaN row is a gap."""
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
        quote_volume=data[:, [5]].copy(),
    )
    return panel, data[:, [6]].copy()


def ref_rows(n: int) -> list[tuple[float, float, float, float, float, float, float]]:
    """The reference rows of the hand fixtures."""
    return [(100.0, 120.0, 80.0, 100.0, 10.0, 100.0, 10.0)] * n


def clean_row(t: int) -> tuple[float, float, float, float, float, float, float]:
    """A clean row whose quote volume, trade count and close vary with the day."""
    return (100.0, 120.0, 80.0, 100.0 + (t % 5), 10.0, 100.0 + 3.0 * (t % 7), 10.0 + (t % 4))


def random_inputs(seed: int, n_days: int, n_coins: int) -> tuple[book.Panel, np.ndarray]:
    rng = np.random.default_rng(seed)
    close = 100.0 * rng.uniform(0.8, 1.2, (n_days, n_coins))
    open_ = 100.0 * rng.uniform(0.8, 1.2, (n_days, n_coins))
    high = np.maximum(open_, close) * 1.02
    low = np.minimum(open_, close) * 0.98
    volume = rng.uniform(10.0, 20.0, (n_days, n_coins))
    trades = rng.integers(50, 500, (n_days, n_coins)).astype(np.float64)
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
    return panel, trades


def panel_fields(panel: book.Panel) -> dict[str, np.ndarray]:
    return {name: getattr(panel, name).copy() for name in FIELDS}


def build_panel(template: book.Panel, fields: dict[str, np.ndarray]) -> book.Panel:
    return book.Panel(days=template.days, symbols=template.symbols, **fields)


def splice(
    panel: book.Panel,
    trades: np.ndarray,
    other: book.Panel,
    other_trades: np.ndarray,
    start: int,
    stop: int | None = None,
) -> tuple[book.Panel, np.ndarray]:
    """The inputs of `panel` with rows `start` to `stop` (the end when `stop` is None) taken from `other`."""
    fields = panel_fields(panel)
    for name in FIELDS:
        fields[name][start:stop] = getattr(other, name)[start:stop]
    mixed = trades.copy()
    mixed[start:stop] = other_trades[start:stop]
    return build_panel(panel, fields), mixed


def assert_same_panel(a: book.Panel, b: book.Panel) -> None:
    np.testing.assert_array_equal(a.days, b.days)
    assert a.symbols == b.symbols
    for name in FIELDS:
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name))


# Helpers: pulls (copied from tests/test_sandbox_x1_universe.py)


# CHOICE: the four pull helpers are copies of `kline_line` (test_sandbox_x1_universe.py:380), `write_zip` (:385),
# `write_pull` (:391) and `make_pulls` (:405), as `test_sandbox_xs2_features.py:203-270` copies them, changed in two
# ways. One: `kline_line` takes a `trades` argument and writes it in field 8 (the XS2 copy writes the constant 10), and
# `make_pulls` passes `trade_count(i, d)` for coin i and day d, so that the column varies by coin and day. Two:
# `make_pulls` takes the keywords `first_ms` and `n_days`, so that a monthly file of 2024-12 can run past the end of
# exploration (test 5). The key and the manifest period of the file name the month of `first_ms`, and the funding file
# holds settlements before 2025-01-01 only. Neither the sums file nor the taker-buy field of XS2's copy is written.
def kline_line(t_ms: int, close: float, volume: float, trades: int) -> str:
    close_ms = t_ms + DAY - 1
    prices = f"{close - 0.5},{close + 1},{close - 1},{close}"
    return f"{t_ms},{prices},{volume},{close_ms},{volume * close},{trades},5.0,500.0,0"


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
    tmp_path: Path,
    symbols: list[str],
    *,
    n_days: int = 31,
    first_ms: int = D0_2024,
    funding_for: list[str] | None = None,
) -> tuple[Path, Path]:
    """A um-1d pull with one monthly file per symbol and a um-funding pull with one file per symbol."""
    period = str(np.datetime64(first_ms, "ms").astype("datetime64[M]"))
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{period}.zip"
        rows.append({"key": key, "symbol": symbol, "period": period})
        zips[key] = "\n".join(
            kline_line(first_ms + d * DAY, 10.0 + i + 0.01 * d, 100.0 + i, trade_count(i, d)) for d in range(n_days)
        )
    bars_dir = write_pull(tmp_path / "bars", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in funding_for if funding_for is not None else symbols:
        key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{period}.zip"
        f_rows.append({"key": key, "symbol": symbol, "period": period})
        lines = ["calc_time,funding_interval_hours,last_funding_rate"]
        times = [first_ms + k * 8 * 3_600_000 for k in range(3 * n_days + 1)]
        lines += [f"{t},8,0.0001" for t in times if t < EXPLORE_END_MS]
        f_zips[key] = "\n".join(lines)
    fund_dir = write_pull(tmp_path / "fund", "um-funding", symbols, f_rows, f_zips)
    return bars_dir, fund_dir


def add_unseen_folder(bars_dir: Path, symbol: str, period: str) -> None:
    """A folder in the bars manifest that the classes file never saw, with one file of `period`."""
    key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{period}.zip"
    write_zip(bars_dir.joinpath("zips", *key.split("/")), kline_line(D0_2024, 10.0, 100.0, 40))
    with (bars_dir / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"key": key, "symbol": symbol, "period": period}) + "\n")


# Helpers: independent loops


def loop_usable(panel: book.Panel, trades: np.ndarray, name: str, t: int, i: int) -> bool:
    """The usable-day rule of one signal on one coin-day, in plain Python."""
    o = float(panel.open[t, i])
    v = float(panel.volume[t, i])
    q = float(panel.quote_volume[t, i])
    n = float(trades[t, i])
    bar = (not math.isnan(o)) and v > 0.0
    quote_ok = math.isfinite(q) and q > 0.0
    if name == "ats":
        return bar and quote_ok and math.isfinite(n) and n > 0.0
    return bar and quote_ok


def loop_scores(panel: book.Panel, trades: np.ndarray, name: str, length: int, *, ref: int = 60) -> np.ndarray:
    """One score at one lookback by plain loops over coins and days. The window sums run from the day t down, as the
    vectorised sums do, so that both add the same numbers in the same order."""
    n_days, n_coins = panel.open.shape
    out = np.full((n_days, n_coins), np.nan)
    for i in range(n_coins):
        usable = [loop_usable(panel, trades, name, t, i) for t in range(n_days)]
        quote = [float(panel.quote_volume[t, i]) for t in range(n_days)]
        count = [float(trades[t, i]) for t in range(n_days)]
        ret = [
            math.log(float(panel.close[t, i]) / float(panel.open[t, i])) if usable[t] and name == "vret" else 0.0
            for t in range(n_days)
        ]
        for t in range(length + ref - 1, n_days):
            window = list(range(t, t - length, -1))
            reference = list(range(t - length, t - length - ref, -1))
            if not all(usable[k] for k in window + reference):
                continue
            if name == "avol":
                out[t, i] = math.log(sum(quote[k] for k in window) / length) - math.log(
                    sum(quote[k] for k in reference) / ref
                )
            elif name == "ats":
                out[t, i] = math.log(sum(quote[k] for k in window) / sum(count[k] for k in window)) - math.log(
                    sum(quote[k] for k in reference) / sum(count[k] for k in reference)
                )
            else:
                median = float(np.median([quote[k] for k in reference]))
                heavy = other = 0.0
                for k in window:
                    if quote[k] > median:
                        heavy += ret[k]
                    else:
                        other += ret[k]
                out[t, i] = heavy - other
    return out


def loop_median(a: np.ndarray, length: int) -> np.ndarray:
    out = np.full(a.shape, np.nan)
    for t in range(length - 1, a.shape[0]):
        for j in range(a.shape[1]):
            window = a[t - length + 1 : t + 1, j]
            if np.isfinite(window).all():
                out[t, j] = np.median(window)
    return out


def assert_hand_rows(column: np.ndarray, expected: dict[int, float]) -> None:
    """Exactly the rows of `expected` are finite and each equals its value, every other row is NaN."""
    finite = {int(t) for t in np.flatnonzero(np.isfinite(column))}
    assert finite == set(expected)
    for t, value in expected.items():
        assert column[t] == pytest.approx(value, rel=1e-12)


# 1 to 7. The loader


def test_01_the_market_ties_to_the_x1_universe() -> None:
    frames = make_frames(SEED_FRAMES, 12, 40, D0_2024)
    funding = funding_of(frames)
    market = feat.market_from_frames(frames, funding, **IDS)
    universe = universe_from_frames(frames, funding, **IDS)
    assert_same_panel(market.panel, universe.panel)
    assert market.universe.summary() == universe.summary()
    assert market.panel is market.universe.panel


def test_02_the_trades_array() -> None:
    names = symbol_names(3)
    frames = make_frames(SEED_FRAMES, 3, 12, D0_2024)
    # The first coin has a gap on day 3 and a flat zero-volume row on day 5, the second starts on day 2 and has a NaN
    # trade count on day 6, the third has no row at all.
    first = frames[names[0]].drop(index=3).reset_index(drop=True)
    flat_row = first.index[first["openTime"] == D0_2024 + 5 * DAY][0]
    for name in ("open", "high", "low", "close"):
        first.loc[flat_row, name] = 10.0
    first.loc[flat_row, ["volume", "quoteVolume", "takerBuyVolume", "trades"]] = 0.0
    second = frames[names[1]].iloc[2:].reset_index(drop=True)
    assert int(second["openTime"].iloc[4]) == D0_2024 + 6 * DAY
    second.loc[4, "trades"] = NAN
    third = frames[names[2]].iloc[0:0]
    market = feat.market_from_frames({names[0]: first, names[1]: second, names[2]: third}, {}, **IDS)
    panel, trades = market.panel, market.trades
    assert panel.symbols == tuple(sorted(names[:2]))
    assert trades.shape == panel.open.shape
    assert trades.dtype == np.float64
    assert market.universe.no_rows_count == 1
    by_name = {names[0]: first, names[1]: second}
    expected = np.full(panel.open.shape, np.nan)
    for j, symbol in enumerate(panel.symbols):
        frame = by_name[symbol]
        rows = (frame["openTime"].to_numpy() - int(panel.days[0])) // DAY
        expected[rows, j] = frame["trades"].to_numpy()
    j_first = panel.symbols.index(names[0])
    j_second = panel.symbols.index(names[1])
    flat_day = (D0_2024 + 5 * DAY - int(panel.days[0])) // DAY
    expected[flat_day, j_first] = np.nan
    np.testing.assert_array_equal(trades, expected)
    assert np.isnan(panel.open[flat_day, j_first])
    assert np.isnan(trades[flat_day, j_first])
    assert np.isnan(trades[3, j_first])
    assert np.isnan(trades[:2, j_second]).all()
    assert np.isfinite(trades[7:, j_second]).all()
    assert np.isfinite(panel.open[6, j_second])
    assert np.isnan(trades[6, j_second])
    bar = book.has_bar(panel)
    assert not np.isfinite(trades[~bar]).any()
    assert not (trades[bar] == panel.quote_volume[bar]).any()
    assert trades[0, j_first] == trade_count(0, 0)
    assert trades[4, j_first] == trade_count(0, 4)


def test_03_an_activity_market_refuses_a_wrong_array() -> None:
    market = market_of(make_frames(SEED_FRAMES, 3, 12, D0_2024))
    universe, trades = market.universe, market.trades
    feat.ActivityMarket(universe, trades.copy())
    for bad in (trades.astype(np.float32), trades[:5], trades[:, :2], trades.tolist()):
        with pytest.raises(ValueError):
            feat.ActivityMarket(universe, bad)  # type: ignore[arg-type]
    with_gap = {
        **make_frames(SEED_FRAMES, 3, 12, D0_2024),
        "BTCUSDT": make_frame(SEED_FRAMES, 0, D0_2024, 12).drop(index=3),
    }
    gap = market_of(with_gap)
    stray = gap.trades.copy()
    stray[3, gap.panel.symbols.index("BTCUSDT")] = 1.0  # a trade count on a day without a bar
    with pytest.raises(ValueError, match="1 days without a bar"):
        feat.ActivityMarket(gap.universe, stray)


def test_04_load_market_ties_to_load_universe(tmp_path: Path) -> None:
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
        want = np.array([float(trade_count(i, d)) for d in range(31)])
        np.testing.assert_array_equal(market.trades[:, j], want)
    with pytest.raises(UniverseError):
        feat.load_market(pulls.open_pull(fund_dir), pulls.open_pull(bars_dir), classes)
    opened = feat.open_market(bars_dir, fund_dir, classes)
    assert_same_panel(opened.panel, market.panel)
    np.testing.assert_array_equal(opened.trades, market.trades)


def test_05_the_end_of_exploration(tmp_path: Path) -> None:
    late = make_frames(SEED_FRAMES, 2, 8, EXPLORE_END_MS - 7 * DAY)  # the last row opens on 2025-01-01
    assert int(late["BTCUSDT"]["openTime"].iloc[-1]) == EXPLORE_END_MS
    with pytest.raises(UniverseError, match="bar frames hold a bar beyond the end of exploration") as info:
        market_of(late)
    message = str(info.value)
    assert "BTCUSDT" not in message
    assert "ETHUSDT" not in message
    assert "2025" not in message
    ok = make_frames(SEED_FRAMES, 2, 7, EXPLORE_END_MS - 7 * DAY)  # the last bar opens on 2024-12-31 and is valid
    assert int(ok["BTCUSDT"]["openTime"].iloc[-1]) == EXPLORE_END_MS - DAY
    accepted = market_of(ok)
    assert accepted.panel.days[-1] == EXPLORE_END_MS - DAY
    # Through a pull: the reader cuts the rows of 2025, so the monthly file of 2024-12 gives three days.
    symbols = list(REQUIRED_COINS)
    bars_dir, fund_dir = make_pulls(tmp_path, symbols, n_days=5, first_ms=EXPLORE_END_MS - 3 * DAY)
    classes = load_classes(ut.write_json(tmp_path / "c.json", ut.classes_body()))
    market = feat.load_market(pulls.open_pull(bars_dir), pulls.open_pull(fund_dir), classes)
    assert market.panel.days[-1] == EXPLORE_END_MS - DAY
    assert len(market.panel.days) == 3
    assert market.trades.shape == market.panel.open.shape


def test_06_the_trades_column() -> None:
    frames = make_frames(SEED_FRAMES, 3, 5, D0_2024)
    frames["AVAXUSDT"] = frames["AVAXUSDT"].drop(columns=["trades"])
    with pytest.raises(UniverseError, match="1 bar frames lack the column trades") as info:
        market_of(frames)
    assert "AVAXUSDT" not in str(info.value)
    # The module never reads the taker-buy column.
    without = make_frames(SEED_FRAMES, 3, 5, D0_2024)
    without["AVAXUSDT"] = without["AVAXUSDT"].drop(columns=["takerBuyVolume"])
    assert market_of(without).trades.shape == (5, 3)


@pytest.mark.parametrize(
    ("period", "refused"),
    [("2024-12", True), ("2024-12-31", True), ("2025-01", False), ("2025-01-01", False)],
)
def test_07_the_copied_period_check(period: str, refused: bool, tmp_path: Path) -> None:
    symbols = [*REQUIRED_COINS, "ETCUSDT"]
    bars_dir, fund_dir = make_pulls(tmp_path, symbols)
    add_unseen_folder(bars_dir, "NEWUSDT", period)
    classes = load_classes(ut.write_json(tmp_path / "c.json", ut.classes_body({"ETCUSDT": True})))
    assert feat._has_exploration_period([(period, "k")]) is refused  # the copy itself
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


def test_07_the_module_defines_no_sealed_period_constant() -> None:
    for node in ast.walk(module_tree()):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            assert not (isinstance(target, ast.Name) and target.id == "SEALED_FROM_PERIOD")


# 8 to 10. Usable days


def test_08_usable_days_by_hand() -> None:
    def row(v: float, q: float, n: float) -> tuple[float, float, float, float, float, float, float]:
        return (10.0, 11.0, 9.0, 10.0, v, q, n)

    gap = (NAN,) * 7
    cases: list[tuple[str, tuple[float, ...], tuple[bool, bool, bool]]] = [
        ("a", row(10.0, 100.0, 5.0), (True, True, True)),
        ("b", row(10.0, NAN, 5.0), (False, False, False)),
        ("c", row(10.0, 0.0, 5.0), (False, False, False)),
        ("d", row(10.0, -1.0, 5.0), (False, False, False)),
        ("e", row(10.0, 100.0, NAN), (True, False, True)),
        ("f", row(10.0, 100.0, 0.0), (True, False, True)),
        ("g", row(10.0, 100.0, -1.0), (True, False, True)),
        ("h", row(0.0, 100.0, 5.0), (False, False, False)),  # zero volume, not flat: a bar for the book, none here
        ("i", gap, (False, False, False)),  # a flat zero-volume bar or a gap
        ("j", row(10.0, math.inf, 5.0), (False, False, False)),
        ("k", row(10.0, 100.0, math.inf), (True, False, True)),
        ("l", row(NAN, 100.0, 5.0), (False, False, False)),
        # A positive trade count that is not a whole number is usable for `ats`, as in Stage 0 (`classify_rows`,
        # `as1_activity_coverage.py:272-274`, where `trades_not_whole` is counted and `ats_usable` does not test it).
        ("m", row(10.0, 100.0, 2.5), (True, True, True)),
    ]
    panel, trades = hand_panel([case[1] for case in cases])  # type: ignore[misc]
    usable = feat.usable_days(panel, trades)
    assert list(usable) == list(decl.SIGNALS)
    for k, (label, _row, expected) in enumerate(cases):
        got = tuple(bool(usable[name][k, 0]) for name in decl.SIGNALS)
        assert got == expected, label
    for name in decl.SIGNALS:
        assert usable[name].dtype == bool
        assert usable[name].shape == panel.open.shape


def test_09_masks_by_month() -> None:
    market = market_of(make_frames(SEED_FRAMES, 3, 40, D0_2024))
    panel, trades = market.panel, market.trades
    plain = feat.usable_days(panel, trades)
    for name in decl.SIGNALS:
        assert plain[name].all()
    labels = feat.day_month_labels(panel.days)
    assert labels[0] == "2024-01"
    assert labels[-1] == "2024-02"
    january = (labels != "2024-01")[:, None]
    masked = feat.usable_days(panel, trades, {"ats": ["2024-01"]})
    np.testing.assert_array_equal(masked["ats"], january & plain["ats"])
    np.testing.assert_array_equal(masked["avol"], plain["avol"])
    np.testing.assert_array_equal(masked["vret"], plain["vret"])
    first = feat.usable_days(panel, trades, {"avol": ["2024-01"]})
    np.testing.assert_array_equal(first["avol"], january & plain["avol"])
    np.testing.assert_array_equal(first["ats"], plain["ats"])
    np.testing.assert_array_equal(first["vret"], plain["vret"])
    both = feat.usable_days(panel, trades, {"vret": ["2024-01"], "ats": ["2024-02"]})
    np.testing.assert_array_equal(both["vret"], january & plain["vret"])
    np.testing.assert_array_equal(both["ats"], (labels != "2024-02")[:, None] & plain["ats"])
    np.testing.assert_array_equal(both["avol"], plain["avol"])
    for nothing in (None, {}):
        none = feat.usable_days(panel, trades, nothing)
        for name in decl.SIGNALS:
            np.testing.assert_array_equal(none[name], plain[name])
    bad_masks: list[Any] = [
        {"tbi": ["2024-01"]},  # a name of XS2
        {"x": ["2024-01"]},
        {"ats": ["2024-13"]},
        {"ats": ["2024-1"]},
        {"ats": [202401]},
        {"ats": "2024-01"},
        ["2024-01"],
    ]
    for bad in bad_masks:
        with pytest.raises(ValueError):
            feat.usable_days(panel, trades, bad)


def test_10_the_tie_to_stage_0() -> None:
    frames = make_frames(SEED_FRAMES, 2, 14, D0_2024)
    edit(frames, "BTCUSDT", 3, quoteVolume=0.0)
    edit(frames, "BTCUSDT", 4, trades=0.0)
    edit(frames, "BTCUSDT", 5, trades=NAN)
    edit(frames, "BTCUSDT", 6, trades=-3.0)
    edit(frames, "BTCUSDT", 7, trades=2.5)
    edit(frames, "BTCUSDT", 8, volume=0.0)  # zero volume, prices not flat: a bar for the book, none for the scores
    for name in ("open", "high", "low", "close"):
        edit(frames, "BTCUSDT", 9, **{name: 10.0})
    edit(frames, "BTCUSDT", 9, volume=0.0, quoteVolume=0.0, trades=0.0)  # flat and empty: no bar in the panel
    market = market_of(frames)
    panel = market.panel
    usable = feat.usable_days(panel, market.trades)
    has_bar = book.has_bar(panel)
    j_btc = panel.symbols.index("BTCUSDT")
    assert not has_bar[9, j_btc]
    assert has_bar[8, j_btc]
    for j in range(len(panel.symbols)):
        rows = has_bar[:, j]
        classified = stage0.classify_rows(panel.volume[rows, j], panel.quote_volume[rows, j], market.trades[rows, j])
        np.testing.assert_array_equal(usable["avol"][rows, j], classified.quote_usable)
        np.testing.assert_array_equal(usable["vret"][rows, j], classified.quote_usable)
        np.testing.assert_array_equal(usable["ats"][rows, j], classified.ats_usable)
    for name in ("avol", "ats", "vret"):
        column = usable[name][has_bar[:, j_btc], j_btc]
        assert column.any()
        assert not column.all()
    assert not usable["avol"][3, j_btc]
    assert usable["avol"][4, j_btc] and not usable["ats"][4, j_btc]
    assert usable["avol"][7, j_btc] and usable["ats"][7, j_btc]
    assert not usable["avol"][8, j_btc]


# 11 to 15. The scores by hand


def fixture_a() -> tuple[book.Panel, np.ndarray]:
    return hand_panel(
        [
            *ref_rows(60),
            (100.0, 120.0, 80.0, 101.0, 10.0, 200.0, 4.0),
            (100.0, 120.0, 80.0, 103.0, 10.0, 50.0, 5.0),
            (100.0, 120.0, 80.0, 107.0, 10.0, 150.0, 6.0),
            (100.0, 120.0, 80.0, 104.0, 10.0, 100.0, 10.0),
        ]
    )


def test_11_avol_by_hand() -> None:
    panel, trades = fixture_a()
    scores = feat.scores_from_activity(panel, trades, lookbacks=(1, 3))
    one = feat.signal_matrix(scores, "avol", 1)[:, 0]
    assert np.isnan(one[:60]).all()
    assert_hand_rows(
        one,
        {
            60: math.log(200.0) - math.log(100.0),
            61: math.log(50.0) - math.log(6100.0 / 60.0),
            62: math.log(150.0) - math.log(6050.0 / 60.0),
            63: math.log(100.0) - math.log(6100.0 / 60.0),
        },
    )
    three = feat.signal_matrix(scores, "avol", 3)[:, 0]
    assert np.isnan(three[:62]).all()
    assert_hand_rows(
        three,
        {
            62: math.log(400.0 / 3.0) - math.log(100.0),
            63: math.log(300.0 / 3.0) - math.log(6100.0 / 60.0),
        },
    )


def test_12_ats_by_hand() -> None:
    panel, trades = fixture_a()
    scores = feat.scores_from_activity(panel, trades, lookbacks=(1, 3))
    one = feat.signal_matrix(scores, "ats", 1)[:, 0]
    assert np.isnan(one[:60]).all()
    assert_hand_rows(
        one,
        {
            60: math.log(200.0 / 4.0) - math.log(6000.0 / 600.0),
            61: math.log(50.0 / 5.0) - math.log(6100.0 / 594.0),
            62: math.log(150.0 / 6.0) - math.log(6050.0 / 589.0),
            63: math.log(100.0 / 10.0) - math.log(6100.0 / 585.0),
        },
    )
    three = feat.signal_matrix(scores, "ats", 3)[:, 0]
    assert np.isnan(three[:62]).all()
    assert_hand_rows(
        three,
        {
            62: math.log(400.0 / 15.0) - math.log(6000.0 / 600.0),
            63: math.log(300.0 / 21.0) - math.log(6100.0 / 594.0),
        },
    )
    # The ratio of the sums is not the mean of the daily ratios Q / N (28.33 against 26.67 at row 62).
    assert math.log(400.0 / 15.0) != pytest.approx(math.log((200.0 / 4.0 + 50.0 / 5.0 + 150.0 / 6.0) / 3.0), rel=1e-3)


def test_13_vret_by_hand() -> None:
    panel, trades = fixture_a()
    scores = feat.scores_from_activity(panel, trades, lookbacks=(1, 3))
    r60, r61, r62, r63 = (math.log(c / 100.0) for c in (101.0, 103.0, 107.0, 104.0))
    one = feat.signal_matrix(scores, "vret", 1)[:, 0]
    assert np.isnan(one[:60]).all()
    # The reference median is 100 at every row. Q 100 at row 63 equals it, so that day is an "other" day.
    assert_hand_rows(one, {60: r60, 61: -r61, 62: r62, 63: -r63})
    three = feat.signal_matrix(scores, "vret", 3)[:, 0]
    assert np.isnan(three[:62]).all()
    assert_hand_rows(three, {62: r60 + r62 - r61, 63: r62 - r61 - r63})


def test_14_the_median_belongs_to_day_t() -> None:
    quote = [10.0] * 30 + [1000.0] * 30 + [1000.0, 600.0, 1500.0]
    close = [100.0] * 60 + [101.0, 103.0, 107.0]
    rows = [(100.0, 120.0, 80.0, close[d], 10.0, quote[d], 10.0) for d in range(63)]
    panel, trades = hand_panel(rows)
    two = feat.signal_matrix(feat.scores_from_activity(panel, trades, lookbacks=(2,)), "vret", 2)[:, 0]
    r60, r61, r62 = (math.log(c / 100.0) for c in (101.0, 103.0, 107.0))
    # At row 61 the reference window is days 0 to 59 and its median is 505, so days 60 and 61 are both heavy. At row 62
    # the reference window is days 1 to 60 and its median is 1000, so day 61 (Q 600) is an "other" day and day 62 is
    # heavy. The same calendar day 61 is heavy at row 61 and other at row 62.
    assert float(np.median(quote[0:60])) == 505.0
    assert float(np.median(quote[1:61])) == 1000.0
    assert_hand_rows(two, {61: r60 + r61, 62: r62 - r61})


def test_15_vret_ties_to_the_books_ret() -> None:
    def rows_of(quote: list[float]) -> list[tuple[float, float, float, float, float, float, float]]:
        out = []
        for j in range(70):
            close = 100.0 * (1.0 + 0.001 * (j % 5 + 1))
            out.append((100.0, close * 1.01, 99.0, close, 10.0, quote[j], 10.0))
        return out

    panel, trades = hand_panel(rows_of([100.0] * 70))
    ret = book.signal(panel, "ret", 7, 0)[:, 0]
    vret = feat.signal_matrix(feat.scores_from_activity(panel, trades, signals=("vret",), lookbacks=(7,)), "vret", 7)
    # A constant Q makes the median equal to every Q, so every day is an "other" day.
    assert np.isnan(vret[:66, 0]).all()
    np.testing.assert_allclose(vret[66:, 0], -ret[66:], rtol=1e-12, atol=1e-15)
    step = [100.0] * 60 + [200.0] * 10
    panel, trades = hand_panel(rows_of(step))
    ret = book.signal(panel, "ret", 7, 0)[:, 0]
    vret = feat.signal_matrix(feat.scores_from_activity(panel, trades, signals=("vret",), lookbacks=(7,)), "vret", 7)
    # Every day of the windows of rows 66 and 67 is heavy and the reference median is 100.
    np.testing.assert_allclose(vret[66:68, 0], ret[66:68], rtol=1e-12, atol=1e-15)


# 16 to 20. The scores against identities, defects and loops


def test_16_ats_against_avol() -> None:
    panel, trades = random_inputs(SEED_RANDOM, 120, 4)
    scores = feat.scores_from_activity(panel, trades, signals=("avol", "ats"), lookbacks=(1, 7, 14))
    for length in (1, 7, 14):
        avol = feat.signal_matrix(scores, "avol", length)
        ats = feat.signal_matrix(scores, "ats", length)
        compared = 0
        for t in range(length + 59, 120):
            for i in range(4):
                assert math.isfinite(avol[t, i]) and math.isfinite(ats[t, i])
                mean_n_l = sum(trades[k, i] for k in range(t - length + 1, t + 1)) / length
                mean_n_ref = sum(trades[k, i] for k in range(t - length - 59, t - length + 1)) / 60
                want = avol[t, i] - (math.log(mean_n_l) - math.log(mean_n_ref))
                assert ats[t, i] == pytest.approx(want, rel=1e-9, abs=1e-12)
                compared += 1
        assert compared >= 20


def test_17_no_fabricated_value() -> None:
    def check(panel: book.Panel, trades: np.ndarray, nan_signals: tuple[str, ...]) -> dict[str, np.ndarray]:
        scores = feat.scores_from_activity(panel, trades, lookbacks=(3,))
        columns = {}
        for name in decl.SIGNALS:
            col = feat.signal_matrix(scores, name, 3)[:, 0]
            columns[name] = col
            assert np.isnan(col[:62]).all()
            assert np.isfinite(col[62:100]).all()
            assert np.isfinite(col[163:]).all()
            if name in nan_signals:
                assert np.isnan(col[100:163]).all()
            else:
                assert np.isfinite(col[100:163]).all()
        return columns

    base = [clean_row(t) for t in range(200)]
    # (a) a quote volume of zero on day 100: the window holds the day for rows 100 to 102, the reference window for
    # rows 103 to 162.
    rows = list(base)
    rows[100] = (*base[100][:5], 0.0, base[100][6])
    panel, trades = hand_panel(rows)
    columns = check(panel, trades, decl.SIGNALS)
    for name in decl.SIGNALS:
        assert columns[name][163] == pytest.approx(loop_scores(panel, trades, name, 3)[163, 0], rel=1e-12)
    # (b) a trade count of zero on day 100 blocks `ats` only.
    panel, trades = hand_panel(base)
    trades[100, 0] = 0.0
    check(panel, trades, ("ats",))
    # (c) a NaN trade count on day 100 blocks `ats` only.
    panel, trades = hand_panel(base)
    trades[100, 0] = NAN
    check(panel, trades, ("ats",))
    # (d) a missing bar on day 100 blocks all three.
    rows = list(base)
    rows[100] = (NAN,) * 7
    panel, trades = hand_panel(rows)
    check(panel, trades, decl.SIGNALS)
    # (e) a masked month: February 2024 is days 31 to 59, so the reference window of row 60 holds masked days and the
    # one of row 119 holds the masked day 59.
    panel, trades = hand_panel([clean_row(t) for t in range(150)])
    scores = feat.scores_from_activity(panel, trades, masked_months={"avol": ["2024-02"]}, lookbacks=(1,))
    avol = feat.signal_matrix(scores, "avol", 1)[:, 0]
    assert np.isnan(avol[:120]).all()
    assert np.isfinite(avol[120:]).all()
    for name in ("ats", "vret"):
        col = feat.signal_matrix(scores, name, 1)[:, 0]
        assert np.isnan(col[:60]).all()
        assert np.isfinite(col[60:]).all()
    # (f) the first rows: a score needs L + 59 rows before it.
    panel, trades = hand_panel([clean_row(t) for t in range(120)])
    for (name, length), matrix in feat.scores_from_activity(panel, trades).matrices.items():
        assert np.isnan(matrix[: length + 59]).all(), (name, length)
        assert np.isfinite(matrix[length + 59 :]).all(), (name, length)


def test_18_causality() -> None:
    panel, trades = random_inputs(SEED_RANDOM, 130, 4)
    other, other_trades = random_inputs(SEED_OTHER, 130, 4)
    t = 100
    before = feat.scores_from_activity(panel, trades)
    assert len(before.matrices) == 13
    from_row_101, trades_101 = splice(panel, trades, other, other_trades, t + 1)
    after = feat.scores_from_activity(from_row_101, trades_101)
    one_row, trades_one = splice(panel, trades, other, other_trades, t + 1, t + 2)
    after_one = feat.scores_from_activity(one_row, trades_one)
    for key, matrix in before.matrices.items():
        assert np.isfinite(matrix[: t + 1]).any(), key
        np.testing.assert_array_equal(matrix[: t + 1], after.matrices[key][: t + 1])
        np.testing.assert_array_equal(matrix[: t + 1], after_one.matrices[key][: t + 1])
    assert any(
        not np.array_equal(matrix[t + 1 :], after.matrices[key][t + 1 :], equal_nan=True)
        for key, matrix in before.matrices.items()
    )
    assert any(
        not np.array_equal(matrix[t + 1 :], after_one.matrices[key][t + 1 :], equal_nan=True)
        for key, matrix in before.matrices.items()
    )


def test_19_rolling_median() -> None:
    rng = np.random.default_rng(SEED_RANDOM)
    a = rng.uniform(1.0, 1000.0, (100, 3))
    a[40, 1] = NAN
    for length in (1, 5, 60):
        got = feat.rolling_median(a, length)
        assert got.shape == a.shape
        np.testing.assert_allclose(got, loop_median(a, length), rtol=1e-12, equal_nan=True)
        assert np.isnan(got[: length - 1]).all()
        assert np.isnan(got[40 : 40 + length, 1]).all()
        assert np.isfinite(got[length - 1 :, [0, 2]]).all()
    # 600 rows cross the 256-row blocks of the module, with a NaN on each side of the boundary at 256 for length 1.
    big = rng.uniform(1.0, 1000.0, (600, 3))
    big[255, 0] = NAN
    big[256, 1] = NAN
    big[300, 2] = NAN
    for length in (60, 1):
        got = feat.rolling_median(big, length)
        np.testing.assert_allclose(got, loop_median(big, length), rtol=1e-12, equal_nan=True)
    assert np.isnan(feat.rolling_median(big, 1)[[255, 256, 300], [0, 1, 2]]).all()
    short = rng.uniform(1.0, 1000.0, (40, 3))
    assert np.isnan(feat.rolling_median(short, 60)).all()
    assert feat.rolling_median(short, 60).shape == short.shape
    assert feat.rolling_median(np.full((60, 1), 7.0), 60)[59, 0] == 7.0
    halves = np.concatenate([np.full((30, 1), 1.0), np.full((30, 1), 3.0)])
    assert feat.rolling_median(halves, 60)[59, 0] == 2.0
    for bad_length in (0, -1, True, 2.5):
        with pytest.raises(ValueError):
            feat.rolling_median(a, bad_length)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        feat.rolling_median(a[:, 0], 5)


def test_20_independent_loop() -> None:
    panel, trades = random_inputs(SEED_RANDOM, 100, 4)
    fields = panel_fields(panel)
    trades = trades.copy()
    fields["quote_volume"][70, 1] = 0.0
    trades[80, 2] = 0.0
    trades[85, 3] = NAN
    for name in FIELDS:
        fields[name][75, 0] = NAN
    trades[75, 0] = NAN
    fields["volume"][90, 1] = 0.0
    broken = build_panel(panel, fields)
    lengths = (1, 3, 7, 14)
    scores = feat.scores_from_activity(broken, trades, lookbacks=lengths)
    assert set(scores.matrices) == {(s, length) for s in decl.SIGNALS for length in lengths}
    for name in decl.SIGNALS:
        for length in lengths:
            got = feat.signal_matrix(scores, name, length)
            want = loop_scores(broken, trades, name, length, ref=60)
            np.testing.assert_allclose(got, want, rtol=1e-12, atol=1e-13, equal_nan=True)
            assert np.isfinite(want).sum() > 0
            assert np.isnan(want[length + 59 :]).sum() > 0


# 21 to 27. Arguments, keys, determinism, the source


def test_21_arguments_shapes_and_immutability() -> None:
    panel, trades = random_inputs(SEED_RANDOM, 10, 3)
    before = (panel_fields(panel), trades.copy())
    bad_kwargs: list[dict[str, Any]] = [
        {"signals": ("x",)},
        {"signals": "avol"},
        {"lookbacks": (0,)},
        {"lookbacks": (-3,)},
        {"lookbacks": (True,)},
        {"lookbacks": (2.5,)},
        {"lookbacks": ("3",)},
        {"lookbacks": {"avol": (1,), "x": (1,)}},
        {"lookbacks": {"avol": (1,)}, "signals": ("avol", "ats")},
        {"lookbacks": {"avol": (1,), "ats": (1,)}, "signals": ("avol",)},
    ]
    for kwargs in bad_kwargs:
        with pytest.raises(ValueError):
            feat.scores_from_activity(panel, trades, **kwargs)
    for bad in (trades[:5], trades.astype(np.float32), trades[:, :2], trades.tolist(), trades.astype(np.int64)):
        with pytest.raises(ValueError):
            feat.scores_from_activity(panel, bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            feat.usable_days(panel, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        feat.scores_from_activity(None, trades)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        feat.usable_days(None, trades)  # type: ignore[arg-type]
    scores = feat.scores_from_activity(panel, trades, lookbacks=(1, 4, 31))
    for (name, length), matrix in scores.matrices.items():
        assert name in decl.SIGNALS
        assert matrix.dtype == np.float64
        assert matrix.shape == panel.open.shape
        assert feat.signal_matrix(scores, name, length) is matrix
        assert scores.matrices[(name, length)] is matrix
    assert np.isnan(feat.signal_matrix(scores, "avol", 31)).all()  # a lookback longer than the panel
    with pytest.raises(ValueError):
        feat.signal_matrix(scores, "x", 1)
    with pytest.raises(ValueError):
        feat.signal_matrix(scores, "avol", 7)
    with pytest.raises(TypeError):
        scores.matrices[("avol", 1)] = np.zeros(panel.open.shape)  # type: ignore[index]
    for name in FIELDS:
        np.testing.assert_array_equal(getattr(panel, name), before[0][name])
    np.testing.assert_array_equal(trades, before[1])
    short_panel, short_trades = random_inputs(SEED_RANDOM, 40, 3)
    short = feat.scores_from_activity(short_panel, short_trades)
    assert len(short.matrices) == 13
    for matrix in short.matrices.values():
        assert matrix.shape == short_panel.open.shape
        assert np.isnan(matrix).all()


def test_22_the_key_set() -> None:
    panel, trades = random_inputs(SEED_RANDOM, 100, 2)
    default = feat.scores_from_activity(panel, trades)
    assert set(default.matrices) == {(s, length) for s in decl.SIGNALS for length in decl.LOOKBACKS_BY_SIGNAL[s]}
    assert len(default.matrices) == 13
    both = feat.scores_from_activity(panel, trades, lookbacks=(1, 30))
    assert set(both.matrices) == {(s, length) for s in decl.SIGNALS for length in (1, 30)}
    assert len(both.matrices) == 6
    only = feat.scores_from_activity(panel, trades, signals=("vret",))
    assert set(only.matrices) == {("vret", length) for length in decl.LOOKBACKS_BY_SIGNAL["vret"]}
    assert len(only.matrices) == 3
    mapped = feat.scores_from_activity(
        panel, trades, signals=("avol", "vret"), lookbacks={"avol": (1, 30), "vret": (7,)}
    )
    assert set(mapped.matrices) == {("avol", 1), ("avol", 30), ("vret", 7)}
    np.testing.assert_array_equal(mapped.matrices[("avol", 30)], default.matrices[("avol", 30)])
    np.testing.assert_array_equal(mapped.matrices[("vret", 7)], default.matrices[("vret", 7)])


def test_23_determinism() -> None:
    frames = make_frames(SEED_ORDER, 6, 130, D0_2024)
    first_market = market_of(frames)
    second_market = market_of(frames)
    reversed_market = market_of(dict(reversed(list(frames.items()))))
    np.testing.assert_array_equal(first_market.trades, second_market.trades)
    np.testing.assert_array_equal(first_market.trades, reversed_market.trades)
    first = feat.scores_from_activity(first_market.panel, first_market.trades)
    second = feat.scores_from_activity(first_market.panel, first_market.trades)
    third = feat.scores_from_activity(reversed_market.panel, reversed_market.trades)
    assert set(first.matrices) == set(second.matrices) == set(third.matrices)
    for key, matrix in first.matrices.items():
        assert np.isfinite(matrix).any()
        np.testing.assert_array_equal(matrix, second.matrices[key])
        np.testing.assert_array_equal(matrix, third.matrices[key])


def test_24_the_reference_window() -> None:
    assert decl.REFERENCE_WINDOW_DAYS == 60 == book.BETA_DAYS
    panel, trades = random_inputs(SEED_RANDOM, 90, 2)
    scores = feat.scores_from_activity(panel, trades, lookbacks=(3,))
    for name in decl.SIGNALS:
        got = feat.signal_matrix(scores, name, 3)
        want = loop_scores(panel, trades, name, 3, ref=60)
        np.testing.assert_allclose(got, want, rtol=1e-12, atol=1e-13, equal_nan=True)
        assert np.isnan(got[:62]).all()
        assert np.isfinite(got[62:]).all()


def module_tree() -> ast.Module:
    return ast.parse(SOURCE.read_text(encoding="utf-8"))


def test_25_the_source() -> None:
    forbidden = {
        "sandbox.studies",
        "sandbox.c1m_features",
        "sandbox.c1m_cells",
        "sandbox.xs2_cells",
        "sandbox.xs2_declaration",
        "random",
        "argparse",
        "inspect",
    }
    for node in ast.walk(module_tree()):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden
                assert not alias.name.startswith("sandbox.studies")
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module not in forbidden
            assert not module.startswith("sandbox.studies")
            for alias in node.names:
                assert f"{module}.{alias.name}" not in forbidden
                assert not alias.name.startswith("_"), alias.name
            if module == "sandbox.xs2_features":
                imported = {alias.name for alias in node.names}
                assert imported == {"day_month_labels", "shift_rows", "window_all", "window_sum"}
        if isinstance(node, ast.Call):
            assert not (isinstance(node.func, ast.Name) and node.func.id == "open")
    text = SOURCE.read_text(encoding="utf-8")
    for token in (
        "takerBuyVolume",
        "taker",
        "default_rng",
        "seed",
        "cell_id",
        "line_id",
        "carrier",
        "x1-res",
        "x1-placebo",
        "STUDY_ID",
        "print(",
        "add_argument",
        "__file__",
    ):
        assert token not in text, token
    for line in text.splitlines():
        if "EXPLORE_END" in line:
            assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line), line
    assert "EXPLORE_END_MS" in text
    assert re.search(r"\btrades\b", text)
    assert "quoteVolume" in text


def test_26_the_seeds_of_the_test_file() -> None:
    assert SEEDS == (49101, 49102, 49103, 49104)
    for seed in SEEDS:
        assert seed >= decl.TEST_SEED_FLOOR
        assert decl.seed_is_reserved(seed) is False
    # No generator of this file is built from a literal: every one takes a name that comes from `SEEDS`.
    generators = 0
    for node in ast.walk(ast.parse(THIS_FILE.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "default_rng")
            or (isinstance(node.func, ast.Name) and node.func.id == "default_rng")
        ):
            generators += 1
            for sub in ast.walk(node):
                assert not (isinstance(sub, ast.Constant) and isinstance(sub.value, int))
    assert generators >= 2


def test_27_all() -> None:
    assert set(feat.__all__) == {
        "ActivityMarket",
        "ActivityScores",
        "load_market",
        "market_from_frames",
        "open_market",
        "rolling_median",
        "scores_from_activity",
        "signal_matrix",
        "usable_days",
    }
    assert len(feat.__all__) == 9
    for name in feat.__all__:
        assert hasattr(feat, name)
