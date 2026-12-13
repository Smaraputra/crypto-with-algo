"""Tests for the checks, the report, the timing run, the smoke command and the lines of the calibration of study AB1
(build brief 37h, draft 2), carried over from the tests of `calibrate_t1`.

The checks are tested on merged files built by hand, in which the position `u` of the real figure among its draws is
set cell by cell, so every branch has a known answer: the lines are the registered ones (100 draws, 300, 600 and 1,000
panels), and no panel is computed. The few tests that compute panels use `DAYS` days and `DRAWS` draws through the
module's documented parameters. An autouse fixture makes any call of `compute_panel` with a seed outside the seeds of
this file raise.

Seeds of this file, all between 37,800 and 37,899:

    37,870 and 37,871  the seed of the trial runs and a second one
    37,872             the timing seed, put in place of the declared one in the tests that time panels
    37,873             the smoke seed, put in place of the declared one in the tests that run the smoke command
    37,891             the seed that stands for the registered one, put in place of it in the module for the tests of
                       the registered mode
"""

from __future__ import annotations

import ast
import builtins
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import test_sandbox_calibrate_ab1 as part1
from scipy import stats as scipy_stats

from r4 import stats as r4_stats
from sandbox import ab1_declaration, calibrate_ab1, calibrate_t1_lines, calibrate_x1, t1_synth
from sandbox.calibrate_ab1 import CalibrationError, Part, TimingMeasurement

SEED_LOW, SEED_HIGH = part1.SEED_LOW, part1.SEED_HIGH
TEST_SEED = 37_870
OTHER_SEED = 37_871
TIMING_TEST_SEED = 37_872
SMOKE_TEST_SEED = 37_873
REG_TEST_SEED = 37_891
DAYS = 40
COMMIT = "a" * 40
D100 = 100
FULL = (300, 300, 300, 300)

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
    """The module's registered seed replaced by a test seed, so that the registered mode runs on it."""
    monkeypatch.setattr(calibrate_ab1, "CALIBRATION_SEED", REG_TEST_SEED)
    return REG_TEST_SEED


# 1. Hand-built merged files


def _arrays(
    part: Part,
    u: Any = None,
    *,
    draws: int = D100,
    real_trades: Any = None,
) -> dict[tuple[int, str], dict[str, np.ndarray]]:
    """The merged arrays of a part. `u(kind, null, timeframe)` gives the position matrix (panels, cells) of the real
    figure among its draws, 1 to draws + 1, or None for the balanced default: the real figure is 0.5 and the first
    `u - 1` draws are 1.0, the rest 0.0, so exactly `u - 1` draws are at or above it. The cells of a kind are those of
    `part.pairs_of(kind)`: kind 3 has the flow cells only. By default every cell has the positions 1, 2, ... cycling, a
    balanced run that holds every line."""
    out: dict[tuple[int, str], dict[str, np.ndarray]] = {}
    for kind in part.kinds():
        n = part.panels[kind]
        cells = len(part.pairs_of(kind))
        for timeframe in part.timeframes:
            by_null: dict[str, np.ndarray] = {}
            real = np.full((n, cells), 0.5)
            for null in calibrate_ab1.NULLS:
                given = None if u is None else u(kind, null, timeframe)
                if given is None:
                    matrix = 1 + (np.arange(n)[:, None] + 7 * np.arange(cells)[None, :]) % (draws + 1)
                else:
                    matrix = np.broadcast_to(np.asarray(given), (n, cells))
                assert matrix.min() >= 1 and matrix.max() <= draws + 1
                above = np.arange(draws)[None, None, :] < (matrix[:, :, None] - 1)
                by_null[null] = np.where(above, 1.0, 0.0)
            trades = np.full((n, cells), 5, dtype=np.int64) if real_trades is None else real_trades(kind, n, cells)
            out[(kind, timeframe)] = {
                "panels": np.arange(n, dtype=np.int64),
                "real": real,
                "block": by_null["block"],
                "sign": by_null["sign"],
                "real_trades": trades,
                "block_trades": np.full((n, cells), 5.0),
                "sign_trades": np.full((n, cells), 5.0),
                "skipped": np.zeros((n, len(t1_synth.SIGNAL_COINS))),
            }
    return out


def _record(part: Part, *, draws: int = D100, registered: bool = False, seed: int = TEST_SEED) -> dict[str, Any]:
    return {
        "registered": registered,
        "part": part.as_mapping(),
        "draws": draws,
        "seed": seed,
        "designHash": calibrate_ab1.design_hash(part, seed, draws),
        "commit": COMMIT,
        "codeDigest": calibrate_x1.code_digest(),
        "environment": calibrate_x1.environment(),
    }


def _result(part: Part, arrays: Any, **kwargs: Any) -> dict[str, Any]:
    return calibrate_ab1.build_check_result(_record(part), arrays, **kwargs)


