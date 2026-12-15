"""Tests for sandbox.sh1_declaration: the grid of SH1, its ids, counts, exit rules, families and constants.

Every expectation is typed in the test and worked in a comment, never taken from the module under test.
"""

from __future__ import annotations

import re

import pytest

from sandbox import sh1_declaration as decl
from sandbox import t1_cells, t1_declaration

ENTRY_IDS = (
    "tsm3",
    "tsm12",
    "tsm48",
    "don12",
    "don48",
    "don288",
    "zs48-2",
    "zs48-3",
    "zs288-2",
    "tb1c",
    "tb12c",
    "tb1f",
    "tb12f",
)
FLOW_IDS = ("tb1c", "tb12c", "tb1f", "tb12f")
EXIT_IDS = ("t1", "t3", "t12", "t24", "t48", "sig", "tr2", "tr4", "s2tp4", "s2sig", "s2t40")


def test_01_the_grid_ids_counts_and_keys() -> None:
    # The order of ruling D1: 13 entries (the last four are the flow entries), 11 exits, 2 delays.
    assert decl.ENTRIES == ENTRY_IDS
    assert decl.FLOW_ENTRIES == FLOW_IDS
    assert decl.PRICE_ENTRIES == ENTRY_IDS[:9]
    assert decl.EXITS == EXIT_IDS
    assert decl.DELAYS == (0, 1)
    assert decl.BASELINE_ID == "sh1-baseline-5m"
    assert decl.STUDY_KEY == "sh1_short_holds"
    assert decl.HELD_KEY == "sh1_short_holds_unrun"
    # The first three lines: entry outermost, then the exit, then the delay innermost.
    assert decl.lines(True)[:3] == ("sh1-tsm3-t1-5m-f-d0", "sh1-tsm3-t1-5m-f-d1", "sh1-tsm3-t3-5m-f-d0")
    # The last line: the last entry, the last exit, delay 1.
    assert decl.lines(True)[-1] == "sh1-tb12f-s2t40-5m-f-d1"
    # Counts with the flow entries: 13 entries x 11 exits = 143 cells, x 2 delays = 286 lines, 286 + 1 baseline = 287.
    assert decl.cell_count(True) == 143
    assert len(decl.lines(True)) == 286
    assert decl.run_count(True) == 287
    assert len(decl.held_lines(True)) == 0
    # Without them: 9 entries x 11 exits = 99 cells, x 2 = 198 lines, 198 + 1 = 199 run, and 4 x 11 x 2 = 88 held.
    assert decl.cell_count(False) == 99
    assert len(decl.lines(False)) == 198
    assert decl.run_count(False) == 199
    assert len(decl.held_lines(False)) == 88
    # The charged count is 286 + 1 = 287 whatever Stage 0 decides: the 88 held lines stay counted.
    assert decl.charged() == 287
    assert decl.run_count(False) + len(decl.held_lines(False)) == 287
    # The default of `cell_count` is the full grid.
    assert decl.cell_count() == 143


def test_01b_held_lines_are_the_flow_lines_and_the_two_sets_make_the_whole() -> None:
    expected_held = {f"sh1-{e}-{x}-5m-f-d{d}" for e in FLOW_IDS for x in EXIT_IDS for d in (0, 1)}
    held = decl.held_lines(False)
    assert len(expected_held) == 88
    assert set(held) == expected_held
    assert len(set(held)) == len(held)
    assert {decl.parse_cell_id(i).entry for i in held} == set(FLOW_IDS)
    assert set(decl.lines(False)) | set(held) == set(decl.lines(True))
    assert set(decl.lines(False)) & set(held) == set()
    # The lines that run without the flow entries are the first 198 of the full list (the flow entries come last).
    assert decl.lines(False) == decl.lines(True)[:198]
    with pytest.raises(ValueError):
        decl.lines(1)  # type: ignore[arg-type]


