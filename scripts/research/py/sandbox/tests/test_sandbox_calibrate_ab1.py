"""Tests for sandbox.calibrate_ab1, the design, per-panel compute, shards and merge of the calibration of study AB1
(build brief 37h, draft 2). Carried over from the tests of `calibrate_t1` with four kinds, AB1's cells and profiles.

Everything is synthetic and small: the panels are `DAYS` days long (a documented constant of this file, patched into
the module's `PANEL_DAYS`, which the registered design never changes) and the draws are `DRAWS` per null. No test draws
on a seed of the declaration. The seeds of this file are 37,800 to 37,899 only, and an autouse fixture makes any call of
`compute_panel` with another seed raise. A test that needs the module's registered-mode paths replaces the module's
`CALIBRATION_SEED` by a test seed first, and the tests that name the declared seeds only compare them.

Seeds of this file:

    37,800 and 37,801  the seed of the trial runs and of most tests, and a second one for the tests that need two
    37,810 and 37,811  the block and sign seeds that tie `draw_frames` to the study's `surrogate_frames`
    37,812             a generator that is given to a draw that must refuse
    37,820 to 37,829   the panels of the one-panel and stream tests
    37,860 to 37,866   a world of seven test seeds put into the declaration for the test of the import guard
    37,890             the seed that stands for the registered one in the tests of the registered mode
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import (
    ab1_declaration,
    ab1_profile,
    ab1_signals,
    ab1_synth,
    calibrate_ab1,
    calibrate_t1,
    calibrate_t1_lines,
    calibrate_x1,
    surrogates,
    t1_synth,
)
from sandbox.bars import DAY_MS, resample
from sandbox.calibrate_ab1 import CalibrationError, Part
from sandbox.studies import ab1_absorption_retest as study

SEED_LOW, SEED_HIGH = 37_800, 37_899
TEST_SEED = 37_800
OTHER_SEED = 37_801
DRAW_BLOCK_SEED = 37_810
DRAW_SIGN_SEED = 37_811
REFUSED_SEED = 37_812
PANEL_SEED = 37_820
STREAM_SEED = 37_822
REG_TEST_SEED = 37_890
DAYS = 40
DRAWS = 3
COMMIT = "a" * 40

# The table of "Calibration before the run", written here independently of the module: entry to its exits.
SPEC_TABLE = {
    "fp20": ("t10", "tr2"),
    "fp55": ("s2tp4", "s2t40"),
    "abs20": ("t10", "s2tp4"),
    "abs55": ("tr2", "s2t40"),
    "exh20": ("tr2", "s2t40"),
    "exh55": ("t10", "s2tp4"),
    "rt20": ("s2tp4", "s2t40"),
    "rt55": ("t10", "tr2"),
}
SPEC_EIGHT = [
    ("fp20", "t10"),
    ("fp55", "s2t40"),
    ("abs20", "s2tp4"),
    ("abs55", "tr2"),
    ("exh20", "s2t40"),
    ("exh55", "t10"),
    ("rt20", "s2tp4"),
    ("rt55", "tr2"),
]
# The flow cells of the 8-cell set, in table order: the cells of kind 3 when the part has the 8 cells.
SPEC_EIGHT_FLOW_IDS = (
    "ab1-abs20-s2tp4-1d-f-d0",
    "ab1-abs55-tr2-1d-f-d0",
    "ab1-exh20-s2t40-1d-f-d0",
    "ab1-exh55-t10-1d-f-d0",
)

_REAL_COMPUTE = calibrate_ab1.compute_panel


class SeedOutsideTheTests(AssertionError):
    """A test reached a panel of a seed outside the range of this file."""


@pytest.fixture(autouse=True)
def _block_other_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(design_: Any, kind: int, panel: int, *, registered: bool = False) -> Any:
        if not SEED_LOW <= int(design_["seed"]) <= SEED_HIGH:
            raise SeedOutsideTheTests("a test reached a panel of a seed outside the range of the tests")
        return _REAL_COMPUTE(design_, kind, panel, registered=registered)

    monkeypatch.setattr(calibrate_ab1, "compute_panel", guard)


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(calibrate_ab1, "PANEL_DAYS", DAYS)
    return DAYS


@pytest.fixture
def registered_as_test_seed(monkeypatch: pytest.MonkeyPatch) -> int:
    """The module's registered seed replaced by a test seed, so that the registered-mode paths run on it."""
    monkeypatch.setattr(calibrate_ab1, "CALIBRATION_SEED", REG_TEST_SEED)
    return REG_TEST_SEED


def _revision(tmp_path: Path, sha: str = COMMIT, name: str = "REVISION") -> Path:
    path = tmp_path / name
    path.write_text(sha + "\n", encoding="utf-8")
    return path


def _part(
    timeframes: tuple[str, ...] = ("1d",), cells: str = "8", panels: tuple[int, int, int, int] = (4, 0, 0, 0)
) -> Part:
    return Part(timeframes, cells, panels)


def _run(
    tmp_path: Path,
    folder: str,
    part: Part,
    count: int,
    *,
    seed: int = TEST_SEED,
    draws: int = DRAWS,
    shards: tuple[int, ...] | None = None,
) -> Path:
    out = tmp_path / folder
    revision = _revision(tmp_path)
    for index in range(count) if shards is None else shards:
        calibrate_ab1.run_trial(part, out, seed, index, count, draws=draws, revision_file=revision)
    return out


# 1. Constants, cells, the part


def test_the_constants_of_the_registered_design() -> None:
    assert calibrate_ab1.CALIBRATION_SEED == ab1_declaration.CALIBRATION_SEED
    assert calibrate_ab1.REGISTERED_DRAWS == 100
    assert calibrate_ab1.PANEL_DAYS == 1_500
    assert calibrate_ab1.KINDS == (0, 1, 2, 3)
    assert calibrate_ab1.BARS_KIND == {0: 0, 1: 1, 2: 2, 3: 0}
    assert calibrate_ab1.FLOW_LAW == {0: "plain", 1: "plain", 2: "persistent", 3: "persistent"}
    assert calibrate_ab1.NULL_CODES == {"block": 0, "sign": 1}
    assert calibrate_ab1.TIMEFRAME_ORDER == ("1d", "4h", "1h")
    assert study.TIMEFRAME_CODES == {"1h": 0, "4h": 1, "1d": 2}
    assert (calibrate_ab1.SIZE, calibrate_ab1.DELAY) == ("f", 0)
    d = calibrate_ab1.design(_part())
    assert d["study"] == "ab1-calibration"
    assert d["seed"] == ab1_declaration.CALIBRATION_SEED and d["draws"] == 100 and d["panelDays"] == 1_500
    assert d["blockBars"] == {"1h": 24, "4h": 6, "1d": 5}
    assert d["streams"] == {
        "draw": "default_rng([seed, kind code, timeframe code, panel, null code, draw])",
        "bars": "default_rng([seed, kind code, panel, 0])",
        "profiles": "default_rng([seed, kind code, panel, 1])",
        "flags": "default_rng([seed, kind code, panel, 2, timeframe code])",
    }
    assert d["barsKind"] == {"0": 0, "1": 1, "2": 2, "3": 0}
    assert d["flowLaw"] == {"0": "plain", "1": "plain", "2": "persistent", "3": "persistent"}
    assert d["costs"] == {symbol: study.cost_of(symbol) for symbol in t1_synth.SIGNAL_COINS}
    assert len(d["costs"]) == 10 and d["surrogateFrom"] == 1 and d["funding"] == "none" and d["baseline"] is False
    assert d["lines"]["tailChecks"] == 384 and d["lines"]["offsetChecks"] == 192
    assert d["lines"]["shiftFor1_5x"] == 0.156 and d["lines"]["alpha"] == 0.05
    assert d["noTradeFailPercent"] == 10
    assert d["signal"] == {
        "lookbacks": list(ab1_signals.LOOKBACKS),
        "referenceMin": ab1_signals.M_REFERENCE,
        "retestWindow": ab1_signals.RETEST_WINDOW,
        "buckets": ab1_profile.K,
    }
    assert d["signal"]["lookbacks"] == [20, 55] and d["signal"]["buckets"] == 48
    assert d["codeDigest"] == calibrate_x1.code_digest()


def test_the_sixteen_cells_and_the_eight_match_the_specification() -> None:
    sixteen = [(entry, exit_id) for entry, exits in SPEC_TABLE.items() for exit_id in exits]
    assert len(sixteen) == 16
    assert list(calibrate_ab1.CELLS_16) == sixteen
    assert list(calibrate_ab1.CELLS_8) == SPEC_EIGHT
    assert calibrate_ab1.CELL_SETS == {"16": calibrate_ab1.CELLS_16, "8": calibrate_ab1.CELLS_8}
    assert set(SPEC_EIGHT) <= set(sixteen)


