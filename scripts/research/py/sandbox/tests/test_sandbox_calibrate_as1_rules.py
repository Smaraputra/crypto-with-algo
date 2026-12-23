"""Rule tests for sandbox.calibrate_as1 (part 1): the counts, the order of the settings, the constants, the seeds and
their refusals, the seed literals of the two Part 1 test files, the real-data guard and the source rules of the module.

Tests that compute a panel run on the tiny shapes of this file and on seeds of its own block, under the same guards as
the main file (a reserved seed or the registered mode raises, and no generator is built on a reserved first seed). The
scan of the seed literals reads both Part 1 test files with `ast`, takes only the integer constants whose type is
exactly `int` (so a `bool` or a `float` is left out), skips the one module level `SEED_BLOCKS` assignment of a file,
and holds every other integer of a file to the reserved set, and every integer at or above 10 ** 4 to the block of
that file.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import re
import tokenize
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest

from sandbox import EXPLORE_END_MS, book, calibrate_c1m, calibrate_x1, calibrate_xs2, synth
from sandbox import as1_declaration as decl
from sandbox import calibrate_as1 as cal
from sandbox.as1_declaration import AS1Cell
from sandbox.calibrate_as1 import CalibrationError

# The seed blocks of the Part 1 test files (R4). Both Part 1 files hold the same table.
SEED_BLOCKS = {
    "test_sandbox_calibrate_as1.py": (49290, 49309),
    "test_sandbox_calibrate_as1_rules.py": (49310, 49319),
}
SEED_TRIAL_OK = 49310
SEED_CAL = 49311
SEED_VIEW_PATCHED = 49312
SEED_TIMING_PATCHED = 49313
SEED_NODATA = 49314
SEED_NODATA_VIEW = 49315
SEED_REFUSED = 49316
THRESHOLD = 10**4
HERE = Path(__file__).resolve().parent
PART_1_FILES = ("test_sandbox_calibrate_as1.py", "test_sandbox_calibrate_as1_rules.py")
SOURCE = Path(cal.__file__).resolve()
RESERVED_FIRST = frozenset((*decl.OWN_SEEDS, *decl.SEEDS_IN_USE))
LOADERS = (
    "load_market",
    "open_market",
    "market_from_frames",
    "load_universe",
    "universe_from_frames",
    "open_pull",
    "load_bars",
    "load_funding",
    "read_kline_file",
)

_REAL_FLOW = cal.synthetic_flow
_REAL_COMBO = cal.compute_combo
_REAL_VIEW_PANEL = cal.view_panel
_REAL_VIEW = cal.compute_view

# G1: the two tiny rows of the shape table.
TINY_SHAPES = {
    "explore": {
        "days": 520,
        "judge_from": 0,
        "early_count": 30,
        "early_start_max": 0,
        "late_count": 20,
        "late_lo": 0,
        "late_hi": 520 - 151,
    },
    "sealed": {
        "days": 560,
        "judge_from": 300,
        "early_count": 30,
        "early_start_max": 5,
        "late_count": 20,
        "late_lo": 300,
        "late_hi": 560 - 31,
    },
}


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of a reserved seed or of the registered mode."""


