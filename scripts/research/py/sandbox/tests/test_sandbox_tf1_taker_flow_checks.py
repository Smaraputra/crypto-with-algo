"""Tests for sandbox.studies.tf1_taker_flow_checks (build brief 63a), on made-up data only.

The world is a panel of 40 coins and 260 days from 2023-01-01 with two coins that stop trading for good, one with a gap
that comes back, funding, BTCUSDT and ETHUSDT. The five cells' books are built with `book.twin_books` on made-up scores
and written with XS2's own row and table helpers. No function of XS2 that uses a registered seed is called, no real
file is read, and every seed is a test seed from 50,000 to 50,999 (the module's two seed constants are patched in every
test). Each test name carries the number of the test list of the brief.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sandbox import EXPLORE_END_MS, book, causality, k1_components, runlog, runner
from sandbox import xs2_declaration as decl
from sandbox.studies import tf1_taker_flow_checks as m
from sandbox.studies import xs2_flow_activity as xs2

DAY = 86_400_000
FIRST_DAY = 19_358  # 2023-01-01
T, N = 260, 40
WORLD_SEED = 50_001
TEST_BOOT_SEED = 50_002
TEST_SYNTH_SEED = 50_003
SCORE_SEED = 50_010  # one seed per cell: 50_010 to 50_014
TEST_DRAWS = 200
DIE1, DIE2, GAP = "C00USDT", "C01USDT", "C02USDT"
DIE1_LAST, DIE2_LAST = 180, 220
GAP_DAYS = slice(200, 205)
STUDY = "sandbox.studies.tf1_taker_flow_checks"
COMMIT = "0" * 40
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
REAL_BOOT_SEED, REAL_SYNTH_SEED, REAL_DRAWS = m.BOOT_SEED, m.SYNTH_SEED, m.DRAWS


@pytest.fixture(autouse=True)
def test_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "BOOT_SEED", TEST_BOOT_SEED)
    monkeypatch.setattr(m, "SYNTH_SEED", TEST_SYNTH_SEED)
    monkeypatch.setattr(m, "DRAWS", TEST_DRAWS)


# The world


@dataclass(frozen=True)
class World:
    folder: Path  # daily.parquet, weights.parquet, funding.parquet
    panel: book.Panel
    R: np.ndarray
    last_bar: np.ndarray
    cost: np.ndarray
    base: SimpleNamespace
    own: tuple[book.Book, ...]
    twins: tuple[tuple[book.Book, ...], ...]


def _panel() -> tuple[book.Panel, np.random.Generator]:
    names = tuple(sorted(["BTCUSDT", "ETHUSDT", *(f"C{j:02d}USDT" for j in range(N - 2))]))
    rng = np.random.default_rng(WORLD_SEED)
    opens = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.03, (T, N)), axis=0))
    close = opens * np.exp(rng.normal(0.0, 0.01, (T, N)))
    high = np.maximum(opens, close) * 1.01
    low = np.minimum(opens, close) * 0.99
    volume = rng.uniform(100.0, 200.0, (T, N))
    fields = [opens, high, low, close, volume, volume * close]
    for field in fields:
        field[DIE1_LAST + 1 :, names.index(DIE1)] = np.nan
        field[DIE2_LAST + 1 :, names.index(DIE2)] = np.nan
        field[GAP_DAYS, names.index(GAP)] = np.nan
    days = (FIRST_DAY + np.arange(T, dtype=np.int64)) * DAY
    return book.Panel(days, names, *fields), rng


def _write(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    with pq.ParquetWriter(path, schema) as writer:
        for table in tables:
            writer.write_table(table)


def build_world(folder: Path) -> World:
    panel, rng = _panel()
    R, last_bar = book.daily_returns(panel)
    first = [DIE1, DIE2, GAP, "BTCUSDT", "ETHUSDT"]
    order = [*first, *(s for s in panel.symbols if s not in first)]
    rank = np.tile(np.array([order.index(s) + 1.0 for s in panel.symbols]), (T, 1))
    cost = 0.0005 + 0.0001 * (1 + (np.arange(T)[:, None] + np.arange(N)[None, :]) % 5)
    rate_open = 0.0001 * rng.normal(size=(T, N))
    rate_intraday = 0.0001 * rng.normal(size=(T, N))
    base = SimpleNamespace(
        panel=panel, R=R, last_bar=last_bar, cost50=cost, rate_open=rate_open, rate_intraday=rate_intraday
    )
    daily, weights, funding, owns, all_twins = [], [], [], [], []
    for k, (cell, cell_id) in enumerate(zip(m.CELLS, m.CELL_IDS, strict=True)):
        score = np.random.default_rng(SCORE_SEED + k).normal(size=(T, N))
        # The three special coins are always at an end of the ranking, so that every tranche holds them.
        score[:, panel.symbols.index(DIE1)] = 10.0
        score[:, panel.symbols.index(DIE2)] = 9.0
        score[:, panel.symbols.index(GAP)] = -10.0
        carrier = decl.carrier(cell)
        own, twins = book.twin_books(panel, R, last_bar, score, rank, cost, rate_open, rate_intraday, cell=carrier)
        series = book.build_series(own, twins)
        columns = {
            "day": panel.days[series.start :],
            "gross": series.gross,
            "cost": series.cost,
            "funding": series.funding,
            "netExFunding": series.net_ex_funding,
            "net": series.net,
            "testedGross": series.tested_gross,
            "testedNet": series.tested_net,
            "held": series.held_per_day,
        }
        daily.append(xs2._book_table(xs2.BOOK_DAILY_SCHEMA, cell_id, "cell", columns))
        cost_matrix = xs2._cost_matrix(base, score, carrier, own, cell_id)
        parts = [xs2._rows_of(base, "cell", own, cost_matrix, series.start)]
        for lag, twin in zip(book.stale_lags(carrier), twins, strict=True):
            parts.append(xs2._rows_of(base, f"twin-{lag}", twin, None, series.start))
        for part in (p for p in parts if len(p.weights["day"])):
            weights.append(xs2._book_table(xs2.BOOK_WEIGHTS_SCHEMA, cell_id, part.book, part.weights))
            if len(part.funding["day"]):
                funding.append(xs2._book_table(xs2.BOOK_FUNDING_SCHEMA, cell_id, part.book, part.funding))
        owns.append(own)
        all_twins.append(twins)
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / "daily.parquet", xs2.BOOK_DAILY_SCHEMA, daily)
    _write(folder / "weights.parquet", xs2.BOOK_WEIGHTS_SCHEMA, weights)
    _write(folder / "funding.parquet", xs2.BOOK_FUNDING_SCHEMA, funding)
    return World(folder, panel, R, last_bar, cost, base, tuple(owns), tuple(all_twins))


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> World:
    return build_world(tmp_path_factory.mktemp("tf1-world") / "run")


def analyse(world: World, folder: Path | None = None) -> m.Figures:
    cells = m.load_inputs(folder or world.folder, world.panel)
    return m.analyse(cells, world.panel.days, list(world.panel.symbols), world.R, world.last_bar)


def _edit(path: Path, key: tuple[str, ...], change: Callable[[dict[str, np.ndarray]], None]) -> None:
    """Rewrite the row group of `key` (cell, or cell and book) after `change` has altered its columns in place."""
    file = pq.ParquetFile(path)
    schema = file.schema_arrow
    tables = [file.read_row_group(g) for g in range(file.metadata.num_row_groups)]
    file.close()
    names = ("cell", "book")[: len(key)]
    hits = 0
    for g, table in enumerate(tables):
        if tuple(table.column(n)[0].as_py() for n in names) != key:
            continue
        columns = {n: np.array(table.column(n).to_numpy()) for n in schema.names}
        change(columns)
        tables[g] = pa.table({f.name: pa.array(columns[f.name], f.type) for f in schema}, schema=schema)
        hits += 1
    assert hits == 1
    _write(path, schema, tables)


def _copy(world: World, tmp_path: Path) -> Path:
    target = tmp_path / "bad"
    shutil.copytree(world.folder, target)
    return target


def _row(columns: dict[str, np.ndarray], day: int, symbol: str | None = None) -> int:
    hit = columns["day"] == day
    if symbol is not None:
        hit &= columns["symbol"] == symbol
    found = np.flatnonzero(hit)
    assert len(found) == 1
    return int(found[0])


def _add(name: str, day: int, symbol: str | None, amount: float) -> Callable[[dict[str, np.ndarray]], None]:
    def change(columns: dict[str, np.ndarray]) -> None:
        columns[name][_row(columns, day, symbol)] += amount

    return change


# 1. Constants


def test_01_ids_and_constants() -> None:
    assert m.STUDY_ID == "tf1_taker_flow_checks"
    assert m.CELL_IDS == (
        "xs2-tbi-L1-mom-H7-U30-q5-d0",
        "xs2-tbi-L3-mom-H7-U30-q5-d0",
        "xs2-tbi-L7-mom-H7-U30-q5-d0",
        "xs2-tbi-L14-mom-H7-U30-q5-d0",
        "xs2-tbi-L30-mom-H7-U30-q5-d0",
    )
    assert m.RECORD_IDS == (
        "tf1-rule-netted",
        "tf1-without-best-five",
        "tf1-cross-fitted",
        "tf1-without-btc-eth",
        "tf1-twin-1",
        "tf1-twin-2",
        "tf1-twin-3",
    )
    assert (REAL_BOOT_SEED, REAL_SYNTH_SEED, REAL_DRAWS) == (20270311, 20270312, 5000)
    assert (m.MEAN_BLOCK, m.YEAR_DAYS, m.BEST) == (10.0, 365, 5)
    assert (m.TESTED_ENDS, m.TESTED_HOLDS, m.KEEP_SHARE, m.P_EVEN_MIN) == (0.5, 1.0, 0.5, 0.05)
    assert (m.TOL_REBUILD, m.TOL_TURNOVER, m.TOL_RATE, m.TOL_COST, m.TOL_IDLE) == (1e-9, 1e-9, 1e-12, 1e-12, 1e-12)
    assert m.XS2_RUN_ID == "20261207T201235Z-eb1e978f"
    assert m.XS2_HASHES == {
        "daily.parquet": "1e60dbea542f0faad17b93233719b986fd6f961316c59c6d1b0799c677bab958",
        "weights.parquet": "4f05d6b7bfce51eefd3f76448bc38e1df8d30d3f900588317507068fea9de7b1",
        "funding.parquet": "af63115bc7357e886b949d3859df2c9999385d056396e626d96e0a0f666b033a",
    }
    assert m.DATASET_HASHES == {
        "um-1d": "0f922c45de697f90ed644cd119bd34a9c2a77faf2f7404608341bf86e3431b8f",
        "um-funding": "36964f15bcf21d38f17f9361ab17adf83b4b52824ba87869b9a47ec171aa41af",
        "x1-classes": "99bc64f1ec0148080ab1e91a7045d0c1b1340ff4bb4b6f43d6c8b0c7cbf993f8",
    }


# 2. Net trades by hand

# Two coins, five days. Coin 1 has its last bar on day 2, and day 4 is the last day of the panel.
HAND_W = np.array([[0.5, -0.5], [0.6, -0.4], [0.2, -0.2], [0.0, 0.0], [0.1, 0.0]])
HAND_R = np.array([[0.1, 0.2], [-0.5, 0.5], [0.0, -0.1], [0.2, np.nan], [0.5, 0.0]])
HAND_LAST = np.array([[False, False], [False, False], [False, True], [False, False], [True, True]])
# Arriving: day 1 (0.5*1.1, -0.5*1.2) = (0.55, -0.6). Day 2 (0.6*0.5, -0.4*1.5) = (0.3, -0.6).
# Day 3 (0.2*1.0, zero after the last bar). Day 4 (0, 0).
HAND_OPEN = np.array([[0.5, 0.5], [0.05, 0.2], [0.1, 0.4], [0.2, 0.0], [0.1, 0.0]])
# The only close trade: day 2, coin 1, |-0.2 * 0.9| = 0.18. None on the last day of the panel.
HAND_CLOSE = np.array([[0.0, 0.0], [0.0, 0.0], [0.0, 0.18], [0.0, 0.0], [0.0, 0.0]])


def test_02_netted_by_hand() -> None:
    open_trade, close_trade = m.netted(HAND_W, HAND_R, HAND_LAST)
    np.testing.assert_allclose(open_trade, HAND_OPEN, rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(close_trade, HAND_CLOSE, rtol=0.0, atol=1e-15)


# 3. A second account


def test_03_netted_cost_equals_a_slow_account(world: World) -> None:
    figures = analyse(world)
    panel = world.panel
    W_mean = sum(own.W for own in world.own) / 5.0
    bar = np.isfinite(panel.open)
    first = figures.first

    def is_last(d: int, i: int) -> bool:
        return d < T - 1 and bool(bar[d, i]) and not bool(bar[d + 1, i])

    units = np.zeros(N)
    for i in range(N):
        if bar[first - 1, i] and not is_last(first - 1, i):
            units[i] = W_mean[first - 1, i] / panel.open[first - 1, i]
    slow = np.zeros((T - first, N))
    for d in range(first, T):
        for i in range(N):
            price = panel.open[d, i]
            arriving = units[i] * price if units[i] != 0.0 else 0.0
            slow[d - first, i] += abs(W_mean[d, i] - arriving) * world.cost[d - 1, i]
            units[i] = W_mean[d, i] / price if bar[d, i] else 0.0
            if is_last(d, i):
                slow[d - first, i] += abs(units[i] * panel.close[d, i]) * world.cost[d - 1, i]
                units[i] = 0.0
    np.testing.assert_allclose(figures.netted_cost, slow, rtol=0.0, atol=1e-12)


# 4. The checks


def test_04_the_checks_pass_on_the_world(world: World) -> None:
    figures = analyse(world)
    assert figures.first == 99  # the longest stale lag of L 30 is 98 days, the first fill is the day after
    assert len(figures.tested) == T - 99
    # The exits of the two dying coins and of the gap coin lie on J.
    symbols = list(world.panel.symbols)
    for symbol, day in ((DIE1, DIE1_LAST), (DIE2, DIE2_LAST), (GAP, 199)):
        i = symbols.index(symbol)
        assert world.last_bar[day, i]
        assert all(own.W[day, i] != 0.0 for own in world.own)


def _refusal(world: World, folder: Path, start: str) -> str:
    with pytest.raises(m.NotReadable) as caught:
        analyse(world, folder)
    message = str(caught.value)
    assert message.startswith(start), message
    assert re.search(r"\d\.\d|\de-\d", message) is None
    return message


def test_04_check_1_fails_on_a_weight_a_funding_row_and_a_total(world: World, tmp_path: Path) -> None:
    day = int(world.panel.days[120])
    cell = m.CELL_IDS[0]
    for file, key, change in (
        ("weights.parquet", (cell, "cell"), _add("weight", day, DIE1, 0.01)),
        ("funding.parquet", (cell, "cell"), _add("funding", day, DIE1, 1e-6)),
        ("daily.parquet", (cell,), _add("cost", day, None, 1e-6)),
    ):
        folder = tmp_path / file.split(".")[0]
        shutil.copytree(world.folder, folder)
        _edit(folder / file, key, change)
        assert cell in _refusal(world, folder, "NOT READABLE: check 1")


def test_04_check_2_fails_on_a_traded_value(world: World, tmp_path: Path) -> None:
    folder = _copy(world, tmp_path)
    cell = m.CELL_IDS[1]
    _edit(folder / "weights.parquet", (cell, "cell"), _add("traded", int(world.panel.days[120]), DIE1, 0.01))
    assert cell in _refusal(world, folder, "NOT READABLE: check 2")


def test_04_check_3_fails_on_a_cost_of_one_cell(world: World, tmp_path: Path) -> None:
    cells = m.load_inputs(world.folder, world.panel)
    j, i = next(
        (j, i) for j in range(120, 180) for i in range(N) if cells[0].traded[j, i] > 0 and cells[1].traded[j, i] > 0
    )
    day = int(world.panel.days[j])
    symbol = world.panel.symbols[i]
    folder = _copy(world, tmp_path)
    cell = m.CELL_IDS[0]
    _edit(folder / "weights.parquet", (cell, "cell"), _add("cost", day, symbol, 1e-6))
    _edit(folder / "daily.parquet", (cell,), _add("cost", day, None, 1e-6))
    assert symbol in _refusal(world, folder, "NOT READABLE: check 3")


def _move(world: World, folder: Path, k: int, j: int, source: int, target: int, amount: float) -> None:
    """Move `amount` of one cell's stored turnover of day j from coin `source` to coin `target`, each at its own rate,
    and correct the cell's daily cost. Checks 1, 2 and 3 still hold."""
    day = int(world.panel.days[j])
    symbols = world.panel.symbols
    rates = world.cost[j - 1]

    def rows(columns: dict[str, np.ndarray]) -> None:
        for i, delta in ((source, -amount), (target, amount)):
            at = _row(columns, day, symbols[i])
            columns["traded"][at] += delta
            columns["cost"][at] = columns["traded"][at] * rates[i]

    cell = m.CELL_IDS[k]
    _edit(folder / "weights.parquet", (cell, "cell"), rows)
    _edit(folder / "daily.parquet", (cell,), _add("cost", day, None, amount * (rates[target] - rates[source])))