def test_the_cell_tables_hold_the_properties_of_the_specification() -> None:
    entries = [entry for entry, _ in ab1_declaration.ENTRIES]
    exits = set(ab1_declaration.EXITS)
    assert len(entries) == 8 and len(exits) == 4
    # The 16: every entry twice, every exit four times, each flow family covers all four exits across its lookbacks.
    by_entry = Counter(entry for entry, _ in calibrate_ab1.CELLS_16)
    by_exit = Counter(exit_id for _, exit_id in calibrate_ab1.CELLS_16)
    assert set(by_entry) == set(entries) and set(by_entry.values()) == {2}
    assert set(by_exit) == exits and set(by_exit.values()) == {4}
    for family in ("abs", "exh"):
        assert {exit_id for entry, exit_id in calibrate_ab1.CELLS_16 if entry.startswith(family)} == exits
    # The 8: a subset of the 16, every entry once, every exit twice.
    assert set(calibrate_ab1.CELLS_8) <= set(calibrate_ab1.CELLS_16)
    by_entry_8 = Counter(entry for entry, _ in calibrate_ab1.CELLS_8)
    by_exit_8 = Counter(exit_id for _, exit_id in calibrate_ab1.CELLS_8)
    assert set(by_entry_8) == set(entries) and set(by_entry_8.values()) == {1}
    assert set(by_exit_8) == exits and set(by_exit_8.values()) == {2}
    assert len(set(calibrate_ab1.CELLS_16)) == 16 and len(set(calibrate_ab1.CELLS_8)) == 8


def test_is_flow_reads_the_entry_id() -> None:
    assert [calibrate_ab1.is_flow(entry) for entry in ("abs20", "abs55", "exh20", "exh55")] == [True] * 4
    assert [calibrate_ab1.is_flow(entry) for entry in ("fp20", "fp55", "rt20", "rt55")] == [False] * 4


def test_kind_three_holds_only_the_flow_cells_and_kinds_zero_to_two_hold_all() -> None:
    for cell_set, size, flow_size in (("16", 16, 8), ("8", 8, 4)):
        part = Part(("1d", "4h"), cell_set, (1, 1, 1, 1))
        table = calibrate_ab1.CELL_SETS[cell_set]
        for kind in (0, 1, 2):
            assert part.pairs_of(kind) == table and len(part.cells("1d", kind)) == size
            assert len(part.cell_ids("4h", kind)) == size
        flow = tuple(pair for pair in table if pair[0].startswith(("abs", "exh")))
        assert len(flow) == flow_size and part.pairs_of(3) == flow
        assert len(part.cells("1d", 3)) == flow_size and len(part.cell_ids("4h", 3)) == flow_size
        assert all(calibrate_ab1.is_flow(cell.entry) for cell in part.cells("1d", 3))
    # In the 8-cell set the four flow cells of kind 3 are these ids, in the order of the table.
    assert tuple(_part(panels=(0, 0, 0, 1)).cell_ids("1d", 3)) == SPEC_EIGHT_FLOW_IDS


def test_every_cell_is_a_real_line_id_of_the_declaration() -> None:
    real = {ab1_declaration.cell_id(cell): cell for cell in ab1_declaration.trial_lines()}
    for cell_set in ("16", "8"):
        for timeframe in calibrate_ab1.TIMEFRAME_ORDER:
            for kind in calibrate_ab1.KINDS:
                panels = tuple(1 if k == kind else 0 for k in calibrate_ab1.KINDS)
                part = Part((timeframe,), cell_set, panels)  # type: ignore[arg-type]
                ids = part.cell_ids(timeframe, kind)
                assert len(ids) == len(set(ids)) == len(part.pairs_of(kind))
                for text, cell in zip(ids, part.cells(timeframe, kind), strict=True):
                    assert text in real and real[text] == cell
                    assert ab1_declaration.parse_cell_id(text) == cell
                    assert (cell.size, cell.delay, cell.timeframe) == ("f", 0, timeframe)