def test_02_ids_match_the_record_pattern_are_unique_and_round_trip() -> None:
    all_lines = decl.lines(True)
    assert len(set(all_lines)) == len(all_lines)
    for line in all_lines:
        assert re.fullmatch(t1_declaration.RECORD_ID_PATTERN, line)
        parts = decl.parse_cell_id(line)
        assert decl.cell_id(parts.entry, parts.exit, parts.delay) == line
    assert re.fullmatch(t1_declaration.RECORD_ID_PATTERN, decl.BASELINE_ID)
    # One parsed by hand: an entry with a hyphen and an exit that is a prefix of another (t1 and t12).
    assert tuple(decl.parse_cell_id("sh1-zs48-2-t12-5m-f-d0")) == ("zs48-2", "t12", 0)
    assert tuple(decl.parse_cell_id("sh1-zs288-2-t1-5m-f-d1")) == ("zs288-2", "t1", 1)
    assert decl.cell_id("zs48-2", "t12", 0) == "sh1-zs48-2-t12-5m-f-d0"


@pytest.mark.parametrize(
    "text",
    [
        "t1-ma20-100-sig-1h-f-d0",  # an id of T1
        "t1-tsm30-t10-1h-f-d0",  # an id of T1 with T1's own exit
        "sh1-tsm3-t10-5m-f-d0",  # an exit of T1 that is not SH1's
        "sh1-tsm3-t1-1h-f-d0",  # a wrong timeframe
        "sh1-tsm3-t1-5m-s-d0",  # a wrong size letter
        "sh1-tsm3-t1-5m-f-d2",  # a delay of 2
        "sh1-tsm3-t1-5m-f-d-1",  # a negative delay
        "sh1-tsm4-t1-5m-f-d0",  # an entry that is not declared
        "sh1-baseline-5m",  # the baseline is not a cell
        "SH1-tsm3-t1-5m-f-d0",  # case matters
        "sh1-tsm3-t1-5m-f-d0 ",  # nothing after the id
        "",
    ],
)
def test_02b_parse_cell_id_refuses_anything_else(text: str) -> None:
    with pytest.raises(ValueError):
        decl.parse_cell_id(text)


