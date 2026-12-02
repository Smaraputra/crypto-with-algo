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
from scipy.stats import chi2

from sandbox import book, calibrate_x1, synth
from sandbox.calibrate_x1 import CALIBRATION_SEED, CalibrationError

_REAL_COMPUTE = calibrate_x1.compute_combo
SMOKE_PANELS = 6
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
    assert len(settings) == 94
    assert sum(s.weights == "q5" and s.signal != "placebo" for s in settings) == 72
    assert sum(s.weights == "rk" for s in settings) == 6
    assert sum(s.signal == "placebo" for s in settings) == 16
    assert calibrate_x1.N_CHECKS == 2 * 2 * 94 * 2 * 2 == 1_504
    assert len({s.setting_id for s in settings}) == 94
    for s in settings:
        reference = book.Cell("ret" if s.signal == "placebo" else s.signal, s.L, 0, s.direction, s.H, s.U, s.weights, 0)
        assert s.J == book.window_j(reference)
        assert s.cell.S == 0
        assert s.cell.delay == 0
    placebo = [s for s in settings if s.signal == "placebo"]
    assert {(s.L, s.H, s.U, s.direction) for s in placebo} == {
        (L, H, U, d) for L in (1, 180) for H in (1, 28) for U in (30, 100) for d in ("mom", "rev")
    }
    rk = [s for s in settings if s.weights == "rk"]
    assert {(s.signal, s.direction) for s in rk} == {(a, d) for a in ("ret", "res", "high") for d in ("mom", "rev")}
    assert all((s.L, s.H, s.U) == (180, 28, 100) for s in rk)
    q5 = [s for s in settings if s.weights == "q5" and s.signal != "placebo"]
    assert {(s.signal, s.direction, s.L, s.H, s.U) for s in q5} == {
        (a, d, L, H, U)
        for a in ("ret", "res", "high")
        for d in ("mom", "rev")
        for L in (1, 30, 180)
        for H in (1, 28)
        for U in (30, 100)
    }


def test_the_design_is_hashed_with_the_settings() -> None:
    d = calibrate_x1.design()
    assert len(d["settings"]) == 94
    assert d["seed"] == CALIBRATION_SEED == 20_261_203
    assert d["synthHash"] == synth.design_hash()
    assert calibrate_x1.design_hash() == calibrate_x1.design_hash()
    assert calibrate_x1.design_hash(100) != calibrate_x1.design_hash(500)
    assert calibrate_x1.TIMING_SEED == CALIBRATION_SEED + 1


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
    meta = calibrate_x1._meta("registered", CALIBRATION_SEED, 1, 2, 2_000, 500, "a" * 40)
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
    assert meta0["seed"] == SMOKE_SEED
    assert meta0["panels"] == [0, 2, 4]
    assert meta0["commit"] == "a" * 40
    assert meta0["designHash"] == calibrate_x1.design_hash(SMOKE_DRAWS)
    with np.load(shards / "shard-0-of-2.npz") as data:
        assert data["p_boot"].dtype == np.float64
        assert data["p_sign"].dtype == np.float64
        assert data["stat"].dtype == np.float32
        assert data["floor_share"].dtype == np.float32
        assert data["p_boot"].shape == (4, 3, 94)
        assert data["panels"].tolist() == [0, 2, 4]
        finite = np.isfinite(data["p_boot"])
        assert finite.any()
        assert ((data["p_boot"][finite] >= 1 / (SMOKE_DRAWS + 1)) & (data["p_boot"][finite] <= 1.0)).all()
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "trial"
    assert result["mode"] == "trial"
    assert result["checks"] == 1_504
    assert result["panels"] == SMOKE_PANELS
    assert len(result["combos"]) == 4
    assert all(len(c["settings"]) == 94 for c in result["combos"])
    assert [(c["kind"], c["shape"]) for c in result["combos"]] == [
        ("independent", "explore"),
        ("independent", "sealed"),
        ("stressed", "explore"),
        ("stressed", "sealed"),
    ]
    sealed = result["combos"][1]["settings"][0]
    assert "bothNullsAt0.01" in sealed
    assert "bothNullsAt0.01" not in result["combos"][0]["settings"][0]
    assert len(result["pooled"]) == 8
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert md.splitlines()[0] == "# SANDBOX, calibration on synthetic data, no market data read, nothing charged"
    assert "| :--- |" in md