def test_04_check_4_fails_when_the_charged_cost_is_below_the_netted(world: World, tmp_path: Path) -> None:
    figures = analyse(world)
    cells = m.load_inputs(world.folder, world.panel)
    target = world.panel.symbols.index(DIE1)
    charged = np.mean([cell.cost for cell in cells], axis=0)
    # A coin-day on which netting saves nothing: any cut of the charged cost puts the netted cost above it.
    j, source = next(
        (j, i)
        for j in range(figures.first + 1, DIE1_LAST)
        for i in range(N)
        if i != target
        and cells[0].traded[j, i] > 0.002
        and abs(figures.netted_cost[j - figures.first, i] - charged[j, i]) < 1e-15
    )
    folder = _copy(world, tmp_path)
    _move(world, folder, 0, j, source, target, 0.001)
    assert world.panel.symbols[source] in _refusal(world, folder, "NOT READABLE: check 4")


def test_04_the_idle_check_fails(world: World, tmp_path: Path) -> None:
    figures = analyse(world)
    cells = m.load_inputs(world.folder, world.panel)
    target = world.panel.symbols.index(DIE1)
    netted_trade = figures.netted_cost / world.cost[figures.first - 1 : T - 1]
    j, source = next(
        (j, i)
        for j in range(figures.first + 1, DIE1_LAST)
        for i in range(N)
        if i != target and netted_trade[j - figures.first, i] > 0.001
    )
    folder = _copy(world, tmp_path)
    for k, cell in enumerate(cells):
        if cell.traded[j, source] > 0.0:
            _move(world, folder, k, j, source, target, float(cell.traded[j, source]))
    assert world.panel.symbols[source] in _refusal(world, folder, "NOT READABLE: idle check")


