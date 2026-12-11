"""Tests for sandbox.checks.real_data_replay: the replay of orders at cut instants (build brief 35, Part B).

SANDBOX, exploration, no claim. Every array, frame and pull tree here is synthetic and lives in memory or under
`tmp_path`. No real pull, export or data folder is read, and no test asserts any count of the real data. Random
generators use `default_rng([35_000, i])` with `i >= 1`. Frames come from `x1_cells.causal_frame(..., seed=35_0xx)` and
`t1_time_series.walk_frame(35_111, n)`, and no seed of a study, a calibration or a scan is used. This is not a trial.

A test may call the three private `_cell_books` of the cell modules and `x1_cells._panel_and_funding` (ruling L28).
The module under test calls no private name of another module.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
import stat
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import (
    EXPLORE_END_MS,
    book,
    c1m_cells,
    c1m_declaration,
    c1m_features,
    pulls,
    t1_cells,
    t1_declaration,
    x1_cells,
    xs2_cells,
    xs2_declaration,
    xs2_features,
)
from sandbox.checks import real_data_replay as rep
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES
from sandbox.studies import t1_time_series
from sandbox.x1_universe import REQUIRED_COINS, UniverseData, universe_from_frames

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
D0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
HEX_A = "a" * 64
HEX_B = "b" * 64
CELL0 = book.Cell("ret", 3, 0, "mom", 7, 30, "q5", 0)
DAY_KINDS = ("rank", "score", "target", "held", "traded", "exits", "tradedEdge", "tradedEdgeUnexplained")


# ---------------------------------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------------------------------


def frames_from_panel(panel: book.Panel, seed_index: int) -> dict[str, pd.DataFrame]:
    """One daily frame per coin of a panel, a row on each day that has a bar, with a taker-buy volume column."""
    bar = book.has_bar(panel)
    out: dict[str, pd.DataFrame] = {}
    for j, symbol in enumerate(panel.symbols):
        rows = np.flatnonzero(bar[:, j])
        rng = np.random.default_rng([35_000, seed_index + j])
        volume = panel.volume[rows, j]
        out[symbol] = pd.DataFrame(
            {
                "openTime": panel.days[rows].astype(np.int64),
                "open": panel.open[rows, j],
                "high": panel.high[rows, j],
                "low": panel.low[rows, j],
                "close": panel.close[rows, j],
                "volume": volume,
                "quoteVolume": panel.quote_volume[rows, j],
                "trades": np.full(len(rows), 100.0),
                "takerBuyVolume": volume * (0.3 + 0.4 * rng.random(len(rows))),
            }
        )
    return out


def make_world(
    seed: int, n_days: int = 120, n_coins: int = 14, drop: tuple[str, int] | None = None
) -> tuple[UniverseData, dict[str, pd.DataFrame]]:
    """A synthetic universe with no hole, or with the bar of the symbol `drop[0]` on day `drop[1]` removed.

    The removed day also loses that coin's funding rows, so no settlement lies on a day without a bar.
    """
    frame = x1_cells.causal_frame(n_days=n_days, n_coins=n_coins, n_partial=0, n_gaps=0, seed=seed)
    panel, funding = x1_cells._panel_and_funding(frame)
    bars = frames_from_panel(panel, 10)
    if drop is not None:
        symbol, day = drop
        gone = int(panel.days[day])
        bars[symbol] = bars[symbol][bars[symbol]["openTime"] != gone].reset_index(drop=True)
        times = funding[symbol]["time"].to_numpy(dtype=np.int64)
        funding[symbol] = funding[symbol][(times < gone) | (times >= gone + DAY_MS)].reset_index(drop=True)
    universe = universe_from_frames(bars, funding, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    return universe, bars


def held_coin_at(seed: int, row: int, free: bool = False) -> str:
    """The symbol of a coin of the world that the cell holds (or, with `free`, does not hold) at the given row."""
    universe, _bars = make_world(seed)
    prep = x1_cells.prepare(universe)
    orders = rep.day_orders(prep, prep.score("ret", 3, 0), CELL0, H=7, U=30, weights="q5", delay=0)
    found = np.flatnonzero((orders.held[row] == 0.0) if free else (orders.held[row] != 0.0))
    assert len(found) >= 1
    return universe.panel.symbols[int(found[0])]


def silent(_line: str) -> None:
    return None


def run_x1(
    universe: UniverseData,
    bars: dict[str, pd.DataFrame],
    cut_rows: tuple[int, ...],
    cells: tuple[book.Cell, ...] = (CELL0,),
) -> list[rep.ReplayRow]:
    """Replay the given X1 cells at the cuts that open on the given panel rows."""
    days = universe.panel.days
    cuts = tuple(rep.Cut("mid", int(days[k])) for k in cut_rows)
    return rep.replay_x1(universe, bars, cuts, specs=rep.x1_specs(cells), progress=silent)


def differ_of(rows: list[rep.ReplayRow], kind: str, cell: str | None = None) -> int:
    return sum(r.differ for r in rows if r.kind == kind and (cell is None or r.cell == cell))


def source_tree() -> ast.Module:
    return ast.parse(Path(rep.__file__).read_text(encoding="utf-8"))


def identifier_names(tree: ast.AST) -> set[str]:
    """Every identifier of a tree: names, attributes, keyword and argument names, definitions and import aliases."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.name.split(".")[-1])
            if node.asname:
                names.add(node.asname)
    return names


def kline_row(t_ms: int, close: float, volume: float) -> str:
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


def month_of(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms / 1000.0, UTC).strftime("%Y-%m")


def write_pulls(pulls_dir: Path, symbols: list[str], n_days: int) -> None:
    """A `um-1d` and a `um-funding` pull of `n_days` days from 2024-01-01, one monthly file per symbol and month."""
    rows, zips = [], {}
    for i, symbol in enumerate(symbols):
        by_month: dict[str, list[str]] = {}
        for d in range(n_days):
            t = D0 + d * DAY_MS
            by_month.setdefault(month_of(t), []).append(
                kline_row(t, 10.0 + i + 0.05 * d + 0.3 * np.sin(d + i), 100.0 + i)
            )
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/klines/{symbol}/1d/{symbol}-1d-{month}.zip"
            rows.append({"key": key, "symbol": symbol, "period": month})
            zips[key] = "\n".join(lines)
    write_pull(pulls_dir / "um-1d", "um-1d", symbols, rows, zips)
    f_rows, f_zips = [], {}
    for symbol in symbols:
        by_month = {}
        for k in range(3 * n_days + 1):
            t = D0 + k * 8 * HOUR_MS
            by_month.setdefault(month_of(t), []).append(f"{t},8,0.0001")
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            f_rows.append({"key": key, "symbol": symbol, "period": month})
            f_zips[key] = "calc_time,funding_interval_hours,last_funding_rate\n" + "\n".join(lines)
    write_pull(pulls_dir / "um-funding", "um-funding", symbols, f_rows, f_zips)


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


