"""Tests for the timing command of study AS1 (build brief 62f3, draft 5): the synthetic panel and trades array, the
sample of lines, the counts of the grid, the projection of the size of the four artifacts and `run_timing` itself.

Synthetic and hand-made data only: a timing panel drawn here, the fixture of the AS1 artifact test file, no file under
`data/`, no pull, no network. The timing run draws from one seed, the declaration's study timing seed, and no test
computes on its real value: every run patches it to a small test seed first, and the declaration's module and sign seeds
are patched to two more, so that a read of either would show. Each test name carries the number of the test table of the
brief (`test_NN_...`) and a letter after the number marks a second function of the same row.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import datetime
import inspect
import io
import os
import re
import resource
import signal
import sys
import time
import tokenize
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_sandbox_as1_artifacts import Small, small, write_small  # noqa: F401

from sandbox import EXPLORE_END_MS, as1_cells, book, x1_cells
from sandbox import as1_artifacts as art
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox import as1_timing as m
from sandbox.studies import as1_activity_states as study
from sandbox.studies import x1_cross_section as x1_study
from sandbox.studies import xs2_flow_activity as xs2

DRAWS = 100
# A sign draw count that differs from DRAWS, so that a run that swaps the two counts is seen.
SIGN_DRAWS_CUT = 120
# The shape of the small run: 45 coins, 200 days, 8 lines (the first four groups at the first pair, both delays).
SMALL_COINS, SMALL_DAYS, SMALL_LINES = 45, 200, 8
# The six seeds of this file, all in 49230 to 49259 and none reserved or own (test 35).
PANEL_SEED = 49231
OTHER_TEST_SEED = 49232
TEST_TIMING_SEED = 49233
TEST_MODULE_SEED = 49234
TEST_SIGN_SEED = 49235
TEST_CALIBRATION_TIMING_SEED = 49236
TEST_SEEDS = (
    PANEL_SEED,
    OTHER_TEST_SEED,
    TEST_TIMING_SEED,
    TEST_MODULE_SEED,
    TEST_SIGN_SEED,
    TEST_CALIBRATION_TIMING_SEED,
)
# The block of 30 seeds that the 62f1 ruling gives to this part, from 49230 to 49259, written as sums of the seeds so
# that the file holds no large literal besides the six seeds (ruling C8 of the brief).
BLOCK_FIRST = PANEL_SEED - 1
BLOCK_LAST = BLOCK_FIRST + 29
WHOLE_LINES = len(decl.trial_lines())  # the trial lines of the whole run: 208 cells at two delays
TEST_SOURCE = Path(__file__)
FIRST_LINE = (
    "Timing of study AS1: a synthetic panel, a sample of lines and the size of the artifacts. "
    "SANDBOX, exploration, no claim."
)
# The names of the declaration's seeds, held as text so that this file never reads one as an attribute (test 35).
STUDY_SEED_NAME = "STUDY_TIMING_SEED"
OWN_SEED_NAMES = (
    "MODULE_SEED",
    "SIGN_SEED",
    "CALIBRATION_SEED",
    "CALIBRATION_TIMING_SEED",
    STUDY_SEED_NAME,
    "VIEW_SEED",
    "TRIAL_SEED",
)
# What each seed of the declaration is, read before any test patches it.
REAL_SEEDS = {name: getattr(decl, name) for name in OWN_SEED_NAMES}
SENTINELS = {
    STUDY_SEED_NAME: TEST_TIMING_SEED,
    "MODULE_SEED": TEST_MODULE_SEED,
    "SIGN_SEED": TEST_SIGN_SEED,
    "CALIBRATION_TIMING_SEED": TEST_CALIBRATION_TIMING_SEED,
}


def patch_seeds(patcher: pytest.MonkeyPatch) -> None:
    """The declaration's study timing seed, module seed, sign seed and calibration timing seed set to test seeds."""
    for name, value in SENTINELS.items():
        patcher.setattr(decl, name, value)