# 5 and 6. Equal and opposite cells


def test_05_equal_cells_pay_the_charged_cost(world: World) -> None:
    own = world.own[2]
    W_mean = np.mean([own.W] * 5, axis=0)
    open_trade, close_trade = m.netted(W_mean, world.R, world.last_bar)
    netted_cost = (open_trade + close_trade)[1:] * world.cost[:-1]
    charged = own.traded[1:] * world.cost[:-1]
    exit_day = (world.last_bar & (own.W != 0.0)).any(axis=1)[1:]
    exit_day[-1] = False
    assert exit_day.any() and not exit_day.all()
    np.testing.assert_allclose(netted_cost[~exit_day], charged[~exit_day], rtol=0.0, atol=1e-12)


def test_06_opposite_cells_net_to_nothing(world: World) -> None:
    W = world.own[0].W
    assert np.abs(W).sum() > 0.0
    W_mean = np.mean([W, -W], axis=0)
    open_trade, close_trade = m.netted(W_mean, world.R, world.last_bar)
    funding = np.full(W.shape, 0.001)
    x, netted_cost = m.contributions(W_mean, world.R, world.cost, open_trade, close_trade, funding)
    assert not netted_cost.any()
    np.testing.assert_array_equal(x, -funding)


# 7. Exit days


