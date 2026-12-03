"""Tests for sandbox.calibrate_x1, the calibration command of study X1, on synthetic panels only.

No test here runs the registered design. An autouse fixture replaces the panel function with a guard that raises for
the registered seed or for `registered=True`, so a test that reached a real registered run would fail at its first
panel. The trial runs and the timing check use other seeds. The hand-made registered shards below hold p values
written in the test, not the output of any panel.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import math
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scipy.stats import binom, chi2

from sandbox import book, calibrate_x1, synth
from sandbox.calibrate_x1 import CALIBRATION_SEED, CalibrationError

_REAL_COMPUTE = calibrate_x1.compute_combo
SMOKE_PANELS = 2
SMOKE_DRAWS = 100
SMOKE_SEED = 31_415


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of the registered design."""


@pytest.fixture(autouse=True)
def _block_the_registered_design(monkeypatch: pytest.MonkeyPatch) -> None:
    def guard(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        if registered or seed == CALIBRATION_SEED:
            raise RegisteredRunBlocked("a test reached a panel of the registered design")
        return _REAL_COMPUTE(seed, kind_index, shape_index, panel_index, draws, registered=False)

    monkeypatch.setattr(calibrate_x1, "compute_combo", guard)


def _revision(tmp_path: Path, name: str = "REVISION", sha: str = "a" * 40) -> Path:
    path = tmp_path / name
    path.write_text(sha + "\n", encoding="utf-8")
    return path


# 1. The settings


def test_the_settings_list() -> None:
    settings = calibrate_x1.SETTINGS
    assert len(settings) == calibrate_x1.N_SETTINGS == 100
    assert sum(s.weights == "q5" and s.signal != "placebo" and s.delay == 0 for s in settings) == 72
    assert sum(s.weights == "rk" for s in settings) == 6
    assert sum(s.delay == 1 for s in settings) == 6
    assert sum(s.signal == "placebo" for s in settings) == 16
    assert calibrate_x1.N_LEVEL_CHECKS == (100 + 16) * 2 * 2 * 2 == 928
    assert calibrate_x1.N_JOINT_CHECKS == 100 + 16 == 116
    assert calibrate_x1.N_GROSS_JOINT_CHECKS == 100 - 16 == 84
    assert calibrate_x1.N_MEAN_T_CHECKS == 84 * 2 == 168
    assert calibrate_x1.N_NO_FIGURE_CHECKS == 100 * 2 * 2 == 400
    assert calibrate_x1.N_ALL_CHECKS == 928 + 116 + 84 + 168 + 400 == 1_696
    assert len({s.setting_id for s in settings}) == 100
    for s in settings:
        reference = book.Cell(
            "ret" if s.signal == "placebo" else s.signal, s.L, 0, s.direction, s.H, s.U, s.weights, s.delay
        )
        assert s.cell.S == 0
        assert s.cell.delay == s.delay
        assert book.stale_lags(s.cell) == book.stale_lags(reference)
    placebo = [s for s in settings if s.signal == "placebo"]
    assert {(s.L, s.H, s.U, s.direction) for s in placebo} == {
        (L, H, U, d) for L in (1, 180) for H in (1, 28) for U in (30, 100) for d in ("mom", "rev")
    }
    assert all(s.delay == 0 for s in placebo)
    rk = [s for s in settings if s.weights == "rk"]
    assert {(s.signal, s.direction) for s in rk} == {(a, d) for a in ("ret", "res", "high") for d in ("mom", "rev")}
    assert all((s.L, s.H, s.U) == (180, 28, 100) for s in rk)
    delayed = [s for s in settings if s.delay == 1]
    assert {(s.signal, s.direction) for s in delayed} == {
        (a, d) for a in ("ret", "res", "high") for d in ("mom", "rev")
    }
    assert all((s.L, s.H, s.U, s.weights) == (1, 1, 100, "q5") for s in delayed)
    assert all(s.setting_id.endswith("-d1") for s in delayed)
    q5 = [s for s in settings if s.weights == "q5" and s.signal != "placebo" and s.delay == 0]
    assert {(s.signal, s.direction, s.L, s.H, s.U) for s in q5} == {
        (a, d, L, H, U)
        for a in ("ret", "res", "high")
        for d in ("mom", "rev")
        for L in (1, 30, 180)
        for H in (1, 28)
        for U in (30, 100)
    }
    # A direction only mirrors the books, so the two directions of a setting share one group.
    assert len(calibrate_x1.GROUPS) == 50
    assert sorted(j for members in calibrate_x1.GROUPS.values() for j in members) == list(range(100))


def test_the_constants_of_the_registered_design() -> None:
    assert calibrate_x1.REGISTERED_PANELS == 3_000
    assert calibrate_x1.REGISTERED_DRAWS == 500
    assert calibrate_x1.MEAN_BLOCK == 5.0
    assert calibrate_x1.VIEW_PANELS == 500
    assert calibrate_x1.LINES == {0.01: 74, 0.05: 285}
    assert calibrate_x1.JOINT_LINE == 51
    assert calibrate_x1.STRESSED_REAL_JOINT_LINE == 90
    assert calibrate_x1.MEAN_T_BOUND == 0.40
    assert calibrate_x1.NO_FIGURE_LINE == 300
    assert calibrate_x1.FORMAT == 2
    assert calibrate_x1.view_total(3_000) == 500 and calibrate_x1.view_total(20) == 20
    assert calibrate_x1.scaled_line(74, 3_000) == 74 and calibrate_x1.scaled_line(51, 3_000) == 51
    assert calibrate_x1.scaled_line(74, 6) == 1 and calibrate_x1.scaled_line(285, 500) == 48


def test_the_design_is_hashed_with_the_settings() -> None:
    d = calibrate_x1.design()
    assert len(d["settings"]) == 100
    assert d["seed"] == CALIBRATION_SEED == 20_261_203
    assert d["synthHash"] == synth.design_hash()
    assert d["meanBlock"] == 5.0 and d["jointLine"] == 51 and d["viewPanels"] == 500
    assert d["viewKinds"] == ["drifting"] and d["registeredPanels"] == 3_000
    assert d["lines"] == {"0.01": 74, "0.05": 285}
    assert d["stressedRealJointLine"] == 90 and d["meanTBound"] == 0.40 and d["noFigureLine"] == 300
    assert d["scopeRule"] == calibrate_x1.SCOPE_RULE
    assert (d["checks"], d["jointChecks"], d["grossJointChecks"], d["meanTChecks"], d["noFigureChecks"]) == (
        928,
        116,
        84,
        168,
        400,
    )
    assert sum(row["delay"] == 1 for row in d["settings"]) == 6
    assert "floor" not in d and all("J" not in row for row in d["settings"])
    assert calibrate_x1.design_hash() == calibrate_x1.design_hash()
    assert calibrate_x1.design_hash(100) != calibrate_x1.design_hash(500)
    assert calibrate_x1.TIMING_SEED == CALIBRATION_SEED + 1


def test_the_design_hash_is_the_one_the_reviews_and_the_amendment_name() -> None:
    """The design of the registered calibration is fixed: a change of the merge, the shard files or the provenance
    must leave this hash as it is."""
    assert calibrate_x1.design_hash() == "cff36d01ddfc3bda5ce55060b98731f30de796783baa1d3010ebd0678acca9ae"


def test_each_constant_of_the_lines_moves_the_design_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    base = calibrate_x1.design_hash()
    seen = {base}
    changes: list[tuple[str, Any]] = [
        ("LINES", {0.01: 75, 0.05: 285}),
        ("LINES", {0.01: 74, 0.05: 286}),
        ("JOINT_LINE", 52),
        ("STRESSED_REAL_JOINT_LINE", 91),
        ("MEAN_T_BOUND", 0.41),
        ("NO_FIGURE_LINE", 301),
        ("SCOPE_RULE", calibrate_x1.SCOPE_RULE + " (changed)"),
    ]
    for name, value in changes:
        with monkeypatch.context() as patch:
            patch.setattr(calibrate_x1, name, value)
            moved = calibrate_x1.design_hash()
        assert moved != base, name
        assert moved not in seen, name
        seen.add(moved)
    assert calibrate_x1.design_hash() == base


def test_the_scope_of_the_lines() -> None:
    settings = calibrate_x1.SETTINGS
    placebo = [s for s in settings if s.is_placebo]
    assert len(placebo) == 16 and all(s.signal == "placebo" for s in placebo)
    assert sum(s.is_placebo for s in settings) == 16
    for s in settings:
        assert calibrate_x1.is_level_checked("independent", s)
        assert not calibrate_x1.is_gross_checked("independent", s)
        assert calibrate_x1.is_level_checked("stressed", s) == s.is_placebo
        assert calibrate_x1.is_gross_checked("stressed", s) == (not s.is_placebo)
        assert not calibrate_x1.is_level_checked("drifting", s)
        assert not calibrate_x1.is_gross_checked("drifting", s)
        assert calibrate_x1.scope_of("independent", s) == "level"
        assert calibrate_x1.scope_of("stressed", s) == ("level" if s.is_placebo else "gross")
        assert calibrate_x1.scope_of("drifting", s) is None
    assert calibrate_x1.N_LEVEL_SETTINGS == 116 and calibrate_x1.N_GROSS_SETTINGS == 84


# 2. Refusals


def test_registered_mode_has_no_seed_and_no_panel_option() -> None:
    params = inspect.signature(calibrate_x1.run_registered).parameters
    assert "seed" not in params
    assert "panels" not in params
    assert "draws" not in params
    for extra in (["--seed", "5"], ["--panels", "3"], ["--draws", "10"]):
        code = calibrate_x1.main(
            ["run", "--mode", "registered", "--out", "/nonexistent-never-created", "--shard", "0/1", *extra]
        )
        assert code == 2


def test_registered_mode_needs_a_shard_spec(capsys: pytest.CaptureFixture[str]) -> None:
    assert calibrate_x1.main(["run", "--mode", "registered", "--out", "/nonexistent-never-created"]) == 2
    assert "--shard" in capsys.readouterr().err
    for bad in ("0", "2/2", "a/b", "-1/3"):
        with pytest.raises(CalibrationError):
            calibrate_x1.parse_shard_spec(bad)
    assert calibrate_x1.parse_shard_spec("1/4") == (1, 4)


def test_registered_mode_refuses_before_any_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    # A shard file of the same name exists.
    (out / "shard-0-of-2.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_x1.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-0-of-2.json").unlink()
    # Only the data file exists.
    (out / "shard-0-of-2.npz").write_bytes(b"x")
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_x1.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-0-of-2.npz").unlink()
    # A result exists.
    (out / "calibration.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_x1.run_registered(out, 0, 2, revision_file=rev)
    (out / "calibration.json").unlink()
    # Shards of another n, another commit, another design hash or another mode.
    meta = calibrate_x1._meta("registered", CALIBRATION_SEED, 1, 2, 3_000, 500, "a" * 40)
    cases = {
        "of": ("shard-1-of-3.json", {"of": 3}),
        "commit": ("shard-1-of-2.json", {"commit": "b" * 40}),
        "designHash": ("shard-1-of-2.json", {"designHash": "0" * 64}),
        "mode": ("shard-1-of-2.json", {"mode": "trial"}),
    }
    for name, patch in cases.values():
        (out / name).write_text(json.dumps({**meta, **patch}), encoding="utf-8")
        with pytest.raises(CalibrationError, match="another run"):
            calibrate_x1.run_registered(out, 0, 2, revision_file=rev)
        (out / name).unlink()
    # The same directory with a matching shard passes the checks and reaches the first panel (blocked by the guard).
    (out / "shard-1-of-2.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(RegisteredRunBlocked):
        calibrate_x1.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-1-of-2.json").unlink()
    assert sorted(p.name for p in out.iterdir()) == []


def test_registered_mode_reaches_its_first_panel_only_after_the_checks(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "fresh"
    with pytest.raises(RegisteredRunBlocked):
        calibrate_x1.run_registered(out, 0, 4, revision_file=rev)
    assert list(out.iterdir()) == []


def test_registered_mode_names_a_missing_revision(tmp_path: Path) -> None:
    with pytest.raises(calibrate_x1.RunnerError, match="not named"):
        calibrate_x1.run_registered(tmp_path / "x", 0, 1, revision_file=tmp_path / "missing")
    (tmp_path / "bad").write_text("not a sha", encoding="utf-8")
    with pytest.raises(calibrate_x1.RunnerError, match="not named"):
        calibrate_x1.run_trial(tmp_path / "y", 5, 1, revision_file=tmp_path / "bad")


def test_trial_mode_refuses_the_registered_seed(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="registered seed"):
        calibrate_x1.run_trial(tmp_path / "t", CALIBRATION_SEED, 1, revision_file=rev)
    code = calibrate_x1.main(
        [
            "run",
            "--mode",
            "trial",
            "--seed",
            str(CALIBRATION_SEED),
            "--panels",
            "1",
            "--out",
            str(tmp_path / "u"),
            "--revision-file",
            str(rev),
        ]
    )
    assert code == 2
    assert not (tmp_path / "t").exists()
    assert not (tmp_path / "u").exists()
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMPUTE(CALIBRATION_SEED, 0, 0, 0, 10)


def test_the_guard_of_this_file_stops_a_registered_panel() -> None:
    with pytest.raises(RegisteredRunBlocked):
        calibrate_x1.compute_combo(CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_x1.compute_combo(5, 0, 0, 0, 10, registered=True)


def test_no_test_in_this_file_calls_the_registered_mode_with_a_real_run() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    inside_raises: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "raises"
            for item in node.items
        ):
            inside_raises.update(id(inner) for stmt in node.body for inner in ast.walk(stmt))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_registered"
    ]
    assert len(calls) >= 6
    for call in calls:
        assert id(call) in inside_raises, f"line {call.lineno} calls run_registered outside a refusal check"
        assert any(kw.arg == "revision_file" for kw in call.keywords)


# 3. A trial of a few panels in two shards, merged (also the smoke run of the whole path)


@pytest.fixture(scope="module")
def trial_dirs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path]]:
    base = tmp_path_factory.mktemp("trial")
    rev = _revision(base)
    shards = base / "shards"
    for i in range(2):
        calibrate_x1.run_trial(shards, SMOKE_SEED, SMOKE_PANELS, i, 2, draws=SMOKE_DRAWS, revision_file=rev)
    merged = base / "merged"
    shutil.copytree(shards, merged)
    calibrate_x1.merge(merged)
    yield shards, merged


def test_the_trial_files_are_written_and_well_formed(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    assert sorted(p.name for p in shards.iterdir()) == [
        "shard-0-of-2.json",
        "shard-0-of-2.npz",
        "shard-1-of-2.json",
        "shard-1-of-2.npz",
    ]
    meta0 = json.loads((shards / "shard-0-of-2.json").read_text(encoding="utf-8"))
    assert meta0["mode"] == "trial"
    assert meta0["format"] == 2
    assert meta0["seed"] == SMOKE_SEED
    assert meta0["panels"] == [0] and meta0["viewPanels"] == [0]
    assert meta0["viewPanelsTotal"] == SMOKE_PANELS
    assert meta0["commit"] == "a" * 40
    assert meta0["designHash"] == calibrate_x1.design_hash(SMOKE_DRAWS)
    assert meta0["codeDigest"] == calibrate_x1.code_digest()
    assert meta0["environment"] == calibrate_x1.environment()
    assert sorted(meta0["environment"]) == ["machine", "numpy", "pandas", "python", "scipy"]
    with np.load(shards / "shard-0-of-2.npz") as data:
        assert sorted(data.files) == sorted(
            ["panels", "p_boot", "p_sign", "stat", "view_panels", "view_p_boot", "view_p_sign", "view_stat"]
        )
        assert data["p_boot"].dtype == np.float64
        assert data["p_sign"].dtype == np.float64
        assert data["stat"].dtype == np.float32
        assert data["p_boot"].shape == (4, 1, 100)
        assert data["view_p_boot"].shape == (2, 1, 100)
        assert data["panels"].tolist() == [0]
        finite = np.isfinite(data["p_boot"])
        assert finite.any()
        assert ((data["p_boot"][finite] >= 1 / (SMOKE_DRAWS + 1)) & (data["p_boot"][finite] <= 1.0)).all()
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "trial"
    assert result["mode"] == "trial"
    assert (result["checks"], result["jointChecks"], result["grossJointChecks"]) == (928, 116, 84)
    assert (result["meanTChecks"], result["noFigureChecks"], result["allChecks"]) == (168, 400, 1_696)
    assert result["lines"] == {
        "0.01": 74,
        "0.05": 285,
        "joint": 51,
        "grossJoint": 90,
        "meanT": 0.40,
        "noFigure": 300,
    }
    assert result["panels"] == SMOKE_PANELS
    assert len(result["combos"]) == 4
    assert all(len(c["settings"]) == 100 for c in result["combos"])
    assert [(c["kind"], c["shape"]) for c in result["combos"]] == [
        ("independent", "explore"),
        ("independent", "sealed"),
        ("stressed", "explore"),
        ("stressed", "sealed"),
    ]
    sealed = result["combos"][1]["settings"][0]
    assert "bothNullsAt0.01" in sealed
    assert "bothNullsAt0.01" not in result["combos"][0]["settings"][0]
    assert all("floorShareMean" not in row for c in result["combos"] for row in c["settings"])
    assert len(result["pooled"]) == 8 + 2
    view = result["view"]
    assert view["title"] == "View, no line" and view["panels"] == SMOKE_PANELS
    assert [(c["kind"], c["shape"]) for c in view["combos"]] == [("drifting", "explore"), ("drifting", "sealed")]
    assert result["scaledLines"] == {"0.01": 1, "0.05": 1, "joint": 1, "grossJoint": 1, "noFigure": 1}
    scopes = [[row["scope"] for row in c["settings"]] for c in result["combos"]]
    assert scopes[0] == scopes[1] == ["level"] * 100
    assert scopes[2] == scopes[3] == ["gross"] * 84 + ["level"] * 16
    assert all(row["scope"] is None for c in result["view"]["combos"] for row in c["settings"])
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert md.splitlines()[0] == "# SANDBOX, calibration on synthetic data, no market data read, nothing charged"
    assert "| :--- |" in md
    assert "## View, no line" in md
    assert "| t mean | t sd |" in md and "Floor share" not in md
    assert md.count("printed, no line") == 2 * 84
    assert f"(bound {calibrate_x1.MEAN_T_BOUND:.2f})" in md and "(line 1)" in md


def _tally(
    arrays: dict[str, list[np.ndarray]], names: tuple[str, str, str], c: int, j: int
) -> tuple[dict[tuple[str, float], int], int, int, list[float]]:
    """Counts of one setting of one combo from the shard arrays, in plain loops over the panels."""
    tallies = {("boot", 0.01): 0, ("boot", 0.05): 0, ("sign", 0.01): 0, ("sign", 0.05): 0}
    no_figure = 0
    both = 0
    stats: list[float] = []
    for p in range(SMOKE_PANELS):
        shard, pos = p % 2, p // 2
        pb = float(arrays[names[0]][shard][c, pos, j])
        ps = float(arrays[names[1]][shard][c, pos, j])
        st = float(arrays[names[2]][shard][c, pos, j])
        if math.isnan(st):
            no_figure += 1
            continue
        stats.append(st)
        for level in (0.01, 0.05):
            tallies[("boot", level)] += pb <= level + 1e-12
            tallies[("sign", level)] += ps <= level + 1e-12
        both += (pb <= 0.01 + 1e-12) and (ps <= 0.01 + 1e-12)
    return tallies, no_figure, both, stats


def test_a_trial_merge_recomputes_the_counts_from_the_data_files(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    arrays: dict[str, list[np.ndarray]] = {
        name: [] for name in calibrate_x1.ARRAY_NAMES + calibrate_x1.VIEW_ARRAY_NAMES
    }
    seen: list[int] = []
    for i in range(2):
        with np.load(shards / f"shard-{i}-of-2.npz") as data:
            seen += data["panels"].tolist()
            for name in arrays:
                arrays[name].append(np.asarray(data[name]))
    assert sorted(seen) == list(range(SMOKE_PANELS))
    groups = [
        (result["combos"], calibrate_x1.ARRAY_NAMES, 4),
        (result["view"]["combos"], calibrate_x1.VIEW_ARRAY_NAMES, 2),
    ]
    for rows, names, n_combos in groups:
        for c in range(n_combos):
            for j, setting in enumerate(calibrate_x1.SETTINGS):
                row = rows[c]["settings"][j]
                assert row["id"] == setting.setting_id
                tallies, no_figure, both, stats = _tally(arrays, names, c, j)
                assert row["noFigure"] == no_figure
                boot = row["counts"]["studentized-block-bootstrap"]
                sign = row["counts"]["book-sign-flip"]
                assert (boot["0.01"], boot["0.05"]) == (tallies[("boot", 0.01)], tallies[("boot", 0.05)])
                assert (sign["0.01"], sign["0.05"]) == (tallies[("sign", 0.01)], tallies[("sign", 0.05)])
                if rows[c]["shape"] == "sealed":
                    assert row["bothNullsAt0.01"] == both
                if stats:
                    assert row["statMean"] == pytest.approx(float(np.mean(stats)))
                if len(stats) > 1:
                    assert row["statSd"] == pytest.approx(float(np.std(stats, ddof=1)))
    pooled = {(r["kind"], r["shape"], r["null"]): r for r in result["pooled"]}
    for c, (kind, shape) in enumerate([(k, s) for k in synth.KINDS for s in synth.SHAPES]):
        want = sum(r["counts"]["studentized-block-bootstrap"]["0.05"] for r in result["combos"][c]["settings"])
        assert pooled[(kind, shape, "studentized-block-bootstrap")]["count0.05"] == want
    for kind in synth.KINDS:
        want = sum(r["bothNullsAt0.01"] for r in result["combos"][synth.KINDS.index(kind) * 2 + 1]["settings"])
        assert pooled[(kind, "sealed", "both nulls")]["count0.01"] == want
        assert (kind, "explore", "both nulls") not in pooled


def test_trial_files_say_trial_and_never_a_verdict(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    for name in ("calibration.json", "calibration.md"):
        text = (merged / name).read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text
        assert "PASS" not in text
        assert "FAIL" not in text
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert "failedChecks" not in result
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: none, this is a trial." in md
    assert "Checks above the scaled line:" in md
    # With two panels the count lines scale to 1 (the mean t bound is not scaled), so a count of 2 or more is above
    # a count line, and only then.
    above = result["aboveScaledLine"]
    reasons_of = {
        "level": "count above the scaled line",
        "joint": "count above the scaled line",
        "grossJoint": "joint above the scaled gross line",
        "meanT": "mean t above the bound",
        "noFigure": "no figure above the scaled line",
    }
    for entry in above:
        assert entry["reasons"] == [reasons_of[entry["check"]]]
        if entry["check"] == "meanT":
            assert entry["line"] == calibrate_x1.MEAN_T_BOUND
            assert entry["count"] is None or abs(entry["count"]) > entry["line"]
        else:
            assert entry["count"] > entry["line"] and entry["line"] == 1
    keys = [(e["kind"], e["shape"], e["setting"], e["check"], e["null"], e["level"]) for e in above]
    assert len(above) == len(set(keys))


def test_a_trial_marks_counts_above_the_scaled_line_and_gives_no_verdict() -> None:
    pb, ps, st = _arrays(600)
    pb[1, :6, 7] = ps[1, :6, 7] = 0.005
    summary = calibrate_x1.summarize(pb, ps, st)
    # 600 panels scale the lines to ceil(74 * 600 / 3000) = 15 and ceil(285 * 600 / 3000) = 57, joint 11.
    assert calibrate_x1.scaled_line(74, 600) == 15 and calibrate_x1.scaled_line(285, 600) == 57
    assert calibrate_x1.scaled_line(51, 600) == 11
    assert calibrate_x1.checks_above_lines(summary, scaled=True) == []
    pb[1, :16, 7] = ps[1, :16, 7] = 0.005
    summary = calibrate_x1.summarize(pb, ps, st)
    above = calibrate_x1.checks_above_lines(summary, scaled=True)
    assert {a["reasons"][0] for a in above} == {"count above the scaled line"}
    assert {(a["null"], a["count"], a["line"]) for a in above} == {
        ("studentized-block-bootstrap", 16, 15),
        ("book-sign-flip", 16, 15),
        ("both nulls", 16, 11),
    }
    # The registered function does not take a trial summary.
    with pytest.raises(ValueError, match="3000"):
        calibrate_x1.failed_checks(summary)


def test_merge_refuses_a_missing_shard(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "missing"
    shutil.copytree(shards, broken)
    (broken / "shard-1-of-2.json").unlink()
    with pytest.raises(CalibrationError, match="missing shards"):
        calibrate_x1.merge(broken)
    assert not (broken / "calibration.json").exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CalibrationError, match="no shard"):
        calibrate_x1.merge(empty)


def test_merge_refuses_a_duplicated_panel(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "duplicate"
    shutil.copytree(shards, broken)
    with np.load(broken / "shard-1-of-2.npz") as data:
        contents = {name: np.asarray(data[name]) for name in data.files}
    contents["panels"] = np.array([0], dtype=np.int64)  # panel 0 also sits in shard 0
    npz = broken / "shard-1-of-2.npz"
    with open(npz, "wb") as handle:
        np.savez(handle, **contents)
    record = json.loads((broken / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["panels"] = [0]
    record["npzSha256"] = hashlib.sha256(npz.read_bytes()).hexdigest()
    (broken / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="exactly its panels"):
        calibrate_x1.merge(broken)


def test_merge_refuses_shards_of_format_1(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    old = tmp_path / "format-1"
    shutil.copytree(shards, old)
    for i in range(2):
        record = json.loads((old / f"shard-{i}-of-2.json").read_text(encoding="utf-8"))
        record["format"] = 1
        (old / f"shard-{i}-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="format 1"):
        calibrate_x1.merge(old)
    assert not (old / "calibration.json").exists()
    # One shard of format 1 among shards of format 2 is refused as well.
    mixed = tmp_path / "mixed"
    shutil.copytree(shards, mixed)
    record = json.loads((mixed / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["format"] = 1
    (mixed / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="format 1"):
        calibrate_x1.merge(mixed)


def test_merge_refuses_changed_data_another_commit_and_an_overwrite(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, merged = trial_dirs
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_x1.merge(merged)
    tampered = tmp_path / "tampered"
    shutil.copytree(shards, tampered)
    with open(tampered / "shard-0-of-2.npz", "ab") as handle:
        handle.write(b"x")
    with pytest.raises(CalibrationError, match="does not match its record"):
        calibrate_x1.merge(tampered)
    other = tmp_path / "other-commit"
    shutil.copytree(shards, other)
    record = json.loads((other / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["commit"] = "b" * 40
    (other / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="differs from shard 0 in commit"):
        calibrate_x1.merge(other)
    other_n = tmp_path / "other-n"
    shutil.copytree(shards, other_n)
    shutil.copy(other_n / "shard-1-of-2.json", other_n / "shard-1-of-3.json")
    with pytest.raises(CalibrationError, match="different n|names another shard"):
        calibrate_x1.merge(other_n)


def test_a_trial_directory_refuses_a_second_run_of_the_same_shard(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, _ = trial_dirs
    rev = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_x1.run_trial(shards, SMOKE_SEED, SMOKE_PANELS, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
    with pytest.raises(CalibrationError, match="another run"):
        calibrate_x1.run_trial(shards, SMOKE_SEED + 1, SMOKE_PANELS, 0, 3, draws=SMOKE_DRAWS, revision_file=rev)


def test_the_command_line_runs_a_trial_and_merges_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "cli"
    args = [
        "run",
        "--mode",
        "trial",
        "--seed",
        "77",
        "--panels",
        "1",
        "--draws",
        "30",
        "--out",
        str(out),
        "--revision-file",
        str(rev),
    ]
    assert calibrate_x1.main(args) == 0
    assert calibrate_x1.main(["merge", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "verdict trial" in printed
    assert (out / "calibration.json").is_file()
    assert calibrate_x1.main(["merge", "--out", str(out)]) == 2


def test_compute_combo_tests_the_tested_net_of_the_twin_of_a_setting() -> None:
    """One panel, two settings recomputed by hand through the book functions: a delay-1 `rev` setting and a placebo."""
    seed, kind_index, shape_index, panel_index = 4_711, 0, 1, 0
    p_boot, p_sign, stat = _REAL_COMPUTE(seed, kind_index, shape_index, panel_index, 50)
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, "independent", "sealed")
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in calibrate_x1.PLACEBO_LS}
    panel = sp.panel
    r, last = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    zero = book.zero_cost(panel)
    ro, ri = book.zero_funding(panel)
    checked = 0
    for j, setting in enumerate(calibrate_x1.SETTINGS):
        if setting.setting_id not in (
            "x1-ret-L1-S0-rev-H1-U100-q5-d1",
            "x1-placebo-L180-S0-mom-H28-U30-q5-d0",
            "x1-res-L180-S0-rev-H28-U100-rk-d0",
        ):
            continue
        score = placebo[setting.L] if setting.signal == "placebo" else book.signal(panel, setting.signal, setting.L, 0)
        cell = setting.cell
        cell_book, twins = book.twin_books(panel, r, last, score, rank, zero, ro, ri, cell=cell)
        assert len(twins) == (1 if setting.L > 30 else 3)
        series = book.build_series(cell_book, twins, judge_from=sp.judge_from)
        assert series.tested_net is not None and series.tested_gross is not None
        np.testing.assert_allclose(series.tested_net, series.tested_gross, atol=1e-15)  # cost and funding are zero
        expected = book.t_stat(series.tested_net)
        if len(series.tested_net) >= book.MIN_STAT_DAYS and not math.isnan(expected):
            assert stat[j] == pytest.approx(expected, rel=1e-12)
            assert 0.0 < p_boot[j] <= 1.0 and 0.0 < p_sign[j] <= 1.0
            checked += 1
        else:
            assert math.isnan(stat[j]) and math.isnan(p_boot[j])
    assert checked >= 2


# 4. The lines, with hand-made p values


REAL_J = 4  # a real-signal setting (kind stressed: gross-checked)
PLACEBO_J = 90  # a placebo setting (kind stressed: level-checked)


def _arrays(panels: int = 3_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    shape = (4, panels, 100)
    return np.full(shape, 0.5), np.full(shape, 0.5), np.zeros(shape, dtype=np.float32)


def _failed(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray) -> list[dict[str, Any]]:
    return calibrate_x1.failed_checks(calibrate_x1.summarize(p_boot, p_sign, stat))


def test_the_lines_at_the_001_level() -> None:
    pb, ps, st = _arrays()
    assert _failed(pb, ps, st) == []
    for null_array in (pb, ps):
        null_array[1, :74, 7] = 0.005
        assert _failed(pb, ps, st) == []
        null_array[1, 74, 7] = 0.005
        failed = _failed(pb, ps, st)
        assert len(failed) == 1
        assert failed[0]["level"] == 0.01
        assert failed[0]["count"] == 75
        assert failed[0]["line"] == 74
        assert (failed[0]["kind"], failed[0]["shape"]) == ("independent", "sealed")
        assert failed[0]["setting"] == calibrate_x1.SETTINGS[7].setting_id
        null_array[1, :, 7] = 0.5


def test_the_lines_at_the_005_level() -> None:
    pb, ps, st = _arrays()
    pb[3, :285, 90] = 0.04
    assert _failed(pb, ps, st) == []
    pb[3, 285, 90] = 0.04
    failed = _failed(pb, ps, st)
    assert len(failed) == 1
    assert (failed[0]["level"], failed[0]["count"], failed[0]["line"]) == (0.05, 286, 285)
    assert failed[0]["null"] == "studentized-block-bootstrap"
    ps[0, :286, 0] = 0.04
    assert [f["null"] for f in _failed(pb, ps, st)] == ["book-sign-flip", "studentized-block-bootstrap"]


def test_the_joint_line_applies_to_the_sealed_shape_only() -> None:
    pb, ps, st = _arrays()
    # Combo 1 is independent and sealed, combo 3 is stressed and sealed (a placebo setting is level-checked there).
    pb[1, :51, REAL_J] = ps[1, :51, REAL_J] = 0.005
    pb[3, :51, PLACEBO_J] = ps[3, :51, PLACEBO_J] = 0.005
    assert _failed(pb, ps, st) == []
    pb[1, 51, REAL_J] = ps[1, 51, REAL_J] = 0.005
    failed = _failed(pb, ps, st)
    assert len(failed) == 1
    assert (failed[0]["null"], failed[0]["level"], failed[0]["count"], failed[0]["line"]) == (
        "both nulls",
        0.01,
        52,
        51,
    )
    assert (failed[0]["check"], failed[0]["reasons"]) == ("joint", ["count above the line"])
    assert (failed[0]["kind"], failed[0]["shape"]) == ("independent", "sealed")
    pb[3, 51, PLACEBO_J] = ps[3, 51, PLACEBO_J] = 0.005
    assert [(f["kind"], f["shape"], f["check"]) for f in _failed(pb, ps, st)] == [
        ("independent", "sealed", "joint"),
        ("stressed", "sealed", "joint"),
    ]
    # The same count in an explore combo is held to no joint line.
    pb[0, :60, REAL_J] = ps[0, :60, REAL_J] = 0.005
    pb[2, :60, PLACEBO_J] = ps[2, :60, PLACEBO_J] = 0.005
    assert len(_failed(pb, ps, st)) == 2
    # Both nulls rejecting on different panels is not a joint rejection.
    pb2, ps2, st2 = _arrays()
    pb2[3, :70, PLACEBO_J] = 0.005
    ps2[3, 70:140, PLACEBO_J] = 0.005
    assert _failed(pb2, ps2, st2) == []
    assert calibrate_x1.summarize(pb2, ps2, st2)["bothAt001"][3, PLACEBO_J] == 0


def test_level_checks_exist_only_for_independent_settings_and_stressed_placebos() -> None:
    pb, ps, st = _arrays()
    pb[:, :75, :] = 0.005
    failed = _failed(pb, ps, st)
    # Combos 0 and 1 (independent): 100 settings each. Combos 2 and 3 (stressed): the 16 placebo settings only.
    assert len(failed) == 2 * 100 + 2 * 16
    assert {f["check"] for f in failed} == {"level"}
    assert {f["null"] for f in failed} == {"studentized-block-bootstrap"}
    stressed = [f for f in failed if f["kind"] == "stressed"]
    placebo_ids = {s.setting_id for s in calibrate_x1.SETTINGS if s.is_placebo}
    assert {f["setting"] for f in stressed} == placebo_ids
    ps[:, :75, :] = 0.005
    failed = _failed(pb, ps, st)
    level = [f for f in failed if f["check"] == "level"]
    joint = [f for f in failed if f["check"] == "joint"]
    gross = [f for f in failed if f["check"] == "grossJoint"]
    # Both nulls fail at 0.01 in each level-checked setting, and the joint line of 51 fails in the two sealed combos.
    assert len(level) == 2 * (2 * 100 + 2 * 16)
    assert len(joint) == 100 + 16
    assert gross == []  # 75 is below the gross line of 90
    assert len(failed) == len(level) + len(joint)


def test_a_stressed_real_setting_has_no_per_null_line() -> None:
    assert not calibrate_x1.SETTINGS[REAL_J].is_placebo and calibrate_x1.SETTINGS[PLACEBO_J].is_placebo
    pb, ps, st = _arrays()
    for combo in (2, 3):
        pb[combo, :200, REAL_J] = 0.005
        ps[combo, :200, REAL_J] = 0.04
        ps[combo, 200:400, REAL_J] = 0.005
    summary = calibrate_x1.summarize(pb, ps, st)
    assert summary["counts"]["bootstrap"][0.01][3, REAL_J] == 200
    assert summary["counts"]["sign"][0.05][3, REAL_J] == 400
    assert _failed(pb, ps, st) == []
    # The same count in an independent setting fails its line at 0.01 (200 is below the line of 285 at 0.05).
    pb[0, :200, REAL_J] = 0.005
    failed = _failed(pb, ps, st)
    assert [(f["kind"], f["null"], f["level"], f["count"], f["line"]) for f in failed] == [
        ("independent", "studentized-block-bootstrap", 0.01, 200, 74)
    ]


def test_a_stressed_placebo_setting_fails_at_75_and_passes_at_74() -> None:
    pb, ps, st = _arrays()
    pb[2, :74, PLACEBO_J] = 0.005
    assert _failed(pb, ps, st) == []
    pb[2, 74, PLACEBO_J] = 0.005
    failed = _failed(pb, ps, st)
    assert [(f["kind"], f["shape"], f["setting"], f["check"], f["count"], f["line"]) for f in failed] == [
        (
            "stressed",
            "explore",
            calibrate_x1.SETTINGS[PLACEBO_J].setting_id,
            "level",
            75,
            74,
        )
    ]
    # An independent real setting at 75 fails in the same way.
    pb2, ps2, st2 = _arrays()
    pb2[0, :75, REAL_J] = 0.005
    failed = _failed(pb2, ps2, st2)
    assert [(f["kind"], f["check"], f["count"]) for f in failed] == [("independent", "level", 75)]


def test_the_gross_joint_line_of_a_stressed_real_setting() -> None:
    pb, ps, st = _arrays()
    pb[3, :90, REAL_J] = ps[3, :90, REAL_J] = 0.005
    assert _failed(pb, ps, st) == []
    pb[3, 90, REAL_J] = ps[3, 90, REAL_J] = 0.005
    failed = _failed(pb, ps, st)
    assert len(failed) == 1
    assert (failed[0]["kind"], failed[0]["shape"], failed[0]["check"]) == ("stressed", "sealed", "grossJoint")
    assert (failed[0]["null"], failed[0]["level"], failed[0]["count"], failed[0]["line"]) == (
        "both nulls",
        0.01,
        91,
        90,
    )
    assert failed[0]["reasons"] == ["joint above the gross line"]
    # The same setting in the explore shape has no joint check, however many panels reject.
    pb2, ps2, st2 = _arrays()
    pb2[2, :500, REAL_J] = ps2[2, :500, REAL_J] = 0.005
    assert _failed(pb2, ps2, st2) == []
    # The lines of an independent setting are not the gross line.
    pb3, ps3, st3 = _arrays()
    pb3[1, :52, REAL_J] = ps3[1, :52, REAL_J] = 0.005
    assert [f["check"] for f in _failed(pb3, ps3, st3)] == ["joint"]


def _with_mean(value: float, combo: int, j: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    pb, ps, st = _arrays()
    st = st.astype(np.float64)
    st[combo, :, j] = value
    return pb, ps, st


def test_the_mean_t_bound_of_a_stressed_real_setting() -> None:
    for combo in (2, 3):
        for value in (0.40, -0.40, 0.0):
            assert _failed(*_with_mean(value, combo, REAL_J)) == []
        for value in (0.41, -0.41):
            failed = _failed(*_with_mean(value, combo, REAL_J))
            assert len(failed) == 1
            assert (failed[0]["check"], failed[0]["reasons"]) == ("meanT", ["mean t above the bound"])
            assert failed[0]["null"] == "mean tested t" and failed[0]["level"] is None
            assert failed[0]["count"] == pytest.approx(value) and failed[0]["line"] == 0.40
            assert (failed[0]["kind"], failed[0]["shape"]) == ("stressed", "sealed" if combo == 3 else "explore")
    # Independent settings and stressed placebo settings have no mean t check.
    for combo, j in ((0, REAL_J), (1, REAL_J), (2, PLACEBO_J), (3, PLACEBO_J), (0, PLACEBO_J)):
        assert _failed(*_with_mean(0.6, combo, j)) == []
    # A mean that is not a number fails: a setting whose every panel has no figure also fails its no-figure check.
    pb, ps, st = _arrays()
    summary = calibrate_x1.summarize(pb, ps, st)
    summary["statMean"][2, REAL_J] = np.nan
    failed = calibrate_x1.failed_checks(summary)
    assert len(failed) == 1 and failed[0]["check"] == "meanT" and failed[0]["count"] is None
    # The bound is a bound on a mean and is not scaled with the panel count.
    pb6, ps6, st6 = _arrays(600)
    st6 = st6.astype(np.float64)
    st6[3, :, REAL_J] = 0.41
    summary6 = calibrate_x1.summarize(pb6, ps6, st6)
    above = calibrate_x1.checks_above_lines(summary6, scaled=True)
    assert [(a["check"], a["line"], a["reasons"]) for a in above] == [("meanT", 0.40, ["mean t above the bound"])]
    st6[3, :, REAL_J] = 0.39
    assert calibrate_x1.checks_above_lines(calibrate_x1.summarize(pb6, ps6, st6), scaled=True) == []


def test_no_figure_above_the_line_fails_its_own_check_only() -> None:
    pb, ps, st = _arrays()
    for p_array in (pb, ps):
        p_array[2, :300, 5] = np.nan
    st[2, :300, 5] = np.nan
    assert _failed(pb, ps, st) == []
    summary = calibrate_x1.summarize(pb, ps, st)
    assert summary["noFigure"][2, 5] == 300
    for p_array in (pb, ps):
        p_array[2, 300, 5] = np.nan
    st[2, 300, 5] = np.nan
    failed = _failed(pb, ps, st)
    assert len(failed) == 1
    assert failed[0]["check"] == "noFigure" and failed[0]["reasons"] == ["no figure above the line"]
    assert (failed[0]["kind"], failed[0]["shape"], failed[0]["noFigure"], failed[0]["count"]) == (
        "stressed",
        "explore",
        301,
        301,
    )
    assert failed[0]["line"] == 300 and failed[0]["setting"] == calibrate_x1.SETTINGS[5].setting_id
    assert calibrate_x1.summarize(pb, ps, st)["noFigure"][2, 5] == 301
    # The other checks of the setting are untouched, and a sealed combo adds nothing but its own no-figure check.
    for p_array in (pb, ps):
        p_array[3, :301, 5] = np.nan
    st[3, :301, 5] = np.nan
    assert [(f["kind"], f["shape"], f["check"]) for f in _failed(pb, ps, st)] == [
        ("stressed", "explore", "noFigure"),
        ("stressed", "sealed", "noFigure"),
    ]
    # 300 of 3,000 are not above the line in an independent setting either.
    pb2, ps2, st2 = _arrays()
    for p_array in (pb2, ps2):
        p_array[0, :301, 8] = np.nan
    st2[0, :301, 8] = np.nan
    assert [(f["kind"], f["check"]) for f in _failed(pb2, ps2, st2)] == [("independent", "noFigure")]


def test_a_panel_with_no_figure_is_no_rejection_and_is_left_out_of_the_mean() -> None:
    pb, ps, st = _arrays(10)
    st = st.astype(np.float64)
    pb[3, :4, 20] = ps[3, :4, 20] = 0.001
    pb[3, 4:6, 20] = ps[3, 4:6, 20] = np.nan
    st[3, 4:6, 20] = np.nan
    st[3, :4, 20] = 0.5
    st[3, 6:, 20] = 0.5
    # A p of 0.001 on a panel whose statistic is missing is still no rejection.
    pb[3, 8, 20] = ps[3, 8, 20] = 0.001
    st[3, 8, 20] = np.nan
    summary = calibrate_x1.summarize(pb, ps, st)
    assert summary["noFigure"][3, 20] == 3
    assert summary["counts"]["bootstrap"][0.01][3, 20] == 4
    assert summary["counts"]["sign"][0.05][3, 20] == 4
    assert summary["bothAt001"][3, 20] == 4
    assert summary["statMean"][3, 20] == pytest.approx(0.5) and summary["statSd"][3, 20] == pytest.approx(0.0)
    assert calibrate_x1.count_at_most(np.array([[[np.nan, 0.001]]]), 0.01).tolist() == [[0, 1]]


def test_every_line_scales_with_the_panel_count() -> None:
    panels = 500
    assert calibrate_x1.scaled_line(calibrate_x1.LINES[0.01], panels) == 13
    assert calibrate_x1.scaled_line(calibrate_x1.LINES[0.05], panels) == 48
    assert calibrate_x1.scaled_line(calibrate_x1.JOINT_LINE, panels) == 9
    assert calibrate_x1.scaled_line(calibrate_x1.STRESSED_REAL_JOINT_LINE, panels) == 15
    assert calibrate_x1.scaled_line(calibrate_x1.NO_FIGURE_LINE, panels) == 50
    pb, ps, st = _arrays(panels)
    summary = calibrate_x1.summarize(pb, ps, st)
    assert calibrate_x1.checks_above_lines(summary, scaled=True) == []

    def above_after(edit: Any) -> list[tuple[str, str, str, int, int]]:
        a, b, c = _arrays(panels)
        edit(a, b, c)
        found = calibrate_x1.checks_above_lines(calibrate_x1.summarize(a, b, c), scaled=True)
        return [(f["kind"], f["shape"], f["check"], f["count"], f["line"]) for f in found]

    def per_null_001(count: int) -> Any:
        return lambda a, b, c: a.__setitem__((0, slice(0, count), REAL_J), 0.005)

    assert above_after(per_null_001(13)) == []
    assert above_after(per_null_001(14)) == [("independent", "explore", "level", 14, 13)]

    def per_null_005(count: int) -> Any:
        return lambda a, b, c: a.__setitem__((0, slice(0, count), REAL_J), 0.04)

    assert above_after(per_null_005(48)) == []
    assert above_after(per_null_005(49)) == [("independent", "explore", "level", 49, 48)]

    def joint(count: int, combo: int, j: int) -> Any:
        def edit(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> None:
            a[combo, :count, j] = 0.005
            b[combo, :count, j] = 0.005

        return edit

    assert above_after(joint(9, 1, REAL_J)) == []
    assert above_after(joint(10, 1, REAL_J)) == [("independent", "sealed", "joint", 10, 9)]
    assert above_after(joint(15, 3, REAL_J)) == []
    assert above_after(joint(16, 3, REAL_J)) == [("stressed", "sealed", "grossJoint", 16, 15)]

    def no_figure(count: int) -> Any:
        def edit(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> None:
            for arr in (a, b, c):
                arr[2, :count, 3] = np.nan

        return edit

    assert above_after(no_figure(50)) == []
    assert above_after(no_figure(51)) == [("stressed", "explore", "noFigure", 51, 50)]
    # Trial reasons say "scaled".
    a, b, c = _arrays(panels)
    a[0, :14, REAL_J] = 0.005
    found = calibrate_x1.checks_above_lines(calibrate_x1.summarize(a, b, c), scaled=True)
    assert found[0]["reasons"] == ["count above the scaled line"]


def test_a_p_of_5_over_501_counts_at_001_and_6_over_501_does_not() -> None:
    p = np.array([[[5 / 501, 6 / 501, 25 / 501, 26 / 501, np.nan]]])
    assert calibrate_x1.count_at_most(p, 0.01).tolist() == [[1, 0, 0, 0, 0]]
    assert calibrate_x1.count_at_most(p, 0.05).tolist() == [[1, 1, 1, 0, 0]]


def test_the_lines_apply_to_three_thousand_panels_only() -> None:
    pb, ps, st = _arrays(100)
    with pytest.raises(ValueError, match="3000"):
        _failed(pb, ps, st)
    with pytest.raises(ValueError, match="shape"):
        calibrate_x1.summarize(pb[:, :, :5], ps, st)
    with pytest.raises(ValueError, match="shape"):
        calibrate_x1.summarize(pb, ps[:, :50], st)


def test_the_line_arithmetic_with_the_binomial() -> None:
    n = calibrate_x1.REGISTERED_PANELS
    per_level = calibrate_x1.N_LEVEL_CHECKS // len(calibrate_x1.LEVELS)  # 464 checks at each level
    assert per_level == 464
    f01 = binom.sf(calibrate_x1.LINES[0.01], n, 0.01 * 1.5)
    f05 = binom.sf(calibrate_x1.LINES[0.05], n, 0.05 * 1.5)
    # With every true level at 1.5 times nominal, at least one of the 928 per-null checks fails with a chance of about
    # 0.021 (the union bound over both levels, and independent checks as a second reading).
    union = per_level * (f01 + f05)
    independent = 1.0 - (1.0 - f01) ** per_level * (1.0 - f05) ** per_level
    assert union == pytest.approx(0.021, abs=0.003)
    assert independent == pytest.approx(0.021, abs=0.003)
    assert independent <= union
    # A setting whose true level is 3 times nominal fails its 0.01 line with a chance of at least 0.9.
    assert binom.sf(calibrate_x1.LINES[0.01], n, 0.03) >= 0.9
    assert binom.sf(calibrate_x1.LINES[0.05], n, 0.15) >= 0.99
    # A true level at the nominal one rarely fails: no more than one check in a thousand.
    assert binom.sf(calibrate_x1.LINES[0.01], n, 0.01) < 1e-3
    # The joint line: with every joint level at exactly 0.01, at least one of the 116 joint checks fails with a chance
    # of about 0.018, and a joint level of 0.02 fails its line with a chance of about 0.87.
    joint = binom.sf(calibrate_x1.JOINT_LINE, n, 0.01)
    assert 1.0 - (1.0 - joint) ** calibrate_x1.N_JOINT_CHECKS == pytest.approx(0.018, abs=0.003)
    assert binom.sf(calibrate_x1.JOINT_LINE, n, 0.02) == pytest.approx(0.87, abs=0.01)
    # One count lower, the line of 50 would fail with a chance of about 0.03 at an exact null.
    assert 1.0 - (1.0 - binom.sf(calibrate_x1.JOINT_LINE - 1, n, 0.01)) ** calibrate_x1.N_JOINT_CHECKS > 0.025
    assert calibrate_x1.scaled_line(calibrate_x1.JOINT_LINE, n) == calibrate_x1.JOINT_LINE
    # The gross line of 90 for both nulls at 0.01: a true 3% fails with a chance of about 0.47, a true 2% with about
    # 1e-4, and a true 3.5% almost surely.
    gross = calibrate_x1.STRESSED_REAL_JOINT_LINE
    assert binom.sf(gross, n, 0.03) == pytest.approx(0.47, abs=0.01)
    assert 3e-5 < binom.sf(gross, n, 0.02) < 3e-4
    assert binom.sf(gross, n, 0.035) > 0.9
    # The no-figure line: a true 5% of panels without a figure exceeds 300 of 3,000 with a chance near zero.
    assert binom.sf(calibrate_x1.NO_FIGURE_LINE, n, 0.05) < 1e-20


def _write_registered(out: Path, rev: Path, edit: Any | None = None, view_value: float = 0.5) -> None:
    commit = rev.read_text(encoding="utf-8").strip()
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, 3_000)
        views = calibrate_x1.expected_panels(i, 2, 500)
        meta = calibrate_x1._meta("registered", CALIBRATION_SEED, i, 2, 3_000, 500, commit)
        pb, ps, st = _arrays(len(panels))
        if edit is not None and i == 0:
            edit(pb, ps, st)
        shape = (2, len(views), 100)
        calibrate_x1.write_shard(
            out,
            meta,
            panels,
            pb,
            ps,
            st,
            views,
            np.full(shape, view_value),
            np.full(shape, view_value),
            np.zeros(shape, dtype=np.float32),
        )


def _hand_edit(bad: int, joint: int = 0) -> Any:
    def edit(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[0, :bad, 3] = 0.005
        if joint:
            pb[1, :joint, 4] = ps[1, :joint, 4] = 0.005

    return edit


def _on_every_line(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
    """Hand-made counts exactly on each of the five lines, all in shard 0 so that the lines apply to the merged 3,000
    panels and not to a shard's 1,500."""
    pb[0, :74, 3] = 0.005  # a per-null line at 0.01 (independent, explore)
    pb[0, :285, 6] = 0.04  # a per-null line at 0.05
    pb[1, :51, 4] = ps[1, :51, 4] = 0.005  # the joint line (independent, sealed)
    pb[2, :74, PLACEBO_J] = 0.005  # a stressed placebo setting on its line
    pb[3, :90, REAL_J] = ps[3, :90, REAL_J] = 0.005  # the gross joint line (stressed real, sealed)
    st[2, :, REAL_J] = 0.75  # a mean of 0.375 over the merged panels (shard 1 holds zeros), below the bound
    st[3, :, REAL_J] = -0.75
    for array in (pb, ps, st):
        array[2, :300, 9] = np.nan  # the no-figure line


def test_a_registered_merge_of_hand_made_shards_gives_pass_or_fail(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    ok = tmp_path / "ok"
    # Exactly on the lines: 74 panels at the 0.01 level of one null and 51 panels where both nulls reject, all in
    # shard 0, so the lines apply to the merged 3,000 panels and not to a shard's 1,500.
    _write_registered(ok, rev, _hand_edit(74, 51))
    result = calibrate_x1.merge(ok)
    assert result["verdict"] == "PASS"
    assert result["failedChecks"] == []
    md = (ok / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: PASS" in md
    assert "TRIAL" not in md
    assert md.splitlines()[0] == "# SANDBOX, calibration on synthetic data, no market data read, nothing charged"
    assert "928 per-null checks, 116 joint checks, 84 gross joint checks, 168 mean t checks and 400 no figure" in md
    assert "(1,696 in all)" in md
    bad = tmp_path / "bad"
    _write_registered(bad, rev, _hand_edit(75))
    result = calibrate_x1.merge(bad)
    assert result["verdict"] == "FAIL"
    assert len(result["failedChecks"]) == 1
    assert "Verdict: FAIL. 1 of 1,696 checks" in (bad / "calibration.md").read_text(encoding="utf-8")
    joint = tmp_path / "joint"
    _write_registered(joint, rev, _hand_edit(0, 52))
    result = calibrate_x1.merge(joint)
    assert result["verdict"] == "FAIL"
    assert [(f["null"], f["count"], f["line"]) for f in result["failedChecks"]] == [("both nulls", 52, 51)]
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_x1.run_registered(ok, 1, 2, revision_file=rev)
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_x1.merge(ok)


def test_a_registered_merge_on_every_line_passes_and_one_past_each_line_fails(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    on_lines = tmp_path / "on-lines"
    _write_registered(on_lines, rev, _on_every_line)
    result = calibrate_x1.merge(on_lines)
    assert result["failedChecks"] == []
    assert result["verdict"] == "PASS"
    md = (on_lines / "calibration.md").read_text(encoding="utf-8")
    assert md.count("printed, no line") == 2 * 84
    assert "(bound 0.40)" in md and "(line 90)" in md and "| Per-null counts |" in md
    assert "held" in md

    def one_past(name: str, edit: Any) -> dict[str, Any]:
        def both(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
            _on_every_line(pb, ps, st)
            edit(pb, ps, st)

        out = tmp_path / name
        _write_registered(out, rev, both)
        return calibrate_x1.merge(out)

    def level(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[2, 74, PLACEBO_J] = 0.005

    def joint(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[1, 51, 4] = ps[1, 51, 4] = 0.005

    def gross(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[3, 90, REAL_J] = ps[3, 90, REAL_J] = 0.005

    def mean_t(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        st[2, :, REAL_J] = 0.85  # a merged mean of 0.425

    def no_figure(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        for array in (pb, ps, st):
            array[2, 300, 9] = np.nan

    cases = {
        "level": (level, "level", "count above the line", ("stressed", "explore")),
        "joint": (joint, "joint", "count above the line", ("independent", "sealed")),
        "gross": (gross, "grossJoint", "joint above the gross line", ("stressed", "sealed")),
        "mean-t": (mean_t, "meanT", "mean t above the bound", ("stressed", "explore")),
        "no-figure": (no_figure, "noFigure", "no figure above the line", ("stressed", "explore")),
    }
    for name, (edit, check, reason, where) in cases.items():
        result = one_past(name, edit)
        assert result["verdict"] == "FAIL", name
        assert len(result["failedChecks"]) == 1, name
        failure = result["failedChecks"][0]
        assert (failure["check"], failure["reasons"], (failure["kind"], failure["shape"])) == (
            check,
            [reason],
            where,
        )
        text = (tmp_path / name / "calibration.md").read_text(encoding="utf-8")
        assert "Verdict: FAIL. 1 of 1,696 checks" in text
        assert reason in text
        assert (tmp_path / name / "calibration.json").is_file()


def test_the_view_kind_never_enters_the_verdict(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "view"
    # Every panel of the view kind rejects at p = 0.002 in every setting: far above any line, and no effect.
    _write_registered(out, rev, view_value=0.002)
    result = calibrate_x1.merge(out)
    assert result["verdict"] == "PASS"
    assert result["failedChecks"] == []
    view = result["view"]
    assert view["panels"] == 500 and view["note"] == "never part of the verdict"
    first = view["combos"][0]["settings"][0]
    assert first["counts"]["studentized-block-bootstrap"]["0.01"] == 500
    assert view["combos"][1]["settings"][0]["bothNullsAt0.01"] == 500
    md = (out / "calibration.md").read_text(encoding="utf-8")
    assert "## View, no line" in md
    assert md.index("## View, no line") > md.index("## stressed, sealed")
    # failed_checks reads the registered combos only and refuses a summary of the view combos.
    view_summary = calibrate_x1.summarize(
        np.full((2, 3_000, 100), 0.001), np.full((2, 3_000, 100), 0.001), np.zeros((2, 3_000, 100))
    )
    with pytest.raises(ValueError, match="combos"):
        calibrate_x1.failed_checks(view_summary)


def test_a_registered_merge_refuses_another_seed_and_panel_count(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    commit = rev.read_text(encoding="utf-8").strip()
    out = tmp_path / "wrong"
    out.mkdir()
    panels = calibrate_x1.expected_panels(0, 1, 10)
    meta = calibrate_x1._meta("registered", CALIBRATION_SEED, 0, 1, 10, 500, commit)
    pb, ps, st = _arrays(10)
    view = (np.full((2, 10, 100), 0.5), np.full((2, 10, 100), 0.5), np.zeros((2, 10, 100), dtype=np.float32))
    calibrate_x1.write_shard(out, meta, panels, pb, ps, st, panels, *view)
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_x1.merge(out)
    out2 = tmp_path / "wrong-seed"
    out2.mkdir()
    meta = calibrate_x1._meta("registered", 5, 0, 1, 3_000, 500, commit)
    pb, ps, st = _arrays(3_000)
    view_panels = calibrate_x1.expected_panels(0, 1, 500)
    view = (np.full((2, 500, 100), 0.5), np.full((2, 500, 100), 0.5), np.zeros((2, 500, 100), dtype=np.float32))
    calibrate_x1.write_shard(out2, meta, calibrate_x1.expected_panels(0, 1, 3_000), pb, ps, st, view_panels, *view)
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_x1.merge(out2)


# 5b. Provenance, consistency and the writing of the merge


def _tiny_package(root: Path) -> Path:
    (root / "sub").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "a.py").write_text("A = 1\n", encoding="utf-8")
    (root / "sub" / "b.py").write_text("B = 2\n", encoding="utf-8")
    (root / "tests" / "test_a.py").write_text("def test_a(): pass\n", encoding="utf-8")
    (root / "notes.txt").write_text("not code\n", encoding="utf-8")
    return root


def test_code_digest_is_stable_and_follows_the_source_and_the_r4_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = _tiny_package(tmp_path / "pkg")
    monkeypatch.setattr(calibrate_x1, "r4_digest", lambda: "f" * 64)
    base = calibrate_x1.code_digest(pkg)
    assert base == calibrate_x1.code_digest(pkg)
    assert len(base) == 64 and base == base.lower()
    # The scheme: relative path, a zero byte, the bytes, a zero byte, in path order, then the r4 digest.
    hasher = hashlib.sha256()
    for rel, body in (("a.py", b"A = 1\n"), ("sub/b.py", b"B = 2\n")):
        hasher.update(rel.encode() + b"\x00" + body + b"\x00")
    hasher.update(b"f" * 64)
    assert base == hasher.hexdigest()
    # The tests folder and other file types are left out.
    (pkg / "tests" / "test_a.py").write_text("def test_a(): assert True\n", encoding="utf-8")
    (pkg / "notes.txt").write_text("changed\n", encoding="utf-8")
    assert calibrate_x1.code_digest(pkg) == base
    # A change of a source file, a new file, a rename and another r4 digest each move it.
    seen = {base}
    (pkg / "sub" / "b.py").write_text("B = 3\n", encoding="utf-8")
    seen.add(calibrate_x1.code_digest(pkg))
    (pkg / "c.py").write_text("C = 1\n", encoding="utf-8")
    seen.add(calibrate_x1.code_digest(pkg))
    (pkg / "c.py").rename(pkg / "d.py")
    seen.add(calibrate_x1.code_digest(pkg))
    monkeypatch.setattr(calibrate_x1, "r4_digest", lambda: "e" * 64)
    seen.add(calibrate_x1.code_digest(pkg))
    assert len(seen) == 5


def test_the_code_digest_of_the_package_covers_its_sources_and_not_its_tests() -> None:
    package = Path(calibrate_x1.__file__).resolve().parent
    hasher = hashlib.sha256()
    names = []
    for path in sorted(package.rglob("*.py"), key=lambda p: p.relative_to(package).as_posix()):
        rel = path.relative_to(package).as_posix()
        if rel.split("/")[0] == "tests":
            continue
        names.append(rel)
        hasher.update(rel.encode() + b"\x00" + path.read_bytes() + b"\x00")
    hasher.update(calibrate_x1.r4_digest().encode("ascii"))
    assert calibrate_x1.code_digest() == hasher.hexdigest()
    assert "calibrate_x1.py" in names and "book.py" in names and "synth.py" in names
    assert not any(n.startswith("tests/") for n in names)


def test_the_environment_names_the_versions() -> None:
    env = calibrate_x1.environment()
    assert list(env) == ["python", "numpy", "scipy", "pandas", "machine"]
    assert env["numpy"] == np.__version__
    assert all(isinstance(v, str) and v for v in env.values())


def test_the_result_holds_the_code_digest_and_the_environment(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert result["codeDigest"] == calibrate_x1.code_digest()
    assert result["environment"] == calibrate_x1.environment()
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert f"Code digest: {calibrate_x1.code_digest()}" in md
    assert "Environment: python " in md and f"numpy {np.__version__}" in md


def _edit_records(directory: Path, edit: Any, only: int | None = None) -> None:
    for i in range(2):
        if only is not None and i != only:
            continue
        path = directory / f"shard-{i}-of-2.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record), encoding="utf-8")


def _shards_copy(trial_dirs: tuple[Path, Path], tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(trial_dirs[0], target)
    return target


def test_merge_refuses_shards_made_by_other_code(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    other = _shards_copy(trial_dirs, tmp_path, "other-code")
    _edit_records(other, lambda r: r.update(codeDigest="0" * 64))
    with pytest.raises(CalibrationError, match="the code that made the shards is not the code that merges them"):
        calibrate_x1.merge(other)
    assert not (other / "calibration.json").exists() and not (other / "calibration.md").exists()
    mixed = _shards_copy(trial_dirs, tmp_path, "mixed-code")
    _edit_records(mixed, lambda r: r.update(codeDigest="1" * 64), only=1)
    with pytest.raises(CalibrationError, match="shard 1 differs from shard 0 in codeDigest"):
        calibrate_x1.merge(mixed)


def test_merge_refuses_shards_without_the_provenance_keys(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    for key in ("codeDigest", "environment"):
        for only in (None, 1):
            broken = _shards_copy(trial_dirs, tmp_path, f"no-{key}-{only}")
            _edit_records(broken, lambda r, key=key: r.pop(key), only=only)
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                calibrate_x1.merge(broken)
    bad_forms = {
        "codeDigest": ["", "A" * 64, "a" * 63, 5, None],
        "environment": [{}, {"python": "3.12"}, "linux", {**calibrate_x1.environment(), "extra": "x"}, None],
    }
    for key, values in bad_forms.items():
        for n, value in enumerate(values):
            broken = _shards_copy(trial_dirs, tmp_path, f"bad-{key}-{n}")
            _edit_records(broken, lambda r, key=key, value=value: r.update({key: value}))
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                calibrate_x1.merge(broken)


def test_merge_refuses_shards_made_in_different_environments(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    broken = _shards_copy(trial_dirs, tmp_path, "environments")
    _edit_records(broken, lambda r: r.update(environment={**r["environment"], "numpy": "0.0.1"}), only=1)
    with pytest.raises(CalibrationError, match="shard 1 differs from shard 0 in environment"):
        calibrate_x1.merge(broken)


def test_a_directory_refuses_a_shard_of_other_code_or_another_environment(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    for key, value in (("codeDigest", "b" * 64), ("environment", {**calibrate_x1.environment(), "numpy": "0.0.1"})):
        out = tmp_path / f"dir-{key}"
        out.mkdir()
        meta = calibrate_x1._meta("trial", 5, 1, 2, 2, SMOKE_DRAWS, "a" * 40)
        (out / "shard-1-of-2.json").write_text(json.dumps({**meta, key: value}), encoding="utf-8")
        with pytest.raises(CalibrationError, match=f"another {key}"):
            calibrate_x1.run_trial(out, 5, 2, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
        assert not (out / "shard-0-of-2.json").exists()


def _write_trial_pair(
    out: Path, edit: Any | None = None, view_edit: Any | None = None, draws: int = SMOKE_DRAWS, total: int = 4
) -> None:
    """Two hand-made trial shards of `total` panels with honest p values of 0.5 and figures of 0."""
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, total)
        meta = calibrate_x1._meta("trial", 5, i, 2, total, draws, "a" * 40)
        pb, ps, st = (np.full((4, len(panels), 100), v) for v in (0.5, 0.5, 0.0))
        vpb, vps, vst = (np.full((2, len(panels), 100), v) for v in (0.5, 0.5, 0.0))
        if i == 0 and edit is not None:
            edit(pb, ps, st)
        if i == 0 and view_edit is not None:
            view_edit(vpb, vps, vst)
        calibrate_x1.write_shard(out, meta, panels, pb, ps, st, panels, vpb, vps, vst)


def test_honest_hand_made_trial_shards_merge(tmp_path: Path) -> None:
    _write_trial_pair(tmp_path / "honest")
    result = calibrate_x1.merge(tmp_path / "honest")
    assert result["verdict"] == "trial"
    nan_ok = tmp_path / "nan-ok"

    def no_figure(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[1, 1, 3] = ps[1, 1, 3] = st[1, 1, 3] = np.nan
        pb[0, 0, 0] = ps[0, 0, 0] = 1 / (SMOKE_DRAWS + 1)
        pb[0, 0, 1] = ps[0, 0, 1] = 1.0

    _write_trial_pair(nan_ok, no_figure)
    assert calibrate_x1.merge(nan_ok)["verdict"] == "trial"


INCONSISTENT = {
    "finite figure, NaN p_boot": lambda pb, ps, st: pb.__setitem__((1, 1, 3), np.nan),
    "finite figure, NaN p_sign": lambda pb, ps, st: ps.__setitem__((1, 1, 3), np.nan),
    "NaN figure, finite p": lambda pb, ps, st: st.__setitem__((1, 1, 3), np.nan),
    "NaN figure and p_boot, finite p_sign": lambda pb, ps, st: (
        pb.__setitem__((1, 1, 3), np.nan),
        st.__setitem__((1, 1, 3), np.nan),
    ),
    "p_boot of 0": lambda pb, ps, st: pb.__setitem__((1, 1, 3), 0.0),
    "p_sign of 0": lambda pb, ps, st: ps.__setitem__((1, 1, 3), 0.0),
    "p_boot above 1": lambda pb, ps, st: pb.__setitem__((1, 1, 3), 1.5),
    "p_sign above 1": lambda pb, ps, st: ps.__setitem__((1, 1, 3), 1.0000001),
    "p_boot below 1 over draws plus 1": lambda pb, ps, st: pb.__setitem__((1, 1, 3), 0.5 / (SMOKE_DRAWS + 1)),
    "p_sign below 1 over draws plus 1": lambda pb, ps, st: ps.__setitem__((1, 1, 3), 0.009),
    "negative p": lambda pb, ps, st: pb.__setitem__((1, 1, 3), -0.5),
    "infinite p": lambda pb, ps, st: pb.__setitem__((1, 1, 3), np.inf),
    "infinite figure with infinite p": lambda pb, ps, st: (
        pb.__setitem__((1, 1, 3), np.inf),
        ps.__setitem__((1, 1, 3), np.inf),
        st.__setitem__((1, 1, 3), np.inf),
    ),
}


@pytest.mark.parametrize("case", list(INCONSISTENT))
def test_merge_refuses_an_inconsistent_p_or_figure(case: str, tmp_path: Path) -> None:
    out = tmp_path / "bad"
    _write_trial_pair(out, INCONSISTENT[case])
    # Panel index 2 is the second panel of shard 0.
    with pytest.raises(
        CalibrationError,
        match=r"shard-0-of-2\.npz holds an inconsistent p value or figure at combo 1, panel 2, setting 3",
    ):
        calibrate_x1.merge(out)
    assert not (out / "calibration.json").exists() and not (out / "calibration.md").exists()


@pytest.mark.parametrize("case", list(INCONSISTENT))
def test_merge_refuses_an_inconsistent_p_or_figure_in_the_view(case: str, tmp_path: Path) -> None:
    out = tmp_path / "bad-view"
    _write_trial_pair(out, view_edit=INCONSISTENT[case])
    with pytest.raises(
        CalibrationError, match=r"holds an inconsistent p value or figure at view combo 1, panel 2, setting 3"
    ):
        calibrate_x1.merge(out)


def test_an_inconsistent_value_reports_the_first_one_by_combo_panel_setting(tmp_path: Path) -> None:
    def two(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> None:
        pb[2, 0, 5] = 1.5
        pb[1, 1, 9] = 1.5
        pb[1, 1, 7] = 1.5

    out = tmp_path / "first"
    _write_trial_pair(out, two)
    with pytest.raises(CalibrationError, match="combo 1, panel 2, setting 7"):
        calibrate_x1.merge(out)


def test_merge_writes_neither_file_when_either_text_fails(
    trial_dirs: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("cannot serialise")

    class JsonThatFails:
        loads = staticmethod(json.loads)
        dumps = staticmethod(refuse)

    for name, attribute, value in (
        ("markdown", "render_markdown", refuse),
        ("json", "json", JsonThatFails),
    ):
        broken = _shards_copy(trial_dirs, tmp_path, f"write-{name}")
        with monkeypatch.context() as patch:
            patch.setattr(calibrate_x1, attribute, value)
            with pytest.raises(ValueError, match="cannot serialise"):
                calibrate_x1.merge(broken)
        assert not (broken / "calibration.md").exists() and not (broken / "calibration.json").exists()
        assert sorted(p.name for p in broken.iterdir()) == [
            "shard-0-of-2.json",
            "shard-0-of-2.npz",
            "shard-1-of-2.json",
            "shard-1-of-2.npz",
        ]
        assert calibrate_x1.merge(broken)["verdict"] == "trial"
        assert (broken / "calibration.md").is_file() and (broken / "calibration.json").is_file()


def test_only_canonical_shard_names_are_read(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    for name, source in (
        ("shard-00-of-2.json", "shard-0-of-2.json"),
        ("shard-0-of-02.json", "shard-0-of-2.json"),
        ("shard-x-of-2.npz", "shard-0-of-2.npz"),
        ("shard-01-of-2.npz", "shard-1-of-2.npz"),
        ("shard-1-of-0.json", "shard-1-of-2.json"),
    ):
        broken = _shards_copy(trial_dirs, tmp_path, f"name-{name}")
        shutil.copy(broken / source, broken / name)
        with pytest.raises(CalibrationError, match=f"{name} is not a canonical shard file name"):
            calibrate_x1.merge(broken)
        assert not (broken / "calibration.json").exists()
    # A run of one shard refuses the same stray files before any panel.
    rev = _revision(tmp_path)
    out = tmp_path / "stray"
    out.mkdir()
    (out / "shard-00-of-2.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="not a canonical shard file name"):
        calibrate_x1.run_trial(out, 5, 2, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
    for good in ("shard-0-of-1.json", "shard-10-of-12.json", "shard-0-of-10.npz"):
        assert (calibrate_x1.SHARD_RE if good.endswith(".json") else calibrate_x1.SHARD_NPZ_RE).fullmatch(good)


# 5. The bootstrap indices as the command calls them


def test_fast_bootstrap_indices_have_the_law_of_a_stationary_bootstrap() -> None:
    t_len = 1_500
    rng = np.random.default_rng([SMOKE_SEED, 5])
    idx = book.bootstrap_indices_fast(t_len, 2_000, rng, mean_block=calibrate_x1.MEAN_BLOCK)
    assert idx.shape == (2_000, t_len)
    assert idx.dtype == np.int64
    assert idx.min() >= 0
    assert idx.max() < t_len
    continues = idx[:, 1:] == (idx[:, :-1] + 1) % t_len
    runs_per_row = 1 + (~continues).sum(axis=1)
    mean_run = float((t_len / runs_per_row).mean())
    assert 4.8 < mean_run < 5.3
    wrapped = (idx[:, :-1] == t_len - 1) & (idx[:, 1:] == 0)
    assert wrapped.any(), "a run wraps from the last index to 0"
    starts = np.concatenate([idx[:, 0], idx[:, 1:][~continues]])
    bins = np.bincount((starts * 10) // t_len, minlength=10)
    expected = len(starts) / 10
    statistic = float(((bins - expected) ** 2 / expected).sum())
    assert chi2.sf(statistic, 9) > 0.001


def test_the_bootstrap_p_with_these_indices_rejects_near_its_level() -> None:
    rng = np.random.default_rng([SMOKE_SEED, 6])
    length = 669
    indices = book.bootstrap_indices_fast(length, 500, rng, mean_block=calibrate_x1.MEAN_BLOCK)
    series = rng.standard_normal((400, length))
    p = np.array([book.bootstrap_p(x, indices)[0] for x in series])
    share = float((p <= 0.05 + 1e-12).mean())
    assert 0.02 <= share <= 0.09


# 7. Timing


def test_timing_prints_seconds_only(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[tuple[int, int, int, int, int]] = []

    def fake(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        assert not registered
        seen.append((seed, k, s, p, draws))
        nan = np.full(100, np.nan)
        return nan, nan, nan

    monkeypatch.setattr(calibrate_x1, "compute_combo", fake)
    assert calibrate_x1.main(["timing", "--panels", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 8
    assert lines[0] == "timing, panels per kind and shape: 2"
    names = [
        "independent explore",
        "independent sealed",
        "stressed explore",
        "stressed sealed",
        "drifting explore",
        "drifting sealed",
    ]
    import re

    for line, name in zip(lines[1:7], names, strict=True):
        assert re.fullmatch(rf"{name}: \d+\.\d\d s per panel", line)
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d", lines[7])
    assert {s for s, *_ in seen} == {calibrate_x1.TIMING_SEED}
    assert len(seen) == 12
    assert {k for _, k, *_ in seen} == {0, 1, 2}
    assert all(d == 500 for *_, d in seen)
    with pytest.raises(CalibrationError):
        calibrate_x1.timing_lines(0)


def test_timing_projects_three_thousand_panels_of_each_registered_kind_and_500_of_the_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter(float(x) for x in range(1_000))

    def counter() -> float:
        return next(ticks)

    monkeypatch.setattr(calibrate_x1.time, "perf_counter", counter)
    nan = np.full(100, np.nan)
    monkeypatch.setattr(calibrate_x1, "compute_combo", lambda *a, **k: (nan, nan, nan))
    lines = calibrate_x1.timing_lines(1)
    # Each combo takes one tick of the fake clock per panel, so 1.00 s a panel everywhere.
    assert all("1.00 s per panel" in line for line in lines[1:7])
    assert lines[7] == f"projected core-hours of the registered design: {(4 * 3_000 + 2 * 500) / 3600.0:.1f}"


def test_timing_writes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    nan = np.full(100, np.nan)
    monkeypatch.setattr(calibrate_x1, "compute_combo", lambda *a, **k: (nan, nan, nan))
    assert calibrate_x1.main(["timing", "--panels", "1"]) == 0
    assert list(tmp_path.iterdir()) == []
