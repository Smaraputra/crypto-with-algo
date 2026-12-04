"""Tests for the checks, the report, the timing run and the smoke command of the calibration of study T1 (brief 30f3).

The checks are tested on merged files built by hand, in which the position `u` of the real figure among its draws is
set cell by cell, so every branch has a known answer: the lines are the registered ones (100 draws, 300 and 600
panels), and no panel is computed. The few tests that compute panels use `DAYS` days and `DRAWS` draws through the
module's documented parameters. An autouse fixture makes any call of `compute_panel` with the registered seed raise.
"""

from __future__ import annotations

import builtins
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scipy import stats as scipy_stats

from r4 import stats as r4_stats
from sandbox import calibrate_t1, calibrate_t1_lines, calibrate_x1, t1_declaration, t1_synth
from sandbox.calibrate_t1 import CalibrationError, Part, TimingMeasurement

REGISTERED_SEED = 20_261_222
TEST_SEED = 4_242_017
DAYS = 40
COMMIT = "a" * 40
D100 = 100

_REAL_COMPUTE = calibrate_t1.compute_panel


class RegisteredRunBlocked(AssertionError):
    """A test reached a panel of the registered design."""


@pytest.fixture(autouse=True)
def _block_the_registered_design(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(design_: Any, kind: int, panel: int, *, registered: bool = False) -> Any:
        if registered or design_["seed"] == REGISTERED_SEED:
            raise RegisteredRunBlocked("a test reached a panel of the registered design")
        return _REAL_COMPUTE(design_, kind, panel, registered=False)

    monkeypatch.setattr(calibrate_t1, "compute_panel", guard)


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(calibrate_t1, "PANEL_DAYS", DAYS)
    return DAYS


# 1. Hand-built merged files


def _arrays(
    part: Part,
    u: Any = None,
    *,
    draws: int = D100,
    real_trades: Any = None,
) -> dict[tuple[int, str], dict[str, np.ndarray]]:
    """The merged arrays of a part. `u(kind, null, timeframe)` gives the position matrix (panels, cells) of the real
    figure among its draws, 1 to draws + 1: the real figure is 0.5 and the first `u - 1` draws are 1.0, the rest 0.0,
    so exactly `u - 1` draws are at or above it. By default every cell has the positions 1, 2, ... cycling, a balanced
    run that holds every line."""
    cells = len(part.pairs)
    out: dict[tuple[int, str], dict[str, np.ndarray]] = {}
    for kind in part.kinds():
        n = part.panels[kind]
        for timeframe in part.timeframes:
            by_null: dict[str, np.ndarray] = {}
            real = np.full((n, cells), 0.5)
            for null in calibrate_t1.NULLS:
                if u is None:
                    matrix = 1 + (np.arange(n)[:, None] + 7 * np.arange(cells)[None, :]) % (draws + 1)
                else:
                    matrix = np.broadcast_to(np.asarray(u(kind, null, timeframe)), (n, cells))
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
        "designHash": calibrate_t1.design_hash(part, seed, draws),
        "commit": COMMIT,
        "codeDigest": calibrate_x1.code_digest(),
        "environment": calibrate_x1.environment(),
    }