def test_02c_parse_cell_id_and_cell_id_refuse_bad_parts() -> None:
    with pytest.raises(ValueError):
        decl.parse_cell_id(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        decl.cell_id("ma10-50", "t1", 0)
    with pytest.raises(ValueError):
        decl.cell_id("tsm3", "t10", 0)
    with pytest.raises(ValueError):
        decl.cell_id("tsm3", "t1", 2)
    with pytest.raises(ValueError):
        decl.cell_id("tsm3", "t1", True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        decl.cell_id("tsm3", "t1", "0")  # type: ignore[arg-type]


def test_03_exit_rules() -> None:
    # The five time stops: only `time` is set, with h = 1, 3, 12, 24, 48 bars.
    for exit_id, hours in (("t1", 1), ("t3", 3), ("t12", 12), ("t24", 24), ("t48", 48)):
        rule = decl.exit_rule(exit_id)
        assert isinstance(rule, t1_cells.ExitRule)
        assert rule.time == hours
        assert rule.stop is None
        assert rule.target is None
        assert rule.trail is None
        assert rule.signal is False
    # The six others, typed here and compared with the fields (T1's table: 2 and 4 units, a time of 40 bars).
    assert decl.exit_rule("sig") == t1_cells.ExitRule(stop=None, target=None, trail=None, time=None, signal=True)
    assert decl.exit_rule("tr2") == t1_cells.ExitRule(stop=None, target=None, trail=2.0, time=None, signal=False)
    assert decl.exit_rule("tr4") == t1_cells.ExitRule(stop=None, target=None, trail=4.0, time=None, signal=False)
    assert decl.exit_rule("s2tp4") == t1_cells.ExitRule(stop=2.0, target=4.0, trail=None, time=None, signal=False)
    assert decl.exit_rule("s2sig") == t1_cells.ExitRule(stop=2.0, target=None, trail=None, time=None, signal=True)
    assert decl.exit_rule("s2t40") == t1_cells.ExitRule(stop=2.0, target=None, trail=None, time=40, signal=False)
    # The six dynamic rules are T1's own, unchanged.
    for exit_id in ("sig", "tr2", "tr4", "s2tp4", "s2sig", "s2t40"):
        assert decl.exit_rule(exit_id) == t1_cells.exit_rule(exit_id)
    # Every declared exit has a rule, and anything else is refused (`t10` and `t40` are T1's, not SH1's).
    assert len({decl.exit_rule(x) for x in EXIT_IDS}) == 11
    for bad in ("t10", "t40", "t2", "", "tr3", "SIG"):
        with pytest.raises(ValueError):
            decl.exit_rule(bad)
    with pytest.raises(ValueError):
        decl.exit_rule(None)  # type: ignore[arg-type]


def test_04_flips_and_family_for_the_13_ids() -> None:
    expected_family = {
        "tsm3": "tsm",
        "tsm12": "tsm",
        "tsm48": "tsm",
        "don12": "don",
        "don48": "don",
        "don288": "don",
        "zs48-2": "zs",
        "zs48-3": "zs",
        "zs288-2": "zs",
        "tb1c": "tb",
        "tb12c": "tb",
        "tb1f": "tb",
        "tb12f": "tb",
    }
    assert tuple(expected_family) == ENTRY_IDS
    for entry_id, name in expected_family.items():
        assert decl.family(entry_id) == name
        # Momentum and breakout flip on their signal exit, the z-score and the flow entries do not.
        assert decl.flips(entry_id) is (name in ("tsm", "don"))
    # Well-formed ids of the same grammars are accepted, so that tests can use short windows.
    assert decl.family("tb7f") == "tb"
    assert decl.family("zs5-1") == "zs"
    assert decl.family("tsm1") == "tsm"
    assert decl.parse_entry("zs288-2").params == (288, 2)
    assert decl.parse_entry("tb12f").params == (12,)
    assert decl.parse_entry("tb12f").variant == "f"
    assert decl.parse_entry("tb12c").variant == "c"
    # T1's ids and malformed ids are refused.
    for bad in ("ma10-50", "rsi14-20", "tb0c", "tb3x", "tb3", "tsm0", "tsm", "zs1-2", "zs48", "don-1", "", "TSM3"):
        with pytest.raises(ValueError):
            decl.family(bad)
        with pytest.raises(ValueError):
            decl.flips(bad)


def test_05_seeds_draw_counts_and_flow_constants() -> None:
    # The five seeds of ruling D3, as literals compared with the named constants. Nothing is ever drawn from them.
    assert decl.REGISTERED_NULL_SEED == 20270261
    assert decl.SIGN_NULL_SEED == 20270262
    assert decl.SHIFT_VIEW_SEED == 20270263
    assert decl.CAUSAL_CASES_SEED == 20270264
    assert decl.TIMING_SEED == 515191
    seeds = (
        decl.REGISTERED_NULL_SEED,
        decl.SIGN_NULL_SEED,
        decl.SHIFT_VIEW_SEED,
        decl.CAUSAL_CASES_SEED,
        decl.TIMING_SEED,
    )
    assert len(set(seeds)) == 5
    # 200 draws of each null and 200 offsets of the shift view.
    assert decl.N_NULL_DRAWS == 200
    assert decl.N_SHIFT_OFFSETS == 200
    # The flow constants: seven days of 5-minute bars (7 x 288 = 2,016), at least half defined (1,008).
    assert decl.FLOW_WINDOW == 2016
    assert decl.FLOW_MIN_DEFINED == 1008
    assert decl.FLOW_LEVELS == (0.1, 0.5, 0.9)