def test_a_part_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(CalibrationError):
        Part((), "16", (1, 0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1h", "1d"), "16", (1, 0, 0, 0))  # not in the canonical order
    with pytest.raises(CalibrationError):
        Part(("1d", "1d"), "16", (1, 0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1w",), "16", (1, 0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "12", (1, 0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (0, 0, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (1, -1, 0, 0))
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (1, 0, 0))  # type: ignore[arg-type]
    with pytest.raises(CalibrationError):
        Part(("1d",), "16", (1, 0, 0, 0, 0))  # type: ignore[arg-type]
    # A cell set with no flow cell cannot carry panels of kind 3.
    monkeypatch.setitem(calibrate_ab1.CELL_SETS, "price", (("fp20", "t10"), ("rt20", "tr2")))
    Part(("1d",), "price", (1, 1, 1, 0))
    with pytest.raises(CalibrationError, match="no flow cell"):
        Part(("1d",), "price", (0, 0, 0, 1))
    assert calibrate_ab1.parse_timeframes("4h,1d") == ("1d", "4h")
    assert calibrate_ab1.parse_timeframes("1h") == ("1h",)
    for bad in ("", "1d,1d", "1w", "1d,,"):
        with pytest.raises(CalibrationError):
            calibrate_ab1.parse_timeframes(bad)
    assert calibrate_ab1.parse_kind_panels("1000,1000,300,1000") == (1_000, 1_000, 300, 1_000)
    for bad in ("1,2,3", "1,2,3,4,5", "01,2,3,4", "a,b,c,d", "-1,2,3,4"):
        with pytest.raises(CalibrationError):
            calibrate_ab1.parse_kind_panels(bad)
    assert Part.from_mapping(_part(("1d", "4h"), "16", (3, 2, 1, 1)).as_mapping()) == _part(
        ("1d", "4h"), "16", (3, 2, 1, 1)
    )
    with pytest.raises(CalibrationError):
        Part.from_mapping({"timeframes": ["1d"]})
    with pytest.raises(CalibrationError):
        Part.from_mapping({"timeframes": ["1d"], "cellSet": "8", "panels": [1, 0, 0]})


def test_the_setting_rule_and_the_bars_stream_of_a_panel(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    assert [calibrate_ab1.setting_of(k) for k in range(4)] == [1, 2, 1, 2]
    seen: list[tuple[int, int, float]] = []
    real_make = t1_synth.make_panel

    def spy(rng: np.random.Generator, kind: int, setting: int, days: int = 1_500, coins: int = 10) -> Any:
        seen.append((kind, setting, float(copy.deepcopy(rng).random())))
        assert days == DAYS and coins == 10
        return real_make(rng, kind, setting, days=days, coins=coins)

    monkeypatch.setattr(t1_synth, "make_panel", spy)
    des = calibrate_ab1.design(_part(panels=(0, 0, 0, 4)), TEST_SEED, DRAWS)
    for panel in range(4):
        calibrate_ab1.compute_panel(des, 3, panel)
    # Kind 3 has the bars law of kind 0, and the setting follows the panel.
    assert [(kind, setting) for kind, setting, _ in seen] == [(0, 1), (0, 2), (0, 1), (0, 2)]
    # The bars stream is [seed, kind code, panel, 0] with the kind code 3 itself, and the setting is not in it.
    expected = [float(np.random.default_rng([TEST_SEED, 3, panel, 0]).random()) for panel in range(4)]
    assert [value for _, _, value in seen] == expected and len(set(expected)) == 4


# 2. The design hash


def _hash(part: Part | None = None, seed: int = TEST_SEED, draws: int = DRAWS) -> str:
    return calibrate_ab1.design_hash(_part() if part is None else part, seed, draws)


def test_the_design_hash_is_stable_and_follows_the_arguments() -> None:
    base = _hash()
    assert base == _hash() and len(base) == 64
    assert (
        base
        == hashlib.sha256(
            calibrate_ab1.canonical_json(calibrate_ab1.design(_part(), TEST_SEED, DRAWS)).encode()
        ).hexdigest()
    )
    assert _hash(seed=OTHER_SEED) != base
    assert _hash(draws=DRAWS + 1) != base
    # The part: timeframes, cells and the panels of each kind.
    assert _hash(_part(("1d", "4h"))) != base
    assert _hash(_part(("4h",))) != base
    assert _hash(_part(cells="16")) != base
    for panels in ((5, 0, 0, 0), (4, 1, 0, 0), (4, 0, 1, 0), (4, 0, 0, 1), (0, 4, 0, 0)):
        assert _hash(_part(panels=panels)) != base
    assert calibrate_ab1.design_hash(_part()) != base


def test_the_design_hash_changes_with_each_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _hash()

    def moved(owner: Any, name: str, value: Any) -> str:
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, value)
            return _hash()

    assert moved(calibrate_ab1, "PANEL_DAYS", 1_501) != base
    assert moved(calibrate_ab1, "TAIL_CHECKS", 385) != base
    assert moved(calibrate_ab1, "OFFSET_CHECKS", 193) != base
    assert moved(calibrate_ab1, "NO_TRADE_FAIL_PERCENT", 11) != base
    assert moved(calibrate_t1_lines, "ALPHA", 0.04) != base
    assert moved(calibrate_t1_lines, "SHIFT_FOR_1_5X", 0.157) != base
    assert moved(calibrate_t1_lines, "TOLERANCE_FACTOR", 1.6) != base
    assert moved(calibrate_t1_lines, "SCORE_VARIANCE_SPEC", 0.986) != base
    assert moved(calibrate_t1_lines, "LEVELS", (0.01, 0.06)) != base
    assert moved(surrogates, "BLOCK_BARS", {**surrogates.BLOCK_BARS, "1d": 6}) != base
    assert moved(surrogates, "BLOCK_BARS", {**surrogates.BLOCK_BARS, "1h": 25}) != base
    assert moved(study, "cost_of", lambda symbol: 0.001) != base
    assert moved(study, "TIMEFRAME_CODES", {"1h": 0, "4h": 2, "1d": 1}) != base
    assert moved(calibrate_t1, "_synth_source_sha256", lambda: "0" * 64) != base
    assert moved(calibrate_ab1, "_flow_synth_source_sha256", lambda: "0" * 64) != base
    assert moved(calibrate_ab1, "code_digest", lambda: "0" * 64) != base
    assert moved(calibrate_ab1, "CELLS_16", calibrate_ab1.CELLS_16[::-1]) != base
    assert moved(calibrate_ab1, "CELLS_8", calibrate_ab1.CELLS_8[::-1]) != base
    assert moved(calibrate_ab1, "BARS_KIND", {0: 0, 1: 1, 2: 2, 3: 2}) != base
    assert moved(calibrate_ab1, "FLOW_LAW", {0: "plain", 1: "plain", 2: "persistent", 3: "plain"}) != base
    # The signal and profile constants that the calibration reads.
    assert moved(ab1_signals, "LOOKBACKS", (20, 56)) != base
    assert moved(ab1_signals, "M_REFERENCE", 31) != base
    assert moved(ab1_signals, "RETEST_WINDOW", 13) != base
    assert moved(ab1_profile, "K", 49) != base
    # Every numeric constant of the bars generator moves the hash, but the five that the design does not hold as such:
    # the default days and coins (the design holds `PANEL_DAYS` and the coin list) and three constants imported from
    # `bars` (the code digest covers them).
    unused = {"DEFAULT_DAYS", "DEFAULT_COINS", "HOUR_MS", "DAY_MS", "INTERVAL_MS"}

    def numeric_constants(module: Any, skip: set[str]) -> list[tuple[str, Any]]:
        found = []
        for name, value in vars(module).items():
            if not name.isupper() or name in skip:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float, dict)):
                continue
            if isinstance(value, dict):
                changed: Any = {**value, 1: value[1] + 1}
            elif isinstance(value, int):
                changed = value + 1
            else:
                changed = value * 1.5 + 0.01
            found.append((name, changed))
        return found

    bars_constants = numeric_constants(t1_synth, unused)
    assert len(bars_constants) >= 20
    for name, changed in bars_constants:
        assert moved(t1_synth, name, changed) != base, name
    # Every numeric constant of the flow generator moves the hash too, none is skipped.
    flow_constants = numeric_constants(ab1_synth, set())
    assert len(flow_constants) >= 15
    for name, changed in flow_constants:
        assert moved(ab1_synth, name, changed) != base, name


def test_the_design_holds_the_generators_constants_and_the_source_hashes() -> None:
    d = calibrate_ab1.design(_part(), TEST_SEED, DRAWS)
    assert d["synthSourceSha256"] == hashlib.sha256(Path(t1_synth.__file__).read_bytes()).hexdigest()
    assert d["flowSynthSourceSha256"] == hashlib.sha256(Path(ab1_synth.__file__).read_bytes()).hexdigest()
    s = d["synth"]
    assert s["halfLifeBars"] == {"1": 240, "2": 120}
    assert s["signalCoins"] == list(t1_synth.SIGNAL_COINS) and s["kindCodes"] == [0, 1, 2]
    assert s["sigmaH"] == t1_synth.SIGMA_H and s["jumpProb"] == t1_synth.JUMP_PROB
    f = d["flowSynth"]
    assert f["k"] == 48 and f["dirichletTotal"] == 96.0 and f["shareNoiseSd"] == 0.10
    assert f["regimeHalfLifeBars"] == 480 and f["rangeLookbackBars"] == 240 and f["unusableShare"] == 0.05
    assert f["laws"] == ["plain", "persistent"] and f["tauCap"] == 0.20 and f["plainC"] == -1.0
    assert d["part"] == {"timeframes": ["1d"], "cellSet": "8", "panels": [4, 0, 0, 0]}
    assert sorted(d["partCellIds"]) == ["0", "1", "2", "3"]
    assert d["partCellIds"]["0"]["1d"] == list(_part().cell_ids("1d", 0)) and len(d["partCellIds"]["0"]["1d"]) == 8
    assert d["partCellIds"]["3"]["1d"] == list(SPEC_EIGHT_FLOW_IDS)


# 3. One panel


def test_the_4h_and_1d_panels_are_the_resample_of_the_1h_panel(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, dict[str, pd.DataFrame]] = {}
    profiles_seen: dict[str, Any] = {}
    real_score = calibrate_ab1._score

    def spy(bars: Any, profiles: Any, timeframe: str, cells: Any) -> Any:
        seen.setdefault(timeframe, dict(bars))
        profiles_seen.setdefault(timeframe, dict(profiles))
        return real_score(bars, profiles, timeframe, cells)

    monkeypatch.setattr(calibrate_ab1, "_score", spy)
    part = Part(("1d", "4h", "1h"), "8", (0, 0, 2, 0))
    des = calibrate_ab1.design(part, TEST_SEED, 1)
    # Panel 1 uses setting 2, kind 2 has the asymmetric bars and a persistent law.
    calibrate_ab1.compute_panel(des, 2, 1)
    made = t1_synth.make_panel(ab1_synth.bars_rng(TEST_SEED, 2, 1), 2, 2, days=DAYS, coins=10)
    panel_1h, _ = ab1_synth.draw_profiles_1h(ab1_synth.profile_rng(TEST_SEED, 2, 1), made, "persistent")
    assert list(seen) == ["1d", "4h", "1h"]
    for timeframe in ("1d", "4h", "1h"):
        assert list(seen[timeframe]) == list(t1_synth.SIGNAL_COINS)
        assert list(profiles_seen[timeframe]) == list(t1_synth.SIGNAL_COINS)
        for symbol, frame in panel_1h.items():
            expected = frame if timeframe == "1h" else resample(frame, "1h", timeframe)[0]
            pd.testing.assert_frame_equal(seen[timeframe][symbol], expected)
            assert len(profiles_seen[timeframe][symbol].usable) == len(expected)
    assert len(seen["1d"]["BTCUSDT"]) == DAYS and len(seen["4h"]["BTCUSDT"]) == 6 * DAYS


def test_the_bars_of_kind_three_are_those_of_kind_zero_and_only_the_taker_volume_differs(small: int) -> None:
    bars, _ = calibrate_ab1.build_panel(PANEL_SEED, 3, 2, DAYS, ("1h",))
    # Kind (iv) has the bars law of kind (i): the same generator state gives the same bars, made here by hand.
    by_hand = t1_synth.make_panel(ab1_synth.bars_rng(PANEL_SEED, 3, 2), 0, 1, days=DAYS, coins=10)
    assert list(bars["1h"]) == list(by_hand) == list(t1_synth.SIGNAL_COINS)
    for symbol, frame in bars["1h"].items():
        pd.testing.assert_frame_equal(
            frame.drop(columns="takerBuyVolume"), by_hand[symbol].drop(columns="takerBuyVolume")
        )
        assert not np.array_equal(frame["takerBuyVolume"].to_numpy(), by_hand[symbol]["takerBuyVolume"].to_numpy())
    # The stream code is the kind code 3 and not the bars kind 0: kind code 0 gives other bars.
    other, _ = calibrate_ab1.build_panel(PANEL_SEED, 0, 2, DAYS, ("1h",))
    assert not np.array_equal(other["1h"]["BTCUSDT"]["close"].to_numpy(), bars["1h"]["BTCUSDT"]["close"].to_numpy())


def test_the_coarse_profiles_conserve_volume_and_the_flags_are_drawn_per_timeframe(small: int) -> None:
    bars, profiles = calibrate_ab1.build_panel(PANEL_SEED, 3, 1, DAYS, ("1d", "4h", "1h"))
    coins = list(t1_synth.SIGNAL_COINS)
    for timeframe, per_bar in (("4h", 4), ("1d", 24)):
        for symbol in coins:
            volume_1h = bars["1h"][symbol]["volume"].to_numpy()
            coarse = profiles[timeframe][symbol]
            expected = volume_1h.reshape(-1, per_bar).sum(axis=1)
            assert coarse.volume.shape == (len(expected), 48)
            np.testing.assert_allclose(coarse.volume.sum(axis=1)[coarse.usable], expected[coarse.usable], rtol=1e-9)
            np.testing.assert_allclose(bars[timeframe][symbol]["volume"].to_numpy(), expected, rtol=1e-9)
    # The flags: about 5% of the bars of each timeframe, a flagged bar has a NaN profile row, a usable one has none.
    bounds = {"1h": (0.04, 0.06), "4h": (0.03, 0.07), "1d": (0.01, 0.10)}
    for timeframe, (low, high) in bounds.items():
        flagged = np.concatenate([~profiles[timeframe][symbol].usable for symbol in coins])
        assert low < flagged.mean() < high, timeframe
        for symbol in coins:
            p = profiles[timeframe][symbol]
            bad = ~p.usable
            assert np.isnan(p.volume[bad]).all() and np.isnan(p.taker[bad]).all()
            assert not np.isnan(p.volume[~bad]).any() and not np.isnan(p.taker[~bad]).any()
            assert (p.reason[bad] == ab1_synth.FLAGGED_REASON).all() and (p.reason[~bad] == -1).all()
    # The flags of the timeframes are independent draws: the 4h flags are not the first 4h-many 1h flags.
    first_1h = ~profiles["1h"]["BTCUSDT"].usable
    first_4h = ~profiles["4h"]["BTCUSDT"].usable
    assert not np.array_equal(first_1h[: len(first_4h)], first_4h)


def test_the_streams_of_a_panel_follow_the_kind_code_the_panel_and_the_timeframe_code(
    small: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, tuple[int, ...]]] = []
    for name in ("bars_rng", "profile_rng", "flag_rng"):
        real = getattr(ab1_synth, name)

        def spy(*args: int, _name: str = name, _real: Any = real) -> Any:
            calls.append((_name, args))
            return _real(*args)

        monkeypatch.setattr(ab1_synth, name, spy)
    timeframes = ("1d", "4h", "1h")
    calibrate_ab1.build_panel(STREAM_SEED, 3, 5, DAYS, timeframes)
    # One bars stream, one profile stream and one flag stream per timeframe, each with the kind code 3 itself.
    assert calls == [
        ("bars_rng", (STREAM_SEED, 3, 5)),
        ("profile_rng", (STREAM_SEED, 3, 5)),
        ("flag_rng", (STREAM_SEED, 3, 5, 2)),
        ("flag_rng", (STREAM_SEED, 3, 5, 1)),
        ("flag_rng", (STREAM_SEED, 3, 5, 0)),
    ]
    monkeypatch.undo()
    monkeypatch.setattr(calibrate_ab1, "PANEL_DAYS", DAYS)
    base_bars, base_profiles = calibrate_ab1.build_panel(STREAM_SEED, 0, 1, DAYS, timeframes)
    # Another panel, or another kind code, gives other bars, other profiles and other flags.
    for kind, panel in ((0, 2), (3, 1)):
        bars, profiles = calibrate_ab1.build_panel(STREAM_SEED, kind, panel, DAYS, timeframes)
        for timeframe in timeframes:
            assert not np.array_equal(
                bars[timeframe]["BTCUSDT"]["close"].to_numpy(), base_bars[timeframe]["BTCUSDT"]["close"].to_numpy()
            )
            assert not np.array_equal(profiles[timeframe]["BTCUSDT"].usable, base_profiles[timeframe]["BTCUSDT"].usable)
    # Another timeframe code for 4h changes the 4h flags and nothing else: the bars, the 1h and 1d flags and the
    # profiles do not depend on a timeframe code.
    with monkeypatch.context() as patch:
        patch.setattr(study, "TIMEFRAME_CODES", {"1h": 0, "4h": 7, "1d": 2})
        bars, profiles = calibrate_ab1.build_panel(STREAM_SEED, 0, 1, DAYS, timeframes)
    for timeframe in timeframes:
        for symbol in t1_synth.SIGNAL_COINS:
            pd.testing.assert_frame_equal(bars[timeframe][symbol], base_bars[timeframe][symbol])
    for symbol in t1_synth.SIGNAL_COINS:
        for timeframe in ("1h", "1d"):
            same, base = profiles[timeframe][symbol], base_profiles[timeframe][symbol]
            np.testing.assert_array_equal(same.usable, base.usable)
            np.testing.assert_array_equal(same.volume, base.volume)
            np.testing.assert_array_equal(same.taker, base.taker)
    changed, base_4h = profiles["4h"]["BTCUSDT"], base_profiles["4h"]["BTCUSDT"]
    assert not np.array_equal(changed.usable, base_4h.usable)
    both = changed.usable & base_4h.usable
    np.testing.assert_array_equal(changed.volume[both], base_4h.volume[both])
    np.testing.assert_array_equal(changed.taker[both], base_4h.taker[both])