def test_a_trial_merge_recomputes_the_counts_from_the_data_files(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    seen: list[int] = []
    arrays: dict[str, list[np.ndarray]] = {"p_boot": [], "p_sign": [], "stat": []}
    for i in range(2):
        with np.load(shards / f"shard-{i}-of-2.npz") as data:
            seen += data["panels"].tolist()
            for name in arrays:
                arrays[name].append(np.asarray(data[name]))
    assert sorted(seen) == list(range(SMOKE_PANELS))
    # Tally in plain loops, by shard and position.
    shard_of = {p: (p % 2, p // 2) for p in range(SMOKE_PANELS)}
    for c in range(4):
        for j, setting in enumerate(calibrate_x1.SETTINGS):
            row = result["combos"][c]["settings"][j]
            assert row["id"] == setting.setting_id
            tallies = {("boot", 0.01): 0, ("boot", 0.05): 0, ("sign", 0.01): 0, ("sign", 0.05): 0}
            no_figure = 0
            both = 0
            stats = []
            for p in range(SMOKE_PANELS):
                shard, pos = shard_of[p]
                pb = float(arrays["p_boot"][shard][c, pos, j])
                ps = float(arrays["p_sign"][shard][c, pos, j])
                st = float(arrays["stat"][shard][c, pos, j])
                if math.isnan(st):
                    no_figure += 1
                    continue
                stats.append(st)
                for level in (0.01, 0.05):
                    tallies[("boot", level)] += pb <= level + 1e-12
                    tallies[("sign", level)] += ps <= level + 1e-12
                both += (pb <= 0.01 + 1e-12) and (ps <= 0.01 + 1e-12)
            assert row["noFigure"] == no_figure
            boot = row["counts"]["studentized-block-bootstrap"]
            sign = row["counts"]["book-sign-flip"]
            assert (boot["0.01"], boot["0.05"]) == (tallies[("boot", 0.01)], tallies[("boot", 0.05)])
            assert (sign["0.01"], sign["0.05"]) == (tallies[("sign", 0.01)], tallies[("sign", 0.05)])
            if c % 2 == 1:
                assert row["bothNullsAt0.01"] == both
            if stats:
                assert row["statMean"] == pytest.approx(float(np.mean(stats)))
            if len(stats) > 1:
                assert row["statSd"] == pytest.approx(float(np.std(stats, ddof=1)))
    pooled = {(r["kind"], r["shape"], r["null"]): r for r in result["pooled"]}
    for c, (kind, shape) in enumerate([(k, s) for k in synth.KINDS for s in synth.SHAPES]):
        want = sum(r["counts"]["studentized-block-bootstrap"]["0.05"] for r in result["combos"][c]["settings"])
        assert pooled[(kind, shape, "studentized-block-bootstrap")]["count0.05"] == want


def test_trial_files_say_trial_and_never_a_verdict(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    for name in ("calibration.json", "calibration.md"):
        text = (merged / name).read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text
        assert "PASS" not in text
        assert "FAIL" not in text
    assert "failedChecks" not in json.loads((merged / "calibration.json").read_text(encoding="utf-8"))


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
    contents["panels"] = np.array([0, 3, 5], dtype=np.int64)  # panel 0 also sits in shard 0
    npz = broken / "shard-1-of-2.npz"
    with open(npz, "wb") as handle:
        np.savez(handle, **contents)
    record = json.loads((broken / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["panels"] = [0, 3, 5]
    record["npzSha256"] = hashlib.sha256(npz.read_bytes()).hexdigest()
    (broken / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="exactly its panels"):
        calibrate_x1.merge(broken)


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


# 4. The lines, with hand-made p values


def _arrays(panels: int = 2_000) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    shape = (4, panels, 94)
    return (
        np.full(shape, 0.5),
        np.full(shape, 0.5),
        np.zeros(shape, dtype=np.float32),
        np.full(shape, 0.1, dtype=np.float32),
    )


def _failed(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray, floor: np.ndarray) -> list[dict[str, Any]]:
    return calibrate_x1.failed_checks(calibrate_x1.summarize(p_boot, p_sign, stat, floor))


def test_the_lines_at_the_001_level() -> None:
    pb, ps, st, fl = _arrays()
    assert _failed(pb, ps, st, fl) == []
    for null_array in (pb, ps):
        null_array[1, :40, 7] = 0.005
        assert _failed(pb, ps, st, fl) == []
        null_array[1, 40, 7] = 0.005
        failed = _failed(pb, ps, st, fl)
        assert len(failed) == 1
        assert failed[0]["level"] == 0.01
        assert failed[0]["count"] == 41
        assert failed[0]["line"] == 40
        assert (failed[0]["kind"], failed[0]["shape"]) == ("independent", "sealed")
        assert failed[0]["setting"] == calibrate_x1.SETTINGS[7].setting_id
        null_array[1, :, 7] = 0.5


def test_the_lines_at_the_005_level() -> None:
    pb, ps, st, fl = _arrays()
    pb[3, :142, 90] = 0.04
    assert _failed(pb, ps, st, fl) == []
    pb[3, 142, 90] = 0.04
    failed = _failed(pb, ps, st, fl)
    assert len(failed) == 1
    assert (failed[0]["level"], failed[0]["count"], failed[0]["line"]) == (0.05, 143, 142)
    assert failed[0]["null"] == "studentized-block-bootstrap"
    ps[0, :143, 0] = 0.04
    assert [f["null"] for f in _failed(pb, ps, st, fl)] == ["book-sign-flip", "studentized-block-bootstrap"]


def test_both_nulls_are_held_to_both_lines_in_every_setting() -> None:
    pb, ps, st, fl = _arrays()
    pb[:, :41, :] = 0.005
    failed = _failed(pb, ps, st, fl)
    assert len(failed) == 4 * 94
    assert {f["null"] for f in failed} == {"studentized-block-bootstrap"}
    ps[:, :41, :] = 0.005
    assert len(_failed(pb, ps, st, fl)) == 2 * 4 * 94


def test_no_figure_above_twenty_fails_all_four_checks_of_the_setting() -> None:
    pb, ps, st, fl = _arrays()
    for p_array in (pb, ps):
        p_array[2, :20, 5] = np.nan
    st[2, :20, 5] = np.nan
    assert _failed(pb, ps, st, fl) == []
    summary = calibrate_x1.summarize(pb, ps, st, fl)
    assert summary["noFigure"][2, 5] == 20
    for p_array in (pb, ps):
        p_array[2, 20, 5] = np.nan
    st[2, 20, 5] = np.nan
    failed = _failed(pb, ps, st, fl)
    assert len(failed) == 4
    assert {(f["null"], f["level"]) for f in failed} == {
        (n, level) for n in ("studentized-block-bootstrap", "book-sign-flip") for level in (0.01, 0.05)
    }
    assert all(f["noFigure"] == 21 and f["reasons"] == ["noFigure above the line"] for f in failed)
    assert calibrate_x1.summarize(pb, ps, st, fl)["noFigure"][2, 5] == 21


def test_a_p_of_5_over_501_counts_at_001_and_6_over_501_does_not() -> None:
    p = np.array([[[5 / 501, 6 / 501, 25 / 501, 26 / 501, np.nan]]])
    assert calibrate_x1.count_at_most(p, 0.01).tolist() == [[1, 0, 0, 0, 0]]
    assert calibrate_x1.count_at_most(p, 0.05).tolist() == [[1, 1, 1, 0, 0]]


def test_the_lines_apply_to_two_thousand_panels_only() -> None:
    pb, ps, st, fl = _arrays(100)
    with pytest.raises(ValueError, match="2000"):
        _failed(pb, ps, st, fl)
    with pytest.raises(ValueError, match="shape"):
        calibrate_x1.summarize(pb[:, :, :5], ps, st, fl)


def _hand_registered(out: Path, rev: Path, bad: int) -> None:
    commit = rev.read_text(encoding="utf-8").strip()
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, 2_000)
        meta = calibrate_x1._meta("registered", CALIBRATION_SEED, i, 2, 2_000, 500, commit)
        pb, ps, st, fl = _arrays(len(panels))
        if i == 0:
            pb[0, :bad, 3] = 0.005
        calibrate_x1.write_shard(out, meta, panels, pb, ps, st, fl)


def test_a_registered_merge_of_hand_made_shards_gives_pass_or_fail(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    ok = tmp_path / "ok"
    _hand_registered(ok, rev, 40)
    result = calibrate_x1.merge(ok)
    assert result["verdict"] == "PASS"
    assert result["failedChecks"] == []
    md = (ok / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: PASS" in md
    assert "TRIAL" not in md
    assert md.splitlines()[0] == "# SANDBOX, calibration on synthetic data, no market data read, nothing charged"
    bad = tmp_path / "bad"
    _hand_registered(bad, rev, 41)
    result = calibrate_x1.merge(bad)
    assert result["verdict"] == "FAIL"
    assert len(result["failedChecks"]) == 1
    assert "Verdict: FAIL. 1 of 1,504 checks" in (bad / "calibration.md").read_text(encoding="utf-8")
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_x1.run_registered(ok, 1, 2, revision_file=rev)
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_x1.merge(ok)


def test_a_registered_merge_refuses_another_seed_and_panel_count(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    commit = rev.read_text(encoding="utf-8").strip()
    out = tmp_path / "wrong"
    out.mkdir()
    panels = calibrate_x1.expected_panels(0, 1, 10)
    meta = calibrate_x1._meta("registered", CALIBRATION_SEED, 0, 1, 10, 500, commit)
    pb, ps, st, fl = _arrays(10)
    calibrate_x1.write_shard(out, meta, panels, pb, ps, st, fl)
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_x1.merge(out)
    out2 = tmp_path / "wrong-seed"
    out2.mkdir()
    meta = calibrate_x1._meta("registered", 5, 0, 1, 2_000, 500, commit)
    pb, ps, st, fl = _arrays(2_000)
    calibrate_x1.write_shard(out2, meta, calibrate_x1.expected_panels(0, 1, 2_000), pb, ps, st, fl)
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_x1.merge(out2)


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
    assert 19.0 < mean_run < 21.0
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
        nan = np.full(94, np.nan)
        return nan, nan, nan, nan

    monkeypatch.setattr(calibrate_x1, "compute_combo", fake)
    assert calibrate_x1.main(["timing", "--panels", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 6
    assert lines[0] == "timing, panels per kind and shape: 2"
    names = ["independent explore", "independent sealed", "stressed explore", "stressed sealed"]
    import re

    for line, name in zip(lines[1:5], names, strict=True):
        assert re.fullmatch(rf"{name}: \d+\.\d\d s per panel", line)
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d", lines[5])
    assert {s for s, *_ in seen} == {calibrate_x1.TIMING_SEED}
    assert len(seen) == 8
    assert all(d == 500 for *_, d in seen)
    with pytest.raises(CalibrationError):
        calibrate_x1.timing_lines(0)


def test_timing_writes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    nan = np.full(94, np.nan)
    monkeypatch.setattr(calibrate_x1, "compute_combo", lambda *a, **k: (nan, nan, nan, nan))
    assert calibrate_x1.main(["timing", "--panels", "1"]) == 0
    assert list(tmp_path.iterdir()) == []