def test_07_check_2_skips_exit_days_only() -> None:
    open_trade, close_trade = m.netted(HAND_W, HAND_R, HAND_LAST)
    traded = open_trade + close_trade

    def check(day: int) -> None:
        wrong = traded.copy()
        wrong[day, 0] += 0.01
        m.check_turnover("cell-x", HAND_W, HAND_R, HAND_LAST, wrong, 1)

    m.check_turnover("cell-x", HAND_W, HAND_R, HAND_LAST, traded, 1)
    check(0)  # before the series
    check(2)  # an exit day
    for day in (1, 3, 4):  # day 4 is the last day of the panel and is judged
        with pytest.raises(m.NotReadable, match="check 2"):
            check(day)


# 8. The removals


def test_08_best_five_ties() -> None:
    sums = np.array([[1.0, 3.0, 3.0, 0.0, 3.0, 3.0, 3.0, 2.0]])
    assert m.best_five(sums).tolist() == [1, 2, 4, 5, 6]
    assert m.best_five(np.full((2, 7), 2.0)).tolist() == [0, 1, 2, 3, 4]


def test_08_literal_removal() -> None:
    x = np.array([[5.0, 4.0, 3.0, 2.0, 1.0, 0.5, -1.0], [5.0, 4.0, 3.0, 2.0, 1.0, 0.25, -2.0]])
    series, coins = m.literal_removal(x)
    assert coins.tolist() == [0, 1, 2, 3, 4]
    assert series.tolist() == [-0.5, -1.75]


def test_08_cross_fitted_over_three_quarters() -> None:
    # 2023-03-30 to 2023-07-02: two days of Q1 (cut short, number 1), 91 of Q2 (number 2), two of Q3 (number 3).
    start = int(np.datetime64("2023-03-30", "D").astype(np.int64))
    days = (start + np.arange(95)) * DAY
    odd = np.zeros(95, dtype=bool)
    odd[:2] = True
    odd[-2:] = True
    x = np.zeros((95, 8))
    x[np.ix_(odd, range(5))] = 1.0
    x[np.ix_(~odd, range(3, 8))] = 2.0
    series, (from_odd, from_even) = m.cross_fitted_removal(x, days)
    assert from_odd.tolist() == [0, 1, 2, 3, 4]
    assert from_even.tolist() == [3, 4, 5, 6, 7]
    # Even days lose coins 0 to 4: coins 5, 6, 7 remain at 2 each. Odd days lose 3 to 7: coins 0, 1, 2 remain at 1.
    assert series.tolist() == np.where(odd, 3.0, 6.0).tolist()