def cheap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nulls cut to a few draws, the worker variable removed and the timing seed set to a test seed: the command
    times what it times, and a test only needs it to run. Every test that runs `run_timing` or `main` past argument
    parsing calls this first."""
    monkeypatch.setattr(study, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(study, "SIGN_DRAWS", SIGN_DRAWS_CUT)
    monkeypatch.delenv(study.WORKERS_ENV, raising=False)
    monkeypatch.setattr(decl, STUDY_SEED_NAME, TEST_TIMING_SEED)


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

RECORDED = ("timing_panel", "timing_trades", "score_part", "book_prepared", "write_artifacts", "project_bytes")


@dataclass
class Run:
    code: int
    printed: list[str]
    out: Path
    cell_seeds: list[int]
    sign_seeds: list[int]
    calls: dict[str, list[tuple[tuple[Any, ...], dict[str, Any], Any]]]
    states: dict[str, list[dict[str, Any]]]


@pytest.fixture(scope="module")
def small_run(tmp_path_factory: pytest.TempPathFactory) -> Run:
    """`run_timing` on 200 days, 45 coins, 8 lines and one worker, into an empty folder, with the draws cut, the four
    seeds of the declaration patched to test seeds and the calls of the engine recorded (and called through)."""
    out = tmp_path_factory.mktemp("as1_timing_small")
    cell_seeds: list[int] = []
    sign_seeds: list[int] = []
    calls: dict[str, list[tuple[tuple[Any, ...], dict[str, Any], Any]]] = {name: [] for name in RECORDED}
    states: dict[str, list[dict[str, Any]]] = {"timing_panel": [], "timing_trades": []}
    owners = {
        "timing_panel": m,
        "timing_trades": m,
        "score_part": study,
        "book_prepared": study,
        "write_artifacts": art,
        "project_bytes": m,
    }
    printed: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        cheap(mp)
        patch_seeds(mp)
        real_rng, real_sign = book.cell_rng, x1_cells.sign_matrix

        def spy_rng(module_seed: int, cell_id: str) -> Any:
            cell_seeds.append(module_seed)
            return real_rng(module_seed, cell_id)

        def spy_sign(days: np.ndarray, seed: int, *rest: Any, **kwargs: Any) -> Any:
            sign_seeds.append(seed)
            return real_sign(days, seed, *rest, **kwargs)

        mp.setattr(book, "cell_rng", spy_rng)
        mp.setattr(x1_cells, "sign_matrix", spy_sign)
        for name, owner in owners.items():
            real = getattr(owner, name)

            def wrapper(*args: Any, _real: Callable[..., Any] = real, _name: str = name, **kwargs: Any) -> Any:
                if _name in states:
                    bound = inspect.signature(_real).bind(*args, **kwargs)
                    states[_name].append(copy.deepcopy(bound.arguments["rng"].bit_generator.state))
                result = _real(*args, **kwargs)
                calls[_name].append((args, kwargs, result))
                return result

            mp.setattr(owner, name, wrapper)
        code = m.run_timing(out, SMALL_LINES, SMALL_DAYS, SMALL_COINS, 1, printed.append)
    return Run(code, printed, out, cell_seeds, sign_seeds, calls, states)


# 1. The constants and the sealed bound


def test_01_the_constants_and_the_sealed_bound() -> None:
    assert m.SIZE_LIMIT_BYTES == x1_study.SIZE_LIMIT_BYTES == xs2.SIZE_LIMIT_BYTES == 40 * 10**9
    assert m.REAL_DAYS == x1_study.REAL_DAYS == xs2.REAL_DAYS == 1_827
    assert m.PROJECTED_DAYS == (1_827, 3_000)
    epoch = datetime.date(1970, 1, 1)
    assert m.TIMING_START_DAY == xs2.TIMING_START_DAY == (datetime.date(2017, 1, 1) - epoch).days
    assert m.TIMING_DAYS == xs2.TIMING_DAYS == 2_900
    assert m.TIMING_COINS == xs2.TIMING_COINS == 400
    assert m.TIMING_MIN_DAYS == 40
    assert m.TIMING_MIN_COINS == len(book.COIN_SLIPPAGE_BPS) + 1 == 11
    assert m.TIMING_MIN_LINES == 2
    assert m.TIMING_MAX_DAYS == 2_922
    assert (m.TIMING_START_DAY + m.TIMING_MAX_DAYS) * book.DAY_MS == EXPLORE_END_MS
    last = epoch + datetime.timedelta(days=m.TIMING_START_DAY + m.TIMING_DAYS - 1)
    assert last == datetime.date(2024, 12, 9)
    assert (m.TIMING_START_DAY + m.TIMING_DAYS) * book.DAY_MS < EXPLORE_END_MS


def test_01_a_the_sealed_span() -> None:
    panel, _ = m.timing_panel(m.TIMING_MIN_COINS, m.TIMING_MAX_DAYS, np.random.default_rng(PANEL_SEED))
    assert int(panel.days[0]) == m.TIMING_START_DAY * book.DAY_MS
    assert int(panel.days[-1]) == EXPLORE_END_MS - book.DAY_MS
    art._refuse_sealed_days(panel.days, "t")  # returns without an error
    with pytest.raises(ValueError, match="sealed span"):
        m.timing_panel(m.TIMING_MIN_COINS, m.TIMING_MAX_DAYS + 1, np.random.default_rng(PANEL_SEED))
    # the engine's own guard still stands: a day on the end of exploration is refused
    days = np.array([EXPLORE_END_MS - book.DAY_MS, EXPLORE_END_MS], dtype=np.int64)
    with pytest.raises(art.ArtifactError):
        art._refuse_sealed_days(days, "t")


# 2. The seed


def seed_violations(source: str) -> list[str]:
    """What the brief forbids in the timing module: a read of the study timing seed outside `timing_seed` or a second
    read of it, an attribute named like another seed of the declaration, `getattr(decl, <seed name>)` with a constant,
    and a call of `default_rng` outside `timing_streams`."""
    found: list[str] = []
    readers: list[str | None] = []
    generators: set[str | None] = set()

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Attribute):
            if node.attr == STUDY_SEED_NAME:
                readers.append(function)
            elif node.attr in OWN_SEED_NAMES:
                found.append(f"an attribute named {node.attr}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value in OWN_SEED_NAMES
        ):
            found.append(f"getattr with the name {node.args[1].value}")
        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if called == "default_rng":
                generators.add(function)
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), None)
    if readers != ["timing_seed"]:
        found.append(f"the study timing seed is read in {readers}")
    if generators != {"timing_streams"}:
        found.append(f"default_rng is called in {sorted(str(g) for g in generators)}")
    return found


def test_02_the_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert m.timing_seed() == REAL_SEEDS[STUDY_SEED_NAME]  # read at the call, nothing is drawn from it
    monkeypatch.setattr(decl, STUDY_SEED_NAME, TEST_TIMING_SEED)
    assert m.timing_seed() == TEST_TIMING_SEED == 49233
    for bad in (decl.RESERVED_BLOCK[0], decl.SEEDS_IN_USE[0], True, "x"):
        monkeypatch.setattr(decl, STUDY_SEED_NAME, bad)
        with pytest.raises(ValueError, match="plain int"):
            m.timing_seed()
    assert seed_violations(inspect.getsource(m)) == []


def test_02_b_the_seed_walk_has_self_tests() -> None:
    proper = (
        f"def timing_seed():\n    return decl.{STUDY_SEED_NAME}\n\n"
        "def timing_streams(s):\n    return np.random.default_rng([s, 1])\n"
    )
    assert seed_violations(proper) == []
    caught = {
        "a second read": proper + f"\ndef other():\n    return decl.{STUDY_SEED_NAME}\n",
        "a read of the module seed": proper + "\ndef other():\n    return decl.MODULE_SEED\n",
        "a read of the sign seed": proper + "\ndef other():\n    return decl.SIGN_SEED\n",
        "getattr with a constant": proper + "\ndef other():\n    return getattr(decl, 'VIEW_SEED')\n",
        "a second generator": proper + "\ndef other():\n    return np.random.default_rng(1)\n",
        "no read at all": "def timing_streams(s):\n    return np.random.default_rng([s, 1])\n",
    }
    for what, source in caught.items():
        assert seed_violations(source), what


def test_02_a_the_streams() -> None:
    first, second = m.timing_streams(PANEL_SEED)
    draw_first, draw_second = first.standard_normal(5), second.standard_normal(5)
    assert np.array_equal(draw_first, np.random.default_rng([PANEL_SEED, 1]).standard_normal(5))
    assert np.array_equal(draw_second, np.random.default_rng([PANEL_SEED, 2]).standard_normal(5))
    sign_stream = np.random.default_rng(PANEL_SEED).standard_normal(5)
    assert not np.array_equal(draw_first, sign_stream) and not np.array_equal(draw_second, sign_stream)
    assert not np.array_equal(draw_first, draw_second)


# 3. The panel beside XS2's


def test_03_the_panel_equals_xs2s() -> None:
    assert m.SIGNAL_COINS == xs2.SIGNAL_COINS == tuple(sorted(book.COIN_SLIPPAGE_BPS))
    for coins, days in ((SMALL_COINS, SMALL_DAYS), (12, 60)):
        ours, our_funding = m.timing_panel(coins, days, np.random.default_rng(PANEL_SEED))
        theirs, their_funding = xs2.timing_panel(coins, days, seed=PANEL_SEED)
        assert np.array_equal(ours.days, theirs.days) and ours.symbols == theirs.symbols
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            assert np.array_equal(getattr(ours, name), getattr(theirs, name), equal_nan=True), name
        assert list(our_funding) == list(their_funding)
        for symbol, frame in our_funding.items():
            pd.testing.assert_frame_equal(frame, their_funding[symbol])
    # the ten signal coins live the whole panel, the others have ragged lives, and the shape is the real one
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS, np.random.default_rng(PANEL_SEED))
    at = [panel.symbols.index(s) for s in m.SIGNAL_COINS]
    assert panel.open.shape == (SMALL_DAYS, SMALL_COINS) and list(panel.symbols) == sorted(panel.symbols)
    assert book.has_bar(panel)[:, at].all() and (~book.has_bar(panel)).any()
    assert int(panel.days[0]) == m.TIMING_START_DAY * book.DAY_MS and int(panel.days[-1]) < EXPLORE_END_MS
    assert set(funding) == set(panel.symbols) and len(funding[panel.symbols[0]]) == 3 * SMALL_DAYS
    with pytest.raises(ValueError, match="at least 11 coins"):
        m.timing_panel(10, SMALL_DAYS, np.random.default_rng(PANEL_SEED))
    other, _ = m.timing_panel(SMALL_COINS, SMALL_DAYS, np.random.default_rng(OTHER_TEST_SEED))
    assert not np.array_equal(panel.close, other.close, equal_nan=True)


# 4. The trades array


def test_04_the_trades_array() -> None:
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS, np.random.default_rng(PANEL_SEED))
    trades = m.timing_trades(panel, np.random.default_rng([PANEL_SEED, 2]))
    bar = book.has_bar(panel)
    assert trades.dtype == np.float64 and trades.shape == panel.open.shape
    assert np.isnan(trades[~bar]).all() and np.isfinite(trades[bar]).all()
    assert (trades[bar] >= 1).all() and np.array_equal(trades[bar], np.floor(trades[bar]))
    # a hand rebuild of the two draws
    rng = np.random.default_rng([PANEL_SEED, 2])
    size = np.exp(rng.normal(np.log(m.TRADE_SIZE_QUOTE), m.TRADE_SIZE_LOG_SD, SMALL_COINS))
    daily = np.exp(m.TRADE_SIZE_DAY_SD * rng.standard_normal((SMALL_DAYS, SMALL_COINS)))
    by_hand = np.where(bar, np.floor(panel.quote_volume / (size[None, :] * daily)) + 1.0, np.nan)
    assert np.array_equal(trades, by_hand, equal_nan=True)
    # the count is not stuck at 1 (a trade size far above the quote volume of the panel would make it so)
    assert np.median(trades[bar]) >= 10
    assert (m.TRADE_SIZE_QUOTE, m.TRADE_SIZE_LOG_SD, m.TRADE_SIZE_DAY_SD) == (0.01, 0.5, 0.3)
    assert np.array_equal(trades, m.timing_trades(panel, np.random.default_rng([PANEL_SEED, 2])), equal_nan=True)
    assert not np.array_equal(trades, m.timing_trades(panel, np.random.default_rng(OTHER_TEST_SEED)), equal_nan=True)
    # every day with a bar is usable for all three signals, and the features accept the array
    usable = feat.usable_days(panel, trades)
    assert set(usable) == set(decl.SIGNALS)
    for name in decl.SIGNALS:
        assert np.array_equal(usable[name], bar), name
    market, _, _ = m.timing_market(panel, funding, np.random.default_rng([PANEL_SEED, 2]))
    assert feat.ActivityMarket(market.universe, trades).trades is trades
    stray = trades.copy()
    stray[~bar] = 1.0
    with pytest.raises(ValueError, match="without a bar"):
        feat.ActivityMarket(market.universe, stray)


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


def functions_constructing(tree: ast.AST, name: str) -> set[str]:
    """The functions of a module whose body calls `name` as a plain name or as an attribute of a module."""
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(call, ast.Call)
            and (
                (isinstance(call.func, ast.Name) and call.func.id == name)
                or (isinstance(call.func, ast.Attribute) and call.func.attr == name)
            )
            for call in ast.walk(node)
        )
    }


def test_05_the_market() -> None:
    panel, funding = m.timing_panel(SMALL_COINS, SMALL_DAYS, np.random.default_rng(PANEL_SEED))
    market, trades_seconds, scores_seconds = m.timing_market(panel, funding, np.random.default_rng([PANEL_SEED, 2]))
    assert isinstance(market, study.AS1Market) and market.panel is panel and market.universe.funding is funding
    assert market.kept == decl.SIGNALS and set(market.windows) == set(decl.SIGNALS)
    direct = feat.scores_from_activity(
        panel, market.trades, masked_months={s: () for s in decl.SIGNALS}, signals=decl.SIGNALS
    )
    assert len(market.scores.matrices) == len(direct.matrices) == 13
    assert set(market.scores.matrices) == set(direct.matrices)
    for key, matrix in direct.matrices.items():
        assert np.array_equal(market.scores.matrices[key], matrix, equal_nan=True), key
    assert trades_seconds >= 0.0 and scores_seconds >= 0.0
    assert isinstance(study.book_prepared(market), as1_cells.AS1Prepared)


def test_05_a_only_run_timing_builds_the_stand_in_market_and_only_main_runs_it() -> None:
    tree = ast.parse(inspect.getsource(m))
    assert functions_calling(tree, "timing_market") == {"run_timing"}
    assert functions_calling(tree, "run_timing") == {"main"}
    assert functions_constructing(tree, "AS1Market") == {"timing_market"}
    planted = ast.parse("def a():\n    timing_market(1)\n\ndef b():\n    pass\n")
    assert functions_calling(planted, "timing_market") == {"a"}
    planted = ast.parse("def a():\n    study.AS1Market(1)\n\ndef b():\n    pass\n")
    assert functions_constructing(planted, "AS1Market") == {"a"}


# 6. The memory reader


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_06_the_memory_reader_equals_xs2s(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(who: int) -> Any:
        return SimpleNamespace(ru_maxrss=2 * 10**6 if who == resource.RUSAGE_SELF else 3 * 10**6)

    monkeypatch.setattr(resource, "getrusage", fake)
    monkeypatch.setattr(sys, "platform", platform)
    scale = 1.0 / (1024.0 * 1024.0) if platform == "darwin" else 1.0 / 1024.0
    assert m._peak_memory_mb() == xs2._peak_memory_mb() == (2 * 10**6 * scale, 3 * 10**6 * scale)


# 7 to 9. The groups and the sample


def test_07_the_groups() -> None:
    groups = m.grid_groups()
    assert len(groups) == len(set(groups)) == 8
    assert set(groups) == {(c.weights, c.H, c.U) for c in decl.expand_cells()}
    assert list(groups) == sorted(groups)
    assert not any(hold == 1 and universe == 100 for _, hold, universe in groups)
    by_hand = [
        ("q5", 1, 30),
        ("q5", 1, 50),
        ("q5", 7, 30),
        ("q5", 7, 50),
        ("q5", 7, 100),
        ("q5", 28, 30),
        ("q5", 28, 50),
        ("q5", 28, 100),
    ]
    assert list(groups) == sorted(by_hand)


def test_08_the_sample() -> None:
    sample = m.size_sample_cells()
    ids = [decl.line_id(c) for c in sample]
    assert len(sample) == len(set(ids)) == 96
    assert set(ids) <= {decl.line_id(c) for c in decl.trial_lines()}
    for first, second in zip(sample[0::2], sample[1::2], strict=True):
        assert (first.delay, second.delay) == (0, 1) and dataclasses.replace(first, delay=1) == second
    assert {c.signal for c in sample} == set(decl.SIGNALS)
    assert m.SIZE_SAMPLE_PAIRS == (("avol", 1), ("ats", 1), ("vret", 7), ("avol", 30), ("ats", 30), ("vret", 30))
    assert {c.direction for c in sample} == {"mom"} and {c.delay for c in sample} == {0, 1}
    # the first 16 lines hold all eight groups, so a short sample still names every group
    assert {(c.weights, c.H, c.U) for c in sample[:16]} == set(m.grid_groups())
    assert [(c.signal, c.L) for c in sample[::16]] == list(m.SIZE_SAMPLE_PAIRS)


def test_09_the_samples_prefix() -> None:
    sample = m.size_sample_cells()
    assert m.timing_sample(2) == sample[:2]
    assert m.timing_sample(7) == m.timing_sample(6) == sample[:6]
    assert m.timing_sample(96) == m.timing_sample(500) == sample and len(m.timing_sample(500)) == 96
    assert m.timing_sample(SMALL_LINES) == sample[:8]
    for bad in (1, 0, -4):
        with pytest.raises(ValueError, match="at least 2"):
            m.timing_sample(bad)


# 10. The counts of the grid


def test_10_the_counts_of_the_grid() -> None:
    counts = m.grid_counts()
    assert sum(counts.book_lines.values()) == WHOLE_LINES == len(decl.trial_lines()) == 416
    assert len(counts.book_lines) == 16 and set(counts.book_lines.values()) == {26}
    assert counts.daily_lines == 425 == WHOLE_LINES + len(decl.control_ids())
    # the twin books of a group, computed here from the lines of the declaration
    expected: dict[tuple[str, int, int], int] = {}
    for line in decl.trial_lines():
        group = (line.weights, line.H, line.U)
        expected[group] = expected.get(group, 0) + (len(art.expected_books(line)) - 1 if line.delay == 0 else 0)
    assert dict(counts.book_twins) == expected and set(counts.book_twins) == set(m.grid_groups())
    # by hand: a group holds 26 delay-0 lines (13 pairs of a signal and a lookback times 2 directions) and every
    # lookback is at most 30, so each has `decl.STALE_LAG_STEPS` = 3 twin books: 78 a group, 624 in all
    assert max(max(v) for v in decl.LOOKBACKS_BY_SIGNAL.values()) <= decl.STALE_LAG_MAX_WINDOW
    assert decl.STALE_LAG_STEPS == 3
    assert set(counts.book_twins.values()) == {78}
    assert sum(counts.book_twins.values()) == 8 * 78 == 624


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


def test_11_the_group_sizes(small: Small, tmp_path: Path) -> None:  # noqa: F811 (the imported fixture small)
    write_small(small, tmp_path)
    for name, key in (
        (art.WEIGHTS_FILE, ("cell", "book")),
        (art.FUNDING_FILE, ("cell", "book")),
        (art.DAILY_FILE, ("cell",)),
    ):
        path = tmp_path / name
        ours = m._group_sizes(path, key)
        assert ours == hand_group_sizes(path, key), name
        assert ours and sum(rows for rows, _ in ours.values()) == pq.ParquetFile(path).metadata.num_rows
        assert all(size > 0 for _, size in ours.values())
        assert m._group_keys(pq.ParquetFile(path), key) == art._group_keys(pq.ParquetFile(path), key), name


def test_11_a_the_helpers_equal_the_writers(small: Small, tmp_path: Path) -> None:  # noqa: F811 (the imported fixture small)
    ok = next(r for r in small.scored[: len(small.lines)] if r.status == x1_cells.STATUS_OK)
    not_ok = next(r for r in small.scored[: len(small.lines)] if r.status != x1_cells.STATUS_OK)
    control = small.scored[len(small.lines)]
    assert isinstance(control, x1_cells.ControlResult)
    for result in (ok, not_ok, control):
        assert m._is_written_cell(result) == art._is_written_cell(result)
    assert (m._is_written_cell(ok), m._is_written_cell(not_ok), m._is_written_cell(control)) == (True, False, False)
    # a file with a row group of two key values is refused by the copy as by the original
    path = tmp_path / "two_keys.parquet"
    with pq.ParquetWriter(path, pa.schema([("cell", pa.string())])) as writer:
        writer.write_table(pa.table({"cell": ["a", "b"]}))
    with pytest.raises(art.ArtifactError):
        m._group_keys(pq.ParquetFile(path), ("cell",))
    with pytest.raises(art.ArtifactError):
        art._group_keys(pq.ParquetFile(path), ("cell",))


def test_12_the_samples(small: Small, tmp_path: Path) -> None:  # noqa: F811 (the imported fixture small)
    write_small(small, tmp_path)
    weights_path, funding_path = tmp_path / art.WEIGHTS_FILE, tmp_path / art.FUNDING_FILE
    samples = m.book_samples(small.lines, small.scored, weights_path, funding_path)
    figured = [k for k, result in enumerate(small.scored[: len(small.lines)]) if result.status == x1_cells.STATUS_OK]
    # the fixture has an all-NaN `vret` line at L = 14 and its delay-1 line, which have no figure
    assert 0 < len(figured) < len(small.lines)
    assert [s.line_id for s in samples] == [decl.line_id(small.lines[k]) for k in figured]
    weights = hand_group_sizes(weights_path, ("cell", "book"))
    funding = hand_group_sizes(funding_path, ("cell", "book"))
    for sample, k in zip(samples, figured, strict=True):
        line, result = small.lines[k], small.scored[k]
        twins = art.expected_books(line)[1:]
        assert sample.delay == line.delay and sample.group == (line.weights, line.H, line.U)
        assert sample.n_twins == (len(art.expected_books(line)) - 1 if line.delay == 0 else 0) == len(twins)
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


def wider_counts(counts: m.GridCounts) -> m.GridCounts:
    """The fixture's counts with one more group `("q5", 7, 30)` that the fixture's sample does not hold."""
    return m.GridCounts(
        book_lines={**counts.book_lines, ("q5", 7, 30, 0): 1, ("q5", 7, 30, 1): 1},
        book_twins={**counts.book_twins, ("q5", 7, 30): 2},
        daily_lines=counts.daily_lines,
    )


def test_13_the_projection_by_hand() -> None:
    book_sample, counts, rates = projection_fixture()
    # By hand, on 100 days. Own book per line-day, the largest of the samples of the kind (not their mean): weights at
    # delay 0 max(100 / 10, 100 / 20) = 10 and at delay 1 70 / 10 = 7, funding at delay 0 max(50 / 10, 80 / 20) = 5 and
    # at delay 1 30 / 10 = 3. Twin book per twin-day: weights max(60 / (2 x 10), 100 / (2 x 20)) = 3, funding
    # max(40 / (2 x 10), 40 / (2 x 20)) = 2. The mean of the two delay-0 samples would give 7.5, so a mean is refused.
    weights = 10 * 2 * 100 + 7 * 2 * 100 + 3 * 4 * 100
    funding = 5 * 2 * 100 + 3 * 2 * 100 + 2 * 4 * 100
    expected = {
        art.DAILY_FILE: round(1.5 * 5 * 100),
        art.WEIGHTS_FILE: weights,
        art.FUNDING_FILE: funding,
        art.FEATURES_FILE: round(0.25 * 4 * 100),
    }
    assert (weights, funding, expected[art.DAILY_FILE], expected[art.FEATURES_FILE]) == (4600, 2400, 750, 100)
    projection = m.project_bytes(book_sample, counts, rates, days=100)
    assert dict(projection.files) == expected and set(projection.files) == set(art.ARTIFACT_FILES)
    assert projection.days == 100 and projection.missing == ()
    assert projection.total == sum(expected.values()) == 4600 + 2400 + 750 + 100 == 7850
    assert len(projection.lines) == 4 and projection.lines[0].startswith(
        "weights.parquet: 4 book lines and 4 twin books"
    )
    means_figure = round(7.5 * 2 * 100 + 7 * 2 * 100 + 2.75 * 4 * 100)  # the figure a mean would give
    assert projection.files[art.WEIGHTS_FILE] != means_figure
    # on 50 days every per-day term halves
    half = m.project_bytes(book_sample, counts, rates, days=50)
    assert (half.files[art.WEIGHTS_FILE], half.files[art.FUNDING_FILE], half.files[art.DAILY_FILE]) == (2300, 1200, 375)
    assert half.files[art.FEATURES_FILE] == 50


def test_13_a_the_projection_equals_xs2s() -> None:
    book_sample, counts, rates = projection_fixture()
    theirs_book = [xs2.BookSample(**dataclasses.asdict(s)) for s in book_sample]
    theirs_rates = xs2.FileRates(**dataclasses.asdict(rates))
    for ours_counts in (counts, wider_counts(counts)):
        theirs_counts = xs2.GridCounts(ours_counts.book_lines, ours_counts.book_twins, ours_counts.daily_lines)
        for days in (100, 1_827):
            ours = m.project_bytes(book_sample, ours_counts, rates, days=days)
            theirs = xs2.project_bytes(theirs_book, theirs_counts, theirs_rates, days=days)
            assert ours.days == theirs.days and ours.total == theirs.total
            assert dict(ours.files) == dict(theirs.files)
            assert ours.missing == theirs.missing and ours.lines == theirs.lines
    for missing_kinds in (0, 1, 3):
        for n_coins in (11, 399, 400, 1_000):
            ours = m.projection_is_estimate(missing_kinds, n_coins)
            assert ours == xs2.projection_is_estimate(missing_kinds, n_coins)


def test_14_a_kind_with_no_sample() -> None:
    book_sample, counts, rates = projection_fixture()
    projection = m.project_bytes(book_sample, wider_counts(counts), rates, days=100)
    assert set(projection.missing) == {"book ('q5', 7, 30, 0)", "book ('q5', 7, 30, 1)", "twin ('q5', 7, 30)"}
    assert len(projection.missing) == 3  # a kind is named once, though two files estimate it
    # the delay-0 kind takes the largest delay-0 figure, 10 a line-day for weights and 5 for funding, the delay-1 kind
    # 7 and 3, and the group with no twin sample the largest twin figure, 3 and 2 a twin-day
    assert projection.files[art.WEIGHTS_FILE] == 4600 + 10 * 1 * 100 + 7 * 1 * 100 + 3 * 2 * 100 == 6900
    assert projection.files[art.FUNDING_FILE] == 2400 + 5 * 1 * 100 + 3 * 1 * 100 + 2 * 2 * 100 == 3600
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
    # by hand: test 13's kinds (weights 4600, funding 2400), the new group's own 20 / 10 = 2 and 10 / 10 = 1 a line-day
    # and twins 20 / (2 x 10) = 1 and 1 a twin-day, the unsampled kind and group at the LARGEST figures of the same
    # delay (own 10 and 5, twin 3 and 2), not the smallest (2 and 1, 1 and 1)
    assert projection.files[art.WEIGHTS_FILE] == 4600 + 2 * 1 * 100 + 1 * 2 * 100 + 10 * 1 * 100 + 3 * 2 * 100 == 6600
    assert projection.files[art.FUNDING_FILE] == 2400 + 1 * 1 * 100 + 1 * 2 * 100 + 5 * 1 * 100 + 2 * 2 * 100 == 3600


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
        ("more days than fit", new, {"days": m.TIMING_MAX_DAYS + 1}, "--days must be from 40"),
        ("10 coins", new, {"coins": 10}, "--coins must be at least 11"),
        ("1 line", new, {"lines": 1}, "--lines must be at least 2"),
    ]
    for what, out, options, message in cases:
        arguments = {"lines": 2, "days": 60, "coins": 12, **options}
        with pytest.raises(ValueError, match=message):
            m.run_timing(out, arguments["lines"], arguments["days"], arguments["coins"], 1, printed.append)
        assert printed == [], what
        assert not new.exists(), what
    assert [p.name for p in full.iterdir()] == ["keep.txt"]
    assert (full / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert a_file.read_text(encoding="utf-8") == "x"
    assert m.main(["--timing", "--out", str(full)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("bad input") and "empty folder" in captured.err
    assert [p.name for p in full.iterdir()] == ["keep.txt"]


# 17. No declared seed is drawn


def test_17_the_small_run_draws_on_the_timing_seed_only(small_run: Run) -> None:
    assert small_run.cell_seeds and small_run.sign_seeds  # at least one of each was recorded
    assert set(small_run.cell_seeds) == {TEST_TIMING_SEED}
    assert set(small_run.sign_seeds) == {TEST_TIMING_SEED}
    recorded = {*small_run.cell_seeds, *small_run.sign_seeds}
    other = {TEST_MODULE_SEED, TEST_SIGN_SEED, TEST_CALIBRATION_TIMING_SEED}
    assert not other & recorded and not other & set(decl.SEEDS_IN_USE)
    assert not {REAL_SEEDS["MODULE_SEED"], REAL_SEEDS["SIGN_SEED"]} & recorded


def test_17_a_what_draws_from_the_seed(small_run: Run) -> None:
    for name, key in (("timing_panel", 1), ("timing_trades", 2)):
        assert len(small_run.calls[name]) == 1, name
        assert len(small_run.states[name]) == 1, name
        assert small_run.states[name][0] == np.random.default_rng([TEST_TIMING_SEED, key]).bit_generator.state, name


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
            "trades array:",
            "scores of the whole panel:",
            "book scoring:",
            "preflight and starts:",
            "artifacts:",
            "book check,",
            "artifacts of the whole run at this rate:",
            "whole run at this rate:",
            "peak memory:",
            "lines scored:",
        ),
    )
    assert the_line(printed, "preflight and starts:") == (
        "preflight and starts: not timed (the stand-in universe has no preflight file and no per-coin reader records)"
    )
    at = positions(printed, ("lines scored:",))[0]
    for days in m.PROJECTED_DAYS:
        heading = positions(printed[at:], (f"artifact size projection on {days} days (",))[0] + at
        assert printed[heading] == f"artifact size projection on {days} days (208 cells with their delay arms):"
        assert len(decl.expand_cells()) == 208
        block = []
        for line in printed[heading + 1 :]:
            if not line.startswith("  "):
                break
            block.append(line)
        for name in art.ARTIFACT_FILES:
            matching = [line for line in block if line.startswith(f"  projected bytes of {name}: ")]
            assert len(matching) == 1 and re.fullmatch(r"  projected bytes of \S+: \d+", matching[0]), name
        assert len([line for line in block if line.startswith(f"  total on {days} days: ")]) == 1
        at = heading + 1 + len(block)
    tail = printed[at:]
    positions(tail, ("projection basis:", f"projection on {m.REAL_DAYS} days is UNDER the limit of 40000000000 bytes"))
    verdict = the_line(tail, "projection on ")
    assert "so this is an estimate and not a bound" in verdict  # 45 coins are fewer than the real panel's
    assert re.fullmatch(r"PROJECTED_TOTAL_BYTES \d+", printed[-1])


def test_19_the_small_run_leaves_nothing(small_run: Run) -> None:
    assert small_run.out.is_dir() and list(small_run.out.iterdir()) == []


def test_20_no_figure_of_a_cell(small_run: Run) -> None:
    panel, _ = m.timing_panel(SMALL_COINS, SMALL_DAYS, np.random.default_rng(PANEL_SEED))
    for line in small_run.printed:
        assert "as1-" not in line and "pSign" not in line, line
        assert not any(symbol in line for symbol in panel.symbols), line
    # the lines of the command hold no id of a line of the grid
    text = "\n".join(small_run.printed)
    assert not any(decl.line_id(c) in text for c in decl.trial_lines())


# 21 to 23. The printed total, the limit and the funding check line


def test_21_the_printed_total_is_the_projection(small_run: Run) -> None:
    recorded = small_run.calls["project_bytes"]
    assert [kwargs["days"] for _, kwargs, _ in recorded] == list(m.PROJECTED_DAYS)
    args, kwargs, result = next(entry for entry in recorded if entry[1]["days"] == m.REAL_DAYS)
    again = m.project_bytes(*args, **kwargs)
    printed_total = int(small_run.printed[-1].split()[1])
    assert printed_total == result.total == again.total and printed_total > 0
    book_sample, counts, rates = args
    ((_, _, report),) = small_run.calls["write_artifacts"]
    assert rates.daily_per_line_day == report.book.file_bytes[art.DAILY_FILE] / report.book.rows[art.DAILY_FILE]
    assert rates.features_per_coin_day == (
        report.features.file_bytes[art.FEATURES_FILE] / report.features.rows[art.FEATURES_FILE]
    )
    assert report.features.rows[art.FEATURES_FILE] == SMALL_COINS * SMALL_DAYS == 9000
    assert rates.coins == SMALL_COINS
    ((_, _, scored),) = small_run.calls["score_part"]
    cells = m.timing_sample(SMALL_LINES)
    figured = [decl.line_id(c) for c, r in zip(cells, scored, strict=False) if r.status == x1_cells.STATUS_OK]
    assert [s.line_id for s in book_sample] == figured and book_sample
    # the kinds the sample does not hold are named, once for each projected span
    assert result.missing
    not_sampled = [line for line in small_run.printed if line.startswith(f"  NOT SAMPLED: {len(result.missing)} kinds")]
    assert len(not_sampled) == len(m.PROJECTED_DAYS)
    assert counts == m.grid_counts()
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


def test_23_the_funding_check_line(small_run: Run) -> None:
    line = the_line(small_run.printed, "book check,")
    found = re.fullmatch(
        r"book check, funding re-derived from the settlements for (\d+) of (\d+) lines \(stride 1\): "
        r"(\d+\.\d+) s a line, (\d+) s for the whole run at this rate",
        line,
    )
    assert found is not None, line
    assert found.group(1) == found.group(2)  # stride 1 checks every line it rebuilt
    assert not any(printed_line.startswith("NOTE:") for printed_line in small_run.printed)
    source = inspect.getsource(m)
    assert "FUNDING_CHECK" not in source and "NOTE" not in source  # case-sensitive, so "note" is allowed
    assert not any(hasattr(m, name) for name in ("FUNDING_CHECK_LIMIT_SECONDS", "FUNDING_CHECK_STRIDE"))


# 24. A failure leaves nothing


@pytest.mark.parametrize("error_type", ["terminated", "artifact"])
def test_24_a_failure_leaves_nothing(error_type: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cheap(monkeypatch)

    def failing(
        prep: Any,
        funding: Any,
        scores: Any,
        panel: Any,
        cells: Any,
        control_list: Any,
        scored: Any,
        run_dir: Path,
        **kwargs: Any,
    ) -> Any:
        (run_dir / art.WEIGHTS_FILE).write_bytes(b"x")
        (run_dir / f"{art.DAILY_FILE}{art.PARTIAL_SUFFIX}").write_bytes(b"x")
        if error_type == "terminated":
            raise study.Terminated(study.TERMINATE_CODE)
        raise art.ArtifactError("the check refused the files")

    monkeypatch.setattr(art, "write_artifacts", failing)
    out = tmp_path / "failed"
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(study.Terminated if error_type == "terminated" else art.ArtifactError):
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
        prep: Any,
        funding: Any,
        scores: Any,
        panel: Any,
        cells: Any,
        control_list: Any,
        scored: Any,
        run_dir: Path,
        **kwargs: Any,
    ) -> Any:
        (run_dir / art.WEIGHTS_FILE).write_bytes(b"x")
        (run_dir / f"{art.FEATURES_FILE}{art.PARTIAL_SUFFIX}").write_bytes(b"x")
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # the handler runs before this returns
        raise AssertionError("the SIGTERM did not interrupt the writer")

    monkeypatch.setattr(art, "write_artifacts", failing)
    previous = signal.signal(signal.SIGTERM, outer)
    try:
        out = tmp_path / "terminated"
        with pytest.raises(study.Terminated) as caught:
            m.run_timing(out, 2, 100, 12, 1, lambda line: None)
        assert caught.value.code == study.TERMINATE_CODE == 143
        assert out.is_dir() and list(out.iterdir()) == []
        assert signal.getsignal(signal.SIGTERM) is outer
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_24_c_the_copy_of_the_handler_equals_the_studys() -> None:
    def seen(manager: Callable[[], Any]) -> tuple[type, Any, bool]:
        """What a manager raises on a real SIGTERM and whether it puts the old handler back."""
        before = signal.getsignal(signal.SIGTERM)
        with pytest.raises(study.Terminated) as caught:
            with manager():
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)  # the handler runs before this returns
        return type(caught.value), caught.value.code, signal.getsignal(signal.SIGTERM) is before

    ours, theirs = seen(m._sigterm_raises), seen(study._sigterm_raises)
    assert ours == theirs == (study.Terminated, study.TERMINATE_CODE, True)


# 25. The parser


def test_25_the_parser() -> None:
    parser = m.build_parser()
    args = parser.parse_args(["--timing", "--out", "x"])
    assert args.timing and args.out == "x"
    assert (args.lines, args.days, args.coins) == (96, m.TIMING_DAYS, m.TIMING_COINS)
    args = parser.parse_args(["--timing", "--out", "x", "--lines", "6", "--days", "60", "--coins", "12"])
    assert (args.lines, args.days, args.coins) == (6, 60, 12)
    for bad in ([], ["--out", "x"], ["--timing", "--lines", "x"], ["--preflight"]):
        with pytest.raises(SystemExit) as caught:
            parser.parse_args(bad)
        assert caught.value.code == 2, bad
    with pytest.raises(SystemExit) as caught:
        m.main(["--timing"])  # no --out
    assert caught.value.code == 2
    flags = {
        argument.value
        for node in ast.walk(ast.parse(inspect.getsource(m)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
        for argument in node.args
        if isinstance(argument, ast.Constant)
    }
    assert flags == {"--timing", "--out", "--lines", "--days", "--coins"}


def test_25_a_main_reads_the_worker_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    cheap(monkeypatch)
    monkeypatch.setenv(study.WORKERS_ENV, "7")  # an invalid count
    out = tmp_path / "workers"
    assert m.main(["--timing", "--out", str(out), "--days", "60", "--coins", "12", "--lines", "2"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and f"{study.WORKERS_ENV} must be at most" in captured.err
    assert not out.exists()


def test_25_b_run_timing_scores_on_the_workers_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The command scores on the worker count it was given. No pool is spawned here: the stand-in records what
    # `run_timing` passes and calls the scorer in place with one worker.
    cheap(monkeypatch)
    real = study.score_part
    seen: list[int] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        bound = inspect.signature(real).bind(*args, **kwargs)
        bound.apply_defaults()
        seen.append(bound.arguments["workers"])
        bound.arguments["workers"] = 1
        return real(*bound.args, **bound.kwargs)

    monkeypatch.setattr(study, "score_part", spy)
    printed: list[str] = []
    assert m.run_timing(tmp_path / "two", 2, SMALL_DAYS, 12, 2, printed.append) == 0
    assert seen == [2]
    assert printed[0].endswith(", 2 worker(s)")
    assert "on 2 worker(s)" in the_line(printed, "book scoring:")


# 26. The module's own source


def choice_violations(source: str) -> list[str]:
    """Every `# CHOICE:` comment block must name an original (XS2, X1 or C1m) in its consecutive comment lines."""
    comments = [
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    ]
    found: list[str] = []
    for position, (row, text) in enumerate(comments):
        if not text.startswith("# CHOICE:"):
            continue
        joined, last = text, row
        for next_row, next_text in comments[position + 1 :]:
            if next_row != last + 1:
                break
            joined += " " + next_text
            last = next_row
        if not any(name in joined for name in ("XS2", "X1", "C1m")):
            found.append(f"a CHOICE comment at line {row} names no original")
    return found


# The imports of the module, as the build brief lists them: (module, name) for `from module import name` and
# (module, None) for a plain `import module`.
ALLOWED_IMPORTS = frozenset(
    {
        ("__future__", "annotations"),
        ("argparse", None),
        ("contextlib", None),
        ("resource", None),
        ("signal", None),
        ("sys", None),
        ("threading", None),
        ("time", None),
        ("collections.abc", "Callable"),
        ("collections.abc", "Iterator"),
        ("collections.abc", "Mapping"),
        ("collections.abc", "Sequence"),
        ("dataclasses", "dataclass"),
        ("pathlib", "Path"),
        ("typing", "Any"),
        ("numpy", None),
        ("pandas", None),
        ("pyarrow.parquet", None),
        ("sandbox", "EXPLORE_END_MS"),
        ("sandbox", "book"),
        ("sandbox", "as1_artifacts"),
        ("sandbox", "as1_declaration"),
        ("sandbox", "as1_features"),
        ("sandbox", "as1_timing"),
        ("sandbox.studies", "as1_activity_states"),
        ("sandbox.x1_cells", "STATUS_OK"),
        ("sandbox.x1_cells", "CellResult"),
        ("sandbox.x1_cells", "ControlResult"),
        ("sandbox.x1_universe", "UniverseData"),
    }
)
FORBIDDEN_IMPORT_WORDS = ("xs2_", "c1m", "x1_cross_section", "as1_preflight", "random")
FORBIDDEN_ATTRIBUTES = {
    "carrier",
    "stale_lags",
    "warmup_days",
    "score_cell",
    "score_book_cell",
    "_cell_books",
    "cell_id",
    # the seeds of the declaration other than the study timing seed, which `seed_violations` holds to one read
    *(name for name in OWN_SEED_NAMES if name != STUDY_SEED_NAME),
}
FORBIDDEN_NAMES = {"cell", "carrier", "__import__"}


def imported_pairs(source: str) -> set[tuple[str, str | None]]:
    """The `(module, name)` of every import statement of a source text, anywhere in it."""
    pairs: set[tuple[str, str | None]] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            pairs.update((alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            pairs.update((node.module or "", alias.name) for alias in node.names)
    return pairs


def print_violations(tree: ast.AST) -> list[str]:
    """A call of `print` in any function but `main`."""
    found: list[str] = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            and function != "main"
        ):
            found.append(f"a call of print in {function}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return found


def source_violations(source: str) -> list[str]:
    """The import, name, seed and print rules of build brief 62f3 (test 33) on a source text, a message per breach."""
    found: list[str] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.name, None) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {alias.name}")
                for word in FORBIDDEN_IMPORT_WORDS:
                    if word in alias.name:
                        found.append(f"the word {word} in the import of {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                found.append("a relative import")
            for alias in node.names:
                if (module, alias.name) not in ALLOWED_IMPORTS:
                    found.append(f"import outside the allowed list: {module}.{alias.name}")
                if alias.name.startswith("_") and alias.name != "annotations":
                    found.append("an underscore name imported")
                for word in FORBIDDEN_IMPORT_WORDS:
                    if word in module or word in alias.name:
                        found.append(f"the word {word} in the import of {module}.{alias.name}")
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTRIBUTES:
                found.append(f"a use of the attribute {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                found.append(f"a use of the name {node.id}")
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("EXPLORE_END"):
                    found.append("a definition of EXPLORE_END")
        elif isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            if node.value in decl.OWN_SEEDS or decl.seed_is_reserved(node.value):
                found.append("an integer that is a reserved or own seed")
    return [*found, *print_violations(tree), *choice_violations(source)]


def test_26_the_modules_own_source() -> None:
    assert source_violations(inspect.getsource(m)) == []


# 27 and 28. The costs the run pays and the scaled figures


def test_27_the_costs_the_run_pays(small_run: Run) -> None:
    scored = small_run.calls["score_part"]
    assert len(scored) == 1
    args, kwargs, _ = scored[0]
    assert list(args[1]) == list(m.timing_sample(SMALL_LINES)) and len(args[1]) == SMALL_LINES
    assert list(args[2]) == list(decl.control_ids()) and len(args[2]) == 9
    assert kwargs == {
        "module_seed": TEST_TIMING_SEED,
        "sign_seed": TEST_TIMING_SEED,
        "workers": 1,
        "draws": DRAWS,
        "sign_draws": SIGN_DRAWS_CUT,
    }
    assert kwargs["draws"] == 100 != kwargs["sign_draws"] == 120  # the two counts of a different size
    assert len(small_run.calls["book_prepared"]) == 2  # once inside `score_part`, once by `run_timing`, as the run does
    written = small_run.calls["write_artifacts"]
    assert len(written) == 1 and written[0][1] == {"keep": True}
    market = args[0]
    assert written[0][0][1] is market.universe.funding
    assert written[0][0][2] is market.scores and written[0][0][3] is market.panel


def test_28_the_scaled_figures(small_run: Run) -> None:
    printed = small_run.printed
    scoring = re.fullmatch(
        r"book scoring: .*, (\d+\.\d+) s a line with the controls .*: (\d+\.\d+) hours\)",
        the_line(printed, "book scoring:"),
    )
    assert scoring is not None
    per_line, hours = float(scoring.group(1)), float(scoring.group(2))
    # CHOICE: as XS2's test 28, the printed seconds a line carry two decimals and the hours two, so the hours are the
    # seconds x 416 / 3600 within half a unit of the last printed digit of each: 0.005 x 416 / 3600 + 0.005 = 0.0056,
    # taken as 0.006. WHOLE_LINES is 416, not the 425 daily lines and not XS2's 320.
    assert WHOLE_LINES == 416
    assert abs(hours - per_line * WHOLE_LINES / 3600) <= 0.006
    check = re.fullmatch(
        r"book check, .*: (\d+\.\d+) s a line, (\d+) s for the whole run at this rate", the_line(printed, "book check,")
    )
    assert check is not None
    per_cell, whole = float(check.group(1)), int(check.group(2))
    # CHOICE: the same, in seconds, as XS2's test 28: 0.005 x 416 = 2.08 for the line's two decimals and 0.5 for the
    # whole seconds.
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
    # CHOICE: as XS2's test 28a, the module reads only `time.perf_counter` and each block it times makes no other call
    # of it. The writer keeps its own clock in `as1_artifacts`, so its seconds are real and are taken from the recorded
    # report. Every figure the module times itself has an exact value, computed here by hand.
    cheap(monkeypatch)
    step = 3600.0
    monkeypatch.setattr(m, "time", FakeClock(step))
    real_writer = art.write_artifacts
    reports: list[Any] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        report = real_writer(*args, **kwargs)
        reports.append(report)
        return report

    monkeypatch.setattr(art, "write_artifacts", record)
    printed: list[str] = []
    assert m.run_timing(tmp_path / "clock", SMALL_LINES, SMALL_DAYS, SMALL_COINS, 1, printed.append) == 0
    assert len(reports) == 1
    report = reports[0]
    head = re.fullmatch(
        rf"timing panel: {SMALL_COINS} coins, {SMALL_DAYS} days \(synthetic\), {SMALL_LINES} lines "
        r"\((\d+) with a figure\), 9 controls, 1 worker\(s\)",
        printed[0],
    )
    assert head is not None
    with_figure = int(head.group(1))
    assert 1 <= with_figure <= SMALL_LINES
    assert the_line(printed, "trades array:") == "trades array: 3600.0 s"
    assert the_line(printed, "scores of the whole panel:").startswith("scores of the whole panel: 3600.0 s (")
    # one step for 8 lines, charged to the lines: 450 s a line, x 416 / 3600 = 52 hours
    scoring = the_line(printed, "book scoring:")
    assert scoring.startswith("book scoring: 3600.0 s for 8 lines and 9 controls on 1 worker(s), 450.00 s a line ")
    assert scoring.endswith("at this rate on the same workers: 52.00 hours)")
    write_seconds = sum(r.write_seconds for r in (report.book, report.features))
    check_seconds = sum(r.check_seconds for r in (report.book, report.features))
    assert the_line(printed, "artifacts:") == (
        f"artifacts: prepare 3600.0 s, write {write_seconds:.1f} s, check {check_seconds:.1f} s, 3600.0 s in all"
    )
    # the check: the report's seconds over the lines it rebuilt, x 416
    check = report.book.check
    per_cell = report.book.check_seconds / max(check.cells_rebuilt, 1)
    whole_check = per_cell * WHOLE_LINES
    assert the_line(printed, "book check,") == (
        f"book check, funding re-derived from the settlements for {check.funding_cells_checked} of "
        f"{check.cells_rebuilt} lines (stride {check.funding_stride}): {per_cell:.2f} s a line, "
        f"{whole_check:.0f} s for the whole run at this rate"
    )
    # the prepare once, the book write per line with a figure x 416, the scaled check, the features write and check
    whole_artifacts = (
        step
        + report.book.write_seconds / max(with_figure, 1) * WHOLE_LINES
        + whole_check
        + report.features.write_seconds
        + report.features.check_seconds
    )
    assert the_line(printed, "artifacts of the whole run at this rate:") == (
        f"artifacts of the whole run at this rate: {whole_artifacts:.0f} s"
    )
    # the scores of the whole panel once, the scoring and the artifacts
    hours = (step + step / SMALL_LINES * WHOLE_LINES + whole_artifacts) / 3600
    assert the_line(printed, "whole run at this rate:").startswith(
        f"whole run at this rate: {hours:.2f} hours (scores, book scoring, prepare, artifacts, not timed: "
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
    # CHOICE: as XS2's test 29a, the brief's own fallback, kept as a second function so that both readings run: the same
    # command on a panel long enough for lines to have a figure, with the measuring of the written files patched to
    # find none. If the 40-day case of test 29 happens to produce a figure, both tests stay and the lead is told.
    cheap(monkeypatch)
    monkeypatch.setattr(m, "book_samples", lambda *args, **kwargs: [])
    out = tmp_path / "patched"
    assert m.main(["--timing", "--out", str(out), "--days", str(SMALL_DAYS), "--coins", "45", "--lines", "2"]) == 2
    captured = capsys.readouterr()
    assert "no book line of the sample has a figure" in captured.err
    assert "PROJECTED_TOTAL_BYTES" not in captured.out and "projection basis:" not in captured.out
    assert captured.out.startswith("timing panel: 45 coins, 200 days (synthetic), 2 lines (")
    assert out.is_dir() and list(out.iterdir()) == []


# 30. No hidden seed in the module


def test_30_the_module_holds_no_seed_value() -> None:
    for name, value in vars(m).items():
        if isinstance(value, int) and not isinstance(value, bool):
            assert not decl.seed_is_reserved(value) and value not in decl.OWN_SEEDS, name


# 31 and 32. The text rules


def text_rules(text: str) -> None:
    """ASCII only, no en or em dash, no line of hyphens alone, and no semicolon in a comment or a docstring."""
    assert all(ord(char) < 128 for char in text)
    for dash in ("\u2013", "\u2014"):
        assert dash not in text
    assert not re.search(r"^\s*-{3,}\s*$", text, flags=re.MULTILINE)
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            assert ";" not in tok.string, tok.string
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            doc = ast.get_docstring(node)
            assert doc is None or ";" not in doc, getattr(node, "name", "module")


def line_scan(text: str) -> list[str]:
    """The lines that name the end of exploration and let something other than the code set it (sealed test d)."""
    return [
        line
        for line in text.splitlines()
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line)
        and re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line)
    ]


def test_31_the_modules_text_rules() -> None:
    text = inspect.getsource(m)
    tree = ast.parse(text)
    docstring = ast.get_docstring(tree)
    assert docstring is not None and docstring.splitlines()[0] == FIRST_LINE
    text_rules(text)
    assert "pins" + "=" not in text
    assert not re.search(r"add_argument\([^)]*(explore|seal)", text, flags=re.IGNORECASE)
    assert not re.search(r"^EXPLORE_END(_MS)?\s*=", text, flags=re.MULTILINE)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            assert not any(isinstance(t, ast.Name) and t.id.startswith("EXPLORE_END") for t in node.targets)
    assert line_scan(text) == []
    # the helpers have self-tests, on lines built here so that this file does not hold the two words together
    flagged = "x = " + "EXPLORE" + "_END_MS  # os." + "environ"
    assert line_scan(flagged) == [flagged]
    assert line_scan("x = EXPLORE" + "_END_MS") == []
    planted_texts = (
        "x = 1  # a; b\n",  # a semicolon in a comment
        'def f():\n    """a; b"""\n',  # a semicolon in a docstring
        "x = '\u2014'\n",  # an em dash
        "x = 1\n---\n",  # a line of hyphens
        "x = '\u00e9'\n",  # a character outside ASCII
    )
    for planted in planted_texts:
        with pytest.raises(AssertionError):
            text_rules(planted)


def test_32_the_test_files_text() -> None:
    text = TEST_SOURCE.read_text(encoding="utf-8")
    text_rules(text)
    assert "pins" + "=" not in text


# 33. The source rules of the module


def test_33_the_import_list_is_the_briefs_exactly() -> None:
    source = inspect.getsource(m)
    assert imported_pairs(source) == ALLOWED_IMPORTS
    assert source_violations(source) == []


def test_33_a_the_helper_has_self_tests() -> None:
    clean = {
        "an import of argparse": "import argparse\n",
        "print in main": "def main():\n    print('x')\n",
        "a CHOICE that names XS2": "# CHOICE: copy of XS2's thing\nx = 1\n",
        "a CHOICE over two lines": "# CHOICE: first line\n# of the block, as C1m does\nx = 1\n",
        "a result's own attribute": "def f(result):\n    return result.status\n",
    }
    for what, snippet in clean.items():
        assert source_violations(snippet) == [], what
    bad = {
        "a study module of XS2": "from sandbox import xs2_cells",
        "a study module": "from sandbox.studies import xs2_flow_activity",
        "the X1 study": "from sandbox.studies import x1_cross_section",
        "the preflight": "from sandbox import as1_preflight",
        "random": "import random",
        "an underscore name": "from sandbox import _private",
        "a relative import": "from . import studies",
        "an own seed": f"x = {decl.OWN_SEEDS[0]}",
        "print in run_timing": "def run_timing():\n    print('x')\n",
        "the carrier": "x = decl.carrier(c)",
        "the name cell": "cell = 1",
        "cell_id": "x = book.cell_id(c)",
        "the module seed": "x = decl.MODULE_SEED",
        "a definition of the end": "EXPLORE_END_MS = 5",
        "a CHOICE with no original": "# CHOICE: a thing\nx = 1\n",
    }
    for what, snippet in bad.items():
        assert source_violations(snippet), what


def test_33_b_mutated_copies_of_the_module() -> None:
    real = inspect.getsource(m)
    swapped = real.replace("from sandbox import as1_artifacts as art", "from sandbox import xs2_cells")
    assert swapped != real and source_violations(swapped)
    inserted = real + "\n_value = decl.MODULE_SEED\n"
    assert source_violations(inserted)
    choice = real + "\n# CHOICE: a thing with no original\nx = 1\n"
    assert source_violations(choice)


# 34. No study module imported but the AS1 study


def studies_imported(source: str) -> set[str]:
    """The `sandbox.studies.*` modules named by the import statements of a source text."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "sandbox.studies":
                found.update(f"sandbox.studies.{alias.name}" for alias in node.names)
            elif module.startswith("sandbox.studies."):
                found.add(module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("sandbox.studies."))
    return found