def test_a_draw_is_the_study_scored_on_an_independently_derived_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    days = 150  # long enough for the price cells to trade
    monkeypatch.setattr(calibrate_ab1, "PANEL_DAYS", days)
    kind, panel, draw, timeframe = 1, 3, 2, "1d"
    des = calibrate_ab1.design(_part(("1d",), "16", (0, 4, 0, 0)), TEST_SEED, DRAWS)
    record = _REAL_COMPUTE(des, kind, panel)[timeframe]
    # An independent derivation: the panel of setting 2 (panel 3 is odd) from [seed, kind, panel, 0], its profiles from
    # [seed, kind, panel, 1], the 1d flags from [seed, kind, panel, 2, 2] (the timeframe code of 1d is 2), and the
    # draws from [seed, kind, timeframe code, panel, null code, draw].
    made = t1_synth.make_panel(np.random.default_rng([TEST_SEED, kind, panel, 0]), 1, 2, days=days, coins=10)
    frames_1h, buckets = ab1_synth.draw_profiles_1h(np.random.default_rng([TEST_SEED, kind, panel, 1]), made, "plain")
    bars = t1_synth.panels_for(frames_1h)[timeframe]
    flags = ab1_synth.draw_flags(np.random.default_rng([TEST_SEED, kind, panel, 2, 2]), len(bars["BTCUSDT"]), 10)
    profiles = {}
    for j, symbol in enumerate(t1_synth.SIGNAL_COINS):
        volume, taker = ab1_synth.coarse_profiles(
            frames_1h[symbol], buckets[symbol][0], buckets[symbol][1], bars[symbol], DAY_MS
        )
        profiles[symbol] = ab1_synth.as_profiles(volume, taker, flags[:, j])
    costs = {symbol: study.cost_of(symbol) for symbol in bars}
    cells = [ab1_declaration.parse_cell_id(text) for text in record.cell_ids]

    def figures(frames: dict[str, pd.DataFrame], profs: dict[str, Any]) -> list[float]:
        scored = study.score_real(frames, timeframe, costs, None, profiles_by_symbol=profs, lines=cells, baseline=False)
        return [scored[text].figure for text in record.cell_ids]

    assert list(record.real) == figures(bars, profiles)
    block_rng = np.random.default_rng([TEST_SEED, kind, 2, panel, 0, draw])
    block, _, block_sources = surrogates.joint_surrogates(
        dict(bars), DAY_MS, surrogates.BLOCK_BARS["1d"], block_rng, with_source=True
    )
    block_profiles = {symbol: study.carry_profiles(profiles[symbol], block_sources[symbol]) for symbol in bars}
    assert list(record.block[:, draw]) == figures({symbol: block[symbol] for symbol in bars}, block_profiles)
    sign_rng = np.random.default_rng([TEST_SEED, kind, 2, panel, 1, draw])
    signed, sign_sources = surrogates.joint_sign_surrogates(dict(bars), DAY_MS, sign_rng, with_source=True)
    sign_profiles = {symbol: study.carry_profiles(profiles[symbol], sign_sources[symbol]) for symbol in bars}
    assert list(record.sign[:, draw]) == figures({symbol: signed[symbol] for symbol in bars}, sign_profiles)
    # The two nulls differ, the draws differ, and the same call twice gives the same record.
    assert record.real_trades.sum() > 0 and np.abs(record.real).sum() > 0
    assert not np.array_equal(record.block[:, draw], record.sign[:, draw])
    assert not np.array_equal(record.block[:, 0], record.block[:, 1])
    again = _REAL_COMPUTE(des, kind, panel)[timeframe]
    for name in ("real", "block", "sign", "real_trades", "block_trades", "sign_trades", "skipped"):
        assert getattr(again, name).tobytes() == getattr(record, name).tobytes()
    assert record.real.dtype == record.block.dtype == record.sign.dtype == np.float64
    assert record.cell_ids == part_ids(des, kind, timeframe)


def part_ids(des: dict[str, Any], kind: int, timeframe: str) -> tuple[str, ...]:
    return Part.from_mapping(des["part"]).cell_ids(timeframe, kind)


def test_the_draw_function_is_tied_to_the_studys(small: int) -> None:
    bars_by_timeframe, profiles_by_timeframe = calibrate_ab1.build_panel(PANEL_SEED, 0, 0, DAYS, ("1d", "4h", "1h"))
    for timeframe in ("1d", "4h", "1h"):
        bars, profiles = bars_by_timeframe[timeframe], profiles_by_timeframe[timeframe]
        for null, study_null in (("block", study.NULL_NAME), ("sign", study.SIGN_NULL_NAME)):
            seed = DRAW_BLOCK_SEED if null == "block" else DRAW_SIGN_SEED
            rng = np.random.default_rng(study.draw_stream(seed, timeframe, 5))
            mine, carried, share = calibrate_ab1.draw_frames(bars, profiles, timeframe, null, rng)
            task = study.DrawTask(timeframe, study_null, 5)
            theirs, their_carried, their_share = study.surrogate_frames(
                bars, profiles, task, DRAW_BLOCK_SEED, DRAW_SIGN_SEED
            )
            assert list(mine) == list(bars) == list(carried) and share == their_share
            for symbol in bars:
                pd.testing.assert_frame_equal(mine[symbol], theirs[symbol])
                for field in ("volume", "taker", "usable", "reason"):
                    np.testing.assert_array_equal(
                        getattr(carried[symbol], field), getattr(their_carried[symbol], field)
                    )
    with pytest.raises(ValueError):
        calibrate_ab1.draw_frames(bars, profiles, "1h", "other", np.random.default_rng(REFUSED_SEED))