# 9 and 10. The even book


def test_09_the_even_book() -> None:
    rng = np.random.default_rng(50_004)
    x = rng.normal(size=(6, 4))
    abs_weight = rng.uniform(0.1, 1.0, size=(6, 4))
    abs_weight[:, 3] = 0.0  # no weight on any day, yet x is not zero
    assert x[:, 3].any()
    even, e_i, e = m.even_book(x, abs_weight)
    assert abs(even.sum() - x.sum()) < 1e-12
    np.testing.assert_allclose(even.sum(axis=0)[:3] / abs_weight.sum(axis=0)[:3], e, rtol=0.0, atol=1e-12)
    assert e == pytest.approx(x.sum(axis=0)[:3].sum() / abs_weight.sum(axis=0)[:3].sum(), abs=1e-12)
    assert math.isnan(e_i[3])
    np.testing.assert_array_equal(even[:, 3], x[:, 3])


def test_10_p_even_against_a_plain_loop() -> None:
    rng = np.random.default_rng(50_005)
    x = rng.normal(0.01, 1.0, size=(30, 9))
    abs_weight = rng.uniform(0.1, 1.0, size=(30, 9))
    indices = np.random.default_rng(50_006).integers(0, 30, size=(50, 30))
    even = m.even_book(x, abs_weight)[0]
    observed = sum(sorted(x.sum(axis=0))[-5:])
    count = 0
    for draw in indices:
        sums = np.zeros(9)
        for day in draw:
            sums += even[day]
        count += sum(sorted(sums)[-5:]) >= observed
    got = m.p_even(x, abs_weight, indices)
    assert got == (1 + count) / 51
    assert 1 / 51 <= got <= 1.0


# 11. The outcome

BASE = {"mean_net": 1.0, "mean_cross": 1.0, "tested_sharpe": 1.0, "p_even": 0.05, "mean_literal": 1.0}


@pytest.mark.parametrize(
    ("changes", "verdict", "fired"),
    [
        ({}, "HOLDS UP", []),
        ({"mean_net": 0.0, "mean_cross": 0.0}, "ENDS", ["net-not-above-zero"]),
        ({"mean_net": 1e-12, "mean_cross": 1e-12}, "HOLDS UP", []),
        ({"mean_cross": 0.5}, "HOLDS UP", []),
        ({"mean_cross": 0.4999999}, "ENDS", ["cross-fitted-below-half"]),
        ({"tested_sharpe": 0.4999999}, "ENDS", ["tested-below-0.50"]),
        ({"tested_sharpe": 0.5}, "IN BETWEEN", ["tested-below-1.00"]),
        ({"tested_sharpe": 0.9999999}, "IN BETWEEN", ["tested-below-1.00"]),
        ({"p_even": 0.0499999}, "IN BETWEEN", ["p-even-below-0.05"]),
        ({"mean_literal": 0.0}, "IN BETWEEN", ["literal-not-above-zero"]),
        ({"mean_literal": 1e-12}, "HOLDS UP", []),
    ],
)
def test_11_outcome(changes: dict[str, float], verdict: str, fired: list[str]) -> None:
    assert m.outcome(**{**BASE, **changes}) == (verdict, fired)


def test_11_outcome_refuses_a_figure_that_is_not_finite() -> None:
    for name in BASE:
        for value in (math.nan, math.inf, -math.inf):
            with pytest.raises(m.NotReadable):
                m.outcome(**{**BASE, name: value})


# 12 and 13. The series


def test_12_the_contributions_add_up(world: World) -> None:
    figures = analyse(world)
    cells = m.load_inputs(world.folder, world.panel)

    def mean(column: str) -> np.ndarray:
        return np.mean([cell.daily[column][figures.first - cell.start :] for cell in cells], axis=0)

    netted_day = figures.netted_cost.sum(axis=1)
    np.testing.assert_allclose(
        figures.x.sum(axis=1), mean("gross") - netted_day - mean("funding"), rtol=0.0, atol=1e-12
    )
    np.testing.assert_allclose(figures.tested, mean("testedNet") + mean("cost") - netted_day, rtol=0.0, atol=1e-12)
    assert (netted_day <= mean("cost") + 1e-12).all()


def _numbers(value: Any) -> list[float]:
    if isinstance(value, dict):
        return [number for item in value.values() for number in _numbers(item)]
    if isinstance(value, (list, tuple)):
        return [number for item in value for number in _numbers(item)]
    if isinstance(value, float):
        return [value]
    return []


def test_13_twins_in_lag_order_and_only_after_the_removal(world: World) -> None:
    figures = analyse(world)
    first = figures.first
    r = np.where(np.isfinite(world.R), world.R, 0.0)
    shown = _numbers(dict(figures.report))
    for gross, net in figures.series.values():
        shown += [float(gross.sum()), float(net.sum())]
    text = "\n".join(m._sections(figures.report))
    for j in range(3):
        books = [twins[j] for twins in world.twins]
        gross = np.mean([b.W * r for b in books], axis=0)[first:]
        x = gross - np.mean([xs2._funding_dense(world.base, b.W) for b in books], axis=0)[first:]
        coins = np.argsort(-x.sum(axis=0), kind="stable")[:5]
        after = x.copy()
        after[:, coins] = 0.0
        np.testing.assert_allclose(figures.series[m.RECORD_IDS[4 + j]][1], after.sum(axis=1), rtol=0.0, atol=1e-12)
        daily = x.sum(axis=1)
        before = (
            float(daily.sum()),
            float(daily.mean() * 365),
            float(daily.mean() / daily.std(ddof=1) * math.sqrt(365)),
            float(gross.sum()),
        )
        for value in before:
            assert not any(math.isclose(value, other, rel_tol=1e-9, abs_tol=0.0) for other in shown)
            assert f"{value:.6g}" not in text


