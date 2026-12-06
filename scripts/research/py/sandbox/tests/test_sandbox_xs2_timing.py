"""Tests for the timing command of study XS2 (build brief 32e3, draft 4): the synthetic panel and flow array, the sample
of lines, the counts of the grid, the projection of the size of the four artifacts and `run_timing` itself.

Synthetic and hand-made data only: a timing panel drawn here, the helpers of the artifact and study test files, no file
under `data/`, no pull, no network. No declared or reserved seed is drawn from: the small timing runs score on the
module's own timing seeds, and the declaration's two seeds are patched to small test seeds (`st.patch_seeds`) wherever a
run could read them, so that a read of one would show. Each test name carries the number of the test table of the brief
(`test_NN_...`); a letter after the number marks a second function of the same row.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import test_sandbox_xs2_study as st
from test_sandbox_xs2_artifacts import Small, small, write_small  # noqa: F401

from sandbox import EXPLORE_END_MS, book, x1_cells, xs2_cells
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.studies import c1m_carry_positioning as c1m_study
from sandbox.studies import x1_cross_section as x1_study
from sandbox.studies import xs2_flow_activity as m

DAY = 86_400_000
DRAWS = 100
# A sign draw count that differs from DRAWS, so that a run that swaps the two counts is seen.
SIGN_DRAWS_CUT = 120
# The shape of the small run: 45 coins, 160 days, 8 lines (the first four groups at L = 1 on `tbi`, both delays).
SMALL_COINS, SMALL_DAYS, SMALL_LINES = 45, 160, 8
# Small test seeds for the panels of tests 3 and 4, none of them reserved (asserted below).
PANEL_TEST_SEED = 3201
OTHER_TEST_SEED = 3202
# The seeds that brief 32e1 section 3 reserves, written out as literals. Nothing is drawn from this tuple.
RESERVED_BY_THE_BRIEF = (
    20261210,
    20261220,
    20261221,
    20261222,
    20270111,
    20270112,
    20270113,
    20270114,
    20270125,
    20270126,
    20270127,
    20270128,
    20270129,
    60331,
    60341,
    60351,
    60353,
    515153,
    515154,
)
assert not {PANEL_TEST_SEED, OTHER_TEST_SEED} & {*RESERVED_BY_THE_BRIEF, *decl.SEEDS_IN_USE, *st.RESERVED}
SEED_NAMES = ("MODULE_SEED", "SIGN_SEED", "CALIBRATION_SEED", "TIMING_SEED", "TRIAL_SEED")
WHOLE_LINES = 320  # the trial lines of the whole run: 160 cells at two delays


def cheap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nulls cut to a few draws and one worker: the command times what it times, and a test only needs it to run."""
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", SIGN_DRAWS_CUT)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)


def positions(printed: Sequence[str], prefixes: Sequence[str]) -> list[int]:
    """The index of the first line that starts with each prefix, found in the order of the prefixes."""
    found: list[int] = []
    at = 0
    for prefix in prefixes:
        hit = next((i for i in range(at, len(printed)) if printed[i].startswith(prefix)), None)
        assert hit is not None, f"no line starts with {prefix!r} after line {at}"
        found.append(hit)
        at = hit + 1
    return found


def the_line(printed: Sequence[str], prefix: str) -> str:
    matches = [line for line in printed if line.startswith(prefix)]
    assert len(matches) == 1, (prefix, matches)
    return matches[0]


# The small run, done once


@dataclass
class Run:
    code: int
    printed: list[str]
    out: Path
    cell_seeds: list[int]
    sign_seeds: list[int]
    calls: dict[str, list[tuple[tuple[Any, ...], dict[str, Any], Any]]]
    sentinels: tuple[int, int]


@pytest.fixture(scope="module")
def small_run(tmp_path_factory: pytest.TempPathFactory) -> Run:
    """`run_timing` on 160 days, 45 coins, 8 lines and one worker, into an empty folder, with the draws cut, the
    declaration's two seeds patched to two sentinel test seeds and the calls of the engine recorded (and called
    through)."""
    out = tmp_path_factory.mktemp("xs2_timing_small")
    cell_seeds: list[int] = []
    sign_seeds: list[int] = []
    calls: dict[str, list[tuple[tuple[Any, ...], dict[str, Any], Any]]] = {
        name: []
        for name in ("score_part", "book_prepared", "write_artifacts", "project_bytes", "timing_panel", "timing_flow")
    }
    printed: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m, "NULL_RESAMPLES", DRAWS)
        mp.setattr(m, "SIGN_DRAWS", SIGN_DRAWS_CUT)
        mp.delenv(m.WORKERS_ENV, raising=False)
        st.patch_seeds(mp)
        sentinels = (decl.MODULE_SEED, decl.SIGN_SEED)
        real_rng, real_sign = book.cell_rng, x1_cells.sign_matrix

        def spy_rng(module_seed: int, cell_id: str) -> Any:
            cell_seeds.append(module_seed)
            return real_rng(module_seed, cell_id)

        def spy_sign(days: np.ndarray, seed: int, *rest: Any, **kwargs: Any) -> Any:
            sign_seeds.append(seed)
            return real_sign(days, seed, *rest, **kwargs)

        mp.setattr(book, "cell_rng", spy_rng)
        mp.setattr(x1_cells, "sign_matrix", spy_sign)
        for name in calls:
            real = getattr(m, name)

            def wrapper(*args: Any, _real: Callable[..., Any] = real, _name: str = name, **kwargs: Any) -> Any:
                result = _real(*args, **kwargs)
                calls[_name].append((args, kwargs, result))
                return result

            mp.setattr(m, name, wrapper)
        code = m.run_timing(out, SMALL_LINES, SMALL_DAYS, SMALL_COINS, 1, printed.append)
    return Run(code, printed, out, cell_seeds, sign_seeds, calls, sentinels)


# 1. The copied constants


def test_01_the_copied_constants_are_x1s_and_the_panel_stays_before_the_end() -> None:
    assert m.SIZE_LIMIT_BYTES == x1_study.SIZE_LIMIT_BYTES == 40 * 10**9
    assert (m.REAL_DAYS, m.PROJECTED_DAYS) == (x1_study.REAL_DAYS, x1_study.PROJECTED_DAYS) == (1_827, (1_827, 3_000))
    assert (m.TIMING_START_DAY, m.TIMING_DAYS, m.TIMING_COINS) == (
        x1_study.TIMING_START_DAY,
        x1_study.TIMING_DAYS,
        x1_study.TIMING_COINS,
    )
    assert (m.TIMING_START_DAY + m.TIMING_DAYS) * DAY < EXPLORE_END_MS
    # the longest panel the command accepts ends before the end of exploration
    most = EXPLORE_END_MS // DAY - m.TIMING_START_DAY
    assert (m.TIMING_START_DAY + most - 1) * DAY < EXPLORE_END_MS <= (m.TIMING_START_DAY + most) * DAY