@pytest.fixture(autouse=True)
def _block_the_reserved_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed in RESERVED_FIRST)

    def flow(seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached the flow of a reserved seed")
        return _REAL_FLOW(seed, kind_index, shape_index, panel_index, registered=False)

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a panel of a reserved seed")
        return _REAL_COMBO(seed, kind_index, shape_index, panel_index, draws, registered=False)

    def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of a reserved seed")
        return _REAL_VIEW_PANEL(seed, shape_index, panel_index, registered=False)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of a reserved seed")
        return _REAL_VIEW(seed, shape_index, panel_index, draws, registered=False)

    monkeypatch.setattr(cal, "synthetic_flow", flow)
    monkeypatch.setattr(cal, "compute_combo", combo)
    monkeypatch.setattr(cal, "view_panel", view_panel)
    monkeypatch.setattr(cal, "compute_view", view)


@pytest.fixture(autouse=True, scope="module")
def _no_generator_on_a_reserved_seed() -> Iterator[None]:
    real = np.random.default_rng

    def guarded(seed: Any = None, *args: Any, **kwargs: Any) -> np.random.Generator:
        first = seed[0] if isinstance(seed, (list, tuple)) and len(seed) else seed
        if isinstance(first, (int, np.integer)) and int(first) in RESERVED_FIRST:
            raise RegisteredRunBlocked("a generator was built on a reserved seed")
        return real(seed, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(np.random, "default_rng", guarded)
        yield


@contextlib.contextmanager
def tiny_shapes() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        for name, row in TINY_SHAPES.items():
            patch.setitem(synth.SHAPE_TABLE, name, dict(row))
        yield


@pytest.fixture
def tiny() -> Iterator[None]:
    with tiny_shapes():
        yield


def patch_seeds(
    monkeypatch: pytest.MonkeyPatch,
    *,
    calibration: int | None = None,
    view: int | None = None,
    timing: int | None = None,
) -> None:
    """G3: set the module's own seed names (never the declaration's) so that no real seed reaches a computation."""
    if calibration is not None:
        monkeypatch.setattr(cal, "CALIBRATION_SEED", calibration)
    if view is not None:
        monkeypatch.setattr(cal, "VIEW_SEED", view)
    if timing is not None:
        monkeypatch.setattr(cal, "CALIBRATION_TIMING_SEED", timing)


def _find(signal: str, direction: str = "mom", L: int = 1, H: int = 1, U: int = 100, delay: int = 0) -> tuple[int, Any]:
    for j, s in enumerate(cal.SETTINGS):
        if (s.signal, s.direction, s.L, s.H, s.U, s.delay) == (signal, direction, L, H, U, delay):
            return j, s
    raise KeyError(signal)


# 1. Counts


def test_the_counts_follow_the_study_brief_and_the_declaration() -> None:
    n_signals, n_directions = len(decl.SIGNALS), len(decl.DIRECTIONS)
    assert (n_signals, n_directions) == (3, 2)
    # Two calibration lookbacks and two holds per signal and direction.
    corners = n_signals * 2 * n_directions * 2
    delays = n_signals * n_directions
    placebos = n_directions * 2 * 2 * 2
    assert (corners, delays, placebos) == (24, 6, 16) and corners + delays + placebos == 46
    assert all(len(cal.LOOKBACKS_BY_SIGNAL[signal]) == 2 for signal in decl.SIGNALS)
    c = cal
    # The study brief's numbers, written as this test's own literals.
    assert (c.N_SETTINGS, c.N_LEVEL_SETTINGS, c.N_GROSS_SETTINGS) == (46, 62, 30)
    assert (c.N_LEVEL_CHECKS, c.N_JOINT_CHECKS, c.N_GROSS_JOINT_CHECKS) == (496, 62, 30)
    assert (c.N_MEAN_T_CHECKS, c.N_NO_FIGURE_CHECKS, c.N_ALL_CHECKS) == (60, 184, 832)
    assert c.N_LEVEL_SETTINGS == c.N_SETTINGS + placebos and c.N_GROSS_SETTINGS == corners + delays
    assert c.N_LEVEL_CHECKS == c.N_LEVEL_SETTINGS * len(c.SHAPES) * len(c.NULLS) * len(c.LEVELS)
    assert c.N_JOINT_CHECKS == c.N_LEVEL_SETTINGS and c.N_GROSS_JOINT_CHECKS == c.N_GROSS_SETTINGS
    assert c.N_MEAN_T_CHECKS == c.N_GROSS_SETTINGS * len(c.SHAPES)
    assert c.N_NO_FIGURE_CHECKS == len(c.KINDS) * c.N_SETTINGS * len(c.SHAPES)
    assert c.N_ALL_CHECKS == 496 + 62 + 30 + 60 + 184
    assert len(c.GROUPS) == 23 == n_signals * 2 * 2 + n_signals + n_directions * 2 * 2 * 2 // n_directions
    assert c.N_COMBOS == 4 == len(c.KINDS) * len(c.SHAPES)
    assert sum(s.is_placebo for s in c.SETTINGS) == 16 and sum(not s.is_placebo for s in c.SETTINGS) == 30
    # Of the 30 real settings, 18 have H 1 with U 100 and the declaration refuses them, 12 are grid cells.
    refused = built = 0
    for s in c.SETTINGS:
        if s.is_placebo:
            continue
        try:
            AS1Cell(s.signal, s.L, s.direction, s.H, s.U, s.weights, s.delay)
        except ValueError as error:
            assert "excluded" in str(error)
            refused += 1
        else:
            built += 1
    assert (refused, built) == (18, 12)


def test_the_scope_functions_on_each_kind() -> None:
    for s in cal.SETTINGS:
        assert cal.is_level_checked("independent", s) and not cal.is_gross_checked("independent", s)
        assert cal.is_level_checked("stressed", s) == s.is_placebo
        assert cal.is_gross_checked("stressed", s) == (not s.is_placebo)
        assert not cal.is_level_checked("drifting", s) and not cal.is_gross_checked("drifting", s)
    assert cal.combos() == [(0, 0), (0, 1), (1, 0), (1, 1)] and cal.SEALED_INDEX == 1


# 2. The settings, in order


def test_the_46_settings_in_the_stated_order_with_their_ids() -> None:
    settings = cal.SETTINGS
    d0, d1 = decl.DIRECTIONS[0], decl.DIRECTIONS[1]
    assert (d0, d1) == ("mom", "rev")
    assert settings[0] == cal.Setting("avol", d0, 1, 1, 100, "q5", 0)
    assert settings[7].L == 30 and settings[7].H == 28 and settings[7].signal == "avol" and settings[7].direction == d1
    assert settings[8].signal == "ats"
    assert settings[16] == cal.Setting("vret", d0, 7, 1, 100, "q5", 0)
    assert settings[23] == cal.Setting("vret", d1, 30, 28, 100, "q5", 0)
    assert settings[24] == cal.Setting("avol", d0, 1, 1, 100, "q5", 1)
    assert settings[29] == cal.Setting("vret", d1, 7, 1, 100, "q5", 1)
    assert settings[30] == cal.Setting(cal.PLACEBO, d0, 1, 1, 30, "q5", 0)
    assert settings[31].U == 100 and settings[31].signal == cal.PLACEBO
    assert settings[45] == cal.Setting(cal.PLACEBO, d1, 30, 28, 100, "q5", 0)
    real = [
        (signal, direction, L, H)
        for signal in decl.SIGNALS
        for direction in decl.DIRECTIONS
        for L in (min(decl.LOOKBACKS_BY_SIGNAL[signal]), 30)
        for H in (1, 28)
    ]
    assert [(s.signal, s.direction, s.L, s.H) for s in settings[:24]] == real
    assert all((s.U, s.weights, s.delay) == (100, "q5", 0) for s in settings[:24])
    delay = [(signal, direction) for signal in decl.SIGNALS for direction in decl.DIRECTIONS]
    assert [(s.signal, s.direction) for s in settings[24:30]] == delay
    assert all((s.H, s.U, s.weights, s.delay) == (1, 100, "q5", 1) for s in settings[24:30])
    assert [s.L for s in settings[24:30]] == [1, 1, 1, 1, 7, 7]
    placebo = [(d, L, H, U) for d in decl.DIRECTIONS for L in (1, 30) for H in (1, 28) for U in (30, 100)]
    assert [(s.direction, s.L, s.H, s.U) for s in settings[30:]] == placebo
    assert all(s.is_placebo and (s.weights, s.delay) == ("q5", 0) for s in settings[30:])
    assert not any(s.is_placebo for s in settings[:30])
    ids = [s.setting_id for s in settings]
    assert len(set(ids)) == 46 and all(i.startswith("as1cal-") for i in ids)
    pattern = re.compile(r"^as1cal-(avol|ats|vret|placebo)-L(1|7|30)-(mom|rev)-H(1|28)-U(30|100)-q5-d[01]$")
    assert all(pattern.fullmatch(i) for i in ids)
    assert ids[0] == "as1cal-avol-L1-mom-H1-U100-q5-d0" and ids[24] == "as1cal-avol-L1-mom-H1-U100-q5-d1"
    assert ids[-1] == "as1cal-placebo-L30-rev-H28-U100-q5-d0"
    rows = cal.design()["settings"]
    assert [r["id"] for r in rows] == ids
    assert [r["isPlacebo"] for r in rows] == [s.is_placebo for s in settings]


def test_groups_are_keyed_by_the_signal_name_and_never_by_the_book_cell() -> None:
    groups = cal.GROUPS
    assert sorted(j for members in groups.values() for j in members) == list(range(46))
    for key, members in groups.items():
        first = cal.SETTINGS[members[0]]
        assert key == (first.signal, first.L, first.H, first.U, first.weights, first.delay)
        assert {cal.SETTINGS[j].group_key for j in members} == {key}
        assert not any(isinstance(part, book.Cell) for part in key)
        assert not any(isinstance(part, str) and part.startswith(("x1-", "as1-", "xs2")) for part in key)
        assert first.direction == "mom" and [cal.SETTINGS[j].direction for j in members] == ["mom", "rev"]
    assert sum(1 for k in groups if k[0] == "placebo") == 8
    assert sum(1 for k in groups if k[0] != "placebo" and k[5] == 0) == 12
    assert sum(1 for k in groups if k[5] == 1) == 3
    # Three settings with one book cell are in three groups.
    three = [_find(signal, L=1, H=1)[1] for signal in ("avol", "ats", "placebo")]
    assert three[0].book_cell == three[1].book_cell == three[2].book_cell
    assert len({s.group_key for s in three}) == 3
    # The module never calls or names the id function of the engine's cells.
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    names = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
    attrs = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
    assert "cell_id" not in names and "cell_id" not in attrs


# 3. The constants


def test_the_imported_constants_and_the_activity_constants() -> None:
    c = cal
    assert (c.REGISTERED_PANELS, c.VIEW_PANELS, c.REGISTERED_DRAWS) == (3_000, 500, 500)
    assert c.MEAN_BLOCK == 5.0 and c.LEVELS == (0.01, 0.05) and c.LINES == {0.01: 74, 0.05: 285}
    assert (c.JOINT_LINE, c.GROSS_JOINT_LINE, c.MEAN_T_BOUND, c.NO_FIGURE_LINE) == (51, 90, 0.40, 300)
    assert c.GROSS_JOINT_LINE == calibrate_x1.STRESSED_REAL_JOINT_LINE and c.JOINT_LINE == calibrate_x1.JOINT_LINE
    assert c.NULLS == calibrate_x1.NULLS == ("bootstrap", "sign")
    assert c.NULL_NAMES is calibrate_x1.NULL_NAMES and c.CalibrationError is calibrate_x1.CalibrationError
    assert c.KINDS == synth.KINDS == ("independent", "stressed") and c.SHAPES == synth.SHAPES == ("explore", "sealed")
    assert c.STUDY == "as1-calibration" and c.PLACEBO_LS == (1, 30) and c.HOLDS == (1, 28) and c.PLACEBO == "placebo"
    assert isinstance(c.LOOKBACKS_BY_SIGNAL, MappingProxyType)
    assert dict(c.LOOKBACKS_BY_SIGNAL) == {"avol": (1, 30), "ats": (1, 30), "vret": (7, 30)}
    assert c.VIEW_SIZES == (0.10, 0.02) and c.VIEW_STREAM_CODE == 9
    assert c.VIEW_SETTING == {"L": 1, "H": 1, "U": 50, "weights": "q5", "direction": "mom", "delay": 0}
    assert c.BANNER == "SANDBOX, calibration of study AS1 on synthetic data, no market data read, nothing charged"
    assert c.Ar1 is calibrate_c1m.Ar1 and c.ar1_matrix is calibrate_c1m.ar1_matrix
    assert c.scaled_line is calibrate_x1.scaled_line and c.count_at_most is calibrate_x1.count_at_most
    assert c.combos is calibrate_x1.combos
    # G7: the activity constants. The trade noise has the STATIONARY standard deviation 0.15.
    assert c.TRADE_NOISE == calibrate_c1m.Ar1(0.9, 0.0, 0.15)
    assert c.TRADE_MEAN_SLOPE == 0.8 and c.TRADE_TIE == 0.3
    assert c.VOLUME_FACTOR == calibrate_xs2.VOLUME_FACTOR == calibrate_c1m.Ar1(0.95, 0.0, 0.4)
    assert c.LISTING_BOOST == calibrate_xs2.LISTING_BOOST == 1.5
    assert c.LISTING_DECAY_DAYS == calibrate_xs2.LISTING_DECAY_DAYS == 20.0
    assert c.TIE_MOVE_SCALE == calibrate_xs2.TIE_MOVE_SCALE == 0.05
    assert c.TIE_MOVE_CAP == calibrate_xs2.TIE_MOVE_CAP == 4.0
    assert ";" not in c.SCOPE_RULE and c.SCOPE_RULE.startswith("level-checked")


# 14. Seeds


def test_the_module_seeds_are_the_declarations_objects_and_the_trial_seed_is_accepted() -> None:
    assert cal.CALIBRATION_SEED is decl.CALIBRATION_SEED and cal.CALIBRATION_SEED == decl.CALIBRATION_SEED
    assert cal.CALIBRATION_TIMING_SEED is decl.CALIBRATION_TIMING_SEED
    assert cal.VIEW_SEED is decl.VIEW_SEED and cal.TRIAL_SEED is decl.TRIAL_SEED
    cal.check_trial_seed(decl.TRIAL_SEED)
    cal.check_trial_seed(SEED_TRIAL_OK)
    assert not decl.seed_is_reserved(SEED_TRIAL_OK) and SEED_TRIAL_OK not in decl.OWN_SEEDS
    expected = {
        decl.CALIBRATION_SEED,
        decl.MODULE_SEED,
        decl.SIGN_SEED,
        decl.CALIBRATION_TIMING_SEED,
        decl.STUDY_TIMING_SEED,
        decl.VIEW_SEED,
        *decl.SEEDS_IN_USE,
    }
    assert set(cal.RESERVED_SEEDS) == expected and len(cal.RESERVED_SEEDS) == len(expected)
    assert decl.TRIAL_SEED not in cal.RESERVED_SEEDS


def test_the_trial_seed_refusals_name_their_reasons() -> None:
    cases = (
        (decl.CALIBRATION_SEED, "registered seed"),
        (decl.VIEW_SEED, "view seed"),
        (decl.MODULE_SEED, "module seed or the sign seed"),
        (decl.SIGN_SEED, "module seed or the sign seed"),
        (decl.CALIBRATION_TIMING_SEED, "calibration timing seed"),
        (decl.STUDY_TIMING_SEED, "study timing seed"),
        (decl.SEEDS_IN_USE[0], "in use"),
        (decl.RESERVED_BLOCK[0], "reserved"),
    )
    for seed, reason in cases:
        with pytest.raises(CalibrationError, match=reason):
            cal.check_trial_seed(seed)
    assert decl.seed_is_reserved(decl.RESERVED_BLOCK[0]) and decl.seed_is_reserved(decl.SEEDS_IN_USE[0])
    for seed in decl.SEEDS_IN_USE:
        with pytest.raises(CalibrationError):
            cal.check_trial_seed(seed)


def test_the_registered_and_view_seeds_are_refused_before_any_draw(monkeypatch: pytest.MonkeyPatch) -> None:
    # G3: the module's own names are patched to test seeds, so the real values never reach a computing function.
    patch_seeds(monkeypatch, calibration=SEED_CAL, view=SEED_VIEW_PATCHED, timing=SEED_TIMING_PATCHED)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a draw was made before the refusal")

    monkeypatch.setattr(synth, "make_panel", boom)
    monkeypatch.setattr(np.random, "default_rng", boom)
    for seed, reason in ((SEED_CAL, "registered seed"), (SEED_VIEW_PATCHED, "view seed")):
        with pytest.raises(CalibrationError, match=reason):
            cal.synthetic_flow(seed, 0, 0, 0)
        with pytest.raises(CalibrationError, match=reason):
            cal.compute_combo(seed, 0, 0, 0, 10)
        with pytest.raises(CalibrationError, match=reason):
            cal.view_panel(seed, 0, 0)
        with pytest.raises(CalibrationError, match=reason):
            cal.compute_view(seed, 0, 0, 10)
        # The seed check comes first, whatever the other arguments hold.
        with pytest.raises(CalibrationError, match=reason):
            cal.compute_combo(seed, 7, 7, 0, 0)
        with pytest.raises(CalibrationError, match=reason):
            cal.view_panel(seed, 7, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        cal.check_trial_seed(SEED_CAL)
    with pytest.raises(CalibrationError, match="view seed"):
        cal.check_trial_seed(SEED_VIEW_PATCHED)
    with pytest.raises(CalibrationError, match="calibration timing seed"):
        cal.check_trial_seed(SEED_TIMING_PATCHED)
    # The registered mode lifts the refusal of the checks, and no other seed is refused.
    cal._check_seed(SEED_CAL, True)
    cal._check_seed(SEED_VIEW_PATCHED, True)
    cal._check_seed(SEED_REFUSED, False)
    cal.check_trial_seed(SEED_REFUSED)


def test_the_guards_of_this_file_stop_a_reserved_seed_and_the_registered_mode() -> None:
    for seed in decl.OWN_SEEDS:
        with pytest.raises(RegisteredRunBlocked):
            cal.synthetic_flow(seed, 0, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_view(seed, 0, 0, 10)
        with pytest.raises(RegisteredRunBlocked):
            np.random.default_rng([seed, 0, 0, 0])
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_combo(SEED_REFUSED, 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.view_panel(SEED_REFUSED, 0, 0, registered=True)


# G4, D2, E1: the seed literals of the two Part 1 test files


def _block_assignments(tree: ast.Module) -> list[ast.Assign]:
    return [
        node
        for node in tree.body
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SEED_BLOCKS" for t in node.targets)
    ]


def _int_constants(tree: ast.Module) -> list[tuple[int, int]]:
    """Every integer constant of exactly the type `int` (a `bool` and a `float` are left out), as (value, line), leaving
    out the constants of the one module level `SEED_BLOCKS` assignment."""
    skipped = {id(inner) for node in _block_assignments(tree) for inner in ast.walk(node)}
    return [
        (node.value, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and type(node.value) is int and id(node) not in skipped
    ]


def _problems(source: str, name: str, blocks: dict[str, tuple[int, int]]) -> list[str]:
    tree = ast.parse(source)
    found = _block_assignments(tree)
    out: list[str] = [] if len(found) == 1 else [f"{name} holds {len(found)} SEED_BLOCKS assignments"]
    first, last = blocks[name]
    for value, line in _int_constants(tree):
        if value in RESERVED_FIRST:
            out.append(f"{name}:{line} holds the reserved integer {value}")
        if value >= THRESHOLD and not first <= value <= last:
            out.append(f"{name}:{line} holds {value} outside its block {first} to {last}")
    return out


def _read_blocks(name: str) -> dict[str, tuple[int, int]]:
    tree = ast.parse((HERE / name).read_text(encoding="utf-8"))
    (assignment,) = _block_assignments(tree)
    table = ast.literal_eval(assignment.value)
    assert isinstance(table, dict)
    return table


def test_every_integer_of_the_part_1_test_files_is_unreserved_and_every_large_one_lies_in_its_block() -> None:
    tables = [_read_blocks(name) for name in PART_1_FILES]
    assert tables[0] == tables[1] == SEED_BLOCKS
    for name in PART_1_FILES:
        text = (HERE / name).read_text(encoding="utf-8")
        assert _problems(text, name, SEED_BLOCKS) == [], name
        large = [v for v, _ in _int_constants(ast.parse(text)) if v >= THRESHOLD]
        assert large and all(decl.TEST_SEED_FLOOR <= v for v in large), name


def test_the_scan_flags_a_planted_literal_and_leaves_out_bools_floats_and_the_blocks_table() -> None:
    blocks = {"x.py": SEED_BLOCKS[PART_1_FILES[0]]}
    header = "SEED_BLOCKS = {'x.py': (49290, 49309)}\n"
    assert _problems(header + "a = 49295\n", "x.py", blocks) == []
    assert _problems(header + "a = 49310\n", "x.py", blocks) != []
    assert _problems(header + "a = 49289\n", "x.py", blocks) != []
    assert _problems(header + f"a = {decl.CALIBRATION_SEED}\n", "x.py", blocks) != []
    assert _problems(header + f"a = {decl.RESERVED_BLOCK[0]}\n", "x.py", blocks) != []
    # Small reserved values count, whatever the threshold says (the declaration holds a few below 10 ** 4).
    small_values = sorted(v for v in decl.SEEDS_IN_USE if v < THRESHOLD)
    assert len(small_values) >= 4
    for small in small_values:
        assert _problems(header + f"a = {small}\n", "x.py", blocks) != [], small
    # A bool and a float of the same value are not integers of the type int.
    assert _problems(header + f"a = True\nb = 49310.0\nc = {small_values[0]}.0\n", "x.py", blocks) == []
    assert _problems(header + "a = 1\nb = 2\n", "x.py", blocks) == []
    assert _problems("a = 1\n", "x.py", blocks) == ["x.py holds 0 SEED_BLOCKS assignments"]
    assert _problems(header + header + "a = 1\n", "x.py", blocks) == ["x.py holds 2 SEED_BLOCKS assignments"]


def test_the_seed_blocks_table_is_contiguous_has_the_stated_widths_and_holds_no_reserved_value() -> None:
    table = _read_blocks(PART_1_FILES[0])
    assert set(table) == set(PART_1_FILES)
    ordered = sorted(table.values())
    assert all(type(v) is int for pair in ordered for v in pair)
    assert ordered[0][0] >= decl.TEST_SEED_FLOOR
    for (_, previous_last), (next_first, _) in zip(ordered, ordered[1:], strict=False):
        assert next_first == previous_last + 1
    assert [last - first + 1 for first, last in ordered] == [20, 10]
    for first, last in ordered:
        assert first <= last
        for value in range(first, last + 1):
            assert not decl.seed_is_reserved(value) and value not in decl.OWN_SEEDS, value
    assert table[Path(__file__).name] == SEED_BLOCKS[Path(__file__).name]
    for seed in (SEED_TRIAL_OK, SEED_CAL, SEED_VIEW_PATCHED, SEED_TIMING_PATCHED, SEED_NODATA, SEED_NODATA_VIEW):
        first, last = table[Path(__file__).name]
        assert first <= seed <= last


# 21. No real data


def test_the_module_imports_no_loader_no_reader_and_names_no_end_token() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(text)
    for token in ("EXPLORE_END", "explore_end", "exploreEnd"):
        assert token not in text
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    assert not names & set(LOADERS) and not names & {"pulls", "measures"}
    allowed_members = {"as1_declaration", "as1_features", "book", "calibrate_x1", "synth"}
    allowed_names = {
        "sandbox.calibrate_c1m": {"Ar1", "ar1_matrix"},
        "sandbox.runner": {"REVISION_FILE", "RunnerError", "read_commit"},
    }
    forbidden = {
        "pulls",
        "bars",
        "measures",
        "series",
        "x1_cells",
        "as1_cells",
        "xs2_cells",
        "x1_universe",
        "xs2_features",
        "calibrate_xs2",
        "studies",
    }
    seen_sandbox = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not forbidden & set(alias.name.split(".")), alias.name
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0
            module = node.module or ""
            assert not forbidden & set(module.split(".")), module
            assert not module.startswith("sandbox.scan"), module
            members = {alias.name for alias in node.names}
            if module == "sandbox":
                assert members <= allowed_members, members
                seen_sandbox += 1
            elif module == "sandbox.calibrate_x1":
                seen_sandbox += 1
            elif module.startswith("sandbox"):
                assert members <= allowed_names[module], (module, members)
                seen_sandbox += 1
    assert seen_sandbox >= 4


def test_no_loader_of_the_package_is_called_by_a_flow_a_combo_or_a_view(
    tiny: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def make(label: str) -> Any:
        def refuse(*args: Any, **kwargs: Any) -> Any:
            calls.append(label)
            raise AssertionError(f"{label} was called")

        return refuse

    patched = 0
    for module_name in ("as1_features", "pulls", "bars", "measures", "series", "x1_universe", "xs2_features"):
        module = importlib.import_module(f"sandbox.{module_name}")
        for name in LOADERS:
            if callable(getattr(module, name, None)):
                monkeypatch.setattr(module, name, make(f"{module_name}.{name}"))
                patched += 1
    assert patched >= 9
    flow = cal.synthetic_flow(SEED_NODATA, 0, 1, 0)
    result = cal.compute_combo(SEED_NODATA, 1, 0, 0, 8)
    view = cal.compute_view(SEED_NODATA_VIEW, 1, 0, 8)
    assert flow.panel.days[-1] < EXPLORE_END_MS and result.stat.shape == (46,) and view.stat.shape == (2,)
    assert calls == []


def test_the_synthetic_days_of_every_shape_end_before_the_explore_end(tiny: None) -> None:
    for shape_index, name in enumerate(cal.SHAPES):
        for kind_index in range(len(cal.KINDS)):
            flow = cal.synthetic_flow(SEED_NODATA, kind_index, shape_index, 0)
            assert flow.panel.days[-1] < EXPLORE_END_MS, (name, cal.KINDS[kind_index])
            assert flow.sp.judge_from == TINY_SHAPES[name]["judge_from"]


def test_the_registered_shapes_end_before_the_explore_end() -> None:
    assert synth.SHAPE_TABLE["explore"]["judge_from"] == 0
    for name in cal.SHAPES:
        row = synth.SHAPE_TABLE[name]
        last_day_ms = (synth.PANEL_START_DAY + row["days"] - 1) * book.DAY_MS
        assert last_day_ms < EXPLORE_END_MS, name
        assert (synth.PANEL_START_DAY + row["days"]) * book.DAY_MS <= EXPLORE_END_MS, name
        assert 0 <= row["judge_from"] < row["days"]


# 22. Source rules


_HORIZONTAL_RULE = re.compile(r"^\s*(#\s*)?[-_=]{3,}\s*$")


def _comments(text: str) -> list[tuple[int, str]]:
    stream = io.StringIO(text).readline
    return [(tok.start[0], tok.string) for tok in tokenize.generate_tokens(stream) if tok.type == tokenize.COMMENT]


def _docstrings(tree: ast.Module) -> list[str]:
    nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    found = [ast.get_docstring(node, clean=False) for node in ast.walk(tree) if isinstance(node, nodes)]
    return [doc for doc in found if doc]


def _comment_blocks(text: str) -> list[str]:
    blocks: list[list[tuple[int, str]]] = []
    for line, comment in _comments(text):
        if blocks and blocks[-1][-1][0] == line - 1:
            blocks[-1].append((line, comment))
        else:
            blocks.append([(line, comment)])
    return [" ".join(comment for _, comment in block) for block in blocks]


@pytest.mark.parametrize("path", [SOURCE, *(HERE / name for name in PART_1_FILES)], ids=lambda p: p.name)
def test_the_text_rules_hold_in_the_module_and_in_each_part_1_test_file(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert all(ord(ch) < 128 for ch in text), "ASCII only, no emoji and no long dash"
    for line, comment in _comments(text):
        assert ";" not in comment, f"{path.name}:{line} holds a semicolon in a comment"
    for doc in _docstrings(ast.parse(text)):
        assert ";" not in doc, f"{path.name} holds a semicolon in a docstring"
    for number, line in enumerate(text.splitlines(), start=1):
        assert not _HORIZONTAL_RULE.match(line), f"{path.name}:{number} is a horizontal rule"
        assert len(line) <= 120, f"{path.name}:{number} is longer than 120 characters"


def test_every_choice_block_of_the_module_names_its_original() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    blocks = [block for block in _comment_blocks(text) if "CHOICE:" in block]
    assert len(blocks) >= 25
    for block in blocks:
        assert re.search(r"calibrate_xs2|calibrate_x1|calibrate_c1m|XS2 draft 3", block), block
    # The trade-size law cites the two lines of XS2 draft 3.
    assert any("XS2 draft 3 (lines 197 and 199)" in block for block in blocks)


REQUIRED_MARKS = (
    "flow_from_draws",
    "trades_from_draws",
    "synthetic_flow",
    "flow_scores",
    "score_of",
    "group_matrices",
    "setting_series",
    "run_nulls",
    "block_signs",
    "view_score",
    "compute_view",
    "panel_context",
    "summarize",
    "checks_above_lines",
    "verdict_of",
)


def test_every_data_to_score_comment_sits_directly_above_a_def_and_the_scope_is_marked() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    lines = text.splitlines()
    defined = {n.name for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef)}
    marked: set[str] = set()
    for line, comment in _comments(text):
        if comment.strip() != "# DATA-TO-SCORE: audit scope of rule A":
            continue
        following = lines[line].strip()
        found = re.match(r"def (\w+)\(", following)
        assert found, f"line {line}: the comment is not directly above a def"
        marked.add(found.group(1))
    assert marked <= defined
    assert set(REQUIRED_MARKS) <= marked, sorted(set(REQUIRED_MARKS) - marked)


def test_no_generator_call_of_the_module_holds_a_reserved_integer_and_no_constant_is_a_seed() -> None:
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    rng_calls = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr == "default_rng") or (
            isinstance(func, ast.Name) and func.id == "default_rng"
        ):
            rng_calls += 1
            for part in ast.walk(node):
                if isinstance(part, ast.Constant) and type(part.value) is int:
                    assert part.value not in RESERVED_FIRST and not decl.seed_is_reserved(part.value), node.lineno
    assert rng_calls >= 2
    for value, line in _int_constants(tree):
        assert value not in RESERVED_FIRST and value not in decl.OWN_SEEDS, f"line {line} holds the seed {value}"
        assert not decl.seed_is_reserved(value), f"line {line} holds a reserved integer {value}"


def test_the_rules_of_the_sealed_test_d_hold_on_this_module() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    for number, line in enumerate(text.splitlines(), start=1):
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line):
            assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line), number
    assert not re.search(r"^EXPLORE_END(_MS)?\s*=", text, flags=re.MULTILINE)
    for name in re.findall(r"environ(?:\.get)?\(\s*\"([A-Z0-9_]+)\"|getenv\(\s*\"([A-Z0-9_]+)\"", text):
        assert not any("EXPLORE" in part or "SEAL" in part for part in name), name
    assert not re.search(r"add_argument\([^)]*(explore|seal)", text, flags=re.IGNORECASE)