def test_a_draw_is_scored_on_the_profiles_the_surrogate_bars_carry(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[dict[str, Any], dict[str, Any]]] = []
    real_score = study.score_real

    def spy(bars: Any, timeframe: str, costs: Any, funding: Any = None, **kwargs: Any) -> Any:
        calls.append((dict(bars), dict(kwargs["profiles_by_symbol"])))
        return real_score(bars, timeframe, costs, funding, **kwargs)

    monkeypatch.setattr(study, "score_real", spy)
    des = calibrate_ab1.design(_part(("1d",), "8", (1, 0, 0, 0)), TEST_SEED, 2)
    _REAL_COMPUTE(des, 0, 0)
    # One real call, then the 2 block draws, then the 2 sign draws.
    assert len(calls) == 1 + 2 + 2
    real_bars, real_profiles = calls[0]
    sign_bars, sign_profiles = calls[3]
    rng = calibrate_ab1.draw_rng(TEST_SEED, 0, "1d", 0, "sign", 0)
    frames, sources = surrogates.joint_sign_surrogates(dict(real_bars), DAY_MS, rng, with_source=True)
    flipped_seen = 0
    for symbol in real_bars:
        pd.testing.assert_frame_equal(sign_bars[symbol], frames[symbol])
        source = sources[symbol]
        flipped_seen += int(source.flipped.sum())
        real_one, got = real_profiles[symbol], sign_profiles[symbol]
        volume, taker = real_one.volume[source.index].copy(), real_one.taker[source.index].copy()
        flipped = source.flipped
        volume[flipped], taker[flipped] = ab1_profile.mirror(volume[flipped], taker[flipped])
        np.testing.assert_array_equal(got.volume, volume)
        np.testing.assert_array_equal(got.taker, taker)
        np.testing.assert_array_equal(got.usable, real_one.usable[source.index])
        # A flipped bar's profile is the reversed profile of its source bar, and so is not the source row itself.
        rows = np.flatnonzero(source.flipped & real_one.usable[source.index])
        if rows.size:
            first = int(rows[0])
            np.testing.assert_array_equal(got.volume[first], real_one.volume[source.index[first]][::-1])
    assert flipped_seen > 0
    # A surrogate is scored on carried profiles, not on the profiles of the real bars in their own order.
    assert any(
        not np.array_equal(sign_profiles[symbol].volume, real_profiles[symbol].volume, equal_nan=True)
        for symbol in real_bars
    )


def test_a_cell_with_no_trade_has_the_figure_zero_and_a_trade_count_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_ab1, "PANEL_DAYS", 30)
    des = calibrate_ab1.design(_part(("1d",), "16", (2, 0, 0, 0)), TEST_SEED, DRAWS)
    record = _REAL_COMPUTE(des, 0, 0)["1d"]
    # The 55-bar lookbacks need 55 bars and the panel has 30 days, so those eight cells cannot trade.
    idle = [j for j, text in enumerate(record.cell_ids) if "55" in text.split("-")[1]]
    assert len(idle) == 8
    for j in idle:
        assert record.real[j] == 0.0 and record.real_trades[j] == 0
        assert (record.block[j] == 0.0).all() and (record.sign[j] == 0.0).all()
        assert record.block_trades[j] == 0.0 and record.sign_trades[j] == 0.0
    assert record.real_trades.dtype == np.int64 and (record.real_trades >= 0).all()
    assert (record.skipped == 0.0).all() and record.skipped.shape == (10,)


def test_the_registered_seed_is_refused_by_compute_panel_without_the_flag_before_any_draw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn: list[Any] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        drawn.append(args)
        raise AssertionError("a stream or a panel was made before the refusal")

    # A spy on the first stream of a panel and on the panel itself: the refusal must come before both.
    monkeypatch.setattr(ab1_synth, "bars_rng", refuse)
    monkeypatch.setattr(t1_synth, "make_panel", refuse)
    des = calibrate_ab1.design(_part())
    assert des["seed"] == ab1_declaration.CALIBRATION_SEED
    with pytest.raises(CalibrationError, match="registered mode only"):
        _REAL_COMPUTE(des, 0, 0)
    assert drawn == []
    # The same refusal on a test seed that stands for the registered one, and the refusals of a bad kind and panel.
    monkeypatch.setattr(calibrate_ab1, "CALIBRATION_SEED", REG_TEST_SEED)
    with pytest.raises(CalibrationError, match="registered mode only"):
        _REAL_COMPUTE(calibrate_ab1.design(_part(), REG_TEST_SEED, DRAWS), 0, 0)
    other = calibrate_ab1.design(_part(), TEST_SEED, DRAWS)
    with pytest.raises(ValueError, match="kind"):
        _REAL_COMPUTE(other, 4, 0)
    with pytest.raises(ValueError, match="panel"):
        _REAL_COMPUTE(other, 0, -1)
    assert drawn == []


# 4. Seeds


FORBIDDEN_NAMES = frozenset(
    {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CASE_SEED",
        "STUDY_TIMING_SEED",
        "CALIBRATION_TIMING_SEED",
        "CALIBRATION_SMOKE_SEED",
    }
)
# The calls whose arguments are seeds: the generators, the panels and the draws, and the helpers of the test files that
# seed a run. `design`, `design_hash`, `run_trial` and `_run_shard` are not listed for the module itself, because its
# registered mode passes the registered seed to them by design, to a function that refuses it without the flag.
MODULE_DRAWING_CALLS = frozenset(
    {
        "default_rng",
        "draw_stream",
        "bars_rng",
        "profile_rng",
        "flag_rng",
        "draw_rng",
        "panel_rng",
        "make_panel",
        "build_panel",
        "compute_panel",
        "_time_panel",
    }
)
TEST_DRAWING_CALLS = MODULE_DRAWING_CALLS | frozenset(
    {"_REAL_COMPUTE", "design", "design_hash", "_hash", "run_trial", "_run", "_record", "_write_merged"}
)


def seed_problems(
    source: str, low: int | None, high: int | None, calls: frozenset[str] = MODULE_DRAWING_CALLS
) -> list[str]:
    """What the source names inside a call that draws: a seed name of the declaration or an integer of 1,000 or more.
    When `low` and `high` are given, an integer of 1,000 or more must lie between them. A module-level integer constant
    that is used as an argument is resolved to its value."""
    tree = ast.parse(source)
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and type(node.value.value) is int
    }
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    problems: list[str] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in calls:
            continue
        for node in [*call.args, *(keyword.value for keyword in call.keywords)]:
            for sub in ast.walk(node):
                value: int | None = None
                if isinstance(sub, ast.Attribute) and sub.attr in FORBIDDEN_NAMES:
                    problems.append(f"line {sub.lineno}: {sub.attr} in a call of {name}")
                if isinstance(sub, ast.Name):
                    if sub.id in FORBIDDEN_NAMES:
                        problems.append(f"line {sub.lineno}: {sub.id} in a call of {name}")
                    value = constants.get(sub.id)
                if isinstance(sub, ast.Constant) and type(sub.value) is int:
                    value = sub.value
                if value is None or value < 1_000:
                    continue
                if value in forbidden:
                    problems.append(f"line {sub.lineno}: a declared seed in a call of {name}")
                elif low is not None and high is not None and not low <= value <= high:
                    problems.append(f"line {sub.lineno}: {value} is outside the seeds of the file, in a call of {name}")
    return problems