# 2. The timing seeds


def test_02_the_timing_seeds_are_plain_and_none_is_declared_or_reserved() -> None:
    seeds = (m.TIMING_SEED, m.TIMING_MODULE_SEED, m.TIMING_SIGN_SEED)
    assert seeds == (515_155, 515_156, 515_157)
    assert all(type(seed) is int for seed in seeds) and len(set(seeds)) == 3
    declared = (decl.CALIBRATION_SEED, decl.MODULE_SEED, decl.SIGN_SEED, decl.TIMING_SEED, decl.TRIAL_SEED)
    for seed in seeds:
        assert seed not in decl.SEEDS_IN_USE, seed
        assert seed not in declared, seed
        assert seed not in RESERVED_BY_THE_BRIEF, seed
    for function in (m.timing_panel, m.timing_flow):
        assert inspect.signature(function).parameters["seed"].default == m.TIMING_SEED


def declared_seed_reads(source: str) -> list[str]:
    """What the brief forbids in the module: an attribute `decl.<seed>` of one of the five declared seeds outside the
    function `parse_config`, `getattr(decl, "<seed>")`, and a top-level name bound to an attribute of `decl` whose name
    ends in `SEED`."""
    found: list[str] = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "decl"
            and node.attr in SEED_NAMES
            and function != "parse_config"
        ):
            found.append(f"decl.{node.attr} outside parse_config")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "decl"
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in SEED_NAMES
        ):
            found.append(f"getattr(decl, {node.args[1].value!r})")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    tree = ast.parse(source)
    visit(tree, None)
    for node in tree.body:
        value = node.value if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        if (
            isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and value.value.id == "decl"
            and value.attr.endswith("SEED")
        ):
            found.append(f"a top-level name bound to decl.{value.attr}")
    return found


def test_02_a_the_module_reads_no_declared_seed_but_in_parse_config() -> None:
    assert declared_seed_reads(inspect.getsource(m)) == []
    # the one allowed read: `parse_config` compares a config with the declared module and sign seeds and draws nothing
    tree = ast.parse(inspect.getsource(m))
    readers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(inner, ast.Attribute)
            and isinstance(inner.value, ast.Name)
            and inner.value.id == "decl"
            and inner.attr in SEED_NAMES
            for inner in ast.walk(node)
        )
    }
    assert readers == {"parse_config"}


def test_02_b_the_seed_walk_has_self_tests() -> None:
    caught = {
        "an attribute read in a helper": "def helper():\n    return decl.TIMING_SEED\n",
        "a read of the module seed outside parse_config": "def other(c):\n    return decl.MODULE_SEED\n",
        "a top-level alias of a declared seed": "ALIAS = decl.SIGN_SEED\n",
        "a top-level alias of another name that ends in SEED": "ALIAS = decl.OTHER_SEED\n",
        "getattr with a constant": "def helper():\n    return getattr(decl, 'TRIAL_SEED')\n",
    }
    for what, source in caught.items():
        assert declared_seed_reads(source), what
    assert len(declared_seed_reads("ALIAS = decl.OTHER_SEED\n")) == 1
    clean = {
        "the read inside parse_config": "def parse_config(c):\n    return decl.MODULE_SEED\n",
        "a name that is not a seed": "def helper():\n    return decl.NULL_RESAMPLES\n",
        "a top-level alias of a name that is not a seed": "N = decl.NULL_RESAMPLES\n",
    }
    for what, source in clean.items():
        assert declared_seed_reads(source) == [], what


# 3. The panel beside C1m's


def test_03_the_panel_equals_c1ms() -> None:
    assert m.SIGNAL_COINS == c1m_study.SINGLE_COINS == tuple(sorted(book.COIN_SLIPPAGE_BPS))
    for coins, days in ((SMALL_COINS, SMALL_DAYS), (12, 60)):
        ours, our_funding = m.timing_panel(coins, days, seed=PANEL_TEST_SEED)
        theirs, their_funding = c1m_study.timing_panel(coins, days, seed=PANEL_TEST_SEED)
        assert np.array_equal(ours.days, theirs.days) and ours.symbols == theirs.symbols
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            assert np.array_equal(getattr(ours, name), getattr(theirs, name), equal_nan=True), name
        assert list(our_funding) == list(their_funding)
        for symbol, frame in our_funding.items():
            pd.testing.assert_frame_equal(frame, their_funding[symbol])
    # the ten signal coins live the whole panel, the others have ragged lives, and the shape is the real one
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS)
    at = [panel.symbols.index(s) for s in m.SIGNAL_COINS]
    assert panel.open.shape == (SMALL_DAYS, SMALL_COINS) and list(panel.symbols) == sorted(panel.symbols)
    assert book.has_bar(panel)[:, at].all() and (~book.has_bar(panel)).any()
    assert int(panel.days[0]) == m.TIMING_START_DAY * DAY and int(panel.days[-1]) < EXPLORE_END_MS
    assert set(funding) == set(panel.symbols) and len(funding[panel.symbols[0]]) == 3 * SMALL_DAYS
    with pytest.raises(ValueError, match="at least 11 coins"):
        m.timing_panel(10, 120)


# 4. The flow array


def test_04_the_flow_array() -> None:
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS)
    taker = m.timing_flow(panel)
    bar = book.has_bar(panel)
    assert taker.dtype == np.float64 and taker.shape == panel.open.shape
    assert np.isnan(taker[~bar]).all() and np.isfinite(taker[bar]).all()
    assert (taker[bar] > 0).all() and (taker[bar] < panel.volume[bar]).all()
    assert np.array_equal(taker, m.timing_flow(panel), equal_nan=True)
    assert np.array_equal(taker, m.timing_flow(panel, seed=m.TIMING_SEED), equal_nan=True)
    assert not np.array_equal(taker, m.timing_flow(panel, seed=OTHER_TEST_SEED), equal_nan=True)
    # every day with a bar is usable for both signals, and the features accept the array
    usable = feat.usable_days(panel, taker)
    for signal_name in decl.SIGNALS:
        assert np.array_equal(usable[signal_name], bar), signal_name
    market, _, _ = m.timing_market(panel, funding)
    assert feat.FlowMarket(market.universe, taker).taker_buy is taker
    stray = taker.copy()
    stray[~bar] = 1.0
    with pytest.raises(ValueError, match="without a bar"):
        feat.FlowMarket(market.universe, stray)
    # the draws: a share from the generator seeded with the pair [TIMING_SEED, 1], never from `TIMING_SEED + 1`
    rng = np.random.default_rng([m.TIMING_SEED, 1])
    share = np.clip(0.5 + 0.1 * rng.standard_normal(panel.open.shape), 0.02, 0.98)
    assert np.array_equal(taker, np.where(bar, panel.volume * share, np.nan), equal_nan=True)