def test_34_the_only_study_module_imported_is_the_as1_study() -> None:
    assert studies_imported(inspect.getsource(m)) == {"sandbox.studies.as1_activity_states"}
    assert studies_imported("from sandbox.studies import a, b\nimport sandbox.studies.c\n") == {
        "sandbox.studies.a",
        "sandbox.studies.b",
        "sandbox.studies.c",
    }


# 35. The seeds of this file


def test_35_the_seeds_of_this_file_are_taken_and_not_reserved() -> None:
    assert len(TEST_SEEDS) == 6 and len(set(TEST_SEEDS)) == 6
    assert (BLOCK_FIRST, BLOCK_LAST) == (min(TEST_SEEDS) - 1, min(TEST_SEEDS) + 28)
    for seed in TEST_SEEDS:
        assert isinstance(seed, int) and BLOCK_FIRST <= seed <= BLOCK_LAST
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed)
        assert seed not in decl.OWN_SEEDS
    tree = ast.parse(TEST_SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in OWN_SEED_NAMES, node.attr
        if isinstance(node, ast.keyword) and node.arg in ("seed", "module_seed", "sign_seed"):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                assert BLOCK_FIRST <= node.value.value <= BLOCK_LAST, node.value.value
        if isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            named = list(zip(positional[len(positional) - len(node.defaults) :], node.defaults, strict=True))
            named += [(a, d) for a, d in zip(node.kwonlyargs, node.kw_defaults, strict=True) if d is not None]
            for argument, default in named:
                if argument.arg == "seed":
                    assert isinstance(default, ast.Constant) and BLOCK_FIRST <= default.value <= BLOCK_LAST
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert not decl.seed_is_reserved(node.value), node.value
            assert node.value not in decl.OWN_SEEDS, node.value
            # no large literal other than the six seeds (ruling C8 of the brief)
            assert node.value < 10**4 or node.value in TEST_SEEDS, node.value