def seed_arithmetic(source: str) -> list[int]:
    """The lines of an arithmetic expression (`seed + 1`, `2 * seed`) that has a seed in it, by name."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.BinOp):
            continue
        for sub in ast.walk(node):
            name = sub.id if isinstance(sub, ast.Name) else sub.attr if isinstance(sub, ast.Attribute) else ""
            if "seed" in name.lower():
                lines.append(node.lineno)
                break
    return lines


def test_the_three_seed_constants_are_the_declared_ones_and_three_different_seeds() -> None:
    assert calibrate_ab1.CALIBRATION_SEED == ab1_declaration.CALIBRATION_SEED
    assert calibrate_ab1.TIMING_SEED == ab1_declaration.CALIBRATION_TIMING_SEED
    assert calibrate_ab1.SMOKE_SEED == ab1_declaration.CALIBRATION_SMOKE_SEED
    chosen = {calibrate_ab1.CALIBRATION_SEED, calibrate_ab1.TIMING_SEED, calibrate_ab1.SMOKE_SEED}
    assert len(chosen) == 3 and chosen <= set(ab1_declaration.OWN_SEEDS)
    calibrate_ab1._check_own_seeds()


def test_the_import_guard_refuses_a_clash(monkeypatch: pytest.MonkeyPatch) -> None:
    # A world of seven test seeds put into the declaration and the module, so that no declared seed is named here.
    names = (
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CASE_SEED",
        "STUDY_TIMING_SEED",
        "CALIBRATION_TIMING_SEED",
        "CALIBRATION_SMOKE_SEED",
    )
    world = (37_860, 37_861, 37_862, 37_863, 37_864, 37_865, 37_866)
    for name, value in zip(names, world, strict=True):
        monkeypatch.setattr(ab1_declaration, name, value)
    monkeypatch.setattr(ab1_declaration, "OWN_SEEDS", world)
    monkeypatch.setattr(calibrate_ab1, "CALIBRATION_SEED", 37_862)
    monkeypatch.setattr(calibrate_ab1, "TIMING_SEED", 37_865)
    monkeypatch.setattr(calibrate_ab1, "SMOKE_SEED", 37_866)
    calibrate_ab1._check_own_seeds()
    clashes = (
        ("TIMING_SEED", 37_860),  # the module seed of the study run
        ("TIMING_SEED", 37_861),  # the sign seed
        ("TIMING_SEED", 37_863),  # the case seed
        ("TIMING_SEED", 37_864),  # the study's timing seed
        ("SMOKE_SEED", 37_860),
        ("SMOKE_SEED", 37_861),
        ("SMOKE_SEED", 37_863),
        ("SMOKE_SEED", 37_864),
        ("SMOKE_SEED", 37_865),  # the same as the timing seed
        ("TIMING_SEED", 37_866),  # the same as the smoke seed
        ("TIMING_SEED", 37_899),  # not a seed of the declaration
        ("SMOKE_SEED", 37_899),
        ("CALIBRATION_SEED", 37_865),  # the same as the timing seed
        ("CALIBRATION_SEED", 37_899),
        ("CALIBRATION_SEED", 37_860),  # a seed of the study run is no calibration seed either
        ("CALIBRATION_SEED", 37_861),
        ("CALIBRATION_SEED", 37_863),
        ("CALIBRATION_SEED", 37_864),
    )
    for name, value in clashes:
        with monkeypatch.context() as patch:
            patch.setattr(calibrate_ab1, name, value)
            with pytest.raises(RuntimeError):
                calibrate_ab1._check_own_seeds()


def test_the_module_names_no_seed_in_a_call_that_draws_holds_no_seed_literal_and_no_seed_arithmetic() -> None:
    source = Path(calibrate_ab1.__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    assert seed_problems(source, None, None) == []
    literals = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert literals.isdisjoint(forbidden)
    assert seed_arithmetic(source) == []
    # The scans see a planted breach.
    assert seed_arithmetic("x = seed + 1") == [1] and seed_arithmetic("y = len(items) + 1") == []
    assert seed_problems("np.random.default_rng(ab1_declaration.CALIBRATION_TIMING_SEED)", None, None) != []
    assert seed_problems("build_panel(CALIBRATION_SMOKE_SEED, 0, 0, 40, tfs)", None, None) != []
    assert seed_problems("SEED = 38_000\nbuild_panel(SEED, 0, 0, 40, tfs)", SEED_LOW, SEED_HIGH) != []
    assert seed_problems("SEED = 37_801\nbuild_panel(SEED, 0, 0, 40, tfs)", SEED_LOW, SEED_HIGH) == []


def test_this_file_draws_on_its_own_seeds_only() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    assert seed_problems(source, SEED_LOW, SEED_HIGH, TEST_DRAWING_CALLS) == []
    literals = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert literals.isdisjoint(forbidden)
    assert seed_problems("build_panel(37_100, 0, 0, 40, tfs)", SEED_LOW, SEED_HIGH, TEST_DRAWING_CALLS) != []
    assert seed_problems("design(part, 38_000, 3)", SEED_LOW, SEED_HIGH, TEST_DRAWING_CALLS) != []
    assert seed_problems("design(part, 37_801, 3)", SEED_LOW, SEED_HIGH, TEST_DRAWING_CALLS) == []


# 5. Shards and merge


def _arrays(folder: Path, prefix: str = calibrate_ab1.FILE_PREFIX) -> dict[str, np.ndarray]:
    with np.load(folder / f"{prefix}merged.npz") as data:
        return {name: np.asarray(data[name]) for name in data.files}


def test_one_shard_equals_two_shards_merged_bit_for_bit(small: int, tmp_path: Path) -> None:
    part = _part(("1d", "4h"), "8", (3, 1, 0, 2))
    one = _run(tmp_path, "one", part, 1)
    two = _run(tmp_path, "two", part, 2)
    calibrate_ab1.merge(one)
    calibrate_ab1.merge(two)
    a, b = _arrays(one), _arrays(two)
    assert sorted(a) == sorted(b) and len(a) == 3 * 2 * len(calibrate_ab1.FILE_ARRAYS)
    for name in a:
        assert a[name].tobytes() == b[name].tobytes() and a[name].shape == b[name].shape, name
    assert a["k0_1d_panels"].tolist() == [0, 1, 2] and a["k1_4h_panels"].tolist() == [0]
    assert a["k3_1d_panels"].tolist() == [0, 1]
    assert a["k0_1d_block"].shape == (3, 8, DRAWS) and a["k0_4h_real"].shape == (3, 8)
    # Kind 3 has the 4 flow cells of the 8.
    assert a["k3_1d_block"].shape == (2, 4, DRAWS) and a["k3_4h_real"].shape == (2, 4)
    assert "k2_1d_real" not in a  # kind 2 has no panels in this part
    ja = json.loads((one / "notregistered-merged.json").read_text())
    jb = json.loads((two / "notregistered-merged.json").read_text())
    for key in ("designHash", "commit", "seed", "draws", "part", "codeDigest", "environment", "cellIds", "banner"):
        assert ja[key] == jb[key]
    assert ja["designHash"] == calibrate_ab1.design_hash(part, TEST_SEED, DRAWS)
    assert ja["registered"] is False and "NOT REGISTERED" in ja["banner"]
    assert sorted(ja["cellIds"]) == ["0", "1", "3"] and ja["kinds"] == [0, 1, 3]
    assert ja["cellIds"]["1"]["4h"] == list(part.cell_ids("4h", 1))
    assert ja["cellIds"]["3"]["1d"] == list(SPEC_EIGHT_FLOW_IDS)
    assert ja["cellIds"] == calibrate_ab1.cell_ids_by_kind(part, [0, 1, 3])
    assert ja["coins"] == list(t1_synth.SIGNAL_COINS)
    assert ja["design"] == calibrate_ab1.design(part, TEST_SEED, DRAWS)
    # The sha256 line per file.
    for folder in (one, two):
        lines = (folder / "notregistered-SHA256SUMS").read_text().splitlines()
        assert [line.split("  ")[1] for line in lines] == ["notregistered-merged.npz", "notregistered-merged.json"]
        for line in lines:
            sha, name = line.split("  ")
            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == sha


def test_the_provenance_of_a_shard(small: int, tmp_path: Path) -> None:
    part = _part(("1d",), "8", (3, 0, 0, 0))
    out = _run(tmp_path, "run", part, 2)
    names = sorted(p.name for p in out.iterdir())
    assert names == [
        "notregistered-shard-0-of-2-k0-1d.npz",
        "notregistered-shard-0-of-2.json",
        "notregistered-shard-1-of-2-k0-1d.npz",
        "notregistered-shard-1-of-2.json",
    ]
    record = json.loads((out / "notregistered-shard-1-of-2.json").read_text())
    assert record["registered"] is False and "NOT REGISTERED" in record["banner"]
    assert (record["seed"], record["draws"], record["shard"], record["of"], record["commit"]) == (
        TEST_SEED,
        DRAWS,
        1,
        2,
        COMMIT,
    )
    assert record["designHash"] == calibrate_ab1.design_hash(part, TEST_SEED, DRAWS)
    assert record["codeDigest"] == calibrate_x1.code_digest() and record["part"] == part.as_mapping()
    assert {"numpy", "pandas"} <= set(record["environment"])
    assert record["panelsByKind"] == {"0": [1]}
    assert list(record["files"]) == ["notregistered-shard-1-of-2-k0-1d.npz"]


def test_more_shards_than_panels_write_an_empty_file_and_merge(small: int, tmp_path: Path) -> None:
    part = _part(("1d",), "8", (1, 0, 0, 0))
    out = _run(tmp_path, "run", part, 2)
    with np.load(out / "notregistered-shard-1-of-2-k0-1d.npz") as data:
        assert data["real"].shape == (0, 8) and data["block"].shape == (0, 8, DRAWS) and data["panels"].shape == (0,)
    record = calibrate_ab1.merge(out)
    assert record["kinds"] == [0]
    assert _arrays(out)["k0_1d_panels"].tolist() == [0]


def test_an_empty_shard_of_kind_three_has_the_flow_cell_count(small: int, tmp_path: Path) -> None:
    part = _part(("1d",), "8", (0, 0, 0, 1))
    out = _run(tmp_path, "run", part, 2)
    with np.load(out / "notregistered-shard-1-of-2-k3-1d.npz") as data:
        assert data["real"].shape == (0, 4) and data["block"].shape == (0, 4, DRAWS)
    calibrate_ab1.merge(out)
    merged = _arrays(out)
    assert merged["k3_1d_real"].shape == (1, 4) and merged["k3_1d_sign"].shape == (1, 4, DRAWS)


def _tamper_json(folder: Path, name: str, change: Any) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


def _tamper_npz(folder: Path, shard: str, npz: str, change: Any) -> None:
    path = folder / npz
    with np.load(path) as data:
        arrays = {name: np.asarray(data[name]) for name in data.files}
    change(arrays)
    np.savez(path, **arrays)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    _tamper_json(folder, shard, lambda d: d["files"].__setitem__(npz, sha))


@pytest.fixture(scope="module")
def _two_shards_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two shards of a small run, made once and copied for each test that tampers with them."""
    root = tmp_path_factory.mktemp("template")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(calibrate_ab1, "PANEL_DAYS", DAYS)
        # The autouse fixture is function-scoped, so the guard is not in place here: the seed is a test seed.
        _run(root, "run", _part(("1d",), "8", (4, 0, 0, 0)), 2)
    return root / "run"