# 5. The market


def functions_calling(tree: ast.AST, name: str) -> set[str]:
    """The functions of a module whose body (a nested function included) calls the plain name `name`."""
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == name
            for call in ast.walk(node)
        )
    }


def test_05_the_market() -> None:
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS)
    market, flow_seconds, scores_seconds = m.timing_market(panel, funding)
    assert isinstance(market, m.XS2Market) and market.panel is panel and market.universe.funding is funding
    assert market.kept == decl.SIGNALS and set(market.windows) == set(decl.SIGNALS)
    direct = feat.scores_from_flow(panel, market.flow.taker_buy)
    assert len(market.scores.matrices) == len(direct.matrices) == len(decl.SIGNALS) * len(decl.LOOKBACKS) == 10
    assert set(market.scores.matrices) == set(direct.matrices)
    for key, matrix in direct.matrices.items():
        assert np.array_equal(market.scores.matrices[key], matrix, equal_nan=True), key
    assert flow_seconds >= 0.0 and scores_seconds >= 0.0
    assert isinstance(m.book_prepared(market), xs2_cells.XS2Prepared)


def test_05_a_only_run_timing_builds_the_stand_in_market_and_only_main_runs_it() -> None:
    tree = ast.parse(inspect.getsource(m))
    assert functions_calling(tree, "timing_market") == {"run_timing"}
    assert functions_calling(tree, "run_timing") == {"main"}
    assert functions_calling(ast.parse("def a():\n    timing_market(1)\n\ndef b():\n    pass\n"), "timing_market") == {
        "a"
    }