def _result(part: Part, arrays: Any, **kwargs: Any) -> dict[str, Any]:
    return calibrate_t1.build_check_result(_record(part), arrays, **kwargs)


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
    prefix = "" if registered else calibrate_t1.FILE_PREFIX
    npz, js, sums = (folder / f"{prefix}{name}" for name in ("merged.npz", "merged.json", "SHA256SUMS"))
    flat = {
        calibrate_t1.merged_key(kind, tf, name): arr
        for (kind, tf), by_name in sorted(arrays.items())
        for name, arr in by_name.items()
    }
    np.savez(npz, **flat)
    npz_sha = hashlib.sha256(npz.read_bytes()).hexdigest()
    record = {
        **_record(part, draws=draws, registered=registered, seed=seed),
        "format": calibrate_t1.FORMAT,
        "banner": "banner",
        "design": calibrate_t1.design(part, seed, draws),
        "cellIds": {tf: list(part.cell_ids(tf)) for tf in part.timeframes},
        "mergedNpz": npz.name,
        "mergedNpzSha256": npz_sha,
    }
    js_bytes = (json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    js.write_bytes(js_bytes)
    sums.write_text(f"{npz_sha}  {npz.name}\n{hashlib.sha256(js_bytes).hexdigest()}  {js.name}\n", encoding="utf-8")
    return folder


def _part(panels: tuple[int, int, int] = (300, 300, 300), timeframes: tuple[str, ...] = ("1d",)) -> Part:
    return Part(timeframes, "8", panels)


def _entry(result: dict[str, Any], kind: int, null: str, check: str, cell: int = 0) -> dict[str, Any]:
    part = Part.from_mapping(result["part"])
    cell_id = part.cell_ids(result["rows"][0]["timeframe"])[cell]
    found = [
        e for e in result["checks"] if (e["kind"], e["null"], e["check"], e["cell"]) == (kind, null, check, cell_id)
    ]
    assert len(found) == 1
    return found[0]


def _u_with(base: Any = None, **special: Any) -> Any:
    """A position function that is balanced except for (kind, null) pairs given as `k0_sign=matrix`."""

    def build(kind: int, null: str, timeframe: str) -> Any:
        if f"k{kind}_{null}" in special:
            return special[f"k{kind}_{null}"]
        return 1 + (np.arange(300)[:, None] + 7 * np.arange(8)[None, :]) % 101

    return build


# 2. The p function and the normal score


def test_p_is_the_studys_function_and_ties_count_at_or_above() -> None:
    real = np.array([1.0, 0.5, 2.0, 1.0])
    draws = np.array([[1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [1.0, 1.0, 1.0]])
    u, p = calibrate_t1.rank_positions(real, draws)
    # Row 0: two draws at or above 1.0 (the tie counts), so u = 3. Row 1: two. Row 2: none. Row 3: all three.
    assert u.tolist() == [3, 3, 1, 4]
    assert p.tolist() == [3 / 4, 3 / 4, 1 / 4, 1.0]
    for i in range(4):
        assert p[i] == r4_stats.p_value(float(real[i]), draws[i])


def test_the_normal_score_sign_and_distribution() -> None:
    n = D100
    u = np.arange(1, n + 2)
    s = calibrate_t1.normal_scores(u, n)
    assert s[0] > 2.5 and s[-1] < -2.5 and s[0] == pytest.approx(-s[-1])
    assert s[0] == pytest.approx(-scipy_stats.norm.ppf(0.5 / 101))
    assert abs(s.mean()) < 1e-12
    assert float((s * s).mean()) == pytest.approx(calibrate_t1_lines.exact_score_variance(n), rel=1e-12)
    assert np.all(np.diff(s) < 0)  # a lower u (the real figure higher among its draws) is a higher score
    # A real figure above all its draws gives a positive score and the study's smallest p.
    u1, p1 = calibrate_t1.rank_positions(np.array([9.0]), np.zeros((1, 100)))
    assert u1.tolist() == [1] and p1.tolist() == [1 / 101]
    assert calibrate_t1.normal_scores(u1, 100)[0] > 0


def test_the_tail_counts_use_p_at_most_the_level() -> None:
    # u = 1 is p 1/101 (at most 0.01), u = 2 is 0.0198, u = 5 is 0.0495 (at most 0.05), u = 6 is 0.0594.
    part = _part((4, 0, 0))
    u = np.array([[1], [2], [5], [6]] * 1)
    arrays = _arrays(part, lambda k, n, tf: np.broadcast_to(u, (4, 8)))
    row = _result(part, arrays)["rows"][0]
    assert (row["count0.01"], row["count0.05"]) == (1, 3)


# 3. The checks, branch by branch


def test_a_balanced_run_holds_every_line_and_the_counts_of_checks() -> None:
    part = _part()
    result = _result(part, _arrays(part))
    assert result["verdict"] == "ALL CHECKS HOLD" and result["failed"] == [] and result["stop"] is None
    # 8 cells, one timeframe: kind 0 with both nulls and kind 1 with the block shuffle, three checks each.
    assert result["checksMade"] == {"offset": 24, "tail": 48, "total": 72}
    assert len(result["checks"]) == 72 and len(result["rows"]) == 8 * 3 * 2
    assert all(e["holds"] is True for e in result["checks"])
    assert result["fixedDivisors"] == {"tail": 288, "offset": 144} and result["levels"] == [0.01, 0.05]
    assert result["status"] == "NOT REGISTERED" and result["registered"] is False and result["smoke"] is False
    assert result["title"] == "SANDBOX, exploration, no claim"


def test_an_offset_mean_above_the_line_fails() -> None:
    part = _part()
    # u = 30 in every panel of the cell: s = -Phi^-1(29.5 / 101) = 0.55 against the line 0.351 at 300 panels. The tails
    # stay at 0 (p 0.297).
    matrix = 1 + (np.arange(300)[:, None] + 7 * np.arange(8)[None, :]) % 101
    matrix = matrix.copy()
    matrix[:, 0] = 30
    result = _result(part, _arrays(part, _u_with(k0_block=matrix)))
    assert [(e["kind"], e["null"], e["check"], e["cell"]) for e in result["failed"]] == [
        (0, "block", "offset", part.cell_ids("1d")[0])
    ]
    fail = result["failed"][0]
    assert fail["value"] == pytest.approx(-scipy_stats.norm.ppf(29.5 / 101))
    assert fail["line"] == pytest.approx(calibrate_t1_lines.offset_line(300, 144)) and fail["line"] == pytest.approx(
        0.351, abs=5e-4
    )
    assert (
        fail["holds"] is False and fail["excess"] == pytest.approx(fail["value"] - fail["line"]) and fail["excess"] > 0
    )
    assert result["verdict"] == "FAILED: 1 checks"
    assert result["stop"] == calibrate_t1.TRIAL_SENTENCE and "decides nothing for T1" in result["stop"]


def test_a_tail_count_above_the_line_fails_and_a_count_at_the_line_holds() -> None:
    part = _part()
    line = calibrate_t1_lines.tail_line(300, 0.05, 288)
    assert line == 40 and calibrate_t1_lines.tail_line(300, 0.01, 288) == 14

    def tail_matrix(count: int) -> np.ndarray:
        matrix = np.full((300, 8), 101)  # the real figure below every draw: a very negative score, no tail
        matrix[:count, 1] = 5  # p 0.0495: at most 0.05, above 0.01
        return matrix

    over = _result(part, _arrays(part, _u_with(k0_sign=tail_matrix(line + 1))))
    fails = over["failed"]
    assert [(e["null"], e["check"], e["value"], e["line"], e["excess"]) for e in fails] == [
        ("sign", "tail0.05", 41, 40, 1)
    ]
    at = _result(part, _arrays(part, _u_with(k0_sign=tail_matrix(line))))
    assert at["failed"] == [] and _entry(at, 0, "sign", "tail0.05", 1)["holds"] is True
    assert _entry(at, 0, "sign", "tail0.05", 1)["value"] == 40
    # 0.01: 14 panels with u = 1 hold, 15 fail.
    one = np.full((300, 8), 101)
    one[:15, 2] = 1
    over_001 = _result(part, _arrays(part, _u_with(k0_block=one)))
    assert [(e["check"], e["value"], e["line"]) for e in over_001["failed"]] == [("tail0.01", 15, 14)]
    one[:14, 2] = 1
    one[14, 2] = 101
    assert _result(part, _arrays(part, _u_with(k0_block=one)))["failed"] == []


def test_a_negative_offset_mean_is_printed_and_holds() -> None:
    part = _part()
    matrix = np.full((300, 8), 101)
    result = _result(part, _arrays(part, _u_with(k0_sign=matrix)))
    entry = _entry(result, 0, "sign", "offset")
    assert entry["value"] < -2.5 and entry["holds"] is True and entry["line"] > 0
    row = next(r for r in result["rows"] if (r["kind"], r["null"], r["cell"]) == (0, "sign", entry["cell"]))
    assert row["offsetMean"] == entry["value"]
    assert result["failed"] == []


def test_kind_one_sign_and_kind_two_have_no_line_and_are_printed() -> None:
    part = _part()
    worst = np.full((300, 8), 1)  # every panel at the strongest position: every count is 300
    u = _u_with(k1_sign=worst, k2_block=worst, k2_sign=worst)
    result = _result(part, _arrays(part, u))
    assert result["failed"] == [] and result["verdict"] == "ALL CHECKS HOLD"
    assert not [e for e in result["checks"] if (e["kind"], e["null"]) == (1, "sign")]
    assert not [e for e in result["checks"] if e["kind"] == 2]
    rows = {(r["kind"], r["null"], r["cell"]): r for r in result["rows"]}
    cell = part.cell_ids("1d")[3]
    for key in ((1, "sign", cell), (2, "block", cell), (2, "sign", cell)):
        assert rows[key]["hasLine"] is False
        assert (rows[key]["count0.01"], rows[key]["count0.05"]) == (300, 300)
        assert rows[key]["offsetMean"] > 2.5
    assert (
        rows[(0, "block", cell)]["hasLine"]
        and rows[(1, "block", cell)]["hasLine"]
        and rows[(0, "sign", cell)]["hasLine"]
    )
    # The kind (iii) note: the sign null's count at 0.05 (300) is above the line it would have (40).
    note = result["kind3"]
    assert note["present"] and len(note["exceeds"]) == 8 and "pSign" in note["sentence"]
    assert all(e["count"] == 300 and e["line"] == 40 for e in note["exceeds"])


def test_the_kind_three_note_is_absent_when_the_sign_null_is_fine_or_kind_two_is_missing() -> None:
    part = _part()
    assert _result(part, _arrays(part))["kind3"]["sentence"] is None
    no_two = _part((300, 300, 0))
    note = _result(no_two, _arrays(no_two))["kind3"]
    assert note == {"present": False, "applied": True, "exceeds": [], "sentence": None}


def test_the_lines_of_a_check_use_the_panels_of_its_kind_and_the_divisors_are_fixed() -> None:
    part = _part((300, 600, 0))
    result = _result(part, _arrays(part, _balanced_by_kind))
    k0, k1 = _entry(result, 0, "block", "offset"), _entry(result, 1, "block", "offset")
    assert (k0["panels"], k1["panels"]) == (300, 600)
    assert k0["line"] == pytest.approx(0.351, abs=5e-4) and k1["line"] == pytest.approx(0.294, abs=5e-4)
    assert (_entry(result, 0, "block", "tail0.01")["line"], _entry(result, 0, "block", "tail0.05")["line"]) == (14, 40)
    assert (_entry(result, 1, "block", "tail0.01")["line"], _entry(result, 1, "block", "tail0.05")["line"]) == (21, 70)
    # One timeframe, 8 cells and kinds 0 and 1 only: 24 offset and 48 tail checks, not the full design's 144 and 288,
    # yet the lines are those of the 144 and 288 divisors.
    assert result["checksMade"] == {"offset": 24, "tail": 48, "total": 72}
    assert k0["line"] == calibrate_t1_lines.offset_line(300, 144) != calibrate_t1_lines.offset_line(300, 24)
    assert _entry(result, 0, "block", "tail0.05")["line"] == calibrate_t1_lines.tail_line(300, 0.05, 288)
    assert (calibrate_t1.TAIL_CHECKS, calibrate_t1.OFFSET_CHECKS) == (288, 144)


def _balanced_by_kind(kind: int, null: str, timeframe: str) -> np.ndarray:
    n = 600 if kind == 1 else 300
    return 1 + (np.arange(n)[:, None] + 7 * np.arange(8)[None, :]) % 101


def test_no_trade_panels_are_printed_and_flagged_above_ten_percent_but_never_fail() -> None:
    part = _part()

    def trades(kind: int, n: int, cells: int) -> np.ndarray:
        out = np.full((n, cells), 5, dtype=np.int64)
        out[:30, 0] = 0  # exactly 10% of 300: not flagged
        out[:31, 1] = 0  # 31 of 300: flagged
        return out

    result = _result(part, _arrays(part, real_trades=trades))
    rows = {(r["kind"], r["null"], r["cell"]): r for r in result["rows"]}
    ids = part.cell_ids("1d")
    assert (rows[(0, "block", ids[0])]["noTradePanels"], rows[(0, "block", ids[0])]["noTradeNote"]) == (30, False)
    assert (rows[(0, "block", ids[1])]["noTradePanels"], rows[(0, "block", ids[1])]["noTradeNote"]) == (31, True)
    assert rows[(0, "block", ids[2])]["noTradePanels"] == 0
    notes = {(n["kind"], n["cell"]) for n in result["noTradeNotes"]}
    assert (0, ids[1]) in notes and (0, ids[0]) not in notes
    assert result["failed"] == [] and result["verdict"] == "ALL CHECKS HOLD"
    assert rows[(0, "block", ids[2])]["realTrades"] == 5.0 and rows[(0, "block", ids[2])]["drawTrades"] == 5.0
    assert rows[(0, "block", ids[2])]["meanFigure"] == 0.5


def test_the_offset_mean_is_printed_per_generator_setting() -> None:
    part = _part()
    # Even panels (setting 1) at the strongest position, odd panels (setting 2) at the weakest.
    matrix = np.where(np.arange(300)[:, None] % 2 == 0, 1, 101) * np.ones((1, 8), dtype=int)
    result = _result(part, _arrays(part, _u_with(k2_block=matrix)))
    row = next(r for r in result["rows"] if (r["kind"], r["null"]) == (2, "block"))
    top = float(-scipy_stats.norm.ppf(0.5 / 101))
    assert row["offsetBySetting"] == {"1": pytest.approx(top), "2": pytest.approx(-top)}
    assert row["offsetMean"] == pytest.approx(0.0, abs=1e-12)
    assert calibrate_t1.setting_of(0) == 1 and calibrate_t1.setting_of(1) == 2


def test_lines_not_applied_gives_values_and_no_verdict_of_failure() -> None:
    part = _part()
    matrix = np.full((300, 8), 1)
    result = _result(part, _arrays(part, _u_with(k0_block=matrix)), smoke=True, apply_lines=False)
    assert result["failed"] == [] and result["linesApplied"] is False and result["smoke"] is True
    assert all(e["line"] is None and e["holds"] is None and e["excess"] is None for e in result["checks"])
    assert result["verdict"].startswith("SMOKE, 2 panels per kind, 3 draws, not a calibration")
    assert result["kind3"]["applied"] is False and result["kind3"]["exceeds"] == []


# 4. The files, the exit codes and the report


def test_check_refuses_a_not_registered_result_unless_allowed_and_marks_it(tmp_path: Path) -> None:
    part = _part()
    folder = _write_merged(tmp_path / "run", part, _arrays(part))
    with pytest.raises(CalibrationError, match="allow-unregistered"):
        calibrate_t1.check_folder(folder)
    assert not list(folder.glob("*calibration*"))
    result = calibrate_t1.check_folder(folder, allow_unregistered=True)
    assert result["status"] == "NOT REGISTERED"
    saved = json.loads((folder / "notregistered-calibration.json").read_text())
    assert saved["status"] == "NOT REGISTERED" and saved["verdict"] == "ALL CHECKS HOLD"
    assert saved["designHash"] == calibrate_t1.design_hash(part, TEST_SEED, D100) and saved["seed"] == TEST_SEED
    assert saved["commit"] == COMMIT and saved["panelsByKind"] == {"0": 300, "1": 300, "2": 300}
    assert len(saved["checks"]) == 72 and saved["part"] == part.as_mapping()
    md = (folder / "notregistered-calibration.md").read_text()
    assert md.startswith("# SANDBOX, exploration, no claim")
    assert "synthetic panels, no real data" in md and "NOT REGISTERED" in md
    assert f"Design hash: {saved['designHash']}" in md and "Verdict: ALL CHECKS HOLD." in md
    assert "1d" in md and part.cell_ids("1d")[0] in md
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_t1.check_folder(folder, allow_unregistered=True)


def test_a_registered_result_is_checked_without_the_flag_and_written_without_the_prefix(tmp_path: Path) -> None:
    part = _part()
    folder = _write_merged(tmp_path / "run", part, _arrays(part), seed=REGISTERED_SEED, registered=True)
    result = calibrate_t1.check_folder(folder)
    assert result["status"] == "REGISTERED" and result["registered"] is True and result["seed"] == REGISTERED_SEED
    assert (folder / "calibration.json").exists() and (folder / "calibration.md").exists()
    assert "Status: REGISTERED." in (folder / "calibration.md").read_text()
    # A registered failure stops T1: the nulls go back to the gate and the seed is never changed.
    bad = _write_merged(
        tmp_path / "bad",
        part,
        _arrays(part, _u_with(k0_block=np.full((300, 8), 30))),
        seed=REGISTERED_SEED,
        registered=True,
    )
    assert calibrate_t1.main(["check", "--out", str(bad)]) == 1
    failed = json.loads((bad / "calibration.json").read_text())
    assert failed["status"] == "REGISTERED" and failed["verdict"] == "FAILED: 8 checks"
    assert "go back to the gate" in failed["stop"] and "never rerun with another seed" in failed["stop"]
    assert "never rerun with another seed" in (bad / "calibration.md").read_text()


def test_the_exit_codes_zero_when_all_hold_one_on_a_failure_two_on_bad_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    part = _part()
    ok = _write_merged(tmp_path / "ok", part, _arrays(part))
    assert calibrate_t1.main(["check", "--out", str(ok)]) == 2
    assert "allow-unregistered" in capsys.readouterr().err
    assert calibrate_t1.main(["check", "--out", str(ok), "--allow-unregistered"]) == 0
    out = capsys.readouterr().out
    assert "verdict: ALL CHECKS HOLD" in out and "status: NOT REGISTERED" in out
    matrix = np.full((300, 8), 30)
    bad = _write_merged(tmp_path / "bad", part, _arrays(part, _u_with(k0_block=matrix)))
    assert calibrate_t1.main(["check", "--out", str(bad), "--allow-unregistered"]) == 1
    out = capsys.readouterr().out
    assert "verdict: FAILED: 8 checks" in out and "decides nothing for T1" in out
    assert out.count("failed: kind 0") == 8
    # The result is written although the checks failed.
    saved = json.loads((bad / "notregistered-calibration.json").read_text())
    assert len(saved["failed"]) == 8 and saved["verdict"] == "FAILED: 8 checks"
    assert "FAILED: 8 checks" in (bad / "notregistered-calibration.md").read_text()
    assert calibrate_t1.main(["check", "--out", str(tmp_path / "nothing"), "--allow-unregistered"]) == 2
    assert "no merged.json" in capsys.readouterr().err


def _tamper_json(folder: Path, name: str, change: Any) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")


def test_check_refuses_another_design_a_changed_file_and_a_misnamed_mode(tmp_path: Path) -> None:
    part = _part()
    arrays = _arrays(part)

    def fresh(name: str, **kwargs: Any) -> Path:
        return _write_merged(tmp_path / name, part, arrays, **kwargs)

    for key, value in (("designHash", "0" * 64), ("seed", TEST_SEED + 1), ("draws", 99), ("codeDigest", "1" * 64)):
        folder = fresh(f"t-{key}")
        _tamper_json(folder, "notregistered-merged.json", lambda d, k=key, v=value: d.__setitem__(k, v))
        with pytest.raises(CalibrationError):
            calibrate_t1.load_merged(folder, True)
    folder = fresh("sums")
    (folder / "notregistered-SHA256SUMS").write_text("0" * 64 + "  notregistered-merged.npz\n")
    with pytest.raises(CalibrationError, match="SHA256SUMS"):
        calibrate_t1.load_merged(folder, True)
    folder = fresh("npz")
    npz = folder / "notregistered-merged.npz"
    npz.write_bytes(npz.read_bytes() + b"x")
    with pytest.raises(CalibrationError, match="SHA256SUMS"):
        calibrate_t1.load_merged(folder, True)
    folder = fresh("seed")  # the registered seed on a NOT REGISTERED record
    _tamper_json(folder, "notregistered-merged.json", lambda d: d.__setitem__("seed", REGISTERED_SEED))
    with pytest.raises(CalibrationError, match="registered seed"):
        calibrate_t1.load_merged(folder, True)
    folder = _write_merged(
        tmp_path / "reg", part, arrays, seed=TEST_SEED, registered=True
    )  # registered flag, other seed
    with pytest.raises(CalibrationError, match="registered seed and draws"):
        calibrate_t1.load_merged(folder, False)
    folder = fresh("both")
    (folder / "merged.json").write_text("{}")
    with pytest.raises(CalibrationError, match="both modes"):
        calibrate_t1.load_merged(folder, True)
    wrong = _arrays(_part((299, 300, 300)))
    _write_merged(tmp_path / "shape", part, wrong)
    with pytest.raises(CalibrationError):
        calibrate_t1.load_merged(tmp_path / "shape", True)


def test_the_markdown_has_the_tables_and_no_ranking_words(tmp_path: Path) -> None:
    part = _part()
    matrix = np.full((300, 8), 30)
    result = _result(part, _arrays(part, _u_with(k0_block=matrix)))
    md = calibrate_t1.render_check_markdown(result)
    assert md.splitlines()[0] == "# SANDBOX, exploration, no claim"
    assert "Calibration, synthetic panels, no real data." in md
    assert "## Failed checks" in md and "| Kind | Timeframe | Cell | Null | Check | Value | Line | By how much |" in md
    assert "kind (i), zero mean, 1d, 300 panels" in md and "kind (iii), asymmetric volatility response" in md
    assert "| :--- | :--- | ---: |" in md  # the alignment row of the tables
    assert "a tie with a draw counts against the real figure" in md
    assert "Checks made in this part: 48 tail checks and 24 offset checks" in md and "288" in md and "144" in md
    for word in ("best", "worst", "rank", "ranked", "ranking", "top", "highest", "lowest", "winner", "leader"):
        assert re.search(rf"\b{word}\b", md, re.IGNORECASE) is None, word
    # The rows keep the order of the part: the cells of the table in their order, no sorting by a figure.
    ids = [i for i in part.cell_ids("1d")]
    first_table = md.split("## kind (i), zero mean, 1d, 300 panels")[1].split("## kind (ii)")[0]
    positions = [first_table.index(f"| {i} |") for i in ids]
    assert positions == sorted(positions)


def test_a_check_of_a_real_small_run_through_merge(small: int, tmp_path: Path) -> None:
    part = Part(("1d",), "8", (4, 3, 0))
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n")
    out = tmp_path / "run"
    for index in range(2):
        calibrate_t1.run_trial(part, out, TEST_SEED, index, 2, draws=3, revision_file=revision)
    calibrate_t1.merge(out)
    result = calibrate_t1.check_folder(out, allow_unregistered=True)
    assert result["verdict"] == "ALL CHECKS HOLD" and result["draws"] == 3
    assert result["linesNote"] and "100 draws and this run has 3" in result["linesNote"]
    assert len(result["rows"]) == 8 * 2 * 2 and result["panelsByKind"] == {"0": 4, "1": 3}
    # The study's p, rebuilt from the arrays of the merged file, equals the counts in the rows.
    with np.load(out / "notregistered-merged.npz") as data:
        real, block = data["k0_1d_real"], data["k0_1d_block"]
    p = [r4_stats.p_value(float(real[i, 0]), block[i, 0]) for i in range(4)]
    row = next(r for r in result["rows"] if (r["kind"], r["null"], r["cell"]) == (0, "block", part.cell_ids("1d")[0]))
    assert row["count0.05"] == sum(x <= 0.05 for x in p) and row["count0.01"] == sum(x <= 0.01 for x in p)


# 5. The timing run


def _measurement(
    s16: dict[str, float] | None = None, s8: dict[str, float] | None = None, generation: float = 0.0
) -> TimingMeasurement:
    """Scoring seconds per panel given by timeframe for the 16 and the 8 cells, the same for every kind."""
    s16 = {"1d": 1.0, "4h": 1.0, "1h": 100.0, **(s16 or {})}
    s8 = {"1d": 1.0, "4h": 1.0, "1h": 50.0, **(s8 or {})}
    scoring = {
        (cells, kind, tf): table[tf]
        for cells, table in (("16", s16), ("8", s8))
        for kind in calibrate_t1.KINDS
        for tf in calibrate_t1.TIMEFRAME_ORDER
    }
    return TimingMeasurement(5, 1_500, dict.fromkeys(calibrate_t1.KINDS, generation), scoring, 123.0)


def test_the_projection_arithmetic_on_hand_numbers() -> None:
    seconds = {0: 36.0, 1: 72.0, 2: 108.0}
    # (36 x 1000 + 72 x 1000 + 108 x 300) s = 140,400 s of work, on six cores 23,400 s, which is 6.5 hours.
    assert calibrate_t1.projected_hours(seconds, (1_000, 1_000, 300), 6) == pytest.approx(6.5)
    assert calibrate_t1.projected_hours(seconds, (1_000, 1_000, 300), 1) == pytest.approx(39.0)
    assert calibrate_t1.projected_hours(seconds, (0, 0, 0), 6) == 0.0
    m = _measurement({"1d": 10.0, "4h": 20.0}, generation=2.0)
    assert calibrate_t1.part_seconds(m, "16", ("1d", "4h")) == {0: 32.0, 1: 32.0, 2: 32.0}
    assert calibrate_t1.part_seconds(m, "8", ("1h",)) == {0: 52.0, 1: 52.0, 2: 52.0}
    assert calibrate_t1.HOURS_LIMIT == 24.0 and calibrate_t1.TIMING_CORES == 6


@pytest.mark.parametrize(
    ("s16_1h", "s8_1h", "expected"),
    [
        (100.0, 50.0, ("16", 1_000, True)),  # 2,000 s x 100 / 21,600 = 9.3 hours, with kind 2 10.6: both fit
        (240.0, 50.0, ("16", 1_000, False)),  # 22.2 hours fit, with kind 2 25.6 do not
        (300.0, 50.0, ("16", 600, False)),  # 1,000 panels 27.8 hours do not fit, 600 panels 16.7 do
        (500.0, 50.0, ("16", 300, False)),  # 600 panels 27.8 do not, 300 panels 13.9 do
        (5_000.0, 400.0, ("8", 600, False)),  # no 16-cell option fits, 8 cells at 1,000 panels 37 hours, 600 22 hours
        (5_000.0, 5_000.0, None),  # nothing fits, not even 300 panels of 8 cells (69 hours)
    ],
)
def test_the_hour_part_takes_the_first_option_that_fits(
    s16_1h: float, s8_1h: float, expected: tuple[str, int, bool] | None
) -> None:
    m = _measurement({"1h": s16_1h}, {"1h": s8_1h})
    options, chosen = calibrate_t1.plan_hour_part(m)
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
    assert first["hours"] == pytest.approx(2_000 * s16_1h / 6 / 3600)
    assert first["hoursWithKind3"] == pytest.approx(2_300 * s16_1h / 6 / 3600)
    assert all(o["hoursWithKind3"] is None for o in options[1:3] + options[4:])


def test_the_report_prints_the_stops_of_the_specification() -> None:
    lines, code = calibrate_t1.timing_report(_measurement())
    text = "\n".join(lines)
    assert code == 0 and "STOP" not in text
    assert "first that fits: 16 cells, 1000 panels of kinds 0 and 1, kind 2 at 300 panels included" in text
    assert f"timing seed {calibrate_t1.TIMING_SEED}" in text and "peak memory: 123 MB" in text
    assert "specification's estimate" in text and calibrate_t1.SPEC_ESTIMATE_FIRST_PART in text
    assert calibrate_t1.SPEC_ESTIMATE_HOUR_PART in text
    # The 1d and 4h part: 2 s a panel of each kind, 2,300 panels, six cores.
    assert "1d and 4h part, 16 cells, panels per kind 1000, 1000 and 300: 0.2 hours on 6 cores" in text
    assert "measured for 1,000 panels of two kinds: 1.1 core-hours" in text
    # The first stop: more than 24 hours for the 1d and 4h part.
    lines, code = calibrate_t1.timing_report(_measurement({"1d": 300.0, "4h": 300.0}))
    text = "\n".join(lines)
    assert code == 1 and calibrate_t1.STOP_FIRST_PART in text and "no reduction pre-authorised" in text
    assert "before the registered seed is used" in text
    # The last stop: not even 300 panels of 8 cells fit.
    lines, code = calibrate_t1.timing_report(_measurement({"1h": 5_000.0}, {"1h": 5_000.0}))
    text = "\n".join(lines)
    assert (
        code == 1 and calibrate_t1.STOP_HOUR_PART in text and "asks the owner" in text and "first that fits" not in text
    )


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
    sentinel = calibrate_t1.PanelRecord(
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

    monkeypatch.setattr(calibrate_t1, "compute_panel", spy)
    _no_writes(monkeypatch, tmp_path)
    assert calibrate_t1.main(["timing", "--draws", "3"]) == 0
    out = capsys.readouterr().out
    assert set(seeds) == {calibrate_t1.TIMING_SEED}
    # 3 kinds x 2 cell sets x 3 timeframes, each timed at 1 draw and at 3.
    assert len(seeds) == 3 * 2 * 3 * 2
    assert f"timing seed {calibrate_t1.TIMING_SEED}" in out and "peak memory" in out and "1h" in out
    for text in ("0.123456", "0.654321", "0.111111", "7777", "8888", "9999"):
        assert text not in out
    lowered = out.lower()
    for word in FORBIDDEN_WORDS:
        assert word not in lowered, word
    assert not list(tmp_path.iterdir())


def test_the_timing_seed_is_none_of_the_registered_or_the_studys_seeds() -> None:
    from sandbox.studies import t1_time_series as study

    taken = {
        t1_declaration.MODULE_SEED,
        t1_declaration.SIGN_SEED,
        t1_declaration.CALIBRATION_SEED,
        study.CASE_SEED,
        study.TIMING_SEED,
        study.TIMING_SEED + 1,
        calibrate_t1.SMOKE_SEED,
        REGISTERED_SEED,
    }
    taken.discard(calibrate_t1.SMOKE_SEED)
    assert calibrate_t1.TIMING_SEED not in taken and calibrate_t1.SMOKE_SEED not in taken | {calibrate_t1.TIMING_SEED}


def test_measure_timing_on_small_panels_and_its_validation(small: int) -> None:
    m = calibrate_t1.measure_timing(2, cell_sets=("8",))
    assert m.draws == 2 and m.days == DAYS and m.peak_mb > 0
    assert sorted(m.generation) == [0, 1, 2] and all(v > 0 for v in m.generation.values())
    assert sorted(m.scoring) == sorted(("8", k, tf) for k in range(3) for tf in ("1d", "4h", "1h"))
    assert all(v >= 0 for v in m.scoring.values())
    with pytest.raises(CalibrationError, match="at least 2"):
        calibrate_t1.measure_timing(1)


# 6. The smoke command


def test_smoke_runs_the_machinery_end_to_end_and_is_not_a_calibration(
    small: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = dict(calibrate_t1.CELL_SETS)
    out = tmp_path / "smoke"
    assert calibrate_t1.main(["smoke", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "SMOKE, 2 panels per kind, 3 draws, not a calibration" in printed
    assert "NOT REGISTERED" in printed and "registered panel counts and are not applied" in printed
    assert dict(calibrate_t1.CELL_SETS) == before and "smoke" not in calibrate_t1.CELL_SETS
    saved = json.loads((out / "notregistered-calibration.json").read_text())
    assert saved["smoke"] is True and saved["status"] == "NOT REGISTERED" and saved["registered"] is False
    assert saved["linesApplied"] is False and saved["failed"] == [] and saved["draws"] == 3
    assert saved["part"] == {"timeframes": ["1d"], "cellSet": "smoke", "panels": [2, 2, 2]}
    assert saved["seed"] == calibrate_t1.SMOKE_SEED != REGISTERED_SEED
    assert len(saved["rows"]) == 2 * 3 * 2 and all(c["line"] is None and c["holds"] is None for c in saved["checks"])
    assert len(saved["checks"]) == 2 * 3 * 3
    assert saved["verdict"].startswith("SMOKE, 2 panels per kind, 3 draws, not a calibration")
    md = (out / "notregistered-calibration.md").read_text()
    assert "SMOKE, 2 panels per kind, 3 draws, not a calibration." in md and md.startswith(
        "# SANDBOX, exploration, no claim"
    )
    assert "not applied" in md
    # The smoke folder is a normal NOT REGISTERED run of two cells: no registered file in it.
    assert not (out / "merged.json").exists() and not (out / "calibration.json").exists()


def test_smoke_without_out_leaves_no_file_and_the_cell_set_is_removed_on_failure(
    small: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = calibrate_t1.run_smoke()
    assert result["smoke"] is True and not list(tmp_path.iterdir())
    assert "smoke" not in calibrate_t1.CELL_SETS

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise CalibrationError("boom")

    monkeypatch.setattr(calibrate_t1, "merge", boom)
    with pytest.raises(CalibrationError, match="boom"):
        calibrate_t1.run_smoke()
    assert "smoke" not in calibrate_t1.CELL_SETS


def test_a_registered_part_without_level_kinds_is_refused() -> None:
    """Review note C: a part with no kind 0 or kind 1 panel would report ALL CHECKS HOLD over zero checks."""
    from sandbox import calibrate_t1 as c

    for panels in ((0, 0, 300), (0, 1000, 300), (1000, 0, 300)):
        part = c.Part(timeframes=("1d",), cell_set=next(iter(c.CELL_SETS)), panels=panels)
        with pytest.raises(c.CalibrationError, match="kind 0 and of kind 1"):
            c.require_level_kinds(part)
    c.require_level_kinds(c.Part(timeframes=("1d",), cell_set=next(iter(c.CELL_SETS)), panels=(1, 1, 0)))