def _write_merged(
    folder: Path,
    part: Part,
    arrays: dict[tuple[int, str], dict[str, np.ndarray]],
    *,
    seed: int = TEST_SEED,
    draws: int = D100,
    registered: bool = False,
) -> Path:
    """What `merge` writes, made from hand-built arrays (same fields, same files, same sums)."""
    folder.mkdir(parents=True, exist_ok=True)
    prefix = "" if registered else calibrate_ab1.FILE_PREFIX
    npz, js, sums = (folder / f"{prefix}{name}" for name in ("merged.npz", "merged.json", "SHA256SUMS"))
    flat = {
        calibrate_ab1.merged_key(kind, tf, name): arr
        for (kind, tf), by_name in sorted(arrays.items())
        for name, arr in by_name.items()
    }
    np.savez(npz, **flat)
    npz_sha = hashlib.sha256(npz.read_bytes()).hexdigest()
    record = {
        **_record(part, draws=draws, registered=registered, seed=seed),
        "format": calibrate_ab1.FORMAT,
        "banner": "banner",
        "design": calibrate_ab1.design(part, seed, draws),
        "cellIds": calibrate_ab1.cell_ids_by_kind(part, part.kinds()),
        "kinds": part.kinds(),
        "mergedNpz": npz.name,
        "mergedNpzSha256": npz_sha,
    }
    js_bytes = (json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    js.write_bytes(js_bytes)
    sums.write_text(f"{npz_sha}  {npz.name}\n{hashlib.sha256(js_bytes).hexdigest()}  {js.name}\n", encoding="utf-8")
    return folder


def _part(panels: tuple[int, int, int, int] = FULL, timeframes: tuple[str, ...] = ("1d",)) -> Part:
    return Part(timeframes, "8", panels)


def _entry(result: dict[str, Any], kind: int, null: str, check: str, cell: int = 0) -> dict[str, Any]:
    part = Part.from_mapping(result["part"])
    cell_id = part.cell_ids(result["rows"][0]["timeframe"], kind)[cell]
    found = [
        e for e in result["checks"] if (e["kind"], e["null"], e["check"], e["cell"]) == (kind, null, check, cell_id)
    ]
    assert len(found) == 1
    return found[0]


def _u_with(**special: Any) -> Any:
    """A position function that is balanced except for (kind, null) pairs given as `k0_sign=matrix`."""

    def build(kind: int, null: str, timeframe: str) -> Any:
        return special.get(f"k{kind}_{null}")

    return build


def _worst(cells: int = 8) -> np.ndarray:
    return np.full((300, cells), 1)


def _best(cells: int = 8) -> np.ndarray:
    return np.full((300, cells), 101)


# 2. The p function and the normal score


def test_p_is_the_studys_function_and_ties_count_at_or_above() -> None:
    real = np.array([1.0, 0.5, 2.0, 1.0])
    draws = np.array([[1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [1.0, 1.0, 1.0]])
    u, p = calibrate_ab1.rank_positions(real, draws)
    # Row 0: two draws at or above 1.0 (the tie counts), so u = 3. Row 1: two. Row 2: none. Row 3: all three.
    assert u.tolist() == [3, 3, 1, 4]
    assert p.tolist() == [3 / 4, 3 / 4, 1 / 4, 1.0]
    for i in range(4):
        assert p[i] == r4_stats.p_value(float(real[i]), draws[i])


def test_the_normal_score_sign_and_distribution() -> None:
    n = D100
    u = np.arange(1, n + 2)
    s = calibrate_ab1.normal_scores(u, n)
    assert s[0] > 2.5 and s[-1] < -2.5 and s[0] == pytest.approx(-s[-1])
    assert s[0] == pytest.approx(-scipy_stats.norm.ppf(0.5 / 101))
    assert abs(s.mean()) < 1e-12
    assert float((s * s).mean()) == pytest.approx(calibrate_t1_lines.exact_score_variance(n), rel=1e-12)
    assert np.all(np.diff(s) < 0)  # a lower u (the real figure higher among its draws) is a higher score
    # A real figure above all its draws gives a positive score and the study's smallest p.
    u1, p1 = calibrate_ab1.rank_positions(np.array([9.0]), np.zeros((1, 100)))
    assert u1.tolist() == [1] and p1.tolist() == [1 / 101]
    assert calibrate_ab1.normal_scores(u1, 100)[0] > 0


def test_the_tail_counts_use_p_at_most_the_level() -> None:
    # u = 1 is p 1/101 (at most 0.01), u = 2 is 0.0198, u = 5 is 0.0495 (at most 0.05), u = 6 is 0.0594.
    part = _part((4, 0, 0, 0))
    u = np.array([[1], [2], [5], [6]])
    row = _result(part, _arrays(part, lambda k, n, tf: u))["rows"][0]
    assert (row["count0.01"], row["count0.05"]) == (1, 3)


# 3. The lines, which kinds have them


def test_the_lines_of_the_specification_at_three_panel_counts() -> None:
    """The numbers of the build brief for the divisors 192 and 384. They are the brief's, not derived here."""
    assert (calibrate_ab1.TAIL_CHECKS, calibrate_ab1.OFFSET_CHECKS) == (384, 192)
    assert calibrate_ab1.LINES_PANEL_COUNTS == (1_000, 600, 300)
    expected = [(1_000, 31, 107, 0.265), (600, 22, 70, 0.297), (300, 14, 41, 0.355)]
    table = calibrate_ab1.lines_table()
    assert [(r["panels"], r["tail0.01"], r["tail0.05"], r["offset"]) for r in table] == expected
    for panels, tail01, tail05, offset in expected:
        assert calibrate_t1_lines.tail_line(panels, 0.01, 384) == tail01
        assert calibrate_t1_lines.tail_line(panels, 0.05, 384) == tail05
        assert calibrate_t1_lines.offset_line(panels, 192) == pytest.approx(offset, abs=1e-3)
    assert calibrate_ab1.lines_table((300,)) == [table[2]]


def test_the_lines_command_prints_the_table_and_computes_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the lines command computed a panel")

    monkeypatch.setattr(calibrate_ab1, "compute_panel", boom)
    monkeypatch.chdir(tmp_path)
    assert calibrate_ab1.main(["lines"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "panels  tail 0.01  tail 0.05  offset" in lines
    rows = [line.split() for line in lines[lines.index("panels  tail 0.01  tail 0.05  offset") + 1 :]]
    assert rows == [["1000", "31", "107", "0.265"], ["600", "22", "70", "0.297"], ["300", "14", "41", "0.355"]]
    assert not list(tmp_path.iterdir())


def test_has_line_for_the_eight_pairs_of_kind_and_null() -> None:
    expected = {
        (0, "block"): True,
        (0, "sign"): True,
        (1, "block"): True,
        (1, "sign"): False,
        (2, "block"): False,
        (2, "sign"): False,
        (3, "block"): True,
        (3, "sign"): True,
    }
    assert {(k, n): calibrate_ab1.has_line(k, n) for k in range(4) for n in ("block", "sign")} == expected
    assert [calibrate_ab1.kind_has_line(k) for k in range(4)] == [True, True, False, True]


def test_a_registered_part_without_the_kinds_that_carry_lines_is_refused() -> None:
    """A part with no panel of kind 0, 1 or 3 would report ALL CHECKS HOLD over fewer checks than the design has."""
    for panels in ((0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 1, 0), (0, 0, 300, 0), (1000, 1000, 300, 0)):
        with pytest.raises(CalibrationError, match="kinds 0, 1 and 3"):
            calibrate_ab1.require_level_kinds(Part(("1d",), "8", panels))
    calibrate_ab1.require_level_kinds(Part(("1d",), "8", (1, 1, 0, 1)))
    calibrate_ab1.require_level_kinds(Part(("1d",), "8", (1, 1, 1, 1)))


# 4. The checks, branch by branch


def test_a_balanced_run_holds_every_line_and_the_counts_of_checks() -> None:
    part = _part()
    result = _result(part, _arrays(part))
    assert result["verdict"] == "ALL CHECKS HOLD" and result["failed"] == [] and result["stop"] is None
    # 8 cells and one timeframe. Rows with a line: kind 0 (both nulls) 16, kind 1 (block) 8, kind 3 (both nulls, 4 flow
    # cells) 8, so 32 offset checks and 64 tail checks. The no-trade check is made once per cell of a kind with a line
    # and not per null: 8 + 8 + 4 = 20. Kind 2 has no line and no check.
    assert result["checksMade"] == {"offset": 32, "tail": 64, "noTrade": 20, "total": 116}
    assert len(result["checks"]) == 116 and len(result["rows"]) == (8 * 2) * 3 + 4 * 2
    assert all(e["holds"] is True for e in result["checks"])
    assert {e["kind"] for e in result["checks"]} == {0, 1, 3}
    assert result["fixedDivisors"] == {"tail": 384, "offset": 192} and result["levels"] == [0.01, 0.05]
    assert result["status"] == "NOT REGISTERED" and result["registered"] is False and result["smoke"] is False
    assert result["title"] == "SANDBOX, exploration, no claim"
    assert result["panelsByKind"] == {"0": 300, "1": 300, "2": 300, "3": 300}


def test_an_offset_mean_above_the_line_fails() -> None:
    part = _part()
    # u = 30 in every panel of the cell: s = -Phi^-1(29.5 / 101) = 0.55 against the line 0.355 at 300 panels. The tails
    # stay at 0 (p 0.297).
    matrix = 1 + (np.arange(300)[:, None] + 7 * np.arange(8)[None, :]) % 101
    matrix = matrix.copy()
    matrix[:, 0] = 30
    result = _result(part, _arrays(part, _u_with(k0_block=matrix)))
    assert [(e["kind"], e["null"], e["check"], e["cell"]) for e in result["failed"]] == [
        (0, "block", "offset", part.cell_ids("1d", 0)[0])
    ]
    fail = result["failed"][0]
    assert fail["value"] == pytest.approx(-scipy_stats.norm.ppf(29.5 / 101))
    assert fail["line"] == pytest.approx(calibrate_t1_lines.offset_line(300, 192)) and fail["line"] == pytest.approx(
        0.355, abs=1e-3
    )
    assert (
        fail["holds"] is False and fail["excess"] == pytest.approx(fail["value"] - fail["line"]) and fail["excess"] > 0
    )
    assert result["verdict"] == "FAILED: 1 checks"
    assert result["stop"] == calibrate_ab1.TRIAL_SENTENCE and "decides nothing for AB1" in result["stop"]


def test_a_tail_count_above_the_line_fails_and_a_count_at_the_line_holds() -> None:
    part = _part()
    line = calibrate_t1_lines.tail_line(300, 0.05, 384)
    assert line == 41 and calibrate_t1_lines.tail_line(300, 0.01, 384) == 14

    def tail_matrix(count: int) -> np.ndarray:
        matrix = np.full((300, 8), 101)  # the real figure below every draw: a very negative score, no tail
        matrix[:count, 1] = 5  # p 0.0495: at most 0.05, above 0.01
        return matrix

    over = _result(part, _arrays(part, _u_with(k0_sign=tail_matrix(line + 1))))
    fails = over["failed"]
    assert [(e["null"], e["check"], e["value"], e["line"], e["excess"]) for e in fails] == [
        ("sign", "tail0.05", 42, 41, 1)
    ]
    at = _result(part, _arrays(part, _u_with(k0_sign=tail_matrix(line))))
    assert at["failed"] == [] and _entry(at, 0, "sign", "tail0.05", 1)["holds"] is True
    assert _entry(at, 0, "sign", "tail0.05", 1)["value"] == 41
    # 0.01: 14 panels with u = 1 hold, 15 fail.
    one = np.full((300, 8), 101)
    one[:15, 2] = 1
    over_001 = _result(part, _arrays(part, _u_with(k0_block=one)))
    assert [(e["check"], e["value"], e["line"]) for e in over_001["failed"]] == [("tail0.01", 15, 14)]
    one[:14, 2] = 1
    one[14, 2] = 101
    assert _result(part, _arrays(part, _u_with(k0_block=one)))["failed"] == []


def test_kind_three_has_a_line_under_both_nulls_on_its_flow_cells_only() -> None:
    part = _part()
    ids = part.cell_ids("1d", 3)
    assert len(ids) == 4 and ids == part1.SPEC_EIGHT_FLOW_IDS
    # Kind (iv), block null: a tail count of 15 at 0.01 and an offset mean above the line, in different cells.
    block = np.full((300, 4), 101)
    block[:15, 1] = 1
    block[:, 2] = 30
    # Sign null: 42 panels at 0.05 in the last cell.
    sign = np.full((300, 4), 101)
    sign[:42, 3] = 5
    result = _result(part, _arrays(part, _u_with(k3_block=block, k3_sign=sign)))
    got = [(e["kind"], e["null"], e["check"], e["cell"], e["value"]) for e in result["failed"]]
    assert (3, "block", "tail0.01", ids[1], 15) in got
    assert (3, "sign", "tail0.05", ids[3], 42) in got
    offsets = [e for e in result["failed"] if (e["kind"], e["null"], e["check"]) == (3, "block", "offset")]
    assert [e["cell"] for e in offsets] == [ids[2]]
    assert all(e["kind"] == 3 for e in result["failed"]) and len(result["failed"]) == 3
    assert result["verdict"] == "FAILED: 3 checks"
    # Every one of the four cells and both nulls has its three checks, and the no-trade check is made once per cell.
    kind3 = [e for e in result["checks"] if e["kind"] == 3]
    assert len(kind3) == 4 * 2 * 3 + 4
    assert {e["cell"] for e in kind3} == set(ids)


def test_a_negative_offset_mean_is_printed_and_holds() -> None:
    part = _part()
    result = _result(part, _arrays(part, _u_with(k0_sign=_best())))
    entry = _entry(result, 0, "sign", "offset")
    assert entry["value"] < -2.5 and entry["holds"] is True and entry["line"] > 0
    row = next(r for r in result["rows"] if (r["kind"], r["null"], r["cell"]) == (0, "sign", entry["cell"]))
    assert row["offsetMean"] == entry["value"]
    assert result["failed"] == []


def test_kind_one_sign_and_kind_two_have_no_line_and_are_printed() -> None:
    part = _part()
    u = _u_with(k1_sign=_worst(), k2_block=_worst(), k2_sign=_worst())
    result = _result(part, _arrays(part, u))
    assert result["failed"] == [] and result["verdict"] == "ALL CHECKS HOLD"
    assert not [e for e in result["checks"] if (e["kind"], e["null"]) == (1, "sign")]
    assert not [e for e in result["checks"] if e["kind"] == 2]
    rows = {(r["kind"], r["null"], r["cell"]): r for r in result["rows"]}
    cell = part.cell_ids("1d", 0)[3]
    for key in ((1, "sign", cell), (2, "block", cell), (2, "sign", cell)):
        assert rows[key]["hasLine"] is False
        assert (rows[key]["count0.01"], rows[key]["count0.05"]) == (300, 300)
        assert rows[key]["offsetMean"] > 2.5
    assert (
        rows[(0, "block", cell)]["hasLine"]
        and rows[(1, "block", cell)]["hasLine"]
        and rows[(0, "sign", cell)]["hasLine"]
    )
    flow_cell = part.cell_ids("1d", 3)[3]
    assert rows[(3, "block", flow_cell)]["hasLine"] and rows[(3, "sign", flow_cell)]["hasLine"]
    # The kind (iii) note: the sign null's count at 0.05 (300) is above the line it would have (41).
    note = result["kind3"]
    assert note["present"] and len(note["exceeds"]) == 8 and "pSign" in note["sentence"]
    assert all(e["count"] == 300 and e["line"] == 41 for e in note["exceeds"])


def test_the_kind_three_note_is_absent_when_the_sign_null_is_fine_or_kind_two_is_missing() -> None:
    part = _part()
    assert _result(part, _arrays(part))["kind3"]["sentence"] is None
    no_two = _part((300, 300, 0, 300))
    note = _result(no_two, _arrays(no_two))["kind3"]
    assert note == {"present": False, "applied": True, "exceeds": [], "sentence": None}


def test_the_lines_of_a_check_use_the_panels_of_its_kind_and_the_divisors_are_fixed() -> None:
    part = _part((300, 600, 0, 1_000))
    result = _result(part, _arrays(part))
    k0, k1, k3 = (_entry(result, k, "block", "offset") for k in (0, 1, 3))
    assert (k0["panels"], k1["panels"], k3["panels"]) == (300, 600, 1_000)
    assert k0["line"] == pytest.approx(0.355, abs=1e-3) and k1["line"] == pytest.approx(0.297, abs=1e-3)
    assert k3["line"] == pytest.approx(0.265, abs=1e-3)
    tails = {
        k: (_entry(result, k, "block", "tail0.01")["line"], _entry(result, k, "block", "tail0.05")["line"])
        for k in (0, 1, 3)
    }
    assert tails == {0: (14, 41), 1: (22, 70), 3: (31, 107)}
    # One timeframe, 8 cells and kinds 0, 1 and 3 only: 32 offset and 64 tail checks, not the full design's 192 and 384,
    # yet the lines are those of the 192 and 384 divisors.
    assert result["checksMade"] == {"offset": 32, "tail": 64, "noTrade": 20, "total": 116}
    assert k0["line"] == calibrate_t1_lines.offset_line(300, 192) != calibrate_t1_lines.offset_line(300, 32)
    assert _entry(result, 0, "block", "tail0.05")["line"] == calibrate_t1_lines.tail_line(300, 0.05, 384)
    assert (calibrate_ab1.TAIL_CHECKS, calibrate_ab1.OFFSET_CHECKS) == (384, 192)
    assert result["failed"] == []


def test_the_offset_mean_is_printed_per_generator_setting() -> None:
    part = _part()
    # Even panels (setting 1) at the strongest position, odd panels (setting 2) at the weakest.
    matrix = np.where(np.arange(300)[:, None] % 2 == 0, 1, 101) * np.ones((1, 8), dtype=int)
    result = _result(part, _arrays(part, _u_with(k2_block=matrix)))
    row = next(r for r in result["rows"] if (r["kind"], r["null"]) == (2, "block"))
    top = float(-scipy_stats.norm.ppf(0.5 / 101))
    assert row["offsetBySetting"] == {"1": pytest.approx(top), "2": pytest.approx(-top)}
    assert row["offsetMean"] == pytest.approx(0.0, abs=1e-12)
    assert calibrate_ab1.setting_of(0) == 1 and calibrate_ab1.setting_of(1) == 2


def test_lines_not_applied_gives_values_and_no_verdict_of_failure() -> None:
    part = _part()
    matrix = np.full((300, 8), 1)
    result = _result(part, _arrays(part, _u_with(k0_block=matrix)), smoke=True, apply_lines=False)
    assert result["failed"] == [] and result["linesApplied"] is False and result["smoke"] is True
    assert all(e["line"] is None and e["holds"] is None and e["excess"] is None for e in result["checks"])
    assert not [e for e in result["checks"] if e["check"] == "noTrade"]
    assert result["verdict"].startswith("SMOKE, 2 panels per kind, 3 draws, not a calibration")
    assert result["kind3"]["applied"] is False and result["kind3"]["exceeds"] == []


# 5. The no-trade rule


def _trades_with(**zeros: tuple[int, int]) -> Any:
    """`real_trades` for `_arrays`: `k0=(cell, count)` makes the first `count` panels of that cell of kind 0 trade 0."""

    def build(kind: int, n: int, cells: int) -> np.ndarray:
        out = np.full((n, cells), 5, dtype=np.int64)
        if f"k{kind}" in zeros:
            cell, count = zeros[f"k{kind}"]
            out[:count, cell] = 0
        return out

    return build


def test_eleven_percent_of_panels_with_no_trade_fail_and_ten_percent_hold() -> None:
    part = _part()
    ids = part.cell_ids("1d", 0)
    held = _result(part, _arrays(part, real_trades=_trades_with(k0=(0, 30))))
    assert held["failed"] == [] and held["verdict"] == "ALL CHECKS HOLD"
    held_entry = _entry(held, 0, "real", "noTrade", 0)
    assert (held_entry["value"], held_entry["line"], held_entry["holds"], held_entry["panels"]) == (30, 30, True, 300)
    # 33 of 300 is 11%.
    failed = _result(part, _arrays(part, real_trades=_trades_with(k0=(1, 33))))
    got = [(e["kind"], e["null"], e["check"], e["cell"], e["value"], e["line"], e["excess"]) for e in failed["failed"]]
    assert got == [(0, "real", "noTrade", ids[1], 33, 30, 3)]
    assert failed["verdict"] == "FAILED: 1 checks"
    assert failed["stop"] == calibrate_ab1.TRIAL_SENTENCE
    assert failed["checksMade"]["noTrade"] == 20
    # 31 of 300 is just above 10% and fails, 30 is exactly 10% and holds.
    just = _result(part, _arrays(part, real_trades=_trades_with(k0=(1, 31))))
    assert [e["value"] for e in just["failed"]] == [31]
    rows = {(r["kind"], r["null"], r["cell"]): r for r in failed["rows"]}
    assert rows[(0, "block", ids[1])]["noTradePanels"] == 33 and rows[(0, "block", ids[1])]["noTradeNote"] is True
    assert rows[(0, "block", ids[2])]["noTradePanels"] == 0 and rows[(0, "block", ids[2])]["noTradeNote"] is False
    assert rows[(0, "block", ids[2])]["realTrades"] == 5.0 and rows[(0, "block", ids[2])]["drawTrades"] == 5.0
    assert rows[(0, "block", ids[2])]["meanFigure"] == 0.5


def test_the_no_trade_check_is_made_for_every_kind_that_has_a_line() -> None:
    part = _part()
    for kind, cells in ((0, 8), (1, 8), (3, 4)):
        ids = part.cell_ids("1d", kind)
        result = _result(part, _arrays(part, real_trades=_trades_with(**{f"k{kind}": (cells - 1, 40)})))
        assert [(e["kind"], e["null"], e["check"], e["cell"], e["value"]) for e in result["failed"]] == [
            (kind, "real", "noTrade", ids[cells - 1], 40)
        ], kind
        # It is made once per cell, on the real panel, whatever the null.
        made = [e for e in result["checks"] if e["check"] == "noTrade" and e["kind"] == kind]
        assert len(made) == cells and {e["null"] for e in made} == {"real"}


def test_the_no_trade_count_of_kind_two_is_printed_and_fails_nothing() -> None:
    part = _part()
    result = _result(part, _arrays(part, real_trades=_trades_with(k2=(2, 100))))
    assert result["failed"] == [] and result["verdict"] == "ALL CHECKS HOLD"
    assert not [e for e in result["checks"] if e["kind"] == 2]
    ids = part.cell_ids("1d", 2)
    assert result["noTradeNotes"] == [
        {"kind": 2, "timeframe": "1d", "cell": ids[2], "null": "block", "panels": 100, "of": 300}
    ]
    rows = {(r["kind"], r["null"], r["cell"]): r for r in result["rows"]}
    assert rows[(2, "block", ids[2])]["noTradePanels"] == 100 and rows[(2, "sign", ids[2])]["noTradePanels"] == 100
    # The same count on a kind with a line is a check and is not repeated as a note.
    failing = _result(part, _arrays(part, real_trades=_trades_with(k0=(2, 100))))
    assert failing["noTradeNotes"] == [] and len(failing["failed"]) == 1


def test_no_trade_checks_are_not_applied_with_the_lines_off() -> None:
    part = _part()
    result = _result(part, _arrays(part, real_trades=_trades_with(k0=(0, 150))), smoke=True, apply_lines=False)
    assert result["failed"] == [] and not [e for e in result["checks"] if e["check"] == "noTrade"]
    assert calibrate_ab1.no_trade_checks(result["rows"], False) == []
    applied = calibrate_ab1.no_trade_checks(result["rows"], True)
    assert [e["cell"] for e in applied if e["holds"] is False] == [part.cell_ids("1d", 0)[0]]


# 6. The files, the exit codes and the report


def test_check_refuses_a_not_registered_result_unless_allowed_and_marks_it(tmp_path: Path) -> None:
    part = _part()
    folder = _write_merged(tmp_path / "run", part, _arrays(part))
    with pytest.raises(CalibrationError, match="allow-unregistered"):
        calibrate_ab1.check_folder(folder)
    assert not list(folder.glob("*calibration*"))
    result = calibrate_ab1.check_folder(folder, allow_unregistered=True)
    assert result["status"] == "NOT REGISTERED"
    saved = json.loads((folder / "notregistered-calibration.json").read_text())
    assert saved["status"] == "NOT REGISTERED" and saved["verdict"] == "ALL CHECKS HOLD"
    assert saved["designHash"] == calibrate_ab1.design_hash(part, TEST_SEED, D100) and saved["seed"] == TEST_SEED
    assert saved["commit"] == COMMIT and saved["panelsByKind"] == {"0": 300, "1": 300, "2": 300, "3": 300}
    assert len(saved["checks"]) == 116 and saved["part"] == part.as_mapping()
    md = (folder / "notregistered-calibration.md").read_text()
    assert md.startswith("# SANDBOX, exploration, no claim")
    assert "synthetic panels, no real data" in md and "NOT REGISTERED" in md
    assert f"Design hash: {saved['designHash']}" in md and "Verdict: ALL CHECKS HOLD." in md
    assert "1d" in md and part.cell_ids("1d", 0)[0] in md
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_ab1.check_folder(folder, allow_unregistered=True)


def test_a_registered_result_is_checked_without_the_flag_and_written_without_the_prefix(
    tmp_path: Path, registered_as_test_seed: int
) -> None:
    part = _part((300, 300, 0, 300))
    folder = _write_merged(tmp_path / "run", part, _arrays(part), seed=REG_TEST_SEED, registered=True)
    result = calibrate_ab1.check_folder(folder)
    assert result["status"] == "REGISTERED" and result["registered"] is True and result["seed"] == REG_TEST_SEED
    assert (folder / "calibration.json").exists() and (folder / "calibration.md").exists()
    assert "Status: REGISTERED." in (folder / "calibration.md").read_text()
    # A registered failure stops AB1: the nulls go back to the gate and the seed is never changed.
    bad = _write_merged(
        tmp_path / "bad",
        part,
        _arrays(part, _u_with(k0_block=np.full((300, 8), 30))),
        seed=REG_TEST_SEED,
        registered=True,
    )
    assert calibrate_ab1.main(["check", "--out", str(bad)]) == 1
    failed = json.loads((bad / "calibration.json").read_text())
    assert failed["status"] == "REGISTERED" and failed["verdict"] == "FAILED: 8 checks"
    assert "go back to the gate" in failed["stop"] and "never rerun with another seed" in failed["stop"]
    assert "never rerun with another seed" in (bad / "calibration.md").read_text()


def test_a_registered_result_without_the_kinds_that_carry_lines_is_refused(
    tmp_path: Path, registered_as_test_seed: int
) -> None:
    part = _part((300, 300, 300, 0))
    folder = _write_merged(tmp_path / "run", part, _arrays(part), seed=REG_TEST_SEED, registered=True)
    with pytest.raises(CalibrationError, match="kinds 0, 1 and 3"):
        calibrate_ab1.check_folder(folder)
    assert not (folder / "calibration.json").exists()
    # A NOT REGISTERED result of the same part is allowed: only the registered mode needs the three kinds.
    trial = _write_merged(tmp_path / "trial", part, _arrays(part))
    assert calibrate_ab1.check_folder(trial, allow_unregistered=True)["verdict"] == "ALL CHECKS HOLD"


def test_the_exit_codes_zero_when_all_hold_one_on_a_failure_two_on_bad_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    part = _part()
    ok = _write_merged(tmp_path / "ok", part, _arrays(part))
    assert calibrate_ab1.main(["check", "--out", str(ok)]) == 2
    assert "allow-unregistered" in capsys.readouterr().err
    assert calibrate_ab1.main(["check", "--out", str(ok), "--allow-unregistered"]) == 0
    out = capsys.readouterr().out
    assert "verdict: ALL CHECKS HOLD" in out and "status: NOT REGISTERED" in out
    matrix = np.full((300, 8), 30)
    bad = _write_merged(tmp_path / "bad", part, _arrays(part, _u_with(k0_block=matrix)))
    assert calibrate_ab1.main(["check", "--out", str(bad), "--allow-unregistered"]) == 1
    out = capsys.readouterr().out
    assert "verdict: FAILED: 8 checks" in out and "decides nothing for AB1" in out
    assert out.count("failed: kind 0") == 8
    # The result is written although the checks failed.
    saved = json.loads((bad / "notregistered-calibration.json").read_text())
    assert len(saved["failed"]) == 8 and saved["verdict"] == "FAILED: 8 checks"
    assert "FAILED: 8 checks" in (bad / "notregistered-calibration.md").read_text()
    # A no-trade failure is a failure of the run too.
    idle = _write_merged(tmp_path / "idle", part, _arrays(part, real_trades=_trades_with(k3=(0, 200))))
    assert calibrate_ab1.main(["check", "--out", str(idle), "--allow-unregistered"]) == 1
    assert "failed: kind 3, 1d" in capsys.readouterr().out.split("verdict: FAILED: 1 checks")[1]
    assert calibrate_ab1.main(["check", "--out", str(tmp_path / "nothing"), "--allow-unregistered"]) == 2
    assert "no merged.json" in capsys.readouterr().err


def _tamper_json(folder: Path, name: str, change: Any) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")


def test_check_refuses_another_design_a_changed_file_and_a_misnamed_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = _part()
    arrays = _arrays(part)

    def fresh(name: str, **kwargs: Any) -> Path:
        return _write_merged(tmp_path / name, part, arrays, **kwargs)

    for key, value in (("designHash", "0" * 64), ("seed", OTHER_SEED), ("draws", 99), ("codeDigest", "1" * 64)):
        folder = fresh(f"t-{key}")
        _tamper_json(folder, "notregistered-merged.json", lambda d, k=key, v=value: d.__setitem__(k, v))
        with pytest.raises(CalibrationError):
            calibrate_ab1.load_merged(folder, True)
    folder = fresh("sums")
    (folder / "notregistered-SHA256SUMS").write_text("0" * 64 + "  notregistered-merged.npz\n")
    with pytest.raises(CalibrationError, match="SHA256SUMS"):
        calibrate_ab1.load_merged(folder, True)
    folder = fresh("npz")
    npz = folder / "notregistered-merged.npz"
    npz.write_bytes(npz.read_bytes() + b"x")
    with pytest.raises(CalibrationError, match="SHA256SUMS"):
        calibrate_ab1.load_merged(folder, True)
    # A NOT REGISTERED record that carries the registered seed, with a test seed in the module's place.
    with monkeypatch.context() as patch:
        patch.setattr(calibrate_ab1, "CALIBRATION_SEED", REG_TEST_SEED)
        folder = fresh("seed")
        _tamper_json(folder, "notregistered-merged.json", lambda d: d.__setitem__("seed", REG_TEST_SEED))
        with pytest.raises(CalibrationError, match="registered seed"):
            calibrate_ab1.load_merged(folder, True)
    # A registered flag with another seed than the registered one.
    folder = _write_merged(tmp_path / "reg", part, arrays, seed=TEST_SEED, registered=True)
    with pytest.raises(CalibrationError, match="registered seed and draws"):
        calibrate_ab1.load_merged(folder, False)
    folder = fresh("both")
    (folder / "merged.json").write_text("{}")
    with pytest.raises(CalibrationError, match="both modes"):
        calibrate_ab1.load_merged(folder, True)
    wrong = _arrays(_part((299, 300, 300, 300)))
    _write_merged(tmp_path / "shape", part, wrong)
    with pytest.raises(CalibrationError):
        calibrate_ab1.load_merged(tmp_path / "shape", True)


def test_check_refuses_the_wrong_number_of_cells_of_kind_three_and_foreign_cell_ids(tmp_path: Path) -> None:
    part = _part()
    arrays = _arrays(part)
    # Kind 3 has 4 flow cells, an array with the 8 cells of the other kinds is a wrong shape.
    eight = _arrays(part)
    eight[(3, "1d")] = _arrays(_part((0, 0, 0, 300)))[(3, "1d")]
    for name in ("real", "real_trades", "block_trades", "sign_trades"):
        eight[(3, "1d")][name] = np.concatenate([eight[(3, "1d")][name]] * 2, axis=1)
    for name in ("block", "sign"):
        eight[(3, "1d")][name] = np.concatenate([eight[(3, "1d")][name]] * 2, axis=1)
    _write_merged(tmp_path / "eight", part, eight)
    with pytest.raises(CalibrationError):
        calibrate_ab1.load_merged(tmp_path / "eight", True)
    folder = _write_merged(tmp_path / "ids", part, arrays)
    _tamper_json(
        folder,
        "notregistered-merged.json",
        lambda d: d["cellIds"].__setitem__("3", {"1d": list(part.cell_ids("1d", 0))}),
    )
    # The sums are written again for the changed record, so that the refusal is the one of the cell ids.
    npz_sha = hashlib.sha256((folder / "notregistered-merged.npz").read_bytes()).hexdigest()
    json_sha = hashlib.sha256((folder / "notregistered-merged.json").read_bytes()).hexdigest()
    (folder / "notregistered-SHA256SUMS").write_text(
        f"{npz_sha}  notregistered-merged.npz\n{json_sha}  notregistered-merged.json\n", encoding="utf-8"
    )
    with pytest.raises(CalibrationError, match="cell ids"):
        calibrate_ab1.load_merged(folder, True)


def test_the_markdown_has_the_tables_and_no_ranking_words(tmp_path: Path) -> None:
    part = _part()
    matrix = np.full((300, 8), 30)
    result = _result(part, _arrays(part, _u_with(k0_block=matrix), real_trades=_trades_with(k1=(0, 40))))
    md = calibrate_ab1.render_check_markdown(result)
    assert md.splitlines()[0] == "# SANDBOX, exploration, no claim"
    assert "Calibration, synthetic panels, no real data." in md
    assert "## Failed checks" in md and "| Kind | Timeframe | Cell | Null | Check | Value | Line | By how much |" in md
    assert "kind (i), zero mean, plain flow law, 1d, 300 panels" in md
    assert "kind (ii), drift of 0.1% a day, plain flow law, 1d, 300 panels" in md
    assert "kind (iii), asymmetric volatility response, persistent flow law, printed only, 1d, 300 panels" in md
    assert "kind (iv), zero mean, persistent flow law, flow cells only, 1d, 300 panels" in md
    assert "(kinds 0, 1, 2 and 3)" in md
    assert "| :--- | :--- | ---: |" in md  # the alignment row of the tables
    assert "a tie with a draw counts against the real figure" in md
    assert "Checks made in this part: 64 tail checks, 32 offset checks and 20 no-trade checks" in md
    assert "384" in md and "192" in md
    # The no-trade table: the failing cell of kind 1 is in it, with its count, its panels and its line.
    assert "## No-trade checks" in md and calibrate_ab1.NO_TRADE_SENTENCE in md
    assert "| Kind | Timeframe | Cell | Panels with no trade | Panels | Line | Holds |" in md
    ids1 = part.cell_ids("1d", 1)
    assert f"| 1 | 1d | {ids1[0]} | 40 | 300 | 30 | NO |" in md
    assert f"| 1 | 1d | {ids1[1]} | 0 | 300 | 30 | yes |" in md
    assert md.count("| 3 | 1d | ") == 4  # four flow cells of kind 3 in the no-trade table
    for word in ("best", "worst", "rank", "ranked", "ranking", "top", "highest", "lowest", "winner", "leader"):
        assert re.search(rf"\b{word}\b", md, re.IGNORECASE) is None, word
    # The rows keep the order of the part: the cells of the table in their order, no sorting by a figure.
    first_table = md.split("## kind (i), zero mean, plain flow law, 1d, 300 panels")[1].split("## kind (ii)")[0]
    positions = [first_table.index(f"| {i} |") for i in part.cell_ids("1d", 0)]
    assert positions == sorted(positions)
    last_table = md.split("## kind (iv), zero mean, persistent flow law, flow cells only, 1d, 300 panels")[1]
    last_table = last_table.split("## No-trade checks")[0]
    flow_positions = [last_table.index(f"| {i} |") for i in part.cell_ids("1d", 3)]
    assert flow_positions == sorted(flow_positions)


def test_the_note_for_kind_two_is_printed_as_a_note_and_not_as_a_failure() -> None:
    part = _part()
    result = _result(part, _arrays(part, real_trades=_trades_with(k2=(1, 60))))
    md = calibrate_ab1.render_check_markdown(result)
    assert f"Note, not a failure: kind 2, 1d, {part.cell_ids('1d', 2)[1]} makes no trade in 60 of 300 panels" in md
    assert "Verdict: ALL CHECKS HOLD." in md


def test_a_check_of_a_real_small_run_through_merge(small: int, tmp_path: Path) -> None:
    part = Part(("1d",), "8", (4, 3, 0, 2))
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n")
    out = tmp_path / "run"
    for index in range(2):
        calibrate_ab1.run_trial(part, out, TEST_SEED, index, 2, draws=3, revision_file=revision)
    calibrate_ab1.merge(out)
    result = calibrate_ab1.check_folder(out, allow_unregistered=True)
    assert result["draws"] == 3 and result["panelsByKind"] == {"0": 4, "1": 3, "3": 2}
    assert result["linesNote"] and "100 draws and this run has 3" in result["linesNote"]
    # 8 cells for kinds 0 and 1 and the 4 flow cells for kind 3, two nulls each.
    assert len(result["rows"]) == (8 + 8 + 4) * 2 and result["checksMade"]["noTrade"] == 8 + 8 + 4
    # The verdict is whatever the lines say on three draws, but it is consistent with the failed checks.
    failed = [e for e in result["checks"] if e["holds"] is False]
    assert failed == result["failed"]
    assert result["verdict"] == ("ALL CHECKS HOLD" if not failed else f"FAILED: {len(failed)} checks")
    # The no-trade counts are the counts of zero in the merged array.
    with np.load(out / "notregistered-merged.npz") as data:
        trades = {kind: np.asarray(data[f"k{kind}_1d_real_trades"]) for kind in (0, 1, 3)}
        real, block = data["k0_1d_real"], data["k0_1d_block"]
    assert trades[0].shape == (4, 8) and trades[1].shape == (3, 8) and trades[3].shape == (2, 4)
    for kind in (0, 1, 3):
        ids = part.cell_ids("1d", kind)
        for j, cell in enumerate(ids):
            entry = _entry(result, kind, "real", "noTrade", j)
            assert entry["cell"] == cell and entry["value"] == int((trades[kind][:, j] == 0).sum())
    # The study's p, rebuilt from the arrays of the merged file, equals the counts in the rows.
    p = [r4_stats.p_value(float(real[i, 0]), block[i, 0]) for i in range(4)]
    row = next(
        r for r in result["rows"] if (r["kind"], r["null"], r["cell"]) == (0, "block", part.cell_ids("1d", 0)[0])
    )
    assert row["count0.05"] == sum(x <= 0.05 for x in p) and row["count0.01"] == sum(x <= 0.01 for x in p)


# 7. The timing run


def _measurement(
    s16: dict[str, float] | None = None, s8: dict[str, float] | None = None, generation: float = 0.0
) -> TimingMeasurement:
    """Scoring seconds per panel given by timeframe for the 16 and the 8 cells, the same for every kind."""
    s16 = {"1d": 1.0, "4h": 1.0, "1h": 100.0, **(s16 or {})}
    s8 = {"1d": 1.0, "4h": 1.0, "1h": 50.0, **(s8 or {})}
    scoring = {
        (cells, kind, tf): table[tf]
        for cells, table in (("16", s16), ("8", s8))
        for kind in calibrate_ab1.KINDS
        for tf in calibrate_ab1.TIMEFRAME_ORDER
    }
    return TimingMeasurement(5, 1_500, dict.fromkeys(calibrate_ab1.KINDS, generation), scoring, 123.0)


def test_the_projection_arithmetic_on_hand_numbers() -> None:
    seconds = {0: 36.0, 1: 72.0, 2: 108.0, 3: 144.0}
    # (36 x 1000 + 72 x 1000 + 108 x 300 + 144 x 1000) s = 284,400 s of work, on six cores 47,400 s, 13.17 hours.
    assert calibrate_ab1.projected_hours(seconds, (1_000, 1_000, 300, 1_000), 6) == pytest.approx(284_400 / 6 / 3600)
    assert calibrate_ab1.projected_hours(seconds, (1_000, 1_000, 300, 1_000), 1) == pytest.approx(79.0)
    assert calibrate_ab1.projected_hours(seconds, (0, 0, 0, 0), 6) == 0.0
    m = _measurement({"1d": 10.0, "4h": 20.0}, generation=2.0)
    assert calibrate_ab1.part_seconds(m, "16", ("1d", "4h")) == {0: 32.0, 1: 32.0, 2: 32.0, 3: 32.0}
    assert calibrate_ab1.part_seconds(m, "8", ("1h",)) == {0: 52.0, 1: 52.0, 2: 52.0, 3: 52.0}
    assert calibrate_ab1.HOURS_LIMIT == 24.0 and calibrate_ab1.TIMING_CORES == 6
    assert calibrate_ab1.FIRST_PART_PANELS == (1_000, 1_000, 300, 1_000)


@pytest.mark.parametrize(
    ("s16_1h", "s8_1h", "expected"),
    [
        # 24 hours on six cores is 518,400 s of work. Three kinds of n panels is 3n panels, kind 2 adds 300 to 1,000.
        (100.0, 50.0, ("16", 1_000, True)),  # 300,000 s fit, with kind 2 330,000 s fit too
        (160.0, 50.0, ("16", 1_000, False)),  # 480,000 s fit, with kind 2 528,000 s do not
        (250.0, 50.0, ("16", 600, False)),  # 1,000 panels 750,000 s do not fit, 600 panels 450,000 s do
        (400.0, 50.0, ("16", 300, False)),  # 600 panels 720,000 s do not fit, 300 panels 360,000 s do
        (5_000.0, 250.0, ("8", 600, False)),  # no 16-cell option fits, 8 cells at 1,000 panels 750,000 s do not
        (5_000.0, 5_000.0, None),  # nothing fits, not even 300 panels of 8 cells (4,500,000 s)
    ],
)
def test_the_hour_part_takes_the_first_option_that_fits(
    s16_1h: float, s8_1h: float, expected: tuple[str, int, bool] | None
) -> None:
    m = _measurement({"1h": s16_1h}, {"1h": s8_1h})
    options, chosen = calibrate_ab1.plan_hour_part(m)
    assert [(o["cells"], o["panels"]) for o in options] == [
        ("16", 1_000),
        ("16", 600),
        ("16", 300),
        ("8", 1_000),
        ("8", 600),
        ("8", 300),
    ]
    if expected is None:
        assert chosen is None
    else:
        assert chosen is not None and (chosen["cells"], chosen["panels"], chosen["kind3"]) == expected
    first = options[0]
    assert first["hours"] == pytest.approx(3_000 * s16_1h / 6 / 3600)
    assert first["hoursWithKind3"] == pytest.approx(3_300 * s16_1h / 6 / 3600)
    assert all(o["hoursWithKind3"] is None for o in options[1:3] + options[4:])


def test_the_report_prints_the_stops_of_the_specification(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_ab1, "TIMING_SEED", TIMING_TEST_SEED)
    lines, code = calibrate_ab1.timing_report(_measurement())
    text = "\n".join(lines)
    assert code == 0 and "STOP" not in text
    assert "first that fits: 16 cells, 1000 panels of kinds 0, 1 and 3, kind 2 at 300 panels included" in text
    assert f"timing seed {TIMING_TEST_SEED}" in text and "peak memory: 123 MB" in text
    assert "kind 3 runs the flow cells of the cell set only" in text
    assert "the carried profiles are in it" in text
    assert "specification's estimate" not in text
    # The 1d and 4h part: 2 s a panel of each kind, 3,300 panels, six cores.
    assert "1d and 4h part, 16 cells, panels per kind 1000, 1000, 300 and 1000: 0.3 hours on 6 cores" in text
    assert "measured for 1,000 panels of kinds 0, 1 and 3: 1.7 core-hours" in text
    for kind in range(4):
        assert f"kind {kind}: generation of the 1h, 4h and 1d panels with their profiles" in text
    # The first stop: more than 24 hours for the 1d and 4h part.
    lines, code = calibrate_ab1.timing_report(_measurement({"1d": 3_000.0, "4h": 3_000.0}))
    text = "\n".join(lines)
    assert code == 1 and calibrate_ab1.STOP_FIRST_PART in text
    assert "before the registered seed is used" in text and "pre-authorised" not in text
    # The last stop: not even 300 panels of 8 cells fit.
    lines, code = calibrate_ab1.timing_report(_measurement({"1h": 5_000.0}, {"1h": 5_000.0}))
    text = "\n".join(lines)
    assert code == 1 and calibrate_ab1.STOP_HOUR_PART in text and "asks the owner" in text
    assert "first that fits" not in text


FORBIDDEN_WORDS = ("count", "p-value", "offset", "trades", "tail", "figure", "holds", "verdict")


def _no_writes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real_open = builtins.open

    def guard(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(flag in mode for flag in "wax+"):
            raise AssertionError(f"the timing run opened {file!r} for writing")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guard)
    monkeypatch.chdir(tmp_path)


def test_timing_uses_its_own_seed_prints_only_seconds_and_writes_nothing(
    small: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seeds: list[int] = []
    sentinel = calibrate_ab1.PanelRecord(
        cell_ids=(),
        real=np.array([0.123456]),
        block=np.array([[0.654321]]),
        sign=np.array([[0.111111]]),
        real_trades=np.array([7777]),
        block_trades=np.array([8888.0]),
        sign_trades=np.array([9999.0]),
        skipped=np.zeros(10),
    )

    def spy(design_: Any, kind: int, panel: int, *, registered: bool = False) -> Any:
        seeds.append(design_["seed"])
        assert registered is False and panel == 0 and design_["draws"] in (1, 3)
        return {tf: sentinel for tf in design_["part"]["timeframes"]}

    monkeypatch.setattr(calibrate_ab1, "TIMING_SEED", TIMING_TEST_SEED)
    monkeypatch.setattr(calibrate_ab1, "compute_panel", spy)
    _no_writes(monkeypatch, tmp_path)
    assert calibrate_ab1.main(["timing", "--draws", "3"]) == 0
    out = capsys.readouterr().out
    assert set(seeds) == {TIMING_TEST_SEED}
    # 4 kinds x 2 cell sets x 3 timeframes, each timed at 1 draw and at 3.
    assert len(seeds) == 4 * 2 * 3 * 2
    assert f"timing seed {TIMING_TEST_SEED}" in out and "peak memory" in out and "1h" in out
    for text in ("0.123456", "0.654321", "0.111111", "7777", "8888", "9999"):
        assert text not in out
    lowered = out.lower()
    for word in FORBIDDEN_WORDS:
        assert word not in lowered, word
    assert not list(tmp_path.iterdir())


def test_measure_timing_on_small_panels_and_its_validation(small: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_ab1, "TIMING_SEED", TIMING_TEST_SEED)
    m = calibrate_ab1.measure_timing(2, cell_sets=("8",))
    assert m.draws == 2 and m.days == DAYS and m.peak_mb > 0
    assert sorted(m.generation) == [0, 1, 2, 3] and all(v > 0 for v in m.generation.values())
    assert sorted(m.scoring) == sorted(("8", k, tf) for k in range(4) for tf in ("1d", "4h", "1h"))
    assert all(v >= 0 for v in m.scoring.values())
    with pytest.raises(CalibrationError, match="at least 2"):
        calibrate_ab1.measure_timing(1)


def test_the_timing_and_smoke_seeds_are_the_declared_ones_and_differ() -> None:
    assert calibrate_ab1.TIMING_SEED == ab1_declaration.CALIBRATION_TIMING_SEED
    assert calibrate_ab1.SMOKE_SEED == ab1_declaration.CALIBRATION_SMOKE_SEED
    assert calibrate_ab1.TIMING_SEED != calibrate_ab1.SMOKE_SEED
    assert calibrate_ab1.TIMING_SEED != calibrate_ab1.CALIBRATION_SEED
    assert calibrate_ab1.SMOKE_SEED != calibrate_ab1.CALIBRATION_SEED


# 8. The smoke command


def test_smoke_runs_the_machinery_end_to_end_and_is_not_a_calibration(
    small: int, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(calibrate_ab1, "SMOKE_SEED", SMOKE_TEST_SEED)
    before = dict(calibrate_ab1.CELL_SETS)
    out = tmp_path / "smoke"
    assert calibrate_ab1.main(["smoke", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "SMOKE, 2 panels per kind, 3 draws, not a calibration" in printed
    assert "NOT REGISTERED" in printed and "registered panel counts and are not applied" in printed
    assert dict(calibrate_ab1.CELL_SETS) == before and "smoke" not in calibrate_ab1.CELL_SETS
    saved = json.loads((out / "notregistered-calibration.json").read_text())
    assert saved["smoke"] is True and saved["status"] == "NOT REGISTERED" and saved["registered"] is False
    assert saved["linesApplied"] is False and saved["failed"] == [] and saved["draws"] == 3
    assert saved["part"] == {"timeframes": ["1d"], "cellSet": "smoke", "panels": [2, 2, 2, 2]}
    assert saved["seed"] == SMOKE_TEST_SEED
    # 2 cells for kinds 0 to 2 and the 1 flow cell for kind 3, two nulls each: 4 + 4 + 4 + 2 rows. A row with a line is
    # a row of kind 0 (4), kind 1 under the block shuffle (2) and kind 3 (2), three checks each and no no-trade check.
    assert len(saved["rows"]) == 14 and all(c["line"] is None and c["holds"] is None for c in saved["checks"])
    assert len(saved["checks"]) == 8 * 3 and not [c for c in saved["checks"] if c["check"] == "noTrade"]
    assert f"machinery ran: 14 rows, {len(saved['checks'])} checks computed" in printed
    assert saved["verdict"].startswith("SMOKE, 2 panels per kind, 3 draws, not a calibration")
    md = (out / "notregistered-calibration.md").read_text()
    assert "SMOKE, 2 panels per kind, 3 draws, not a calibration." in md and md.startswith(
        "# SANDBOX, exploration, no claim"
    )
    assert "not applied" in md
    # The smoke folder is a normal NOT REGISTERED run of two cells: no registered file in it.
    assert not (out / "merged.json").exists() and not (out / "calibration.json").exists()
    flow_ids = [e["cell"] for e in saved["checks"] if e["kind"] == 3]
    assert set(flow_ids) == {"ab1-abs20-s2tp4-1d-f-d0"}


def test_smoke_without_out_leaves_no_file_and_the_cell_set_is_removed_on_failure(
    small: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(calibrate_ab1, "SMOKE_SEED", SMOKE_TEST_SEED)
    monkeypatch.chdir(tmp_path)
    result = calibrate_ab1.run_smoke()
    assert result["smoke"] is True and not list(tmp_path.iterdir())
    assert "smoke" not in calibrate_ab1.CELL_SETS

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise CalibrationError("boom")

    monkeypatch.setattr(calibrate_ab1, "merge", boom)
    with pytest.raises(CalibrationError, match="boom"):
        calibrate_ab1.run_smoke()
    assert "smoke" not in calibrate_ab1.CELL_SETS


def test_the_smoke_cells_are_two_cells_of_the_sixteen_with_one_flow_cell() -> None:
    assert calibrate_ab1.SMOKE_CELLS == (("fp20", "t10"), ("abs20", "s2tp4"))
    assert set(calibrate_ab1.SMOKE_CELLS) <= set(calibrate_ab1.CELLS_16)
    assert calibrate_ab1.SMOKE_PANELS == (2, 2, 2, 2) and calibrate_ab1.SMOKE_DRAWS == 3
    assert [calibrate_ab1.is_flow(entry) for entry, _ in calibrate_ab1.SMOKE_CELLS] == [False, True]


# 9. Seeds


def test_this_file_draws_on_its_own_seeds_only() -> None:
    source = Path(__file__).read_text(encoding="utf-8")
    assert part1.seed_problems(source, SEED_LOW, SEED_HIGH, part1.TEST_DRAWING_CALLS) == []
    assert part1.seed_arithmetic(source) == []
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    literals = {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }
    assert literals.isdisjoint(forbidden)
    # Every seed of this file lies in the range, and the seeds are different from one another.
    seeds = (TEST_SEED, OTHER_SEED, TIMING_TEST_SEED, SMOKE_TEST_SEED, REG_TEST_SEED)
    assert len(set(seeds)) == len(seeds) and all(SEED_LOW <= seed <= SEED_HIGH for seed in seeds)
    assert part1.seed_problems("_write_merged(f, p, a, seed=38_000)", SEED_LOW, SEED_HIGH, part1.TEST_DRAWING_CALLS)


def test_the_module_text_names_no_seed_literal_and_no_seed_arithmetic() -> None:
    source = Path(calibrate_ab1.__file__).read_text(encoding="utf-8")
    assert part1.seed_problems(source, None, None) == []
    assert part1.seed_arithmetic(source) == []