# 14 to 16. Through the runner


@dataclass(frozen=True)
class Study:
    config: dict[str, Any]
    out: Path
    revision: Path

    def run(self) -> runner.RunRecord:
        return runner.run_study(m, STUDY, self.config, self.out, revision_file=self.revision, now=lambda: NOW)


def _study(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: Path | None = None) -> Study:
    datasets, hashes = [], {}
    for name, kind in (("um-1d", "sums"), ("um-funding", "sums"), ("x1-classes", "file")):
        path = tmp_path / name
        if kind == "sums":
            path.mkdir()
            content = path / "SHA256SUMS"
        else:
            content = path
        content.write_text(f"made up {name}\n", encoding="utf-8")
        hashes[name] = hashlib.sha256(content.read_bytes()).hexdigest()
        datasets.append({"id": name, "path": str(path), "kind": kind})
    monkeypatch.setattr(m, "DATASET_HASHES", hashes)
    monkeypatch.setattr(xs2, "load_flow", lambda paths: SimpleNamespace(panel=world.panel))
    bound = SimpleNamespace(module="xs2", run_dir=folder or world.folder, artifacts=tuple(m.XS2_HASHES.items()))
    monkeypatch.setattr(k1_components, "bind_run", lambda root, module, run_id: bound)
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    config = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": m.BOOT_SEED,
        "datasets": datasets,
    }
    return Study(config, tmp_path / "out", revision)