# 6. The memory reader


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_06_the_memory_reader_equals_x1s(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    def fake(who: int) -> Any:
        return SimpleNamespace(ru_maxrss=2_000_000 if who == resource.RUSAGE_SELF else 3_000_000)

    monkeypatch.setattr(resource, "getrusage", fake)
    monkeypatch.setattr(sys, "platform", platform)
    assert m._peak_memory_mb() == x1_study._peak_memory_mb()
    scale = 1.0 / (1024.0 * 1024.0) if platform == "darwin" else 1.0 / 1024.0
    assert m._peak_memory_mb() == (2_000_000 * scale, 3_000_000 * scale)


# 7 to 9. The groups and the sample


def test_07_the_groups() -> None:
    groups = m.grid_groups()
    assert len(groups) == len(set(groups)) == 8
    assert set(groups) == {(c.weights, c.H, c.U) for c in decl.expand_cells()}
    assert list(groups) == sorted(groups)
    assert not any(hold == 1 and universe == 100 for _, hold, universe in groups)


def test_08_the_sample() -> None:
    sample = m.size_sample_cells()
    ids = [decl.line_id(c) for c in sample]
    assert len(sample) == len(set(ids)) == 64
    assert set(ids) <= {decl.line_id(c) for c in decl.trial_lines()}
    for first, second in zip(sample[0::2], sample[1::2], strict=True):
        assert (first.delay, second.delay) == (0, 1) and dataclasses.replace(first, delay=1) == second
    assert {c.signal for c in sample} == set(decl.SIGNALS)
    assert {c.L for c in sample} == set(m.SIZE_SAMPLE_LOOKBACKS) == {1, 30}
    assert {c.direction for c in sample} == {"mom"} and {c.delay for c in sample} == {0, 1}
    # the first 16 lines hold all eight groups, so a short sample still names every group
    assert {(c.weights, c.H, c.U) for c in sample[:16]} == set(m.grid_groups())
    assert [(c.L, c.signal) for c in sample[::16]] == [(L, s) for L in m.SIZE_SAMPLE_LOOKBACKS for s in decl.SIGNALS]


def test_09_the_samples_prefix() -> None:
    sample = m.size_sample_cells()
    assert m.timing_sample(2) == sample[:2]
    assert m.timing_sample(7) == m.timing_sample(6) == sample[:6]
    assert m.timing_sample(64) == m.timing_sample(500) == sample and len(m.timing_sample(500)) == 64
    assert m.timing_sample(SMALL_LINES) == sample[:SMALL_LINES]
    for bad in (1, 0, -4):
        with pytest.raises(ValueError, match="at least 2"):
            m.timing_sample(bad)


# 10. The counts of the grid


def test_10_the_counts_of_the_grid() -> None:
    counts = m.grid_counts()
    assert sum(counts.book_lines.values()) == WHOLE_LINES == len(decl.trial_lines())
    assert len(counts.book_lines) == 16 and set(counts.book_lines.values()) == {20}
    assert counts.daily_lines == 329 == len(decl.trial_lines()) + len(decl.control_ids())
    # the twin books of a group, computed here from the lines of the declaration
    expected: dict[tuple[str, int, int], int] = {}
    for line in decl.trial_lines():
        group = (line.weights, line.H, line.U)
        expected[group] = expected.get(group, 0) + (len(m.expected_books(line)) - 1 if line.delay == 0 else 0)
    assert dict(counts.book_twins) == expected and set(counts.book_twins) == set(m.grid_groups())
    # by hand: a group holds 20 delay-0 lines (2 signals x 5 lookbacks x 2 directions), every lookback is at most 30 so
    # each has `decl.STALE_LAG_STEPS` = 3 twin books: 60 a group, 480 in all
    assert max(decl.LOOKBACKS) <= decl.STALE_LAG_MAX_WINDOW and decl.STALE_LAG_STEPS == 3
    assert set(counts.book_twins.values()) == {60}
    assert sum(counts.book_twins.values()) == 8 * 60 == 480


# 11 and 12. The sizes of what the writer wrote


def hand_group_sizes(path: Path, names: Sequence[str]) -> dict[tuple[str, ...], tuple[int, int]]:
    """Key of each row group to its rows and compressed bytes, with the key read from the data of the group (the module
    reads it from the statistics of the file)."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[tuple[str, ...], tuple[int, int]] = {}
    for g in range(meta.num_row_groups):
        table = file.read_row_group(g, columns=list(names))
        key = tuple(table.column(name)[0].as_py() for name in names)
        group = meta.row_group(g)
        size = sum(group.column(c).total_compressed_size for c in range(group.num_columns))
        rows, have = out.get(key, (0, 0))
        out[key] = (rows + group.num_rows, have + size)
    return out


def test_11_the_group_sizes(small: Small, tmp_path: Path) -> None:  # noqa: F811 (the imported fixture)
    write_small(small, tmp_path)
    for name, key in (
        ("weights.parquet", ("cell", "book")),
        ("funding.parquet", ("cell", "book")),
        ("daily.parquet", ("cell",)),
    ):
        path = tmp_path / name
        ours = m._group_sizes(path, key)
        assert ours == hand_group_sizes(path, key) == c1m_study._group_sizes(path, key), name
        assert ours and sum(rows for rows, _ in ours.values()) == pq.ParquetFile(path).metadata.num_rows
        assert all(size > 0 for _, size in ours.values())


def test_12_the_samples(small: Small, tmp_path: Path) -> None:  # noqa: F811 (the imported fixture)
    write_small(small, tmp_path)
    weights_path, funding_path = tmp_path / "weights.parquet", tmp_path / "funding.parquet"
    samples = m.book_samples(small.lines, small.scored, weights_path, funding_path)
    figured = [k for k, result in enumerate(small.scored[: len(small.lines)]) if result.status == x1_cells.STATUS_OK]
    assert len(figured) == 6 and len(figured) < len(small.lines)  # two lines of the fixture have no figure
    assert [s.line_id for s in samples] == [decl.line_id(small.lines[k]) for k in figured]
    weights = hand_group_sizes(weights_path, ("cell", "book"))
    funding = hand_group_sizes(funding_path, ("cell", "book"))
    for sample, k in zip(samples, figured, strict=True):
        line, result = small.lines[k], small.scored[k]
        twins = m.expected_books(line)[1:]
        assert sample.delay == line.delay and sample.group == (line.weights, line.H, line.U)
        assert sample.n_twins == (len(m.expected_books(line)) - 1 if line.delay == 0 else 0) == len(twins)
        assert sample.days == len(result.days)
        own, twin = (sample.line_id, "cell"), [(sample.line_id, name) for name in twins]
        assert sample.own_weights == weights.get(own, (0, 0))[1] and sample.own_funding == funding.get(own, (0, 0))[1]
        assert sample.twin_weights == sum(weights.get(key, (0, 0))[1] for key in twin)
        assert sample.twin_funding == sum(funding.get(key, (0, 0))[1] for key in twin)
        if line.delay == 1:
            assert sample.n_twins == 0 and sample.twin_weights == 0 and sample.twin_funding == 0
        else:
            assert sample.n_twins == 3 and sample.twin_weights > 0  # a twin of a delay-0 line holds rows


# 13 to 15. The projection


def projection_fixture() -> tuple[list[m.BookSample], m.GridCounts, m.FileRates]:
    group = ("q5", 1, 30)
    book_sample = [
        m.BookSample("a", group, 0, 2, 10, own_weights=100, own_funding=50, twin_weights=60, twin_funding=40),
        m.BookSample("b", group, 0, 2, 20, own_weights=100, own_funding=80, twin_weights=100, twin_funding=40),
        m.BookSample("c", group, 1, 0, 10, own_weights=70, own_funding=30, twin_weights=0, twin_funding=0),
    ]
    counts = m.GridCounts(book_lines={("q5", 1, 30, 0): 2, ("q5", 1, 30, 1): 2}, book_twins={group: 4}, daily_lines=5)
    rates = m.FileRates(daily_per_line_day=1.5, features_per_coin_day=0.25, coins=4)
    return book_sample, counts, rates


def test_13_the_projection_by_hand() -> None:
    book_sample, counts, rates = projection_fixture()
    # By hand, on 100 days. Own book per line-day, the largest of the samples of the kind (not their mean): weights at
    # delay 0 max(100 / 10, 100 / 20) = 10 and at delay 1 70 / 10 = 7, funding at delay 0 max(50 / 10, 80 / 20) = 5 and
    # at delay 1 30 / 10 = 3. Twin book per twin-day: weights max(60 / (2 x 10), 100 / (2 x 20)) = 3, funding
    # max(40 / (2 x 10), 40 / (2 x 20)) = 2. The mean of the two delay-0 samples would give 7.5, so a mean is refused.
    weights = 10 * 2 * 100 + 7 * 2 * 100 + 3 * 4 * 100
    funding = 5 * 2 * 100 + 3 * 2 * 100 + 2 * 4 * 100
    expected = {
        m.DAILY_FILE: round(1.5 * 5 * 100),
        m.WEIGHTS_FILE: weights,
        m.FUNDING_FILE: funding,
        m.FEATURES_FILE: round(0.25 * 4 * 100),
    }
    assert (weights, funding, expected[m.DAILY_FILE], expected[m.FEATURES_FILE]) == (4600, 2400, 750, 100)
    projection = m.project_bytes(book_sample, counts, rates, days=100)
    assert dict(projection.files) == expected and set(projection.files) == set(m.ARTIFACT_FILES)
    assert projection.days == 100 and projection.missing == ()
    assert projection.total == sum(expected.values()) == 4600 + 2400 + 750 + 100 == 7850
    assert len(projection.lines) == 4 and projection.lines[0].startswith(
        "weights.parquet: 4 book lines and 4 twin books"
    )
    assert projection.files[m.WEIGHTS_FILE] != round(7.5 * 2 * 100 + 7 * 2 * 100 + 2.75 * 4 * 100)  # the mean's figure
    # on 50 days every per-day term halves
    half = m.project_bytes(book_sample, counts, rates, days=50)
    assert (half.files[m.WEIGHTS_FILE], half.files[m.FUNDING_FILE], half.files[m.DAILY_FILE]) == (2300, 1200, 375)
    assert half.files[m.FEATURES_FILE] == 50


def test_13_a_the_projection_equals_c1ms_on_the_files_the_two_share() -> None:
    book_sample, counts, rates = projection_fixture()
    theirs_book = [c1m_study.BookSample(**dataclasses.asdict(s)) for s in book_sample]
    single = [
        c1m_study.SingleSample("s1", (80, 0), 1000, 999, 20, 500),
        c1m_study.SingleSample("s3", (80, 1), 1000, 999, 10, 300),
    ]
    wider = m.GridCounts(
        book_lines={**counts.book_lines, ("q5", 7, 30, 0): 1, ("q5", 7, 30, 1): 1},
        book_twins={**counts.book_twins, ("q5", 7, 30): 2},
        daily_lines=counts.daily_lines,
    )
    for ours_counts in (counts, wider):
        theirs_counts = c1m_study.GridCounts(
            book_lines=ours_counts.book_lines,
            book_twins=ours_counts.book_twins,
            single_lines={(80, 0): 3, (80, 1): 3},
            daily_lines=ours_counts.daily_lines,
            single_daily_lines=7,
        )
        theirs_rates = c1m_study.FileRates(
            daily_per_line_day=rates.daily_per_line_day,
            single_daily_per_row=2.0,
            features_per_coin_day=rates.features_per_coin_day,
            baseline_trade_bytes=77,
            coins=rates.coins,
        )
        for days in (100, 1_827):
            ours = m.project_bytes(book_sample, ours_counts, rates, days=days)
            theirs = c1m_study.project_bytes(theirs_book, single, theirs_counts, theirs_rates, days=days)
            for name in m.ARTIFACT_FILES:
                assert ours.files[name] == theirs.files[name], (name, days)
            assert ours.missing == theirs.missing
            assert ours.lines[:3] == theirs.lines[:3] and ours.lines[3] == theirs.lines[5]
    for missing_kinds in (0, 1, 3):
        for n_coins in (11, 399, 400, 1_000):
            assert m.projection_is_estimate(missing_kinds, n_coins) == c1m_study.projection_is_estimate(
                missing_kinds, 5, n_coins
            )


def test_14_a_kind_with_no_sample() -> None:
    book_sample, counts, rates = projection_fixture()
    wider = m.GridCounts(
        book_lines={**counts.book_lines, ("q5", 7, 30, 0): 1, ("q5", 7, 30, 1): 1},
        book_twins={**counts.book_twins, ("q5", 7, 30): 2},
        daily_lines=counts.daily_lines,
    )
    projection = m.project_bytes(book_sample, wider, rates, days=100)
    assert set(projection.missing) == {"book ('q5', 7, 30, 0)", "book ('q5', 7, 30, 1)", "twin ('q5', 7, 30)"}
    assert len(projection.missing) == 3  # a kind is named once, though two files estimate it
    # the delay-0 kind takes the largest delay-0 figure, 10 a line-day for weights and 5 for funding, the delay-1 kind
    # 7 and 3, and the group with no twin sample the largest twin figure, 3 and 2 a twin-day
    assert projection.files[m.WEIGHTS_FILE] == 4600 + 10 * 1 * 100 + 7 * 1 * 100 + 3 * 2 * 100 == 6900
    assert projection.files[m.FUNDING_FILE] == 2400 + 5 * 1 * 100 + 3 * 1 * 100 + 2 * 2 * 100 == 3600
    with pytest.raises(ValueError, match="no book line"):
        m.project_bytes([], counts, rates, days=100)
    only_delay_one = [s for s in book_sample if s.delay == 1]
    with pytest.raises(ValueError, match="no sample"):
        m.project_bytes(only_delay_one, counts, rates, days=100)


def test_14_a_an_unsampled_kind_takes_the_largest_and_not_the_smallest_figure() -> None:
    book_sample, counts, rates = projection_fixture()
    small_group = ("q5", 7, 50)
    book_sample = [
        *book_sample,
        m.BookSample("d", small_group, 0, 2, 10, own_weights=20, own_funding=10, twin_weights=20, twin_funding=20),
    ]
    wider = m.GridCounts(
        book_lines={**counts.book_lines, (*small_group, 0): 1, ("q5", 7, 30, 0): 1},
        book_twins={**counts.book_twins, small_group: 2, ("q5", 7, 30): 2},
        daily_lines=counts.daily_lines,
    )
    projection = m.project_bytes(book_sample, wider, rates, days=100)
    assert set(projection.missing) == {"book ('q5', 7, 30, 0)", "twin ('q5', 7, 30)"}
    # by hand: test 13's kinds (weights 4600, funding 2400); the new group's own 20 / 10 = 2 and 10 / 10 = 1 a line-day
    # and twins 20 / (2 x 10) = 1 and 1 a twin-day; the unsampled kind and group at the LARGEST figures of the same
    # delay (own 10 and 5, twin 3 and 2), not the smallest (2 and 1, 1 and 1)
    assert projection.files[m.WEIGHTS_FILE] == 4600 + 2 * 1 * 100 + 1 * 2 * 100 + 10 * 1 * 100 + 3 * 2 * 100 == 6600
    assert projection.files[m.FUNDING_FILE] == 2400 + 1 * 1 * 100 + 1 * 2 * 100 + 5 * 1 * 100 + 2 * 2 * 100 == 3600


def test_15_bound_or_estimate() -> None:
    assert m.projection_is_estimate(1, m.TIMING_COINS) is True
    assert m.projection_is_estimate(0, m.TIMING_COINS - 1) is True
    assert m.projection_is_estimate(0, m.TIMING_COINS) is False
    assert m.projection_is_estimate(0, 2 * m.TIMING_COINS) is False
    assert m.projection_is_estimate(5, 10) is True


# 16. The refusals


def test_16_the_refusals(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    cheap(monkeypatch)
    printed: list[str] = []
    most = EXPLORE_END_MS // DAY - m.TIMING_START_DAY
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("mine", encoding="utf-8")
    a_file = tmp_path / "file"
    a_file.write_text("x", encoding="utf-8")
    new = tmp_path / "new"
    cases: list[tuple[str, Path, dict[str, int], str]] = [
        ("a folder that holds a file", full, {}, "empty folder"),
        ("a path that is a file", a_file, {}, "empty folder"),
        ("39 days", new, {"days": 39}, "--days must be from 40"),
        ("more days than fit", new, {"days": most + 1}, "--days must be from 40"),
        ("10 coins", new, {"coins": 10}, "--coins must be at least 11"),
        ("1 line", new, {"lines": 1}, "--lines must be at least 2"),
    ]
    for what, out, options, message in cases:
        arguments = {"lines": 2, "days": 60, "coins": 12, **options}
        with pytest.raises(ValueError, match=message):
            m.run_timing(out, arguments["lines"], arguments["days"], arguments["coins"], 1, printed.append)
        assert printed == [], what
        assert not new.exists(), what
    assert [p.name for p in full.iterdir()] == ["keep.txt"] and (full / "keep.txt").read_text(
        encoding="utf-8"
    ) == "mine"
    assert a_file.read_text(encoding="utf-8") == "x"
    assert m.main(["--timing", "--out", str(full)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("bad input") and "empty folder" in captured.err
    assert [p.name for p in full.iterdir()] == ["keep.txt"]


# 17. No declared seed is drawn


def test_17_the_small_run_draws_no_declared_seed(small_run: Run) -> None:
    assert small_run.sentinels == (st.TEST_MODULE_SEED, st.TEST_SIGN_SEED)
    assert small_run.cell_seeds and small_run.sign_seeds  # at least one of each was recorded
    recorded = [*small_run.cell_seeds, *small_run.sign_seeds]
    assert set(recorded) <= {m.TIMING_MODULE_SEED, m.TIMING_SIGN_SEED}
    assert set(small_run.cell_seeds) == {m.TIMING_MODULE_SEED} and set(small_run.sign_seeds) == {m.TIMING_SIGN_SEED}
    assert not set(small_run.sentinels) & set(recorded)
    assert not set(recorded) & {*decl.SEEDS_IN_USE, *RESERVED_BY_THE_BRIEF}


def test_17_a_the_panel_and_the_flow_of_the_small_run_draw_from_the_timing_seed(small_run: Run) -> None:
    for name in ("timing_panel", "timing_flow"):
        recorded = small_run.calls[name]
        assert len(recorded) == 1, name
        args, kwargs, _ = recorded[0]
        bound = inspect.signature(getattr(m, name)).bind(*args, **kwargs)
        bound.apply_defaults()
        assert bound.arguments["seed"] == m.TIMING_SEED, name


# 18 to 20. What the small run prints


def test_18_the_small_runs_lines(small_run: Run) -> None:
    printed = small_run.printed
    assert small_run.code == 0
    assert printed[0].startswith(
        f"timing panel: {SMALL_COINS} coins, {SMALL_DAYS} days (synthetic), {SMALL_LINES} lines ("
    )
    assert "9 controls, 1 worker(s)" in printed[0]
    positions(
        printed,
        (
            "timing panel:",
            "coverage:",
            "flow array:",
            "scores of the whole panel:",
            "book scoring:",
            "preflight counts:",
            "artifacts:",
            "book check,",
            "artifacts of the whole run at this rate:",
            "whole run at this rate:",
            "peak memory:",
            "lines scored:",
        ),
    )
    assert the_line(printed, "preflight counts:") == (
        "preflight counts: not timed (the stand-in universe has no per-coin reader records)"
    )
    at = positions(printed, ("lines scored:",))[0]
    for days in m.PROJECTED_DAYS:
        heading = positions(printed[at:], (f"artifact size projection on {days} days (",))[0] + at
        assert "160 cells" in printed[heading]
        block = []
        for line in printed[heading + 1 :]:
            if not line.startswith("  "):
                break
            block.append(line)
        for name in m.ARTIFACT_FILES:
            matching = [line for line in block if line.startswith(f"  projected bytes of {name}: ")]
            assert len(matching) == 1 and re.fullmatch(r"  projected bytes of \S+: \d+", matching[0]), name
        assert any(line.startswith(f"  total on {days} days: ") for line in block)
        at = heading + 1 + len(block)
    tail = printed[at:]
    positions(tail, ("projection basis:", f"projection on {m.REAL_DAYS} days is UNDER the limit of 40000000000 bytes"))
    verdict = the_line(tail, "projection on ")
    assert "so this is an estimate and not a bound" in verdict  # 45 coins are fewer than the real panel's
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", printed[-1])


def test_19_the_small_run_leaves_nothing(small_run: Run) -> None:
    assert small_run.out.is_dir() and list(small_run.out.iterdir()) == []


def test_20_no_figure_of_a_cell(small_run: Run) -> None:
    panel, _ = m.timing_panel(SMALL_COINS, SMALL_DAYS)
    for line in small_run.printed:
        assert "xs2-" not in line and "pSign" not in line, line
        assert not any(symbol in line for symbol in panel.symbols), line
    # the helper that reads a line is not fooled: the lines of the command hold no per-line id of the grid
    assert not any(decl.line_id(c) in "\n".join(small_run.printed) for c in decl.trial_lines())


# 21 to 23. The printed total, the limit and the check's note


def test_21_the_printed_total_is_the_projection(small_run: Run) -> None:
    recorded = small_run.calls["project_bytes"]
    assert [kwargs["days"] for _, kwargs, _ in recorded] == list(m.PROJECTED_DAYS)
    args, kwargs, result = next(entry for entry in recorded if entry[1]["days"] == m.REAL_DAYS)
    again = m.project_bytes(*args, **kwargs)
    printed_total = int(small_run.printed[-1].split()[1])
    assert printed_total == result.total == again.total and printed_total > 0
    book_sample, counts, rates = args
    ((_, _, report),) = small_run.calls["write_artifacts"]
    assert rates.daily_per_line_day == report.book.file_bytes[m.DAILY_FILE] / report.book.rows[m.DAILY_FILE]
    assert rates.features_per_coin_day == (
        report.features.file_bytes[m.FEATURES_FILE] / report.features.rows[m.FEATURES_FILE]
    )
    assert report.features.rows[m.FEATURES_FILE] == SMALL_COINS * SMALL_DAYS
    ((_, _, scored),) = small_run.calls["score_part"]
    cells = m.timing_sample(SMALL_LINES)
    figured = [decl.line_id(c) for c, r in zip(cells, scored, strict=False) if r.status == x1_cells.STATUS_OK]
    assert [s.line_id for s in book_sample] == figured
    # the kinds the sample does not hold are named, once for each projected span
    assert result.missing
    not_sampled = [line for line in small_run.printed if line.startswith(f"  NOT SAMPLED: {len(result.missing)} kinds")]
    assert len(not_sampled) == len(m.PROJECTED_DAYS)
    assert counts == m.grid_counts() and rates.coins == SMALL_COINS and book_sample
    assert f"{printed_total / 1e9:.3f} GB" in the_line(small_run.printed, f"  total on {m.REAL_DAYS} days")


def test_22_over_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cheap(monkeypatch)
    monkeypatch.setattr(m, "SIZE_LIMIT_BYTES", 1)
    out = tmp_path / "over"
    printed: list[str] = []
    assert m.run_timing(out, SMALL_LINES, SMALL_DAYS, SMALL_COINS, 1, printed.append) == 1
    assert any(line.startswith(f"projection on {m.REAL_DAYS} days is OVER the limit of 1 bytes") for line in printed)
    assert any(line.startswith(f"STOP: the projection on {m.REAL_DAYS} days exceeds") for line in printed)
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", printed[-1])
    assert out.is_dir() and list(out.iterdir()) == []


@pytest.mark.parametrize(("limit", "printed_note"), [(0, True), (10**9, False)])
def test_23_the_checks_note(limit: int, printed_note: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cheap(monkeypatch)
    monkeypatch.setattr(m, "FUNDING_CHECK_LIMIT_SECONDS", limit)
    printed: list[str] = []
    assert m.run_timing(tmp_path / "note", 2, SMALL_DAYS, SMALL_COINS, 1, printed.append) == 0
    notes = [line for line in printed if line.startswith("NOTE: the book check of the whole run is over")]
    if printed_note:
        assert len(notes) == 1 and "FUNDING_CHECK_STRIDE" in notes[0] and f"over {limit} s" in notes[0]
        # the note follows the check line it speaks of
        at = positions(printed, ("book check,", "NOTE: the book check"))
        assert at[1] == at[0] + 1
    else:
        assert notes == []


# 24. A failure leaves nothing


@pytest.mark.parametrize("error_type", ["terminated", "artifact"])
def test_24_a_failure_leaves_nothing(error_type: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cheap(monkeypatch)

    def failing(
        prep: Any, market: Any, cells: Any, control_list: Any, scored: Any, run_dir: Path, **kwargs: Any
    ) -> Any:
        (run_dir / m.WEIGHTS_FILE).write_bytes(b"x")
        (run_dir / f"{m.DAILY_FILE}{m.PARTIAL_SUFFIX}").write_bytes(b"x")
        if error_type == "terminated":
            raise m.Terminated(m.TERMINATE_CODE)
        raise m.ArtifactError("the check refused the files")

    monkeypatch.setattr(m, "write_artifacts", failing)
    out = tmp_path / "failed"
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(m.Terminated if error_type == "terminated" else m.ArtifactError):
        m.run_timing(out, 2, 100, 12, 1, lambda line: None)
    assert out.is_dir() and list(out.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) is before


def test_24_b_a_sigterm_while_the_files_exist_unwinds_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A real SIGTERM to this process while the files exist. The handler in place before the call raises another error,
    # so a command without its own handler is seen without ending the test process, and it must be back afterwards.
    cheap(monkeypatch)

    class OuterHandlerRan(Exception):
        pass

    def outer(signum: int, frame: Any) -> None:
        raise OuterHandlerRan

    def failing(
        prep: Any, market: Any, cells: Any, control_list: Any, scored: Any, run_dir: Path, **kwargs: Any
    ) -> Any:
        (run_dir / m.WEIGHTS_FILE).write_bytes(b"x")
        (run_dir / f"{m.FEATURES_FILE}{m.PARTIAL_SUFFIX}").write_bytes(b"x")
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # the handler runs before this returns
        raise AssertionError("the SIGTERM did not interrupt the writer")

    monkeypatch.setattr(m, "write_artifacts", failing)
    previous = signal.signal(signal.SIGTERM, outer)
    try:
        out = tmp_path / "terminated"
        with pytest.raises(m.Terminated) as caught:
            m.run_timing(out, 2, 100, 12, 1, lambda line: None)
        assert caught.value.code == m.TERMINATE_CODE
        assert out.is_dir() and list(out.iterdir()) == []
        assert signal.getsignal(signal.SIGTERM) is outer
    finally:
        signal.signal(signal.SIGTERM, previous)


# 25. The parser


def test_25_the_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    parser = m.build_parser()
    args = parser.parse_args(["--timing", "--out", "x"])
    assert args.timing and not args.preflight and args.out == "x"
    assert (args.lines, args.days, args.coins) == (64, m.TIMING_DAYS, m.TIMING_COINS)
    args = parser.parse_args(["--timing", "--out", "x", "--lines", "6", "--days", "60", "--coins", "12"])
    assert (args.lines, args.days, args.coins) == (6, 60, 12)
    assert parser.parse_args(["--preflight", "--config", "c.json"]).preflight
    for bad in (["--preflight", "--timing"], [], ["--out", "x"], ["--timing", "--lines", "x"]):
        with pytest.raises(SystemExit) as caught:
            parser.parse_args(bad)
        assert caught.value.code == 2, bad
    for half in (["--timing"], ["--preflight"]):  # no --out, no --config
        with pytest.raises(SystemExit) as caught:
            m.main(half)
        assert caught.value.code == 2, half


def test_25_a_main_reads_the_worker_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cheap(monkeypatch)
    monkeypatch.setenv(m.WORKERS_ENV, "7")
    out = tmp_path / "workers"
    assert m.main(["--timing", "--out", str(out), "--days", "60", "--coins", "12", "--lines", "2"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and f"{m.WORKERS_ENV} must be at most" in captured.err
    assert not out.exists()


def test_25_b_run_timing_scores_on_the_workers_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The command scores on the worker count it was given. No pool is spawned here: the stand-in records what
    # `run_timing` passes and calls the scorer in place with one worker.
    cheap(monkeypatch)
    real = m.score_part
    seen: list[int] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        bound = inspect.signature(real).bind(*args, **kwargs)
        bound.apply_defaults()
        seen.append(bound.arguments["workers"])
        bound.arguments["workers"] = 1
        return real(*bound.args, **bound.kwargs)

    monkeypatch.setattr(m, "score_part", spy)
    printed: list[str] = []
    assert m.run_timing(tmp_path / "two", 2, 100, 12, 2, printed.append) == 0
    assert seen == [2]
    assert printed[0].endswith(", 2 worker(s)")
    assert "on 2 worker(s)" in the_line(printed, "book scoring:")


# 26. The module's own lines


def test_26_the_modules_own_lines() -> None:
    # `st.cell_id_violations` is the `ast` check of test 22 of part 32e1 (its own self-tests are in the study test file)
    assert st.cell_id_violations(inspect.getsource(m)) == []
    assert st.cell_id_violations("from sandbox import book\nbook.cell_id(carrier)")


# 27 and 28. The costs the run pays and the scaled figures


def test_27_the_costs_the_run_pays(small_run: Run) -> None:
    scored = small_run.calls["score_part"]
    assert len(scored) == 1
    args, kwargs, _ = scored[0]
    assert list(args[1]) == list(m.timing_sample(SMALL_LINES)) and len(args[1]) == SMALL_LINES
    assert list(args[2]) == list(decl.control_ids()) and len(args[2]) == 9
    assert kwargs == {
        "module_seed": m.TIMING_MODULE_SEED,
        "sign_seed": m.TIMING_SIGN_SEED,
        "workers": 1,
        "draws": DRAWS,
        "sign_draws": SIGN_DRAWS_CUT,
    }
    assert kwargs["draws"] == 100 != kwargs["sign_draws"] == 120  # the two counts of a different size
    assert len(small_run.calls["book_prepared"]) == 2  # once inside `score_part`, once by `run_timing`, as `_run` does
    written = small_run.calls["write_artifacts"]
    assert len(written) == 1 and written[0][1] == {"keep": True}


def test_28_the_scaled_figures(small_run: Run) -> None:
    printed = small_run.printed
    scoring = re.fullmatch(
        r"book scoring: .*, (\d+\.\d+) s a line with the controls .*: (\d+\.\d+) hours\)",
        the_line(printed, "book scoring:"),
    )
    assert scoring is not None
    per_line, hours = float(scoring.group(1)), float(scoring.group(2))
    # CHOICE: the printed seconds a line carry two decimals and the hours two, so the hours are the seconds x 320 / 3600
    # within half a unit of the last printed digit of each: 0.005 x 320 / 3600 + 0.005 = 0.0055, taken as 0.006.
    assert abs(hours - per_line * WHOLE_LINES / 3600) <= 0.006
    check = re.fullmatch(
        r"book check, .*: (\d+\.\d+) s a line, (\d+) s for the whole run at this rate", the_line(printed, "book check,")
    )
    assert check is not None
    per_cell, whole = float(check.group(1)), int(check.group(2))
    # CHOICE: the same, in seconds: 0.005 x 320 = 1.6 for the line's two decimals and 0.5 for the whole seconds.
    assert abs(whole - per_cell * WHOLE_LINES) <= 0.005 * WHOLE_LINES + 0.5 + 1e-9
    artifacts = re.fullmatch(
        r"artifacts of the whole run at this rate: (\d+) s", the_line(printed, "artifacts of the whole run")
    )
    assert artifacts is not None
    assert int(artifacts.group(1)) + 0.5 >= whole - 0.5  # the whole-run artifact seconds hold the scaled book check
    total = re.match(r"whole run at this rate: (\d+\.\d+) hours \(", the_line(printed, "whole run at this rate:"))
    assert total is not None and float(total.group(1)) + 0.005 >= hours - 0.005


class FakeClock:
    """A stand-in for the module's `time`: `perf_counter` moves on by a fixed step at every call."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def perf_counter(self) -> float:
        self.now += self.step
        return self.now


def test_28_a_the_scaled_figures_on_a_fake_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # CHOICE: the module reads only `time.perf_counter`, and each block it times makes no other call of it, except the
    # "in all" of the artifacts, which holds the four timed blocks of the two writers (nine steps). So every printed
    # figure has an exact value, computed here by hand. 400 coins, so that the estimate words come from the missing
    # kinds alone (8 lines leave four of the eight groups unsampled).
    cheap(monkeypatch)
    step = 3600.0
    monkeypatch.setattr(m, "time", FakeClock(step))
    printed: list[str] = []
    assert m.run_timing(tmp_path / "clock", SMALL_LINES, SMALL_DAYS, m.TIMING_COINS, 1, printed.append) == 0
    head = re.fullmatch(
        rf"timing panel: {m.TIMING_COINS} coins, {SMALL_DAYS} days \(synthetic\), {SMALL_LINES} lines "
        r"\((\d+) with a figure\), 9 controls, 1 worker\(s\)",
        printed[0],
    )
    assert head is not None
    k = int(head.group(1))
    assert 1 <= k <= SMALL_LINES
    assert the_line(printed, "flow array:") == "flow array: 3600.0 s"
    assert the_line(printed, "scores of the whole panel:").startswith("scores of the whole panel: 3600.0 s (")
    # one step for 8 lines, charged to the lines: 450 s a line, x 320 / 3600 = 40 hours
    scoring = the_line(printed, "book scoring:")
    assert scoring.startswith("book scoring: 3600.0 s for 8 lines and 9 controls on 1 worker(s), 450.00 s a line ")
    assert scoring.endswith("at this rate on the same workers: 40.00 hours)")
    assert (
        the_line(printed, "artifacts:")
        == "artifacts: prepare 3600.0 s, write 7200.0 s, check 7200.0 s, 32400.0 s in all"
    )
    # the check: one step over the k lines it rebuilt, x 320
    per_cell = step / k
    whole_check = per_cell * WHOLE_LINES
    assert the_line(printed, "book check,") == (
        f"book check, funding re-derived from the settlements for {k} of {k} lines (stride 1): "
        f"{per_cell:.2f} s a line, {whole_check:.0f} s for the whole run at this rate"
    )
    # the prepare once, the book write per line with a figure x 320, the scaled check, the features write and check once
    whole_artifacts = step + step / k * WHOLE_LINES + whole_check + step + step
    assert the_line(printed, "artifacts of the whole run at this rate:") == (
        f"artifacts of the whole run at this rate: {whole_artifacts:.0f} s"
    )
    # the scores of the whole panel once (the lead's addition after the review's note 1), the scoring, the artifacts
    hours = (step + step / SMALL_LINES * WHOLE_LINES + whole_artifacts) / 3600
    assert the_line(printed, "whole run at this rate:").startswith(
        f"whole run at this rate: {hours:.2f} hours (scores, "
    )
    assert the_line(printed, f"projection on {m.REAL_DAYS} days is ").endswith("so this is an estimate and not a bound")


# 29. No figure, no projection


def test_29_no_figure_no_projection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cheap(monkeypatch)
    out = tmp_path / "short"
    options = ["--days", "40", "--coins", "45", "--lines", "2"]
    assert m.main(["--timing", "--out", str(out), *options]) == 2
    captured = capsys.readouterr()
    assert "no book line of the sample has a figure" in captured.err
    assert "PROJECTED_TOTAL_BYTES" not in captured.out
    assert out.is_dir() and list(out.iterdir()) == []


def test_29_a_no_figure_no_projection_when_the_sample_is_patched_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # CHOICE: the brief's own fallback, kept as a second function so that both readings run: the same command on a
    # panel long enough for lines to have a figure, with the measuring of the written files patched to find none.
    cheap(monkeypatch)
    monkeypatch.setattr(m, "book_samples", lambda *args, **kwargs: [])
    out = tmp_path / "patched"
    assert m.main(["--timing", "--out", str(out), "--days", str(SMALL_DAYS), "--coins", "45", "--lines", "2"]) == 2
    captured = capsys.readouterr()
    assert "no book line of the sample has a figure" in captured.err
    assert "PROJECTED_TOTAL_BYTES" not in captured.out and "projection basis:" not in captured.out
    assert captured.out.startswith("timing panel: 45 coins, 160 days (synthetic), 2 lines (")
    assert out.is_dir() and list(out.iterdir()) == []