def make_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The pulls folder, the export folder and the classes file, in a folder of their own beside every output case."""
    pulls_dir = tmp_path / "inputs" / "pulls"
    export_dir = tmp_path / "inputs" / "export"
    pulls_dir.mkdir(parents=True)
    export_dir.mkdir(parents=True)
    classes = tmp_path / "inputs" / "classes.json"
    classes.write_text("{}", encoding="utf-8")
    return pulls_dir, export_dir, classes


def command(out: Path, pulls_dir: Path, export_dir: Path, classes: Path, path: str = "x1") -> list[str]:
    return [
        "replay",
        "--pulls",
        str(pulls_dir),
        "--export",
        str(export_dir),
        "--classes",
        str(classes),
        "--out",
        str(out),
        "--path",
        path,
    ]


def patch_world(
    monkeypatch: pytest.MonkeyPatch, universe: UniverseData, bars: dict[str, pd.DataFrame], cut_rows: tuple[int, ...]
) -> None:
    """Replace the reader by a synthetic world, the cut list by the given rows and the X1 cell list by `CELL0`."""
    monkeypatch.setattr(rep, "load_day_inputs", lambda _p, _c: rep.DayInputs(universe, bars))
    days = universe.panel.days
    monkeypatch.setattr(rep, "ALL_CUTS", tuple(rep.Cut("mid", int(days[k])) for k in cut_rows))
    monkeypatch.setattr(rep, "x1_cell_list", lambda: (CELL0,))


# ---------------------------------------------------------------------------------------------------------------------
# 1 to 5, 7c: the pure helpers
# ---------------------------------------------------------------------------------------------------------------------


def test_the_cuts_are_the_thirty_two_instants_and_before_the_end() -> None:
    quarters, mids = rep.quarter_cuts(), rep.mid_cuts()
    assert len(quarters) == 16
    assert len(mids) == 16

    def when(ms: int) -> datetime:
        return datetime.fromtimestamp(ms / 1000.0, UTC)

    assert when(quarters[0]) == datetime(2021, 1, 1, tzinfo=UTC)
    assert when(quarters[-1]) == datetime(2024, 10, 1, tzinfo=UTC)
    assert all(when(ms).day == 1 and ms % DAY_MS == 0 for ms in quarters)
    assert when(mids[0]) == datetime(2021, 2, 17, tzinfo=UTC)
    assert when(mids[-1]) == datetime(2024, 11, 17, tzinfo=UTC)
    assert all(when(ms).day != 1 and ms % DAY_MS == 0 for ms in mids)
    every = (*quarters, *mids)
    assert len(set(every)) == 32
    assert all(ms < EXPLORE_END_MS for ms in every)
    assert [c.ms for c in rep.ALL_CUTS] == list(every)


def test_cut_day_frames_keeps_rows_closing_by_the_cut_and_refuses_a_late_cut() -> None:
    frame = pd.DataFrame({"openTime": D0 + np.arange(10, dtype=np.int64) * DAY_MS, "open": np.arange(10.0)})
    kept = rep.cut_day_frames({"AAA": frame}, D0 + 5 * DAY_MS)["AAA"]
    assert len(kept) == 5
    assert int(kept["openTime"].iloc[-1]) == D0 + 4 * DAY_MS
    assert list(kept.index) == [0, 1, 2, 3, 4]
    assert len(rep.cut_day_frames({"AAA": frame}, D0 + 5 * DAY_MS + 1)["AAA"]) == 5
    assert len(rep.cut_day_frames({"AAA": frame}, D0 + 5 * DAY_MS - 1)["AAA"]) == 4
    assert len(rep.cut_day_frames({"AAA": frame}, D0)["AAA"]) == 0
    for bad in (EXPLORE_END_MS, EXPLORE_END_MS + DAY_MS, 0, -5, True):
        with pytest.raises(rep.ReplayError):
            rep.cut_day_frames({"AAA": frame}, bad)
    # funding is kept by the hour a settlement is assigned to: 20 minutes before the cut rounds up to the cut.
    cut = D0 + 5 * DAY_MS
    funding = pd.DataFrame({"time": [cut - 40 * 60_000, cut - 20 * 60_000, cut], "rate": [0.1, 0.1, 0.1]})
    assert len(rep.cut_funding_frames({"AAA": funding}, cut)["AAA"]) == 1
    metrics = pd.DataFrame({"time": [cut - 300_000, cut]})
    assert len(rep.cut_time_frames({"AAA": metrics}, cut)["AAA"]) == 1


def test_largest_hole_from_bar_times_only() -> None:
    step = DAY_MS
    two_holes = np.array([0, 1, 2, 6, 7, 13]) * step
    assert rep.largest_hole(two_holes, step) == (4, 5, 5)
    tie = np.array([0, 1, 5, 6, 10]) * step
    assert rep.largest_hole(tie, step) == (1, 2, 3)
    assert rep.largest_hole(np.arange(6) * step, step) is None
    assert rep.largest_hole(np.array([5]) * step, step) is None
    with pytest.raises(rep.ReplayError):
        rep.largest_hole(np.array([0, 3, 3]) * step, step)
    # the function takes open times and a step and nothing else: no price can reach it.
    import inspect

    assert list(inspect.signature(rep.largest_hole).parameters) == ["open_times", "step"]


def test_day_hole_cuts_take_the_five_longest_inside_holes_ties_by_symbol() -> None:
    hole = {"AAA": (2, 3), "BBB": (4, 5), "CCC": (7, 3), "DDD": (8, 1), "EEE": (10, 2), "FFF": (12, 4), "GGG": (20, 3)}
    frames = {}
    for symbol, (start, length) in hole.items():
        days = np.array([d for d in range(30) if not start <= d < start + length], dtype=np.int64)
        frames[symbol] = pd.DataFrame(
            {
                "openTime": D0 + days * DAY_MS,
                "open": np.full(len(days), 10.0),
                "high": np.full(len(days), 11.0),
                "low": np.full(len(days), 9.0),
                "close": np.full(len(days), 10.5),
                "volume": np.full(len(days), 100.0),
                "quoteVolume": np.full(len(days), 1050.0),
            }
        )
    cuts = rep.day_hole_cuts(book.panel_from_frames(frames))
    # BBB (5), FFF (4), then the holes of 3 by symbol: AAA, CCC, GGG. DDD and EEE are left out. A cut is the close of
    # the last bar before the hole and the close of the first bar after it.
    expected = []
    for start, length in (hole["BBB"], hole["FFF"], hole["AAA"], hole["CCC"], hole["GGG"]):
        expected.append(rep.Cut("before_hole", D0 + start * DAY_MS))
        expected.append(rep.Cut("after_hole", D0 + (start + length + 1) * DAY_MS))
    assert list(cuts) == expected


def test_compare_prefix_counts_orders_and_names_the_first_difference() -> None:
    rng = np.random.default_rng([35_000, 1])
    full = rng.normal(size=(5, 3))
    cut = full.copy()
    cut[2, 1] += 1.0
    days = np.arange(5)
    tally = rep.compare_prefix(
        full,
        cut,
        ("AAA", "BBB", "CCC"),
        ("AAA", "BBB", "CCC"),
        5,
        path="x1",
        cell="c",
        cut_kind="mid",
        kind="score",
        days=days,
    )
    assert tally.compared == 15
    assert tally.differ == 1
    assert tally.first == rep.Diff("x1", "c", "mid", "score", 2, "BBB")
    assert tally.max_depth == 2
    assert all(isinstance(v, int | str) for v in (tally.first.day, tally.first.symbol))
    # NaN equals NaN, and a cut that has fewer rows than the full matrix compares only the rows asked for.
    nan_full = np.full((6, 2), np.nan)
    same = rep.compare_prefix(
        nan_full, nan_full[:4], ("AAA", "BBB"), ("AAA", "BBB"), 4, path="x1", cell="c", cut_kind="mid", kind="rank",
        days=np.arange(6),
    )  # fmt: skip
    assert (same.compared, same.differ, same.first, same.max_depth) == (8, 0, None, None)


def test_compare_prefix_checks_the_columns_the_cut_lacks() -> None:
    days = np.arange(5)
    full = np.zeros((5, 4))
    full[1:4, 3] = 0.25
    common = {"path": "x1", "cell": "c", "cut_kind": "mid", "kind": "held", "days": days}
    tally = rep.compare_prefix(full, full[:, :3], ("A", "B", "C", "D"), ("A", "B", "C"), 5, **common)
    assert tally.differ == 1
    assert tally.first is not None
    assert tally.first.symbol == "D"
    assert tally.first.day == 1
    assert tally.compared == 3 * 5 + 1
    for filler in (np.nan, 0.0):
        quiet = full.copy()
        quiet[:, 3] = filler
        assert rep.compare_prefix(quiet, quiet[:, :3], ("A", "B", "C", "D"), ("A", "B", "C"), 5, **common).differ == 0
    with pytest.raises(rep.ReplayError):
        rep.compare_prefix(full[:, :3], full, ("A", "B", "C"), ("A", "B", "C", "D"), 5, **common)
    # ordersNonZero counts the FULL frame's non-zero orders, and the first difference is the earliest of all rows.
    early = full.copy()
    early[0, 0] = 1.0
    both = rep.compare_prefix(early, np.zeros((5, 3)), ("A", "B", "C", "D"), ("A", "B", "C"), 5, **common)
    assert both.nonzero == 1
    assert both.differ == 2
    assert both.first is not None
    assert (both.first.day, both.first.symbol) == (0, "A")
    assert both.max_depth == 4


def test_max_depth_is_the_distance_from_the_last_compared_row(tmp_path: Path) -> None:
    days = np.arange(8)
    full = np.zeros((8, 2))
    common = {"path": "x1", "cell": "c", "cut_kind": "mid", "kind": "held", "days": days}

    def tally_of(rows_changed: tuple[int, ...]) -> rep.Tally:
        cut = full.copy()
        for r in rows_changed:
            cut[r, 0] = 1.0
        return rep.compare_prefix(full, cut, ("A", "B"), ("A", "B"), 8, **common)

    assert tally_of((7,)).max_depth == 0
    assert tally_of((7, 2)).max_depth == 5
    assert tally_of(()).max_depth is None
    acc = rep.Accumulator()
    acc.add("x1", "c", "mid", "held", tally_of((7, 2)))
    acc.add("x1", "c", "mid", "rank", tally_of(()))
    out = tmp_path / "out"
    rep.write_outputs(out, acc.rows(), rep.build_summary(acc.rows(), (), {}, {}))
    with (out / "replay_rows.csv").open(encoding="utf-8", newline="") as handle:
        records = {r["kind"]: r for r in csv.DictReader(handle)}
    assert records["held"]["maxDepth"] == "5"
    assert records["rank"]["maxDepth"] == ""
    assert records["rank"]["firstDiffDay"] == ""


def test_the_tally_and_accumulator_refuse_unknown_names_and_merge_counts() -> None:
    with pytest.raises(rep.ReplayError):
        rep.Cut("noon", 5)
    acc = rep.Accumulator()
    with pytest.raises(rep.ReplayError):
        acc.add("x9", "c", "mid", "held", rep.Tally())
    with pytest.raises(rep.ReplayError):
        acc.add("x1", "c", "weekly", "held", rep.Tally())
    with pytest.raises(rep.ReplayError):
        acc.add("x1", "c", "mid", "price", rep.Tally())
    a = rep.Tally(compared=4, differ=1, nonzero=2, max_depth=3, first=rep.Diff("x1", "c", "mid", "held", 7, "AAA"))
    b = rep.Tally(compared=6, differ=2, nonzero=1, max_depth=5, first=rep.Diff("x1", "c", "mid", "held", 2, "BBB"))
    a.merge(b)
    assert (a.compared, a.differ, a.nonzero, a.max_depth) == (10, 3, 3, 5)
    assert a.first is not None
    assert a.first.day == 7


# ---------------------------------------------------------------------------------------------------------------------
# 6 to 9: the day paths
# ---------------------------------------------------------------------------------------------------------------------


def test_a_day_book_replay_of_a_cell_with_no_hole_has_no_difference() -> None:
    universe, bars = make_world(35_006)
    rows = run_x1(universe, bars, (70, 100))
    expected = {book.cell_id(replace(CELL0, delay=d)) for d in (0, 1)}
    assert {r.cell for r in rows} == expected
    assert {r.kind for r in rows} == set(DAY_KINDS)
    for r in rows:
        assert r.differ == 0, (r.cell, r.kind)
    for kind in ("held", "traded"):
        for r in (x for x in rows if x.kind == kind):
            assert r.compared > 0
    assert all(r.nonzero >= 20 for r in rows if r.kind == "held")
    for cell in expected:
        assert sum(r.cuts for r in rows if r.cell == cell and r.kind == "held") == 2


def test_the_missing_bar_sale_shows_as_a_traded_edge_difference_at_a_cut_before_a_hole() -> None:
    """The documented signature of the known sale of the day book (see the Part C test of the book level).

    A coin that is held and has no bar on day 70 is sold at the close of day 69 in the full frame. A cut at the close of
    day 69 cannot see that the bar is missing, so its last row leaves the exit uncharged: `traded` differs at the edge
    row, under the kind `tradedEdge`, and nowhere else.
    """
    symbol = held_coin_at(35_007, 69)
    universe, bars = make_world(35_007, drop=(symbol, 70))
    rows = run_x1(universe, bars, (70,))
    for kind in DAY_KINDS:
        if kind != "tradedEdge":
            assert differ_of(rows, kind) == 0, kind
    edge = [r for r in rows if r.kind == "tradedEdge"]
    assert sum(r.differ for r in edge) >= 1
    assert all(r.edge_held is not None and r.edge_held >= 1 for r in edge)
    assert any(r.first is not None and r.first.symbol == symbol and r.first.day == 69 for r in edge if r.differ)
    assert differ_of(rows, "tradedEdgeUnexplained") == 0
    # one coin has no bar on day 70: the edge row compares that coin alone, the thirteen others are 'unexplained'.
    assert all(r.compared == 1 for r in edge)
    assert all(r.compared == 13 for r in rows if r.kind == "tradedEdgeUnexplained")
    # a third panel: the coin of the hole is NOT held at the edge, so the sale shows nothing.
    quiet_universe, quiet_bars = make_world(35_007, drop=(held_coin_at(35_007, 69, free=True), 70))
    quiet = run_x1(quiet_universe, quiet_bars, (70,))
    assert all(r.edge_held == 0 for r in quiet if r.kind == "tradedEdge")
    assert differ_of(quiet, "tradedEdge") == 0
    assert sum(r.differ for r in quiet) == 0


def test_an_edge_difference_of_a_coin_with_a_bar_on_the_next_day_is_unexplained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    universe, bars = make_world(35_008)
    full_len = len(universe.panel.days)
    real = book.run_book

    def tampered(panel: book.Panel, *args: Any, **kwargs: Any) -> Any:
        run = real(panel, *args, **kwargs)
        if len(panel.days) != full_len:
            return run
        traded = run.traded.copy()
        traded[69, 3] += 1.0
        return SimpleNamespace(W=run.W, traded=traded, exits=run.exits)

    monkeypatch.setattr(book, "run_book", tampered)
    rows = run_x1(universe, bars, (70,))
    unexplained = [r for r in rows if r.kind == "tradedEdgeUnexplained"]
    assert sum(r.differ for r in unexplained) >= 1
    assert any(r.first is not None and r.first.symbol == universe.panel.symbols[3] for r in unexplained if r.differ)
    assert differ_of(rows, "tradedEdge") == 0
    for kind in ("rank", "score", "target", "held", "traded", "exits"):
        assert differ_of(rows, kind) == 0, kind


def test_a_held_weight_that_differs_on_the_last_row_of_the_cut_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, bars = make_world(35_008)
    full_len = len(universe.panel.days)
    real = book.run_book

    def tampered(panel: book.Panel, *args: Any, **kwargs: Any) -> Any:
        run = real(panel, *args, **kwargs)
        if len(panel.days) != full_len:
            return run
        held = run.W.copy()
        held[69, 3] += 1.0
        return SimpleNamespace(W=held, traded=run.traded, exits=run.exits)

    monkeypatch.setattr(book, "run_book", tampered)
    rows = run_x1(universe, bars, (70,))
    found = [r for r in rows if r.kind == "held" and r.differ]
    assert found
    assert all(r.max_depth == 0 for r in found)
    symbol = universe.panel.symbols[3]
    assert any(r.first is not None and (r.first.day, r.first.symbol) == (69, symbol) for r in found)


def test_an_injected_look_ahead_in_a_score_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    universe, bars = make_world(35_009)
    real = book.signal

    def ahead(panel: book.Panel, kind: str, L: int, S: int, **kwargs: Any) -> np.ndarray:
        """A score whose row t holds the true score of row t + 1: a deliberate look-ahead."""
        score = real(panel, kind, L, S, **kwargs)
        out = np.full_like(score, np.nan)
        out[:-1] = score[1:]
        return out

    monkeypatch.setattr(book, "signal", ahead)
    rows = run_x1(universe, bars, (100,))
    for kind in ("score", "target"):
        found = [r for r in rows if r.kind == kind and r.differ >= 1]
        assert found, kind
        first = found[0].first
        assert first is not None
        assert 0 <= first.day < 100
        assert first.symbol in universe.panel.symbols


def test_xs2_replay_runs_the_flow_scores_without_a_mask() -> None:
    universe, bars = make_world(35_010)
    cell = xs2_cell_first()
    specs = rep.xs2_specs((cell,))
    days = universe.panel.days
    cuts = (rep.Cut("mid", int(days[70])), rep.Cut("quarter", int(days[100])))
    rows = rep.replay_xs2(universe, bars, cuts, specs=specs, progress=silent)
    assert {r.cell for r in rows} == {xs2_declaration.line_id(replace(cell, delay=d)) for d in (0, 1)}
    for r in rows:
        assert r.differ == 0, (r.cell, r.kind)
    assert all(r.compared > 0 for r in rows if r.kind in ("score", "target", "held"))


def xs2_cell_first() -> xs2_declaration.XS2Cell:
    return rep.xs2_cell_list()[0]


# ---------------------------------------------------------------------------------------------------------------------
# 10: the C1m single-coin states and episodes
# ---------------------------------------------------------------------------------------------------------------------


def sine_scores(n_days: int, n_coins: int, signal: str, L: int) -> c1m_features.Scores:
    """Score matrices of sines: row t holds only the value of day t, so a prefix of the matrix is the cut matrix."""
    t = np.arange(n_days, dtype=np.float64)[:, None]
    j = np.arange(n_coins, dtype=np.float64)[None, :]
    matrix = np.sin(0.21 * t + j) * (1.0 + 0.05 * j)
    return c1m_features.Scores(MappingProxyType({(signal, L): matrix}), np.zeros(n_coins, dtype=np.int64))


def plain_frames(n_days: int, n_coins: int) -> dict[str, pd.DataFrame]:
    frames = {}
    for j in range(n_coins):
        rng = np.random.default_rng([35_000, 60 + j])
        close = 10.0 + j + np.cumsum(rng.normal(0.0, 0.1, n_days))
        frames[f"C{j:02d}USDT"] = pd.DataFrame(
            {
                "openTime": D0 + np.arange(n_days, dtype=np.int64) * DAY_MS,
                "open": close - 0.05,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
                "volume": np.full(n_days, 100.0 + j),
                "quoteVolume": np.full(n_days, 1000.0 + j),
            }
        )
    return frames


def test_c1m_single_states_and_complete_episodes_are_equal_on_a_cut() -> None:
    n_days, k, n_coins = 330, 300, 6
    frames = plain_frames(n_days, n_coins)
    panel = book.panel_from_frames(frames)
    cut_panel = book.panel_from_frames(rep.cut_day_frames(frames, D0 + k * DAY_MS))
    cell = rep.c1m_single_cell_list()[0]
    full = rep.single_orders(sine_scores(n_days, n_coins, cell.signal, cell.L), panel, cell)
    cut = rep.single_orders(sine_scores(k, n_coins, cell.signal, cell.L), cut_panel, cell)
    common = {"path": "c1m", "cell": "c", "cut_kind": "mid"}
    states = rep.compare_prefix(
        full.states, cut.states, full.symbols, cut.symbols, k, kind="states", days=panel.days, **common
    )
    episodes = rep.compare_episodes(full, cut, **common)
    assert states.compared == k * n_coins
    assert states.nonzero > 0
    assert states.differ == 0
    assert episodes.compared > 0
    assert episodes.differ == 0


def test_c1m_single_cells_refuse_a_cut_signal_grid_that_is_not_a_prefix() -> None:
    # Mutation M35 of the review: the prefix check of the single cells' signal panel must test the days, not only the
    # number of rows. The day panel is the full one in both states, so only the signal panel's check can refuse.
    n_days, k, n_coins = 330, 300, 6
    frames = plain_frames(n_days, n_coins)
    panel = book.panel_from_frames(frames)
    cell = rep.c1m_single_cell_list()[0]
    cut_ms = D0 + k * DAY_MS

    def market(signal_frames: dict[str, pd.DataFrame], rows: int) -> Any:
        return SimpleNamespace(
            signal_scores=sine_scores(rows, n_coins, cell.signal, cell.L),
            signal_inputs=SimpleNamespace(panel=book.panel_from_frames(signal_frames)),
        )

    def states(signal_frames: dict[str, pd.DataFrame]) -> Any:
        def state_of(ms: int | None) -> rep.DayState:
            extra = market(frames, n_days) if ms is None else market(signal_frames, k)
            return rep.DayState(panel, None, lambda _s: None, extra=extra)

        return state_of

    cuts = (rep.Cut("mid", cut_ms),)
    common: dict[str, Any] = {"book_specs": (), "single_cells": (cell,), "progress": silent}
    rows = rep.replay_c1m_states(states(rep.cut_day_frames(frames, cut_ms)), cuts, **common)
    assert len(rows) == 4
    assert all(r.differ == 0 for r in rows)
    assert all(r.compared > 0 for r in rows)
    shifted = {s: f.iloc[1 : k + 1].reset_index(drop=True) for s, f in frames.items()}
    assert all(len(f) == k for f in shifted.values())
    with pytest.raises(rep.ReplayError, match="not a prefix"):
        rep.replay_c1m_states(states(shifted), cuts, **common)


def test_episodes_are_matched_by_the_known_row_and_a_wrong_one_is_a_difference() -> None:
    def episodes(rows: list[tuple[int, int, int, bool]]) -> pd.DataFrame:
        return pd.DataFrame(rows, columns=["sign", "knownIdx", "endIdx", "complete"])

    def orders(table: pd.DataFrame, bars: int) -> rep.SingleOrders:
        return rep.SingleOrders(("AAA",), np.zeros((bars, 1), dtype=np.int8), {"AAA": table}, {"AAA": bars})

    common = {"path": "c1m", "cell": "c", "cut_kind": "mid"}
    full = orders(episodes([(1, 2, 6, True), (-1, 8, 12, True)]), 20)
    same = orders(episodes([(1, 2, 6, True), (-1, 8, 9, False)]), 10)
    tally = rep.compare_episodes(full, same, **common)
    assert (tally.compared, tally.differ) == (2, 0)
    wrong_end = orders(episodes([(1, 2, 5, True)]), 10)
    assert rep.compare_episodes(full, wrong_end, **common).differ >= 1
    wrong_sign = orders(episodes([(1, 2, 6, True), (1, 8, 9, False)]), 10)
    found = rep.compare_episodes(full, wrong_sign, **common)
    assert found.differ == 1
    assert found.first is not None
    assert (found.first.day, found.first.symbol) == (8, "AAA")
    missing = orders(episodes([(-1, 8, 9, False)]), 10)
    assert rep.compare_episodes(full, missing, **common).differ == 1
    # a full episode that becomes known on the first bar after the cut lies after the cut and is not counted.
    later = orders(episodes([(1, 2, 6, True), (-1, 8, 9, True), (1, 10, 12, True)]), 20)
    upto = orders(episodes([(1, 2, 6, True), (-1, 8, 9, False)]), 10)
    after = rep.compare_episodes(later, upto, **common)
    assert (after.compared, after.differ) == (2, 0)


# ---------------------------------------------------------------------------------------------------------------------
# 11, 12: T1
# ---------------------------------------------------------------------------------------------------------------------


T1_CELLS = (
    t1_declaration.Cell("ma10-50", "t10", "1h", "f", 0),
    t1_declaration.Cell("ma10-50", "sig", "1h", "f", 0),
)


def t1_full_run(frame: pd.DataFrame, cell: t1_declaration.Cell, delay: int) -> t1_cells.CellRun:
    prep = t1_time_series.prepare({"BTCUSDT": frame}, "1h", {"BTCUSDT": t1_time_series.cost_of("BTCUSDT")})
    a = prep.arrays["BTCUSDT"]
    state, fresh_long, fresh_short = prep.signals("BTCUSDT", cell.entry)
    return t1_cells.run_cell(
        a.open,
        a.high,
        a.low,
        a.close,
        a.unit,
        state,
        fresh_long,
        fresh_short,
        t1_cells.exit_rule(cell.exit),
        delay,
        prep.costs["BTCUSDT"],
        flip=t1_cells.flips(cell.entry),
    )


def test_t1_replay_compares_position_and_completed_trades() -> None:
    frame = t1_time_series.walk_frame(35_111, 400)
    start = int(frame["openTime"].iloc[0])
    cuts = tuple(rep.Cut("mid", start + n * HOUR_MS) for n in (200, 280, 350))
    rows = rep.replay_t1({"1h": {"BTCUSDT": frame}}, cuts, cells=T1_CELLS, progress=silent)
    expected = {t1_declaration.cell_id(replace(c, delay=d)) for c in T1_CELLS for d in (0, 1)}
    assert {r.cell for r in rows} == expected
    assert {r.kind for r in rows} == {"positionAtOpen", "trades"}
    for r in rows:
        assert r.differ == 0, (r.cell, r.kind)
    assert sum(r.compared for r in rows if r.kind == "positionAtOpen") > 0
    assert sum(r.compared for r in rows if r.kind == "trades") > 0
    # each cut compares the position at the open of every bar that closes by the cut: 200 + 280 + 350 rows per run.
    assert all(r.compared == 830 and r.cuts == 3 for r in rows if r.kind == "positionAtOpen")


def test_t1_cut_after_a_trade_still_open_is_not_compared_as_complete() -> None:
    frame = t1_time_series.walk_frame(35_111, 400)
    cell = T1_CELLS[0]
    full = t1_full_run(frame, cell, 0)
    assert len(full.trades) >= 3
    entry = int(full.trades["entryIdx"].iloc[1])
    m = entry + 6
    assert m < len(frame)
    cut = t1_full_run(frame.iloc[:m].reset_index(drop=True), cell, 0)
    last = cut.trades.iloc[-1]
    assert int(last["entryIdx"]) == entry
    assert last["exitKind"] == t1_cells.KIND_END
    tally = rep.compare_trades(full.trades, cut.trades, m, path="t1", cell="c", cut_kind="mid", symbol="BTCUSDT")
    done = full.trades[(full.trades["exitKind"] != t1_cells.KIND_END) & (full.trades["exitIdx"] <= m - 1)]
    assert tally.differ == 0
    assert tally.compared == len(done)
    assert tally.compared >= 1
    # a changed completed trade IS a difference, and the open trade is counted nowhere.
    broken = cut.trades.copy()
    broken.loc[0, "exitIdx"] = int(broken.loc[0, "exitIdx"]) - 1
    found = rep.compare_trades(full.trades, broken, m, path="t1", cell="c", cut_kind="mid", symbol="BTCUSDT")
    assert found.differ >= 1
    assert found.first is not None
    assert found.first.symbol == "BTCUSDT"


def test_c1m_leaves_out_a_cut_before_every_signal_coin_has_had_a_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    # Defect D1 of the code review: a cut before a signal coin's first bar gives a universe the study's `signal_panel`
    # refuses, which would end the whole run with exit 2. The C1m path leaves such a cut out.
    coins = sorted(book.COIN_SLIPPAGE_BPS)
    late = coins[3]
    frames = {}
    for symbol in [*coins, "ZZZUSDT"]:
        days = np.arange(6 if symbol == late else 0, 20, dtype=np.int64)
        frames[symbol] = pd.DataFrame(
            {
                "openTime": D0 + days * DAY_MS,
                "open": np.full(len(days), 10.0),
                "high": np.full(len(days), 11.0),
                "low": np.full(len(days), 9.0),
                "close": np.full(len(days), 10.5),
                "volume": np.full(len(days), 100.0),
                "quoteVolume": np.full(len(days), 1050.0),
            }
        )
    panel = book.panel_from_frames(frames)
    cuts = tuple(
        rep.Cut(kind, D0 + d * DAY_MS) for kind, d in (("before_hole", 4), ("mid", 6), ("after_hole", 7), ("mid", 8))
    )
    # the late coin's first bar opens on day 6 and closes at the start of day 7: the cuts at days 4 and 6 are left out
    assert rep.c1m_usable_cuts(panel, cuts) == cuts[2:]
    assert rep.c1m_usable_cuts(panel, ()) == ()
    without = book.panel_from_frames({s: f for s, f in frames.items() if s != late})
    assert rep.c1m_usable_cuts(without, cuts) == ()
    assert any("signal coins have had" in text for text in rep.STATEMENTS)

    # `replay_c1m` hands only the kept cuts on
    seen: list[tuple[rep.Cut, ...]] = []

    def stand_in(_state_of: Any, given: Any, **_kwargs: Any) -> list[Any]:
        seen.append(tuple(given))
        return []

    monkeypatch.setattr(rep, "replay_c1m_states", stand_in)
    assert rep.replay_c1m(SimpleNamespace(universe=SimpleNamespace(panel=panel)), cuts) == []
    assert seen == [cuts[2:]]


def test_t1_a_trade_that_leaves_on_the_last_bar_of_the_cut_is_compared_and_equal() -> None:
    # The lead's reading of `compare_trades` (bar m - 1 included): a rule exit on the last bar of the cut carries the
    # same row in the cut run, for both cells and both delays.
    frame = t1_time_series.walk_frame(35_111, 400)
    checked = 0
    for cell in T1_CELLS:
        for delay in (0, 1):
            full = t1_full_run(frame, cell, delay)
            done = full.trades[full.trades["exitKind"] != t1_cells.KIND_END]
            for exit_idx in done["exitIdx"].iloc[:3].tolist():
                m = int(exit_idx) + 1
                cut = t1_full_run(frame.iloc[:m].reset_index(drop=True), cell, delay)
                tally = rep.compare_trades(
                    full.trades, cut.trades, m, path="t1", cell="c", cut_kind="mid", symbol="BTCUSDT"
                )
                assert tally.compared == int((done["exitIdx"] <= m - 1).sum()), (cell, delay, m)
                assert tally.differ == 0, (cell, delay, m)
                checked += 1
    assert checked >= 3


def test_t1_hole_cuts_follow_the_bar_times_of_each_coin() -> None:
    frame = t1_time_series.walk_frame(35_112, 60)
    holed = frame.drop(index=[20, 21, 22]).reset_index(drop=True)
    cuts = rep.t1_hole_cuts({"1h": {"BTCUSDT": holed, "ETHUSDT": frame}})
    assert set(cuts) == {("1h", "BTCUSDT")}
    before, after = cuts[("1h", "BTCUSDT")]
    start = int(frame["openTime"].iloc[0])
    assert (before.kind, before.ms) == ("before_hole", start + 20 * HOUR_MS)
    assert (after.kind, after.ms) == ("after_hole", start + 24 * HOUR_MS)


# ---------------------------------------------------------------------------------------------------------------------
# 13, 14: the cell lists, the rows and the summary
# ---------------------------------------------------------------------------------------------------------------------


def test_the_cell_lists_are_derived_from_the_declarations() -> None:
    from sandbox import x1_declaration

    x1_every = x1_declaration.expand_cells()
    x1_list = rep.x1_cell_list()
    assert len(x1_list) == 6
    for signal in x1_declaration.SIGNALS:
        own = [c for c in x1_every if c.signal == signal and c.direction == "mom"]
        assert [c for c in x1_list if c.signal == signal] == [own[0], own[-1]]
    xs2_list = rep.xs2_cell_list()
    assert len(xs2_list) == 4
    xs2_every = xs2_declaration.expand_cells()
    for signal in xs2_declaration.SIGNALS:
        own = [c for c in xs2_every if c.signal == signal and c.direction == "mom"]
        assert [c for c in xs2_list if c.signal == signal] == [own[0], own[-1]]
    books = rep.c1m_book_cell_list()
    assert len(books) == 16
    singles = rep.c1m_single_cell_list()
    assert len(singles) == 28
    every_single = c1m_declaration.expand_single_cells()
    assert all(c in every_single for c in singles)
    t1_list = rep.t1_cell_list()
    assert len(t1_list) == 36
    ids = {t1_declaration.cell_id(c) for c in t1_declaration.expand_cells()}
    assert all(t1_declaration.cell_id(c) in ids and c.delay == 0 for c in t1_list)
    runs = {t1_declaration.cell_id(replace(c, delay=d)) for c in t1_list for d in (0, 1)}
    assert len(runs) == 72
    for cells in (x1_list, xs2_list, books):
        assert all(c.direction == "mom" and c.delay == 0 for c in cells)
    assert len(rep.x1_specs()) == 12
    assert len(rep.xs2_specs()) == 8
    assert len(rep.c1m_specs()) == 32


def test_the_rows_and_summary_hold_no_value(tmp_path: Path) -> None:
    universe, bars = make_world(35_013)
    rows = run_x1(universe, bars, (70, 100))
    summary = rep.build_summary(rows, rep.ALL_CUTS[:2], {"x1": 0}, {"x1": [r.cell for r in rows[:1]]})
    out = tmp_path / "out"
    hashes = rep.write_outputs(out, rows, summary)
    assert sorted(hashes) == sorted(rep.OUTPUT_NAMES)
    with (out / "replay_rows.csv").open(encoding="utf-8", newline="") as handle:
        records = list(csv.DictReader(handle))
    assert records
    assert list(records[0]) == list(rep.CSV_COLUMNS)
    for record in records:
        for column in ("cuts", "ordersCompared", "ordersNonZero", "ordersDiffer"):
            assert re.fullmatch(r"\d+", record[column])
        for column in ("maxDepth", "edgeHeldNoNextBar", "firstDiffDay"):
            assert re.fullmatch(r"\d*", record[column])
        assert re.fullmatch(r"x1-ret-L3-S0-mom-H7-U30-q5-d[01]", record["cell"])
        assert record["kind"] in rep.ORDER_KINDS
        assert record["cutKind"] in rep.CUT_KINDS
        assert re.fullmatch(r"[A-Za-z0-9]*", record["firstDiffSymbol"])
    document = json.loads((out / "replay_summary.json").read_text(encoding="utf-8"))

    def walk(value: object) -> None:
        assert not isinstance(value, float)
        if isinstance(value, dict):
            for key, inner in value.items():
                assert isinstance(key, str)
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(document)
    assert document["schema"] == rep.SCHEMA
    assert document["marking"] == rep.MARKING
    assert "this is not a trial" in json.dumps(document).lower()
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for ds in document["cutInstants"].values() for d in ds)
    # the 'showed nothing' list: a cell whose target is all zero while its rank and score are not.
    acc = rep.Accumulator()
    for cell, target_nonzero in (("quiet", 0), ("busy", 3)):
        acc.add("x1", cell, "mid", "rank", rep.Tally(compared=10, nonzero=10))
        acc.add("x1", cell, "mid", "score", rep.Tally(compared=10, nonzero=10))
        acc.add("x1", cell, "mid", "target", rep.Tally(compared=10, nonzero=target_nonzero))
    assert rep.showed_nothing(acc.rows()) == [("x1", "quiet")]
    named = rep.build_summary(acc.rows(), (), {}, {})
    assert named["showedNothing"] == [{"path": "x1", "cell": "quiet"}]


# ---------------------------------------------------------------------------------------------------------------------
# 15, 15b, 20, 21: the command
# ---------------------------------------------------------------------------------------------------------------------


def test_main_writes_exclusively_prints_hashes_and_exits_2_on_an_existing_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    universe, bars = make_world(35_015)
    patch_world(monkeypatch, universe, bars, (70, 100))
    pulls_dir, export_dir, classes = make_inputs(tmp_path)
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    assert rep.main(command(out, pulls_dir, export_dir, classes)) == 0
    printed = capsys.readouterr().out.splitlines()
    assert sorted(p.name for p in out.iterdir()) == sorted(rep.OUTPUT_NAMES)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    resolved = out.resolve()
    for name in rep.OUTPUT_NAMES:
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
        assert f"{resolved / name} sha256 {digest}" in printed
    assert printed[-1].startswith("elapsed ")
    assert rep.main(command(out, pulls_dir, export_dir, classes)) == 2
    assert capsys.readouterr().err.strip() == "bad input: --out already exists"


def test_each_refusal_of_the_out_rule(tmp_path: Path) -> None:
    pulls_dir, export_dir, classes = make_inputs(tmp_path)
    (tmp_path / "run").mkdir()
    existing = tmp_path / "run" / "taken"
    existing.mkdir()
    cases = {
        "existing": existing,
        "no parent": tmp_path / "absent" / "out",
        "inside pulls": pulls_dir / "sub" / "out",
        "inside export": export_dir / "out",
        "the pulls folder itself": pulls_dir,
    }
    (pulls_dir / "sub").mkdir()
    for name, out in cases.items():
        with pytest.raises(rep.ReplayError):
            rep.check_out_dir(out, pulls_dir, export_dir)
        assert not (out / "replay_rows.csv").exists(), name
    logs = tmp_path / "runlogs"
    logs.mkdir()
    (logs / "runs.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(rep.ReplayError):
        rep.check_out_dir(logs / "out", pulls_dir, export_dir)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "intents.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(rep.ReplayError):
        rep.check_out_dir(tmp_path / "other" / "deeper" / "out", pulls_dir, export_dir)
    assert (
        rep.check_out_dir(tmp_path / "run" / "fresh", pulls_dir, export_dir) == (tmp_path / "run" / "fresh").resolve()
    )
    assert classes.exists()


def test_progress_lines_and_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    universe, bars = make_world(35_020, drop=(held_coin_at(35_020, 69), 70))
    patch_world(monkeypatch, universe, bars, (100,))
    pulls_dir, export_dir, classes = make_inputs(tmp_path)
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    assert rep.main(command(out, pulls_dir, export_dir, classes)) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    first_hash = next(i for i, line in enumerate(lines) if " sha256 " in line)
    progress = lines[:first_hash]
    pattern = re.compile(r"^x1 (quarter|mid|before_hole|after_hole) \d{4}-\d{2}-\d{2} \d+/\d+ elapsed \d+\.\d$")
    assert progress
    assert all(pattern.fullmatch(line) for line in progress)
    hole = rep.day_hole_cuts(universe.panel)
    assert len(progress) == 1 + len(hole)
    assert len(hole) == 2
    # a difference is present and the exit code is still 0.
    assert any(line.startswith("DIFF x1 ") and " tradedEdge " in line for line in lines)
    assert any(line.startswith("note: ") for line in lines)
    # exit 2: a refusal of the out rule, an unreadable input and a cut at the end of exploration.
    assert rep.main(command(out, pulls_dir, export_dir, classes)) == 2
    capsys.readouterr()

    def broken(_p: Path, _c: Path) -> Any:
        raise ValueError("price 12.5 is bad")

    monkeypatch.setattr(rep, "load_day_inputs", broken)
    assert rep.main(command(tmp_path / "run" / "out2", pulls_dir, export_dir, classes)) == 2
    err = capsys.readouterr().err
    assert err.strip() == "bad input: ValueError"
    assert "12.5" not in err
    monkeypatch.setattr(rep, "ALL_CUTS", (rep.Cut("mid", EXPLORE_END_MS),))
    monkeypatch.setattr(rep, "load_day_inputs", lambda _p, _c: rep.DayInputs(universe, bars))
    assert rep.main(command(tmp_path / "run" / "out3", pulls_dir, export_dir, classes)) == 2
    assert not (tmp_path / "run" / "out3").exists()


def test_replay_x1_end_to_end_through_a_synthetic_pull_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    n_days = 75
    extra = ["ETCUSDT", "LTCUSDT", "TRXUSDT", "XLMUSDT"]
    symbols = [*REQUIRED_COINS, *extra, "BTCDOMUSDT"]
    pulls_dir, export_dir, _unused = make_inputs(tmp_path)
    write_pulls(pulls_dir, symbols, n_days)
    classes = write_classes(tmp_path / "inputs" / "real-classes.json", dict.fromkeys(extra, True))
    monkeypatch.setattr(rep, "ALL_CUTS", tuple(rep.Cut("mid", D0 + d * DAY_MS) for d in (50, 65)))
    monkeypatch.setattr(rep, "x1_cell_list", lambda: (CELL0,))
    (tmp_path / "run").mkdir()
    out = tmp_path / "run" / "out"
    assert rep.main(command(out, pulls_dir, export_dir, classes)) == 0
    printed = capsys.readouterr().out
    assert "x1 mid 2024-02-20 1/2" in printed
    assert "x1 mid 2024-03-06 2/2" in printed
    assert sorted(p.name for p in out.iterdir()) == sorted(rep.OUTPUT_NAMES)
    with (out / "replay_rows.csv").open(encoding="utf-8", newline="") as handle:
        records = list(csv.DictReader(handle))
    assert {r["kind"] for r in records} == set(DAY_KINDS)
    assert all(int(r["ordersDiffer"]) == 0 for r in records)
    assert all(int(r["ordersCompared"]) > 0 for r in records if r["kind"] in ("rank", "score", "target", "held"))


# ---------------------------------------------------------------------------------------------------------------------
# 16, 17: the source
# ---------------------------------------------------------------------------------------------------------------------


def test_the_replay_source_has_no_seed_no_ledger_and_no_statistic_call() -> None:
    tree = source_tree()
    names = identifier_names(tree)
    forbidden = {
        "default_rng",
        "t_stat",
        "p_value",
        "build_series",
        "score_cell",
        "score_line",
        "score_book_cell",
        "gross",
        "cost",
        "net",
        "net_ex_funding",
        "tested_gross",
        "tested_net",
        "tested_funding",
    }
    assert not (names & forbidden)
    assert not [n for n in names if "seed" in n.lower() or "ledger" in n.lower()]
    assert "funding" in names  # allowed: `UniverseData.funding` is an input the day paths cut
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not [a.name for a in node.names if a.name.startswith(("sandbox.runner", "sandbox.runlog"))]
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(("sandbox.runner", "sandbox.runlog"))
            assert not [a.name for a in node.names if a.name in ("runner", "runlog")]
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            assert called not in ("load_market", "plan", "load_metrics")
            if called == "signal" and isinstance(func, ast.Attribute):
                assert not (isinstance(func.value, ast.Name) and func.value.id == "book")


def test_the_replay_source_calls_no_private_name_of_another_module() -> None:
    tree = source_tree()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                assert not alias.name.startswith("_")
                modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            modules.update((a.asname or a.name).split(".")[0] for a in node.names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules:
            assert not node.attr.startswith("_"), node.attr


def test_the_help_texts_hold_neither_explore_nor_seal(capsys: pytest.CaptureFixture[str]) -> None:
    for args in (["--help"], ["replay", "--help"]):
        with pytest.raises(SystemExit) as stop:
            rep.main(args)
        assert stop.value.code == 0
        text = capsys.readouterr().out.lower()
        assert text
        assert "explore" not in text
        assert "seal" not in text
    source = Path(rep.__file__).read_text(encoding="utf-8")
    assert not re.search(r"add_argument\([^)]*(explore|seal)", source, flags=re.IGNORECASE)
    for line in source.splitlines():
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line):
            assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line)
    parser = rep.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["replay", "--pulls", "a", "--export", "b", "--classes", "c", "--out", "d", "--path", "z9"])


# ---------------------------------------------------------------------------------------------------------------------
# 18: the replay book equals the production cell book
# ---------------------------------------------------------------------------------------------------------------------


def assert_same_book(mine: rep.DayOrders, production: book.Book, twin_of_rev: bool = False) -> None:
    sign = -1.0 if twin_of_rev else 1.0
    assert np.array_equal(mine.held * sign, production.W, equal_nan=True)
    assert np.array_equal(mine.traded, production.traded, equal_nan=True)
    assert np.array_equal(mine.exits, production.exits, equal_nan=True)


def test_the_replay_book_equals_the_production_cell_book_for_x1() -> None:
    universe, _bars = make_world(35_018)
    prep = x1_cells.prepare(universe)
    for delay in (0, 1):
        cell = replace(CELL0, delay=delay)
        score, production, _twins = x1_cells._cell_books(prep, cell)
        mine = rep.day_orders(prep, score, cell, H=cell.H, U=cell.U, weights=cell.weights, delay=cell.delay)
        assert int((production.W != 0.0).any(axis=1).sum()) >= 20
        assert_same_book(mine, production)
        rev = replace(cell, direction="rev")
        _score, rev_book, _rev_twins = x1_cells._cell_books(prep, rev)
        assert_same_book(mine, rev_book, twin_of_rev=True)
        assert np.array_equal(rev_book.traded, production.traded, equal_nan=True)
    with pytest.raises(rep.ReplayError):
        rep.day_orders(prep, prep.score("ret", 3, 0), CELL0, H=1, U=30, weights="q5", delay=0)


def test_the_replay_book_restricts_the_score_by_its_stale_lags() -> None:
    # Mutation M45 of the review: on a world with no hole the restriction removes only warm-up rows, which have no
    # monthly rank yet, so the book-equality tests cannot see it. A NaN of a score inside a life must take the coin out
    # of the candidates 11, 14 and 17 days later, as `book.twin_books` does. With `rk` weights a candidate fewer
    # changes every weight of the row.
    universe, _bars = make_world(35_018)
    prep = x1_cells.prepare(universe)
    cell = book.Cell("ret", 3, 0, "mom", 7, 30, "rk", 0)
    lags = book.stale_lags(cell)
    assert lags == (11, 14, 17)
    score = prep.score("ret", 3, 0).copy()
    assert np.isfinite(score[60, 0])
    score[60, 0] = np.nan
    bar = book.has_bar(prep.panel)
    restricted = book.target_weights(book.restrict(score, lags), prep.rank, bar, U=30, weights="rk")
    plain = book.target_weights(score, prep.rank, bar, U=30, weights="rk")
    assert not np.array_equal(restricted, plain, equal_nan=True)
    production, _twins = book.twin_books(
        prep.panel,
        prep.R,
        prep.last_bar,
        score,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    mine = rep.day_orders(prep, score, cell, H=7, U=30, weights="rk", delay=0)
    assert np.array_equal(mine.target, restricted, equal_nan=True)
    assert_same_book(mine, production)


def test_the_replay_target_is_the_target_the_book_fills() -> None:
    universe, _bars = make_world(35_018)
    prep = x1_cells.prepare(universe)
    one = book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 0)
    mine = rep.day_orders(prep, prep.score("ret", 3, 0), one, H=1, U=30, weights="q5", delay=0)
    bar = book.has_bar(prep.panel)
    # with H 1 and delay 0 the book holds at the open of t + 1 the target decided at the close of t, where t + 1 has a
    # bar (`book.run_book` 587).
    expected = np.where(bar[1:], mine.target[:-1], 0.0)
    assert int((expected != 0.0).any(axis=1).sum()) >= 20
    assert np.array_equal(mine.held[1:], expected, equal_nan=True)


def test_a_cut_day_grid_that_is_not_a_prefix_is_refused() -> None:
    universe, _bars = make_world(35_016)
    panel = universe.panel
    fields = ("open", "high", "low", "close", "volume", "quote_volume")

    def rows_of(start: int, stop: int) -> book.Panel:
        arrays = {name: getattr(panel, name)[start:stop].copy() for name in fields}
        return book.Panel(days=panel.days[start:stop].copy(), symbols=panel.symbols, **arrays)

    def states(shift: int) -> Any:
        return lambda ms: rep.DayState(panel if ms is None else rows_of(shift, 50 + shift), None, lambda _s: None)

    cut = (rep.Cut("mid", int(panel.days[50])),)
    rep.replay_day_path("x1", states(0), (), cut, rep.Accumulator(), progress=silent)
    with pytest.raises(rep.ReplayError):
        rep.replay_day_path("x1", states(1), (), cut, rep.Accumulator(), progress=silent)


def test_the_replay_book_equals_the_production_cell_book_for_xs2() -> None:
    universe, bars = make_world(35_019)
    cell = xs2_cell_first()
    market = xs2_features.market_from_frames(bars, universe.funding, classes_sha256=HEX_A, exchange_info_sha256=HEX_B)
    scores = xs2_features.scores_from_flow(
        market.panel, market.taker_buy, masked_months=None, signals=(cell.signal,), lookbacks=(cell.L,)
    )
    prep = xs2_cells.prepare_xs2(market.panel, market.universe.funding, scores, scores_panel=market.panel)
    for delay in (0, 1):
        line = replace(cell, delay=delay)
        carrier = xs2_declaration.carrier(line)
        score = xs2_features.signal_matrix(prep.scores, line.signal, line.L)
        _s, production, _twins = xs2_cells._cell_books(prep.base, score, carrier)
        mine = rep.day_orders(prep, score, carrier, H=line.H, U=line.U, weights=line.weights, delay=line.delay)
        assert int((production.W != 0.0).any(axis=1).sum()) >= 1
        assert_same_book(mine, production)
        _r, rev_book, _rt = xs2_cells._cell_books(prep.base, score, replace(carrier, direction="rev"))
        assert_same_book(mine, rev_book, twin_of_rev=True)


def test_the_replay_book_equals_the_production_cell_book_for_c1m() -> None:
    universe, _bars = make_world(35_021)
    panel = universe.panel
    cell = rep.c1m_book_cell_list()[0]
    n_days, n_coins = len(panel.days), len(panel.symbols)
    t = np.arange(n_days, dtype=np.float64)[:, None]
    j = np.arange(n_coins, dtype=np.float64)[None, :]
    matrix = np.where(book.has_bar(panel), np.sin(0.4 * t + 1.7 * j), np.nan)
    scores = c1m_features.Scores(MappingProxyType({(cell.signal, cell.L): matrix}), np.zeros(n_coins, dtype=np.int64))
    prep = c1m_cells.prepare_c1m(panel, universe.funding, scores, scores_panel=panel)
    for delay in (0, 1):
        line = replace(cell, delay=delay)
        carrier = c1m_declaration.carrier(line)
        score = c1m_features.signal_matrix(prep.scores, line.signal, line.L)
        _s, production, _twins = c1m_cells._cell_books(prep.base, score, carrier)
        mine = rep.day_orders(prep, score, carrier, H=line.H, U=line.U, weights=line.weights, delay=line.delay)
        assert int((production.W != 0.0).any(axis=1).sum()) >= 1
        assert_same_book(mine, production)
        _r, rev_book, _rt = c1m_cells._cell_books(prep.base, score, replace(carrier, direction="rev"))
        assert_same_book(mine, rev_book, twin_of_rev=True)


# ---------------------------------------------------------------------------------------------------------------------
# 19: the metrics reader
# ---------------------------------------------------------------------------------------------------------------------


def test_metrics_are_read_through_the_production_reader_and_a_locked_file_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = set(LOCKED_METRICS_FILES)
    assert len(locked) == 3
    signal_coins = sorted(book.COIN_SLIPPAGE_BPS)
    files: dict[str, tuple[tuple[str, str], ...]] = {}
    for symbol in (*signal_coins, "ETCUSDT", "LTCUSDT"):
        files[symbol] = (("2024-01", f"k/{symbol}/2024-01"), ("2024-02", f"k/{symbol}/2024-02"))
    for symbol, period in LOCKED_METRICS_FILES:
        other = "2023-05" if period != "2023-05" else "2023-06"
        files[symbol] = ((other, f"k/{symbol}/{other}"), (period, f"k/{symbol}/{period}"))
    pull = pulls.Pull(directory=tmp_path, dataset="um-metrics", flags={}, files=files)
    seen: list[tuple[str, dict[str, tuple[tuple[str, str], ...]]]] = []

    def recorder(handed: pulls.Pull, symbol: str) -> pd.DataFrame:
        seen.append((symbol, dict(handed.files)))
        return pd.DataFrame({"time": np.arange(3, dtype=np.int64)})

    monkeypatch.setattr(pulls, "load_metrics", recorder)
    frames, removed = rep.load_c1m_metrics(pull)
    assert removed == 3
    assert sorted(frames) == signal_coins
    assert sorted(s for s, _f in seen) == signal_coins
    for _symbol, handed_files in seen:
        for symbol, entries in handed_files.items():
            assert all((symbol, period) not in locked for period, _key in entries)
    assert all(isinstance(f, pd.DataFrame) for f in frames.values())
    with pytest.raises(Exception, match="metrics pull"):
        rep.load_c1m_metrics(replace(pull, dataset="um-1d"))
    # the module never calls the raw reader: it goes through `read_metrics_frames` only.
    for node in ast.walk(source_tree()):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            assert called != "load_metrics"