@pytest.fixture
def two_shards(small: int, tmp_path: Path, _two_shards_template: Path) -> tuple[Path, Part, Path]:
    _revision(tmp_path)
    out = tmp_path / "run"
    shutil.copytree(_two_shards_template, out)
    return out, _part(("1d",), "8", (4, 0, 0, 0)), tmp_path


S1_JSON = "notregistered-shard-1-of-2.json"
S1_NPZ = "notregistered-shard-1-of-2-k0-1d.npz"


def test_merge_refuses_a_missing_shard(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    (out / S1_JSON).unlink()
    with pytest.raises(CalibrationError, match="missing shards"):
        calibrate_ab1.merge(out)
    empty = out.parent / "empty"
    empty.mkdir()
    with pytest.raises(CalibrationError, match="no shard"):
        calibrate_ab1.merge(empty)


@pytest.mark.parametrize("key", ["designHash", "commit", "seed", "draws", "codeDigest", "banner", "format"])
def test_merge_refuses_shards_that_differ_in_a_provenance_field(two_shards: tuple[Path, Part, Path], key: str) -> None:
    out, _, _ = two_shards
    other = {
        "designHash": "b" * 64,
        "commit": "b" * 40,
        "seed": OTHER_SEED,
        "draws": DRAWS + 1,
        "codeDigest": "b" * 64,
        "banner": "another",
        "format": 99,
    }[key]
    _tamper_json(out, S1_JSON, lambda d: d.__setitem__(key, other))
    with pytest.raises(CalibrationError):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_shard_of_another_part(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, root = two_shards
    other = _run(root, "other", _part(("1d",), "8", (6, 0, 0, 0)), 2, shards=(1,))
    shutil.copy(other / S1_JSON, out / S1_JSON)
    shutil.copy(other / S1_NPZ, out / S1_NPZ)
    with pytest.raises(CalibrationError, match="differs from shard 0 in part"):
        calibrate_ab1.merge(out)
    # A shard of another timeframe set is refused the same way.
    third = _run(root, "third", _part(("4h",), "8", (4, 0, 0, 0)), 2, shards=(1,))
    shutil.copy(third / S1_JSON, out / S1_JSON)
    with pytest.raises(CalibrationError, match="differs from shard 0 in part"):
        calibrate_ab1.merge(out)


def test_merge_refuses_another_environment(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_json(out, S1_JSON, lambda d: d["environment"].__setitem__("numpy", "0.0.1"))
    with pytest.raises(CalibrationError, match="environment"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_design_or_code_that_is_not_this_codes(
    two_shards: tuple[Path, Part, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    out, _, _ = two_shards
    monkeypatch.setattr(calibrate_ab1, "code_digest", lambda: "c" * 64)
    with pytest.raises(CalibrationError, match="design hash"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_panel_that_is_missing_or_twice(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("panels", np.array([1, 1], dtype=np.int64)))
    with pytest.raises(CalibrationError, match="does not hold exactly its panels"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_data_file_that_does_not_match_its_record(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    raw = bytearray((out / S1_NPZ).read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    (out / S1_NPZ).write_bytes(bytes(raw))
    with pytest.raises(CalibrationError, match="does not match its record"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_value_that_is_not_finite_or_not_a_count(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards

    def nan(a: dict[str, np.ndarray]) -> None:
        a["real"] = a["real"].copy()
        a["real"][0, 0] = np.nan

    _tamper_npz(out, S1_JSON, S1_NPZ, nan)
    with pytest.raises(CalibrationError, match="not finite"):
        calibrate_ab1.merge(out)

    def negative(a: dict[str, np.ndarray]) -> None:
        a["real"] = np.nan_to_num(a["real"])
        a["real_trades"] = a["real_trades"] - 10_000

    _tamper_npz(out, S1_JSON, S1_NPZ, negative)
    with pytest.raises(CalibrationError, match="negative trade count"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_wrong_shape_or_dtype_or_a_foreign_array(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("block", a["block"][:, :, :2]))
    with pytest.raises(CalibrationError, match="wrong shape"):
        calibrate_ab1.merge(out)
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("block", np.zeros((2, 8, DRAWS), dtype=np.float32)))
    with pytest.raises(CalibrationError, match="wrong dtype"):
        calibrate_ab1.merge(out)
    _tamper_npz(out, S1_JSON, S1_NPZ, lambda a: a.__setitem__("extra", np.zeros(1)))
    with pytest.raises(CalibrationError, match="does not hold the arrays"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_record_that_names_other_files_or_other_panels(two_shards: tuple[Path, Part, Path]) -> None:
    out, _, _ = two_shards
    _tamper_json(out, S1_JSON, lambda d: d["files"].__setitem__("other.npz", "0" * 64))
    with pytest.raises(CalibrationError, match="exactly the data files"):
        calibrate_ab1.merge(out)


def test_merge_refuses_a_file_name_of_the_other_mode_and_a_noncanonical_name(
    two_shards: tuple[Path, Part, Path],
) -> None:
    out, _, _ = two_shards
    (out / S1_JSON).rename(out / "shard-1-of-2.json")
    with pytest.raises(CalibrationError, match="mixes registered and NOT REGISTERED|other mode"):
        calibrate_ab1.merge(out)
    (out / "shard-1-of-2.json").rename(out / S1_JSON)
    (out / "notregistered-shard-01-of-2.json").write_text("{}")
    with pytest.raises(CalibrationError, match="not a canonical shard file name"):
        calibrate_ab1.merge(out)


def test_merge_does_not_overwrite_and_a_shard_is_not_rerun(two_shards: tuple[Path, Part, Path]) -> None:
    out, part, root = two_shards
    revision = root / "REVISION"
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_ab1.run_trial(part, out, TEST_SEED, 0, 2, draws=DRAWS, revision_file=revision)
    # A crashed shard (data files, no JSON) is also refused: it is removed by hand and rerun from its start.
    (out / S1_JSON).unlink()
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_ab1.run_trial(part, out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)
    (out / S1_NPZ).unlink()
    calibrate_ab1.run_trial(part, out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)
    calibrate_ab1.merge(out)
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_ab1.merge(out)
    with pytest.raises(CalibrationError, match="merged result exists"):
        calibrate_ab1.run_trial(part, out, TEST_SEED, 0, 2, draws=DRAWS, revision_file=revision)


def test_a_shard_of_another_run_is_refused_in_the_same_folder(two_shards: tuple[Path, Part, Path]) -> None:
    out, part, root = two_shards
    (out / S1_JSON).unlink()
    (out / S1_NPZ).unlink()
    revision = root / "REVISION"
    for seed, draws, rev in (
        (OTHER_SEED, DRAWS, revision),
        (TEST_SEED, DRAWS + 1, revision),
        (TEST_SEED, DRAWS, _revision(root, "b" * 40, "REVISION2")),
    ):
        with pytest.raises(CalibrationError, match="another run"):
            calibrate_ab1.run_trial(part, out, seed, 1, 2, draws=draws, revision_file=rev)
    with pytest.raises(CalibrationError, match="another run"):
        calibrate_ab1.run_trial(_part(("1d", "4h")), out, TEST_SEED, 1, 2, draws=DRAWS, revision_file=revision)


def test_a_trial_run_with_the_registered_seed_or_a_bad_shard_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registered_as_test_seed: int
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a shard was run before the refusal")

    monkeypatch.setattr(calibrate_ab1, "_run_shard", boom)
    revision = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="not a trial seed"):
        calibrate_ab1.run_trial(_part(), tmp_path / "x", registered_as_test_seed, revision_file=revision)
    with pytest.raises(CalibrationError, match="--shard"):
        calibrate_ab1.run_trial(_part(), tmp_path / "x", TEST_SEED, 2, 2, revision_file=revision)
    assert not (tmp_path / "x").exists()
    monkeypatch.undo()
    with pytest.raises(calibrate_ab1.RunnerError):
        calibrate_ab1.run_trial(_part(), tmp_path / "x", TEST_SEED, revision_file=tmp_path / "missing")
    assert not (tmp_path / "x").exists()


def test_the_copies_of_the_atomic_writes_behave_as_calibrate_x1s(tmp_path: Path) -> None:
    for module, label in ((calibrate_x1, "x1"), (calibrate_ab1, "ab1")):
        folder = tmp_path / label
        folder.mkdir()
        target = folder / "final.bin"
        module._write_bytes_atomic(target, b"payload")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in folder.iterdir()) == ["final.bin"]
        with pytest.raises(CalibrationError, match="already exists"):
            module._write_bytes_atomic(target, b"other")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in folder.iterdir()) == ["final.bin"]


# 6. The command line and the registered mode

# The smallest part the registered mode takes: panels of kinds 0, 1 and 3, the kinds that carry lines.
REG_PANELS = (2, 1, 0, 1)
REG_ARG = "2,1,0,1"


def _argv(out: Path, *extra: str, shard: str = "0/1", panels: str = "2,0,0,0") -> list[str]:
    return [
        "compute",
        "--timeframes",
        "1d",
        "--cells",
        "8",
        "--kind-panels",
        panels,
        "--shard",
        shard,
        "--out",
        str(out),
        *extra,
    ]


def test_the_registered_mode_refuses_without_the_exact_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    registered_as_test_seed: int,
) -> None:
    revision = _revision(tmp_path)
    monkeypatch.setattr(calibrate_ab1, "REVISION_FILE", revision)
    part = _part(panels=REG_PANELS)
    # The module's registered seed is a test seed in this test, so the registered mode runs on it and nothing else.
    good_hash = calibrate_ab1.design_hash(part, REG_TEST_SEED, 100)
    called: list[Any] = []
    monkeypatch.setattr(calibrate_ab1, "_run_shard", lambda *a, **k: called.append(a) or tmp_path / "stub.json")
    out = tmp_path / "reg"
    cases: list[tuple[list[str], str]] = [
        ([], "--commit and --design-hash"),
        (["--commit", COMMIT], "--commit and --design-hash"),
        (["--design-hash", good_hash], "--commit and --design-hash"),
        (["--commit", "b" * 40, "--design-hash", good_hash], "not the commit"),
        (["--commit", COMMIT, "--design-hash", "0" * 64], "not the design hash"),
        (["--commit", "abc", "--design-hash", good_hash], "40 lowercase hex"),
        (["--commit", COMMIT, "--design-hash", "XYZ"], "64 lowercase hex"),
        (["--commit", COMMIT, "--design-hash", good_hash, "--draws", "5"], "no --draws"),
        (["--commit", COMMIT, "--design-hash", good_hash, "--revision-file", str(revision)], "no --revision-file"),
        (["--seed", str(REG_TEST_SEED), "--commit", COMMIT], "--commit and --design-hash"),
    ]
    for extra, message in cases:
        assert calibrate_ab1.main(_argv(out, *extra, panels=REG_ARG)) == 2, extra
        assert message in capsys.readouterr().err, extra
    # A design hash of another part is refused too.
    other_hash = calibrate_ab1.design_hash(_part(panels=(3, 1, 0, 1)), REG_TEST_SEED, 100)
    assert calibrate_ab1.main(_argv(out, "--commit", COMMIT, "--design-hash", other_hash, panels=REG_ARG)) == 2
    # A part without kind 0, 1 or 3 is refused although its own design hash and the commit are exact: `check` could
    # never judge it, and the registered seed would be spent on it.
    for panels in ((2, 0, 0, 0), (2, 1, 0, 0), (2, 0, 0, 1), (0, 1, 0, 1), (2, 1, 3, 0)):
        own_hash = calibrate_ab1.design_hash(_part(panels=panels), REG_TEST_SEED, 100)
        arg = ",".join(str(count) for count in panels)
        assert calibrate_ab1.main(_argv(out, "--commit", COMMIT, "--design-hash", own_hash, panels=arg)) == 2, panels
        assert "kinds 0, 1 and 3" in capsys.readouterr().err, panels
        with pytest.raises(CalibrationError, match="kinds 0, 1 and 3"):
            calibrate_ab1.run_registered(_part(panels=panels), out, 0, 1, commit=COMMIT, design_hash_=own_hash)
    # Without a REVISION file the registered mode cannot name a commit.
    monkeypatch.setattr(calibrate_ab1, "REVISION_FILE", tmp_path / "absent")
    assert calibrate_ab1.main(_argv(out, "--commit", COMMIT, "--design-hash", good_hash, panels=REG_ARG)) == 2
    assert "not named" in capsys.readouterr().err.splitlines()[-1]
    assert called == [] and not out.exists()
    # The exact arguments pass the checks. The shard itself is a stub here: no test computes a registered panel.
    monkeypatch.setattr(calibrate_ab1, "REVISION_FILE", revision)
    exact = _argv(out, "--commit", COMMIT, "--design-hash", good_hash, shard="1/3", panels=REG_ARG)
    assert calibrate_ab1.main(exact) == 0
    assert len(called) == 1
    path, registered, seed, got_part, draws, index, count, commit = called[0]
    assert (path, registered, seed, got_part, draws, index, count, commit) == (
        out,
        True,
        REG_TEST_SEED,
        part,
        100,
        1,
        3,
        COMMIT,
    )
    assert "shard written" in capsys.readouterr().out


def test_a_trial_seed_marks_the_run_and_refuses_the_registered_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[Any] = []
    monkeypatch.setattr(calibrate_ab1, "_run_shard", lambda *a, **k: called.append(a) or tmp_path / "stub.json")
    revision = _revision(tmp_path)
    out = tmp_path / "trial"
    argv = _argv(out, "--seed", str(TEST_SEED), "--draws", "7", "--revision-file", str(revision))
    assert calibrate_ab1.main(argv) == 0
    assert called[0][1:] == (False, TEST_SEED, _part(panels=(2, 0, 0, 0)), 7, 0, 1, COMMIT)
    assert calibrate_ab1.main([*argv, "--commit", COMMIT]) == 2
    assert "belong to the registered mode" in capsys.readouterr().err


def test_the_trial_mode_refuses_a_seed_of_ab1_and_a_seed_reserved_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A world of test seeds stands for the declaration's two tables, so that no declared seed is passed to anything.
    own, others = (37_860, 37_861, 37_862), (37_867, 37_868)
    monkeypatch.setattr(ab1_declaration, "OWN_SEEDS", own)
    monkeypatch.setattr(ab1_declaration, "SEEDS_OF_OTHERS", others)
    called: list[Any] = []
    monkeypatch.setattr(calibrate_ab1, "_run_shard", lambda *a, **k: called.append(a) or tmp_path / "stub.json")
    revision = _revision(tmp_path)
    out = tmp_path / "trial"
    for seed in (*own, *others):
        with pytest.raises(CalibrationError, match="not a trial seed"):
            calibrate_ab1.check_trial_seed(seed)
        with pytest.raises(CalibrationError, match="not a trial seed"):
            calibrate_ab1.run_trial(_part(), out, seed, revision_file=revision)
        assert calibrate_ab1.main(_argv(out, "--seed", str(seed), "--revision-file", str(revision))) == 2
        assert "not a trial seed" in capsys.readouterr().err
    assert called == [] and not out.exists()
    # A seed that is in neither table passes, and the smoke run's own entry does not ask.
    calibrate_ab1.check_trial_seed(TEST_SEED)
    calibrate_ab1.run_trial(_part(), out, TEST_SEED, revision_file=revision)
    calibrate_ab1._run_unregistered(_part(), out, own[0], 0, 1, DRAWS, revision)
    assert [args[2] for args in called] == [TEST_SEED, own[0]]
    # The real tables are the ones the refusal reads.
    monkeypatch.undo()
    reserved = {*ab1_declaration.OWN_SEEDS, *ab1_declaration.SEEDS_OF_OTHERS}
    assert len(reserved) > 40 and not any(SEED_LOW <= seed <= SEED_HIGH for seed in reserved)


def test_the_design_command_prints_the_hash_and_computes_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("nothing is computed by the design command")

    monkeypatch.setattr(calibrate_ab1, "_run_shard", boom)
    argv = ["design", "--timeframes", "4h,1d", "--cells", "16", "--kind-panels", "1000,1000,300,1000"]
    assert calibrate_ab1.main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    part = Part(("1d", "4h"), "16", (1_000, 1_000, 300, 1_000))
    assert lines[0] == f"design hash: {calibrate_ab1.design_hash(part)}"
    assert json.loads(lines[1]) == calibrate_ab1.design(part)
    assert calibrate_ab1.main([*argv, "--draws", "5"]) == 2
    assert "another seed" in capsys.readouterr().err
    assert calibrate_ab1.main([*argv, "--seed", str(TEST_SEED), "--draws", "5"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"design hash: {calibrate_ab1.design_hash(part, TEST_SEED, 5)}"


def test_the_part_arguments_are_alternatives_and_required(capsys: pytest.CaptureFixture[str]) -> None:
    base = ["design", "--timeframes", "1d", "--cells", "8"]
    assert calibrate_ab1.main(base) == 2
    assert "needs --kind-panels" in capsys.readouterr().err
    assert calibrate_ab1.main([*base, "--panels", "3", "--kind-panels", "1,2,3,4"]) == 2
    assert "alternatives" in capsys.readouterr().err
    assert calibrate_ab1.main([*base, "--panels", "0"]) == 2
    assert calibrate_ab1.main([*base, "--kind-panels", "1,2,3"]) == 2
    assert calibrate_ab1.main([*base, "--panels", "3"]) == 0
    assert calibrate_ab1.design_hash(Part(("1d",), "8", (3, 3, 3, 3))) in capsys.readouterr().out


def test_a_trial_command_line_run_writes_and_merges(
    small: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    revision = _revision(tmp_path)
    out = tmp_path / "cli"
    for shard in ("0/2", "1/2"):
        argv = _argv(out, "--seed", str(TEST_SEED), "--draws", "2", "--revision-file", str(revision), shard=shard)
        assert calibrate_ab1.main(argv) == 0
    assert calibrate_ab1.main(["merge", "--out", str(out)]) == 0
    assert "notregistered-merged.npz" in capsys.readouterr().out
    assert _arrays(out)["k0_1d_block"].shape == (2, 8, 2)