def test_14_a_run_end_to_end(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    study = _study(world, tmp_path, monkeypatch)
    record = study.run()
    assert [row["recordId"] for row in record.rows] == list(m.RECORD_IDS)
    for position, row in enumerate(record.rows):
        assert (row["status"], row["kind"], row["configurations"]) == ("ok", "control", 1)
        assert "kind is control because no p value is declared" in row["notes"]
        assert "charged like a trial" in row["notes"] and "a finding of the study" in row["notes"]
        years = row["figures"][0]["years"]
        assert [y["year"] for y in years] == [2023]
        assert (years[0]["gross"] is None) == (position > 0) == (years[0]["net"] is None)
    charge = runlog.ledger_count(study.out, "2026-12")
    assert (charge.configurations, charge.control_configurations) == (7, 7)
    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    heads = (
        "## Outcome: ",
        "## Limits",
        "## Lines",
        "## Cost",
        "## Best five",
        "## Bitcoin and Ether",
        "## Over time",
        "## Charged cost",
        "## Span J",
    )
    places = [report.index(head) for head in heads]
    assert places == sorted(places)
    assert "e is taken over the coins with a positive sum of absolute weight on J" in report
    payload = json.loads((record.run_dir / "tf1.json").read_text(encoding="utf-8"))
    assert payload["outcome"] in ("ENDS", "HOLDS UP", "IN BETWEEN")
    assert payload["span"] == {"first": "2023-04-10", "last": "2023-09-17", "days": 161}
    even = payload["evenBook"]
    assert set(even) == {"reading", "coinsWithoutWeightWithX", "sumOfTheirX"}
    if even["coinsWithoutWeightWithX"] == 0:
        assert "both readings of e give the same figure" in report


def test_15_a_corrupted_file(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _copy(world, tmp_path)
    day = int(world.panel.days[120])
    _edit(folder / "weights.parquet", (m.CELL_IDS[0], "cell"), _add("weight", day, DIE1, 0.01))
    study = _study(world, tmp_path, monkeypatch, folder)
    with pytest.raises(m.NotReadable):
        study.run()
    rows, bad = runlog.read_jsonl(study.out / runlog.RUNS_FILE)
    assert bad == 0 and len(rows) == 7
    for row in rows:
        assert row["status"] == "failed" and row["figures"] == []
        assert row["error"].startswith("NotReadable: NOT READABLE")  # the runner puts the class name first
    assert runlog.ledger_count(study.out, "2026-12").configurations == 7
    run_dir = study.out / "runs" / STUDY / rows[0]["runId"]
    assert list(run_dir.iterdir()) == []


@pytest.mark.parametrize(
    "case",
    ["extra-key", "no-holdout", "no-lockbox", "seed", "two-datasets", "four-datasets", "fingerprint", "artifact"],
)
def test_16_plan_refuses_before_the_intent_line(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    study = _study(world, tmp_path, monkeypatch)
    config = study.config
    expected: type[Exception] = m.ConfigError
    if case == "extra-key":
        config["workers"] = 1
    elif case == "no-holdout":
        config["include_holdout_a"] = False
    elif case == "no-lockbox":
        config["include_lockbox"] = False
    elif case == "seed":
        config["seed"] += 100
    elif case == "two-datasets":
        config["datasets"] = config["datasets"][:2]
    elif case == "four-datasets":
        config["datasets"].append({**config["datasets"][2], "id": "one-more"})
    elif case == "fingerprint":
        monkeypatch.setattr(m, "DATASET_HASHES", {**m.DATASET_HASHES, "um-1d": "0" * 64})
    else:
        expected = k1_components.ComponentError
        wrong = {**m.XS2_HASHES, "weights.parquet": "0" * 64}
        bound = SimpleNamespace(module="xs2", run_dir=world.folder, artifacts=tuple(wrong.items()))
        monkeypatch.setattr(k1_components, "bind_run", lambda root, module, run_id: bound)
    with pytest.raises(expected):
        study.run()
    assert not (study.out / runlog.INTENTS_FILE).exists()
    assert not (study.out / runlog.RUNS_FILE).exists()


# 17. Look-ahead


def test_17_the_look_ahead_case() -> None:
    (case,) = m.causal_cases()
    causality.check_causal(case, seed=50_008)
    ahead = causality.CausalCase("ahead", lambda frame: m._causal_build(frame).shift(-1).fillna(0.0), case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(ahead, seed=50_008)


# 18. The synthetic command


def test_18_the_truths() -> None:
    mu = 1.3 / math.sqrt(365) * 0.01
    for truth in m.TRUTHS:
        means = m.synthetic_means(truth)
        assert means.shape == (1570, 30)
        assert means.sum() == pytest.approx(mu * 1570, rel=1e-12)
    assert m.synthetic_means("five-half")[:, :5].sum() == pytest.approx(mu * 1570 / 2, rel=1e-12)
    assert not m.synthetic_means("five-all")[:, 5:].any()
    episode = m.synthetic_means("one-episode")
    assert episode[:, 0].sum() == pytest.approx(mu * 1570 / 2, rel=1e-12)
    # 2020-09-14 to 2022-02-01: 109 days of 2020, 365 of 2021 and 31 of January.
    assert np.flatnonzero(episode[:, 0]).tolist() == list(range(505, 535))
    quarter = m.synthetic_means("one-quarter")
    assert np.flatnonzero(quarter.any(axis=1)).tolist() == list(range(474, 564))
    assert np.flatnonzero(quarter.any(axis=0)).tolist() == list(range(10))


def test_18_the_command(tmp_path: Path) -> None:
    def args(books: int, out: Path) -> list[str]:
        return ["--synthetic", "--books", str(books), "--out", str(out)]

    first, second = tmp_path / "a", tmp_path / "b"
    assert m.main(args(99, first)) == 2
    assert not first.exists()
    assert m.main(args(100, first)) == 0
    payload = json.loads((first / "tf1-synthetic.json").read_text(encoding="utf-8"))
    assert (payload["books"], payload["draws"], payload["seed"]) == (100, TEST_DRAWS, TEST_SYNTH_SEED)
    assert list(payload["truths"]) == ["even", "five-half", "five-all", "one-episode", "one-quarter"]
    columns = {
        "crossEnds",
        "crossEndsForced",
        "pEvenBelow",
        "neitherFires",
        "literalNotAboveZero",
        "allThreePass",
    }
    for truth, rates in payload["truths"].items():
        assert set(rates) == columns
        for name, row in rates.items():
            if name == "crossEndsForced" and truth not in ("five-half", "five-all"):
                assert row is None
                continue
            assert 0.0 <= row["rate"] <= 1.0
            assert row["se"] == pytest.approx(math.sqrt(row["rate"] * (1 - row["rate"]) / 100))
    assert "all three pass" in (first / "tf1-synthetic.md").read_text(encoding="utf-8")
    assert m.main(args(100, first)) == 2  # the output files exist
    assert m.main(args(100, second)) == 0
    for name in ("tf1-synthetic.json", "tf1-synthetic.md"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


# 19. The sealed span


@pytest.mark.parametrize(
    ("file", "key"),
    [
        ("daily.parquet", (m.CELL_IDS[0],)),
        ("weights.parquet", (m.CELL_IDS[0], "cell")),
        ("funding.parquet", (m.CELL_IDS[0], "cell")),
    ],
)
def test_19_no_sealed_day_is_accepted(world: World, tmp_path: Path, file: str, key: tuple[str, ...]) -> None:
    folder = _copy(world, tmp_path)

    def sealed(columns: dict[str, np.ndarray]) -> None:
        columns["day"][-1] = EXPLORE_END_MS

    _edit(folder / file, key, sealed)
    with pytest.raises(m.NotReadable, match="at or after 2025-01-01"):
        m.load_inputs(folder, world.panel)


# 20. Import and seeds


def test_20_imports_first_and_holds_two_seeds() -> None:
    done = subprocess.run(
        [sys.executable, "-c", f"import {STUDY}"],
        cwd=Path(m.__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]
    source = Path(m.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r"\b2027\d{4}\b", source)) == {"20270311", "20270312"}
    assert re.findall(r"\b50_?\d{3}\b", source) == []


# 21 to 25. The figures of the report, the bound run, a tie, the rates and the shares


def test_21_the_report_is_computed_from_the_right_series(world: World) -> None:
    figures = analyse(world)
    report, x, first = figures.report, figures.x, figures.first
    cells = m.load_inputs(world.folder, world.panel)
    symbols = list(world.panel.symbols)
    # J holds two quarters: 2023Q2 (number 1) and 2023Q3 (number 2).
    odd = world.panel.days[first:] < int(np.datetime64("2023-07-01", "D").astype(np.int64)) * DAY

    def near(value: Any) -> Any:
        return pytest.approx(value, rel=1e-9, abs=1e-11)

    def annual(values: np.ndarray) -> float:
        return float(values.mean() * 365)

    def sharpe(values: np.ndarray) -> float:
        return float(values.mean() / values.std(ddof=1) * math.sqrt(365))

    def mean(column: str) -> np.ndarray:
        return np.mean([cell.daily[column][first - cell.start :] for cell in cells], axis=0)

    def top(part: np.ndarray) -> list[int]:
        sums = part.sum(axis=0)
        return sorted(range(N), key=lambda i: (-sums[i], i))[:5]

    def drop(coins: list[int]) -> np.ndarray:
        return np.delete(x, coins, axis=1).sum(axis=1)

    net, total = x.sum(axis=1), float(x.sum())
    best, from_odd, from_even = top(x), top(x[odd]), top(x[~odd])
    literal = drop(best)
    cross = np.where(odd, drop(from_even), drop(from_odd))
    pair = [symbols.index("BTCUSDT"), symbols.index("ETHUSDT")]
    netted_day = figures.netted_cost.sum(axis=1)
    tested = mean("testedNet") + mean("cost") - netted_day
    weight = np.abs(sum(own.W for own in world.own) / 5.0)[first:]
    rng = np.random.default_rng(TEST_BOOT_SEED)
    p = m.p_even(x, weight, book.bootstrap_indices(T - first, TEST_DRAWS, rng, mean_block=10.0))

    for key, series in zip(m.RECORD_IDS[:4], (net, literal, cross, drop(pair)), strict=True):
        np.testing.assert_allclose(figures.series[key][1], series, rtol=0.0, atol=1e-12)
        assert report["records"][key]["annualMeanNet"] == near(annual(series))
        assert report["records"][key]["annualNetSharpe"] == near(sharpe(series))
    assert report["records"][m.RECORD_IDS[0]]["testedSharpe"] == near(sharpe(tested))

    values = [annual(net), annual(cross), sharpe(tested), p, annual(literal), sharpe(tested)]
    assert [row["value"] for row in report["lines"]] == near(values)
    assert [row["limit"] for row in report["lines"]] == near([0.0, 0.5 * annual(net), 0.5, 0.05, 0.0, 1.0])
    ends = [net.mean() <= 0.0, cross.mean() < 0.5 * net.mean(), sharpe(tested) < 0.5]
    held = [p >= 0.05, literal.mean() > 0.0, sharpe(tested) >= 1.0]
    states = ["fired" if hit else "not fired" for hit in ends] + ["met" if ok else "failed" for ok in held]
    assert [row["state"] for row in report["lines"]] == states
    judged = m.outcome(float(net.mean()), float(cross.mean()), sharpe(tested), p, float(literal.mean()))
    assert (report["outcome"], report["outcomeLines"]) == judged

    charged = mean("cost")
    assert report["cost"]["chargedPerYear"] == near(annual(charged))
    assert report["cost"]["nettedPerYear"] == near(annual(netted_day))
    assert report["cost"]["savingPercent"] == near(100.0 * (1.0 - annual(netted_day) / annual(charged)))
    assert report["chargedRule"]["annualNetSharpe"] == near(sharpe(mean("net")))
    assert [row["symbol"] for row in report["bestFive"]["coins"]] == [symbols[i] for i in best]
    assert report["bestFive"]["sum"] == near(float(x[:, best].sum()))
    assert report["crossFitted"]["removedInEvenQuarters"] == [symbols[i] for i in from_odd]
    assert report["crossFitted"]["removedInOddQuarters"] == [symbols[i] for i in from_even]
    both = report["btcEth"]["both"]
    assert both["sum"] == near(float(x[:, pair].sum()))
    if total > 0.0:
        assert both["share"] == near(float(x[:, pair].sum()) / total)
    else:
        assert both["share"] is None
    (year,) = report["byYear"]
    assert (year["year"], year["days"]) == (2023, T - first)
    assert year["net"] == near(total)
    better = "2023Q2" if net[odd].sum() >= net[~odd].sum() else "2023Q3"
    assert report["bestQuarter"]["quarter"] == better


def test_22_the_study_binds_the_named_run_of_the_out_root(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study = _study(world, tmp_path, monkeypatch)
    bound = SimpleNamespace(module="xs2", run_dir=world.folder, artifacts=tuple(m.XS2_HASHES.items()))
    asked = []

    def bind(root: Path, module: str, run_id: str) -> SimpleNamespace:
        asked.append((Path(root), module, run_id))
        return bound

    monkeypatch.setattr(k1_components, "bind_run", bind)
    study.run()
    assert asked == [(study.out, "xs2", "20261207T201235Z-eb1e978f")] * 2  # once in plan, once in run


def test_23_a_draw_equal_to_the_rule_counts() -> None:
    # Every coin earns the same per weight, so the even book is x and every draw has the best five of x exactly.
    x = np.ones((20, 7))
    indices = np.random.default_rng(50_007).integers(0, 20, size=(50, 20))
    assert m.p_even(x, np.ones((20, 7)), indices) == 1.0


def test_24_the_rates_count_what_their_names_say() -> None:
    books = 20
    rates = m._synthetic_rates(books)
    days = (int(np.datetime64("2020-09-14", "D").astype(np.int64)) + np.arange(1570)) * DAY
    weight = np.full((1570, 30), 1.0 / 30)
    rng = np.random.default_rng([TEST_SYNTH_SEED, 99])
    indices = book.bootstrap_indices_fast(1570, TEST_DRAWS, rng, mean_block=10.0)
    for t, truth in enumerate(("even", "five-half", "five-all", "one-episode", "one-quarter")):
        hits = dict.fromkeys(rates[truth], 0)
        for b in range(books):
            noise = np.random.default_rng([TEST_SYNTH_SEED, t, b]).normal(0.0, 0.01 / math.sqrt(30), (1570, 30))
            x = m.synthetic_means(truth) + noise
            half = 0.5 * float(x.sum(axis=1).mean())
            cross = bool(m.cross_fitted_removal(x, days)[0].mean() < half)
            low = m.p_even(x, weight, indices) < 0.05
            literal = bool(m.literal_removal(x)[0].mean() <= 0.0)
            hits["crossEnds"] += cross
            hits["crossEndsForced"] += bool(x[:, 5:].sum(axis=1).mean() < half)
            hits["pEvenBelow"] += low
            hits["neitherFires"] += not (cross or low)
            hits["literalNotAboveZero"] += literal
            hits["allThreePass"] += not (cross or low or literal)
        for name, row in rates[truth].items():
            if name == "crossEndsForced" and truth not in ("five-half", "five-all"):
                assert row is None
            else:
                assert row["rate"] == hits[name] / books


def test_25_a_share_needs_a_total_above_zero() -> None:
    assert m._share(1.0, 4.0) == 0.25
    assert m._share(1.0, 0.0) is None and m._share(-1.0, -2.0) is None
    assert m._fmt(None) == "n/a"
