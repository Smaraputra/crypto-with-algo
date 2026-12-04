"""Tests for the command of sandbox.calibrate_c1m (Part 2: shards, merge, report, timing), on synthetic data only.

No test here computes anything on the registered seed. An autouse fixture replaces the panel functions with guards that
raise for the registered seed or for `registered=True`, an AST test shows that no call of the registered mode lies
outside a refusal check or a block that replaces both panel functions with fakes (`fake_computation`), and that no
`default_rng` call draws from the registered seed. A test of the registered mode reaches its refusals, or runs with
`compute_combo` and `compute_view` replaced by fakes that return hand-made arrays. The hand-made registered shards
hold p values written in the test, not the output of any panel. The trial runs use the tiny shapes of Part 1's test
file (40 coins, about 400 days) and 30 draws.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import math
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import book, c1m_declaration, calibrate_c1m, calibrate_x1, synth
from sandbox.calibrate_c1m import CALIBRATION_SEED, CalibrationError

_REAL_COMBO = calibrate_c1m.compute_combo
_REAL_INPUTS = calibrate_c1m.synthetic_inputs
_REAL_VIEW = calibrate_c1m.compute_view
_REAL_VIEW_PANEL = calibrate_c1m.view_panel
REGISTERED_LITERAL = 20_261_210
SMOKE_SEED = 31_415
SMOKE_PANELS = 2
SMOKE_DRAWS = 30
N_A, N_B = calibrate_c1m.N_A, calibrate_c1m.N_B

TINY_SHAPES = {
    "explore": {
        "days": 400,
        "judge_from": 0,
        "early_count": 12,
        "early_start_max": 0,
        "late_count": 28,
        "late_lo": 0,
        "late_hi": 400 - 151,
    },
    "sealed": {
        "days": 420,
        "judge_from": 150,
        "early_count": 14,
        "early_start_max": 5,
        "late_count": 26,
        "late_lo": 150,
        "late_hi": 420 - 31,
    },
}


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of the registered design."""


@pytest.fixture(autouse=True)
def _block_the_registered_design(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed == CALIBRATION_SEED)

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a panel of the registered design")
        return _REAL_COMBO(seed, kind_index, shape_index, panel_index, draws, registered=False)

    def inputs(seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached the inputs of the registered design")
        return _REAL_INPUTS(seed, kind_index, shape_index, panel_index, registered=False)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of the registered design")
        return _REAL_VIEW(seed, shape_index, panel_index, draws, registered=False)

    def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of the registered design")
        return _REAL_VIEW_PANEL(seed, shape_index, panel_index, registered=False)

    monkeypatch.setattr(calibrate_c1m, "compute_combo", combo)
    monkeypatch.setattr(calibrate_c1m, "synthetic_inputs", inputs)
    monkeypatch.setattr(calibrate_c1m, "compute_view", view)
    monkeypatch.setattr(calibrate_c1m, "view_panel", view_panel)


@contextlib.contextmanager
def tiny_shapes() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        for name, row in TINY_SHAPES.items():
            patch.setitem(synth.SHAPE_TABLE, name, dict(row))
        yield


@pytest.fixture(autouse=True)
def _tiny_shapes_everywhere() -> Iterator[None]:
    """The design hash covers the shape table, so every test (the merges too) sees the same tiny table that the trial
    shards were made under."""
    with tiny_shapes():
        yield


def _fake_combo_result(seconds: dict[str, float] | None = None) -> calibrate_c1m.ComboResult:
    """Honest hand-made figures: p of 0.5 and a figure of 0 everywhere."""
    return calibrate_c1m.ComboResult(
        a_p_boot=np.full(N_A, 0.5),
        a_p_sign=np.full(N_A, 0.5),
        a_stat=np.zeros(N_A),
        b_p_boot=np.full(N_B, 0.5),
        b_p_sign=np.full(N_B, 0.5),
        b_stat=np.zeros(N_B),
        b_t_funding=np.zeros(N_B),
        b_t_gross=np.zeros(N_B),
        seconds=MappingProxyType(
            seconds or {"inputs": 0.0, "scores": 0.0, "a_books": 0.0, "a_nulls": 0.0, "b_books": 0.0, "b_nulls": 0.0}
        ),
    )


@contextlib.contextmanager
def fake_computation() -> Iterator[list[tuple[Any, ...]]]:
    """Replace `compute_combo` and `compute_view` of the module with fakes that return hand-made arrays and record
    every call. The registered mode is run only inside this block or inside a refusal check."""
    seen: list[tuple[Any, ...]] = []

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        seen.append(("combo", seed, kind_index, shape_index, panel_index, draws, registered))
        return _fake_combo_result()

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        seen.append(("view", seed, shape_index, panel_index, draws, registered))
        return calibrate_c1m.ViewResult(0.5, 0.5, 0.0, 0.0, 0.0)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(calibrate_c1m, "compute_combo", combo)
        patch.setattr(calibrate_c1m, "compute_view", view)
        yield seen


def _revision(tmp_path: Path, name: str = "REVISION", sha: str = "a" * 40) -> Path:
    path = tmp_path / name
    path.write_text(sha + "\n", encoding="utf-8")
    return path


def _a(signal: str, direction: str = "mom", L: int = 1, H: int = 1, U: int = 100, weights: str = "q5", delay: int = 0):
    for j, s in enumerate(calibrate_c1m.SETTINGS_A):
        if (s.signal, s.direction, s.L, s.H, s.U, s.weights, s.delay) == (signal, direction, L, H, U, weights, delay):
            return j
    raise KeyError(signal)


def _b(signal: str, funding_kind: int, direction: str = "mom", L: int = 1, H: int = 1, U: int = 30):
    for j, s in enumerate(calibrate_c1m.SETTINGS_B):
        if (s.signal, s.funding_kind, s.direction, s.L, s.H, s.U) == (signal, funding_kind, direction, L, H, U):
            return j
    raise KeyError(signal)


LEVEL_A = _a("doi")
LEVEL_A2 = _a("basis", L=30, H=28)
OIPX_A = _a("oipx")
PLACEBO_A = _a("placebo", U=30)
NO_FIGURE_A = 9
PLACEBO_B0 = _b("placebo", 0)
PLACEBO_B1 = _b("placebo", 1)
FDELTA_B0 = _b("fdelta", 0, L=30)
FDELTA_B1 = _b("fdelta", 1, L=7, U=100)


# 1. The guard of the registered seed


def test_the_guard_of_this_file_stops_a_registered_panel() -> None:
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_combo(CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_combo(5, 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.synthetic_inputs(CALIBRATION_SEED, 0, 0, 0)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.synthetic_inputs(5, 0, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_view(CALIBRATION_SEED, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_view(5, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.view_panel(CALIBRATION_SEED, 0, 0)


def test_the_real_functions_refuse_the_registered_seed_before_any_draw() -> None:
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_INPUTS(CALIBRATION_SEED, 0, 0, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW_PANEL(CALIBRATION_SEED, 0, 0)


def _with_blocks(tree: ast.AST, names: set[str]) -> set[int]:
    """The ids of every node inside a `with` block whose context call is named in `names` (a `pytest.raises`, or a
    function of this file)."""
    inside: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call = item.context_expr
            if not isinstance(call, ast.Call):
                continue
            name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
            if name in names:
                inside.update(id(inner) for stmt in node.body for inner in ast.walk(stmt))
    return inside


def test_no_test_in_this_file_calls_the_registered_mode_with_a_real_run() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    allowed = _with_blocks(tree, {"raises", "fake_computation"})
    registered_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            kw.arg == "registered" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            for kw in node.keywords
        )
    ]
    assert len(registered_calls) >= 3
    for call in registered_calls:
        assert id(call) in allowed, f"line {call.lineno} uses the registered mode outside a refusal check"
    runs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_registered"
    ]
    assert len(runs) >= 8
    for call in runs:
        assert id(call) in allowed, f"line {call.lineno} calls run_registered outside a refusal check or fakes"
        assert any(kw.arg == "revision_file" for kw in call.keywords)
    rng_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "default_rng")
            or (isinstance(node.func, ast.Name) and node.func.id == "default_rng")
        )
    ]
    for call in rng_calls:
        for part in ast.walk(call):
            named = (isinstance(part, ast.Name) and part.id == "CALIBRATION_SEED") or (
                isinstance(part, ast.Attribute) and part.attr == "CALIBRATION_SEED"
            )
            literal = isinstance(part, ast.Constant) and part.value == REGISTERED_LITERAL
            assert not named and not literal, f"line {call.lineno} draws from the registered seed"
    # `fake_computation` replaces both panel functions, and the module-level guard fixture wraps all four.
    fake = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "fake_computation")
    patched = {
        node.args[1].value
        for node in ast.walk(fake)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "setattr"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
    }
    assert patched == {"compute_combo", "compute_view"}


# 2. The registered mode: no options, refusals before any panel, the seed it passes


def test_registered_mode_has_no_seed_and_no_panel_option() -> None:
    import inspect

    params = inspect.signature(calibrate_c1m.run_registered).parameters
    assert set(params) == {"out", "shard_index", "shard_count", "revision_file"}
    for extra in (["--seed", "5"], ["--panels", "3"], ["--draws", "10"], ["--revision-file", "/nonexistent"]):
        code = calibrate_c1m.main(
            ["run", "--mode", "registered", "--out", "/nonexistent-never-created", "--shard", "0/1", *extra]
        )
        assert code == 2
    assert not Path("/nonexistent-never-created").exists()


def test_registered_mode_needs_a_shard_spec(capsys: pytest.CaptureFixture[str]) -> None:
    assert calibrate_c1m.main(["run", "--mode", "registered", "--out", "/nonexistent-never-created"]) == 2
    assert "--shard" in capsys.readouterr().err
    for bad in ("0", "2/2", "a/b", "-1/3"):
        with pytest.raises(CalibrationError):
            calibrate_c1m.parse_shard_spec(bad)
    assert calibrate_c1m.parse_shard_spec("1/4") == (1, 4)
    assert calibrate_c1m.parse_shard_spec is calibrate_x1.parse_shard_spec
    with pytest.raises(CalibrationError, match="--shard needs"):
        calibrate_c1m.run_registered("/nonexistent-never-created", 2, 2, revision_file="/nonexistent")


def test_registered_mode_refuses_before_any_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "shard-0-of-2.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-0-of-2.json").unlink()
    (out / "shard-0-of-2.npz").write_bytes(b"x")
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-0-of-2.npz").unlink()
    (out / "calibration.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
    (out / "calibration.json").unlink()
    (out / "calibration.md").write_text("x", encoding="utf-8")
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
    (out / "calibration.md").unlink()
    meta = calibrate_c1m._meta("registered", CALIBRATION_SEED, 1, 2, 3_000, 500, "a" * 40)
    cases = {
        "of": ("shard-1-of-3.json", {"of": 3}),
        "commit": ("shard-1-of-2.json", {"commit": "b" * 40}),
        "designHash": ("shard-1-of-2.json", {"designHash": "0" * 64}),
        "mode": ("shard-1-of-2.json", {"mode": "trial"}),
        "codeDigest": ("shard-1-of-2.json", {"codeDigest": "b" * 64}),
        "fileSha256": ("shard-1-of-2.json", {"fileSha256": {**meta["fileSha256"], "book.py": "0" * 64}}),
        "environment": ("shard-1-of-2.json", {"environment": {**meta["environment"], "numpy": "0.0.1"}}),
        "study": ("shard-1-of-2.json", {"study": "x1-calibration"}),
    }
    for name, patch in cases.values():
        (out / name).write_text(json.dumps({**meta, **patch}), encoding="utf-8")
        with pytest.raises(CalibrationError, match="another run"):
            calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
        (out / name).unlink()
    # The same directory with a matching shard passes the checks and reaches the first panel (blocked by the guard).
    (out / "shard-1-of-2.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.run_registered(out, 0, 2, revision_file=rev)
    (out / "shard-1-of-2.json").unlink()
    assert sorted(p.name for p in out.iterdir()) == []


def test_registered_mode_reaches_its_first_panel_only_after_the_checks(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "fresh"
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.run_registered(out, 0, 4, revision_file=rev)
    assert list(out.iterdir()) == []


def test_registered_mode_names_a_missing_revision(tmp_path: Path) -> None:
    with pytest.raises(calibrate_c1m.RunnerError, match="not named"):
        calibrate_c1m.run_registered(tmp_path / "x", 0, 1, revision_file=tmp_path / "missing")
    (tmp_path / "bad").write_text("not a sha", encoding="utf-8")
    with pytest.raises(calibrate_c1m.RunnerError, match="not named"):
        calibrate_c1m.run_trial(tmp_path / "y", 5, 1, revision_file=tmp_path / "bad")
    assert not (tmp_path / "x").exists() and not (tmp_path / "y").exists()


def test_the_registered_mode_passes_the_registered_seed_and_nothing_else(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "registered"
    with fake_computation() as seen:
        path = calibrate_c1m.run_registered(out, 3, 200, revision_file=rev)
    panels = calibrate_x1.expected_panels(3, 200, 3_000)
    views = calibrate_x1.expected_panels(3, 200, 500)
    assert panels == list(range(3, 3_000, 200)) and views == [3, 203, 403]
    combo_calls = [c for c in seen if c[0] == "combo"]
    view_calls = [c for c in seen if c[0] == "view"]
    assert len(combo_calls) == 4 * len(panels) and len(view_calls) == 2 * len(views)
    assert {c[1] for c in seen} == {CALIBRATION_SEED}
    assert {c[-1] for c in seen} == {True}
    assert {c[5] for c in combo_calls} == {500} and {c[4] for c in view_calls} == {500}
    assert sorted({(c[2], c[3], c[4]) for c in combo_calls}) == sorted(
        (k, s, p) for k, s in calibrate_c1m.combos() for p in panels
    )
    assert sorted({(c[2], c[3]) for c in view_calls}) == sorted((s, p) for s in (0, 1) for p in views)
    meta = json.loads(path.read_text(encoding="utf-8"))
    assert (meta["mode"], meta["seed"], meta["panelsTotal"], meta["draws"], meta["shard"], meta["of"]) == (
        "registered",
        CALIBRATION_SEED,
        3_000,
        500,
        3,
        200,
    )
    assert meta["viewPanelsTotal"] == 500 and meta["panels"] == panels and meta["viewPanels"] == views
    assert meta["designHash"] == calibrate_c1m.design_hash(500) and meta["commit"] == "a" * 40
    assert meta["banner"] == calibrate_c1m.BANNER and meta["study"] == "c1m-calibration"
    assert "TRIAL" not in json.dumps(meta)
    # A second run of the same shard, or of any shard once a result exists, is refused.
    with fake_computation() as again, pytest.raises(CalibrationError, match="already exists"):
        calibrate_c1m.run_registered(out, 3, 200, revision_file=rev)
    assert again == []


def test_the_registered_run_refuses_a_seed_other_than_the_registered_one(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="registered seed only"):
        calibrate_c1m._run_shard(tmp_path / "other", "registered", 5, 3_000, 500, 0, 1, rev)
    assert not (tmp_path / "other").exists()


def test_trial_mode_refuses_every_reserved_seed_before_any_file_or_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    for n, seed in enumerate(calibrate_c1m.RESERVED_SEEDS):
        with pytest.raises(CalibrationError, match="never uses"):
            calibrate_c1m.run_trial(tmp_path / f"t{n}", seed, 1, revision_file=rev)
        code = calibrate_c1m.main(
            [
                "run",
                "--mode",
                "trial",
                "--seed",
                str(seed),
                "--panels",
                "1",
                "--out",
                str(tmp_path / f"u{n}"),
                "--revision-file",
                str(rev),
            ]
        )
        assert code == 2
        assert not (tmp_path / f"t{n}").exists() and not (tmp_path / f"u{n}").exists()
    assert (
        CALIBRATION_SEED in calibrate_c1m.RESERVED_SEEDS and calibrate_c1m.TIMING_SEED in calibrate_c1m.RESERVED_SEEDS
    )
    for bad in ({"panels": 0}, {"draws": 0}):
        with pytest.raises(CalibrationError, match="positive"):
            calibrate_c1m.run_trial(tmp_path / "p", 5, **{"panels": 1, **bad}, revision_file=rev)
    for spec in ((1, 1), (-1, 2), (0, 0)):
        with pytest.raises(CalibrationError, match="--shard needs"):
            calibrate_c1m.run_trial(tmp_path / "p", 5, 1, *spec, revision_file=rev)
    assert not (tmp_path / "p").exists()
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(CALIBRATION_SEED, 0, 0, 0, 10)


def test_a_trial_passes_its_own_seed_and_never_the_registered_flag(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with fake_computation() as seen:
        calibrate_c1m.run_trial(tmp_path / "t", SMOKE_SEED, 3, 1, 2, draws=77, revision_file=rev)
    assert {c[1] for c in seen} == {SMOKE_SEED} and {c[-1] for c in seen} == {False}
    assert {c[5] for c in seen if c[0] == "combo"} == {77}
    assert sorted({c[4] for c in seen if c[0] == "combo"}) == [1]
    assert sorted({c[3] for c in seen if c[0] == "view"}) == [1]


# 3. A trial of 2 panels in 2 shards, merged (also the smoke run of the whole path)


@pytest.fixture(scope="module")
def trial_dirs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path]]:
    base = tmp_path_factory.mktemp("trial")
    rev = _revision(base)
    shards = base / "shards"
    with tiny_shapes():
        for i in range(2):
            calibrate_c1m.run_trial(shards, SMOKE_SEED, SMOKE_PANELS, i, 2, draws=SMOKE_DRAWS, revision_file=rev)
    merged = base / "merged"
    shutil.copytree(shards, merged)
    with tiny_shapes():
        calibrate_c1m.merge(merged)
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
    assert meta0["mode"] == "trial" and meta0["format"] == 1 and meta0["study"] == "c1m-calibration"
    assert meta0["seed"] == SMOKE_SEED and meta0["panels"] == [0] and meta0["viewPanels"] == [0]
    assert meta0["viewPanelsTotal"] == SMOKE_PANELS and meta0["commit"] == "a" * 40
    assert meta0["designHash"] == calibrate_c1m.design_hash(SMOKE_DRAWS)
    assert meta0["codeDigest"] == calibrate_c1m.code_digest() == calibrate_x1.code_digest()
    assert meta0["fileSha256"] == calibrate_c1m.file_hashes()
    assert meta0["environment"] == calibrate_c1m.environment()
    assert sorted(meta0["environment"]) == ["machine", "numpy", "pandas", "python", "scipy"]
    assert (meta0["settingsA"], meta0["settingsB"]) == (112, 80)
    assert "TRIAL" in meta0["banner"]
    with np.load(shards / "shard-0-of-2.npz") as data:
        names = sorted(data.files)
        assert names == sorted(
            [
                "panels",
                "view_panels",
                *calibrate_c1m.ARRAYS_A,
                *calibrate_c1m.ARRAYS_B,
                *calibrate_c1m.ARRAYS_VIEW,
            ]
        )
        assert not any("second" in n for n in names)
        assert data["panels"].tolist() == [0] and data["view_panels"].tolist() == [0]
        for name in sorted(set(names) - {"panels", "view_panels"}):
            expected = np.float32 if name in calibrate_c1m.FLOAT32_ARRAYS else np.float64
            assert data[name].dtype == expected, name
        assert data["a_p_boot"].shape == data["a_p_sign"].shape == data["a_stat"].shape == (4, 1, 112)
        for name in calibrate_c1m.ARRAYS_B:
            assert data[name].shape == (4, 1, 80)
        for name in calibrate_c1m.ARRAYS_VIEW:
            assert data[name].shape == (2, 1, 1)
        finite = np.isfinite(data["a_p_boot"])
        assert finite.sum() > 300
        low = 1 / (SMOKE_DRAWS + 1)
        assert ((data["a_p_boot"][finite] >= low) & (data["a_p_boot"][finite] <= 1.0)).all()
        assert np.isfinite(data["b_t_funding"]).any() and np.isfinite(data["b_t_gross"]).any()
        assert np.isfinite(data["view_stat"]).all()
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "trial" and result["mode"] == "trial" and result["study"] == "c1m-calibration"
    assert result["checksA"] == {
        "level": 1_696,
        "joint": 212,
        "grossJoint": 12,
        "meanT": 24,
        "noFigure": 448,
        "all": 2_392,
    }
    assert result["checksB"] == {"level": 512, "joint": 64, "all": 576} and result["allChecks"] == 2_968
    assert result["lines"] == {
        "0.01": 74,
        "0.05": 285,
        "joint": 51,
        "grossJoint": 90,
        "meanT": 0.40,
        "noFigure": 300,
    }
    assert result["panels"] == SMOKE_PANELS and result["viewPanels"] == SMOKE_PANELS
    assert result["fileSha256"] == calibrate_c1m.file_hashes()
    assert sorted(result["fileSha256"]) == sorted(calibrate_c1m.HASHED_FILES)  # the JSON is written with sorted keys
    assert result["designHash"] == meta0["designHash"] and result["design"]["draws"] == SMOKE_DRAWS
    parts = (("partA", 112), ("partB", 80))
    for part, width in parts:
        combos = result[part]["combos"]
        assert [(c["kind"], c["shape"]) for c in combos] == [
            ("independent", "explore"),
            ("independent", "sealed"),
            ("stressed", "explore"),
            ("stressed", "sealed"),
        ]
        assert all(len(c["settings"]) == width for c in combos)
    scopes_a = [[r["scope"] for r in c["settings"]] for c in result["partA"]["combos"]]
    assert scopes_a[0] == scopes_a[1] == ["level"] * 112
    assert (
        scopes_a[2]
        == scopes_a[3]
        == ["gross" if "oipx" in r["id"] else "level" for r in result["partA"]["combos"][2]["settings"]]
    )
    assert scopes_a[2].count("gross") == 12
    scopes_b = [[r["scope"] for r in c["settings"]] for c in result["partB"]["combos"]]
    assert all(s == ["level"] * 32 + [None] * 48 for s in scopes_b)
    assert "bothNullsAt0.01" in result["partA"]["combos"][1]["settings"][0]
    assert "bothNullsAt0.01" not in result["partA"]["combos"][0]["settings"][0]
    assert len(result["partA"]["pooled"]) == 4 * 2 + 2
    assert [(r["shape"]) for r in result["view"]["combos"]] == ["explore", "sealed"]
    assert result["scaledLines"] == {"0.01": 1, "0.05": 1, "joint": 1, "grossJoint": 1, "noFigure": 1}
    assert [e["shape"] for e in result["delistingLean"]] == ["explore", "sealed"]
    assert all(len(e["settings"]) == 12 for e in result["delistingLean"])
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert (
        md.splitlines()[0]
        == "# SANDBOX, calibration of study C1m on synthetic data, no market data read, nothing charged"
    )
    assert "| :--- |" in md and "## View, no line" in md and "## Part A" in md and "## Part B" in md
    assert "## Size of the delisting lean" in md and "## Checks by family" in md
    assert calibrate_c1m.DELISTING_SENTENCE in md
    assert "the placebo settings of C1m" in md and "x1-" in md
    assert md.count("printed, no line") == 2 * 12 + 4 * 48
    assert f"(bound {calibrate_c1m.MEAN_T_BOUND:.2f})" in md and "(line 1)" in md
    assert f"Code digest: {calibrate_c1m.code_digest()}" in md and f"Design hash: {meta0['designHash']}" in md
    for name in calibrate_c1m.HASHED_FILES:
        assert f"| {name} | {calibrate_c1m.file_hashes()[name]} |" in md


def _tally(
    arrays: dict[str, list[np.ndarray]], names: tuple[str, ...], c: int, j: int
) -> tuple[dict[tuple[str, float], int], int, int, list[float]]:
    """Counts of one setting of one combo from the shard arrays, in plain loops over the two panels."""
    tallies = {("boot", 0.01): 0, ("boot", 0.05): 0, ("sign", 0.01): 0, ("sign", 0.05): 0}
    no_figure = both = 0
    stats: list[float] = []
    for p in range(SMOKE_PANELS):
        shard, pos = p % 2, p // 2
        pb, ps, st = (float(arrays[n][shard][c, pos, j]) for n in names[:3])
        if math.isnan(st):
            no_figure += 1
            continue
        stats.append(st)
        for level in (0.01, 0.05):
            tallies[("boot", level)] += pb <= level + 1e-12
            tallies[("sign", level)] += ps <= level + 1e-12
        both += (pb <= 0.01 + 1e-12) and (ps <= 0.01 + 1e-12)
    return tallies, no_figure, both, stats


def _t_mean(arrays: dict[str, list[np.ndarray]], names: tuple[str, ...], c: int, j: int, t_name: str):
    values = []
    for p in range(SMOKE_PANELS):
        shard, pos = p % 2, p // 2
        stat, t = float(arrays[names[2]][shard][c, pos, j]), float(arrays[t_name][shard][c, pos, j])
        if math.isfinite(stat) and math.isfinite(t):
            values.append(t)
    return values


def test_a_trial_merge_recomputes_the_counts_from_the_data_files(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    every = (*calibrate_c1m.ARRAYS_A, *calibrate_c1m.ARRAYS_B, *calibrate_c1m.ARRAYS_VIEW)
    arrays: dict[str, list[np.ndarray]] = {name: [] for name in every}
    seen: list[int] = []
    for i in range(2):
        with np.load(shards / f"shard-{i}-of-2.npz") as data:
            seen += data["panels"].tolist()
            for name in arrays:
                arrays[name].append(np.asarray(data[name]))
    assert sorted(seen) == list(range(SMOKE_PANELS))
    groups = [
        (result["partA"]["combos"], calibrate_c1m.ARRAYS_A, calibrate_c1m.SETTINGS_A, False),
        (result["partB"]["combos"], calibrate_c1m.ARRAYS_B, calibrate_c1m.SETTINGS_B, True),
    ]
    for rows, names, settings, with_t in groups:
        for c in range(4):
            for j, setting in enumerate(settings):
                row = rows[c]["settings"][j]
                assert row["id"] == setting.setting_id
                tallies, no_figure, both, stats = _tally(arrays, names, c, j)
                assert row["noFigure"] == no_figure and row["panelsWithFigure"] == SMOKE_PANELS - no_figure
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
                if with_t:
                    for key, t_name in (("tFunding", "b_t_funding"), ("tGross", "b_t_gross")):
                        values = _t_mean(arrays, names, c, j, t_name)
                        assert row[f"{key}N"] == len(values)
                        if values:
                            assert row[f"{key}Mean"] == pytest.approx(float(np.mean(values)))
                        else:
                            assert row[f"{key}Mean"] is None
    for s, row in enumerate(result["view"]["combos"]):
        tallies, no_figure, both, stats = _tally(arrays, calibrate_c1m.ARRAYS_VIEW, s, 0)
        assert row["noFigure"] == no_figure and row["bothNullsAt0.01"] == both
        assert row["counts"]["studentized-block-bootstrap"]["0.05"] == tallies[("boot", 0.05)]
        assert row["statMean"] == pytest.approx(float(np.mean(stats)))
        for key, t_name in (("tFunding", "view_t_funding"), ("tGross", "view_t_gross")):
            values = _t_mean(arrays, calibrate_c1m.ARRAYS_VIEW, s, 0, t_name)
            assert row[f"{key}N"] == len(values) and row[f"{key}Mean"] == pytest.approx(float(np.mean(values)))
    pooled = {(r["kind"], r["shape"], r["null"]): r for r in result["partA"]["pooled"]}
    for c, (kind, shape) in enumerate([(k, s) for k in synth.KINDS for s in synth.SHAPES]):
        want = sum(r["counts"]["studentized-block-bootstrap"]["0.05"] for r in result["partA"]["combos"][c]["settings"])
        assert pooled[(kind, shape, "studentized-block-bootstrap")]["count0.05"] == want
    # The lean: the 12 oipx settings of the stressed kind per shape, and the mean over the six `mom` settings only (each
    # `rev` setting is the mirror of its `mom` setting, so a mean over all twelve is zero by construction).
    for entry, c in zip(result["delistingLean"], (2, 3), strict=True):
        gross_rows = [r for r in result["partA"]["combos"][c]["settings"] if r["scope"] == "gross"]
        mom_means = [r["statMean"] for r in gross_rows if "-mom-" in r["id"] and r["statMean"] is not None]
        rev_means = [r["statMean"] for r in gross_rows if "-rev-" in r["id"] and r["statMean"] is not None]
        assert len(gross_rows) == 12 and len(mom_means) == 6 and len(rev_means) == 6
        assert [r["statMean"] for r in entry["settings"]] == [r["statMean"] for r in gross_rows]
        assert "meanOverSettings" not in entry
        assert entry["meanOverMomSettings"] == pytest.approx(float(np.mean(mom_means)))
        assert sorted(rev_means) == pytest.approx(sorted(-m for m in mom_means))
        assert abs(entry["meanOverMomSettings"]) > 1e-9, "the figure of the trial is not the zero of the old mean"


def _md_rows(md: str, section: str, heading: str | None, first_cell: str) -> list[list[str]]:
    """The cells of every table row of `calibration.md` whose first cell is `first_cell`, inside the `## section` and
    (when given) under the `### heading` that last opened."""
    rows: list[list[str]] = []
    current_section = current_heading = ""
    for line in md.splitlines():
        if line.startswith("## "):
            current_section, current_heading = line[3:], ""
        elif line.startswith("### "):
            current_heading = line[4:]
        elif line.startswith("|") and current_section == section and heading in (None, current_heading):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells[0] == first_cell:
                rows.append(cells)
    return rows


def _f3(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def _f3_n(mean: float | None, n: int) -> str:
    return f"{_f3(mean)} (n {n})"


def _counts(row: dict[str, Any]) -> list[str]:
    boot = row["counts"]["studentized-block-bootstrap"]
    sign = row["counts"]["book-sign-flip"]
    return [
        str(row["panelsWithFigure"]),
        *(str(boot[k]) for k in ("0.01", "0.05")),
        *(str(sign[k]) for k in ("0.01", "0.05")),
    ]


def _differing(rows: list[dict[str, Any]], *keys: str) -> dict[str, Any]:
    """The first row whose named figures all exist and print differently, so a mix-up of two columns shows."""
    for row in rows:
        values = [row[k] for k in keys]
        if all(v is not None for v in values) and len({_f3(v) for v in values}) == len(values):
            return row
    raise AssertionError(f"no row has distinct printed figures for {keys}")


def test_the_figures_printed_in_calibration_md_are_those_of_calibration_json(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    # Part A, a sealed combo (independent, sealed): a level-checked row.
    combo = result["partA"]["combos"][1]
    assert (combo["kind"], combo["shape"]) == ("independent", "sealed")
    row = _differing([r for r in combo["settings"] if r["scope"] == "level"], "statMean", "statSd")
    cells = _md_rows(md, "Part A", "independent, sealed", row["id"])
    assert len(cells) == 1
    assert cells[0] == [
        row["id"],
        *_counts(row),
        _f3(row["statMean"]),
        _f3(row["statSd"]),
        str(row["bothNullsAt0.01"]),
        "held",
    ]
    # Part A, a gross-checked row of the stressed sealed combo (bound and line printed beside the figures).
    combo = result["partA"]["combos"][3]
    row = _differing([r for r in combo["settings"] if r["scope"] == "gross"], "statMean", "statSd")
    cells = _md_rows(md, "Part A", "stressed, sealed", row["id"])
    assert len(cells) == 1
    assert cells[0] == [
        row["id"],
        *_counts(row),
        f"{_f3(row['statMean'])} (bound 0.40)",
        _f3(row["statSd"]),
        f"{row['bothNullsAt0.01']} (line 1)",
        "printed, no line",
    ]
    # Part B, a level-checked row and a printed row of the stressed sealed combo.
    combo = result["partB"]["combos"][3]
    assert (combo["kind"], combo["shape"]) == ("stressed", "sealed")
    for scope, last in (("level", "held"), (None, "printed, no line")):
        row = _differing(
            [r for r in combo["settings"] if r["scope"] == scope], "statMean", "tFundingMean", "tGrossMean"
        )
        cells = _md_rows(md, "Part B", "stressed, sealed", row["id"])
        assert len(cells) == 1
        assert cells[0] == [
            row["id"],
            *_counts(row),
            _f3(row["statMean"]),
            _f3_n(row["tFundingMean"], row["tFundingN"]),
            _f3_n(row["tGrossMean"], row["tGrossN"]),
            str(row["bothNullsAt0.01"]),
            last,
        ]
    # Part B in an explore combo has no "Both at 0.01" column.
    combo = result["partB"]["combos"][0]
    row = _differing([r for r in combo["settings"] if r["scope"] == "level"], "statMean", "tFundingMean", "tGrossMean")
    cells = _md_rows(md, "Part B", "independent, explore", row["id"])
    assert len(cells) == 1 and len(cells[0]) == 10
    assert cells[0][6:9] == [
        _f3(row["statMean"]),
        _f3_n(row["tFundingMean"], row["tFundingN"]),
        _f3_n(row["tGrossMean"], row["tGrossN"]),
    ]
    # The view, one row per shape.
    for row in result["view"]["combos"]:
        assert len({_f3(row["statMean"]), _f3(row["statSd"]), _f3(row["tFundingMean"]), _f3(row["tGrossMean"])}) == 4
        cells = _md_rows(md, calibrate_c1m.VIEW_TITLE, None, row["shape"])
        assert len(cells) == 1
        assert cells[0] == [
            row["shape"],
            *_counts(row),
            str(row["bothNullsAt0.01"]),
            _f3(row["statMean"]),
            _f3_n(row["tFundingMean"], row["tFundingN"]),
            _f3_n(row["tGrossMean"], row["tGrossN"]),
        ]
    # The delisting lean: a setting row and the mean over the six `mom` settings.
    for entry in result["delistingLean"]:
        first = entry["settings"][0]
        assert _md_rows(md, "Size of the delisting lean", None, entry["shape"])[0] == [
            entry["shape"],
            first["id"],
            _f3(first["statMean"]),
        ]
        mean_row = [
            r for r in _md_rows(md, "Size of the delisting lean", None, entry["shape"]) if r[1].startswith("mean over")
        ]
        assert mean_row == [
            [
                entry["shape"],
                "mean over the six `mom` settings (each `rev` setting is its mirror, with minus the same figure)",
                _f3(entry["meanOverMomSettings"]),
            ]
        ]
    assert "mean over the settings" not in md


def test_the_report_words_name_their_figures_and_their_lines(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert (
        "Source files that made the shards (sha256 read from disk at the start of each shard and again at the merge):"
    ) in md
    assert "at the commit of the run" not in md
    view = md.split(f"## {calibrate_c1m.VIEW_TITLE}")[1].split("## Size of the delisting lean")[0]
    assert "| t mean | t of minus funding | t gross |" in view and "| t funding |" not in view
    sentence = " ".join(view.split())
    assert (
        "The t of minus funding column is the mean t of minus the tested funding series and the t gross column the "
        "mean t of the tested gross series, each over the panels with a figure and a finite value, with the number of "
        "those "
        "panels in brackets, as in Part B."
    ) in sentence
    # A trial names the scaled lines (1 at 0.01, 1 at 0.05, 1 joint) above each level-checked table of Part B.
    part_b = md.split("## Part B")[1].split(f"## {calibrate_c1m.VIEW_TITLE}")[0]
    explore = "The rows are held to 1 at 0.01 and 1 at 0.05, per null (lines scaled to 2 panels, a trial)."
    sealed = (
        "The rows are held to 1 at 0.01 and 1 at 0.05, per null, and to 1 for both nulls at 0.01 in the sealed shape "
        "(lines scaled to 2 panels, a trial)."
    )
    assert part_b.count(explore) == 2 and part_b.count(sealed) == 2
    assert part_b.count("The rows are held to") == 4


def test_trial_files_say_trial_and_never_a_verdict(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    for name in ("calibration.json", "calibration.md"):
        text = (merged / name).read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text
        assert "PASS" not in text and "FAIL" not in text
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert "failedChecks" not in result
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: none, this is a trial." in md and "Checks above the scaled line:" in md
    reasons_of = {
        "level": "count above the scaled line",
        "joint": "count above the scaled line",
        "grossJoint": "joint above the scaled gross line",
        "meanT": "mean t above the bound",
        "noFigure": "no figure above the scaled line",
    }
    for entry in result["aboveScaledLine"]:
        assert entry["reasons"] == [reasons_of[entry["check"]]] and entry["part"] in ("A", "B")
        if entry["check"] == "meanT":
            assert entry["count"] is None or abs(entry["count"]) > entry["line"]
        else:
            assert entry["count"] > entry["line"] and entry["line"] == 1
    keys = [
        (e["part"], e["kind"], e["shape"], e["setting"], e["check"], e["null"], e["level"])
        for e in result["aboveScaledLine"]
    ]
    assert len(keys) == len(set(keys))


def test_the_seconds_of_a_panel_are_never_in_a_data_file(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    for path in (*shards.glob("*.json"), merged / "calibration.json"):
        assert "seconds" not in path.read_text(encoding="utf-8")
    with np.load(shards / "shard-1-of-2.npz") as data:
        assert not any("sec" in n for n in data.files)
    first = _fake_combo_result(
        {"inputs": 1.5, "scores": 2.5, "a_books": 3.5, "a_nulls": 4.5, "b_books": 5.5, "b_nulls": 6.5}
    )
    second = _fake_combo_result(
        {"inputs": 9.0, "scores": 9.0, "a_books": 9.0, "a_nulls": 9.0, "b_books": 9.0, "b_nulls": 9.0}
    )
    arrays = {name: getattr(first, name) for name in (*calibrate_c1m.ARRAYS_A, *calibrate_c1m.ARRAYS_B)}
    assert all(np.array_equal(arrays[n], getattr(second, n)) for n in arrays)
    assert dict(first.seconds) != dict(second.seconds)


def test_merge_refuses_a_missing_shard(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "missing"
    shutil.copytree(shards, broken)
    (broken / "shard-1-of-2.json").unlink()
    with pytest.raises(CalibrationError, match="missing shards"):
        calibrate_c1m.merge(broken)
    assert not (broken / "calibration.json").exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CalibrationError, match="no shard"):
        calibrate_c1m.merge(empty)


def test_merge_refuses_a_duplicated_panel(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "duplicate"
    shutil.copytree(shards, broken)
    with np.load(broken / "shard-1-of-2.npz") as data:
        contents = {name: np.asarray(data[name]) for name in data.files}
    contents["panels"] = np.array([0], dtype=np.int64)
    npz = broken / "shard-1-of-2.npz"
    with open(npz, "wb") as handle:
        np.savez(handle, **contents)
    record = json.loads((broken / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["panels"] = [0]
    record["npzSha256"] = hashlib.sha256(npz.read_bytes()).hexdigest()
    (broken / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="exactly its panels"):
        calibrate_c1m.merge(broken)
    # A view panel listed twice is refused in the same way.
    other = tmp_path / "duplicate-view"
    shutil.copytree(shards, other)
    with np.load(other / "shard-1-of-2.npz") as data:
        contents = {name: np.asarray(data[name]) for name in data.files}
    contents["view_panels"] = np.array([0], dtype=np.int64)
    npz = other / "shard-1-of-2.npz"
    with open(npz, "wb") as handle:
        np.savez(handle, **contents)
    record = json.loads((other / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["viewPanels"] = [0]
    record["npzSha256"] = hashlib.sha256(npz.read_bytes()).hexdigest()
    (other / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="exactly its view panels"):
        calibrate_c1m.merge(other)


def test_merge_refuses_shards_of_another_format(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    old = tmp_path / "format-0"
    shutil.copytree(shards, old)
    for i in range(2):
        record = json.loads((old / f"shard-{i}-of-2.json").read_text(encoding="utf-8"))
        record["format"] = 2
        (old / f"shard-{i}-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="format 2"):
        calibrate_c1m.merge(old)
    assert not (old / "calibration.json").exists()
    mixed = tmp_path / "mixed"
    shutil.copytree(shards, mixed)
    record = json.loads((mixed / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["format"] = 2
    (mixed / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="format 2"):
        calibrate_c1m.merge(mixed)


def test_merge_refuses_changed_data_another_commit_and_an_overwrite(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, merged = trial_dirs
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_c1m.merge(merged)
    (tmp_path / "md-only").mkdir()
    shutil.copytree(shards, tmp_path / "md-only", dirs_exist_ok=True)
    (tmp_path / "md-only" / "calibration.md").write_text("x", encoding="utf-8")
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_c1m.merge(tmp_path / "md-only")
    tampered = tmp_path / "tampered"
    shutil.copytree(shards, tampered)
    with open(tampered / "shard-0-of-2.npz", "ab") as handle:
        handle.write(b"x")
    with pytest.raises(CalibrationError, match="does not match its record"):
        calibrate_c1m.merge(tampered)
    other = tmp_path / "other-commit"
    shutil.copytree(shards, other)
    record = json.loads((other / "shard-1-of-2.json").read_text(encoding="utf-8"))
    record["commit"] = "b" * 40
    (other / "shard-1-of-2.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(CalibrationError, match="differs from shard 0 in commit"):
        calibrate_c1m.merge(other)
    other_n = tmp_path / "other-n"
    shutil.copytree(shards, other_n)
    shutil.copy(other_n / "shard-1-of-2.json", other_n / "shard-1-of-3.json")
    with pytest.raises(CalibrationError, match="different n|names another shard"):
        calibrate_c1m.merge(other_n)
    for key, value, message in (
        ("designHash", "0" * 64, "design hash of the shards"),
        ("study", "x1-calibration", "another study"),
    ):
        edited = tmp_path / f"edit-{key}"
        shutil.copytree(shards, edited)
        _edit_records(edited, lambda r, key=key, value=value: r.update({key: value}))
        with pytest.raises(CalibrationError, match=message):
            calibrate_c1m.merge(edited)


def test_a_trial_directory_refuses_a_second_run_of_the_same_shard(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, _ = trial_dirs
    rev = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_c1m.run_trial(shards, SMOKE_SEED, SMOKE_PANELS, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
    with pytest.raises(CalibrationError, match="another run"):
        calibrate_c1m.run_trial(shards, SMOKE_SEED + 1, SMOKE_PANELS, 0, 3, draws=SMOKE_DRAWS, revision_file=rev)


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
    with tiny_shapes():
        assert calibrate_c1m.main(args) == 0
    assert calibrate_c1m.main(["merge", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "shard written:" in printed and "verdict trial" in printed
    assert (out / "calibration.json").is_file() and (out / "calibration.md").is_file()
    assert calibrate_c1m.main(["merge", "--out", str(out)]) == 2
    assert calibrate_c1m.main(["run", "--mode", "trial", "--out", str(tmp_path / "none")]) == 2
    assert not (tmp_path / "none").exists()


@contextlib.contextmanager
def _encoding_computation() -> Iterator[None]:
    """Fakes whose figures encode their arguments: Part A's `stat` is 100 k + 10 s + panel / 1000, Part B's `stat` the
    same plus 1000, its t funding plus 2000 and its t gross plus 3000, the view's `stat` 10 s + panel / 1000 and its t
    funding and t gross that plus 2000 and 3000. Every p value is 0.5."""

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        code = 100.0 * kind_index + 10.0 * shape_index + panel_index / 1000.0
        return calibrate_c1m.ComboResult(
            a_p_boot=np.full(N_A, 0.5),
            a_p_sign=np.full(N_A, 0.5),
            a_stat=np.full(N_A, code),
            b_p_boot=np.full(N_B, 0.5),
            b_p_sign=np.full(N_B, 0.5),
            b_stat=np.full(N_B, 1000.0 + code),
            b_t_funding=np.full(N_B, 2000.0 + code),
            b_t_gross=np.full(N_B, 3000.0 + code),
            seconds=MappingProxyType(
                dict.fromkeys(("inputs", "scores", "a_books", "a_nulls", "b_books", "b_nulls"), 0.0)
            ),
        )

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        code = 10.0 * shape_index + panel_index / 1000.0
        return calibrate_c1m.ViewResult(0.5, 0.5, code, 2000.0 + code, 3000.0 + code)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(calibrate_c1m, "compute_combo", combo)
        patch.setattr(calibrate_c1m, "compute_view", view)
        yield


def test_a_shard_stores_each_panel_under_its_combo_its_panel_row_and_its_view_shape(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    total, count = 7, 2
    with _encoding_computation():
        for i in range(count):
            calibrate_c1m.run_trial(tmp_path / "enc", 4711, total, i, count, draws=SMOKE_DRAWS, revision_file=rev)
    f32 = np.float32
    grid = calibrate_c1m.combos()
    assert len(grid) == 4 and len({calibrate_c1m.combo_index(k, s) for k, s in grid}) == 4
    for i in range(count):
        panels = calibrate_x1.expected_panels(i, count, total)
        views = calibrate_x1.expected_panels(i, count, calibrate_x1.view_total(total))
        assert len(panels) >= 3 and len(views) >= 3
        with np.load(tmp_path / "enc" / f"shard-{i}-of-{count}.npz") as data:
            assert data["panels"].tolist() == panels and data["view_panels"].tolist() == views
            for c, (k, s) in enumerate(grid):
                assert calibrate_c1m.combo_index(k, s) == c
                for a, panel in enumerate(panels):
                    code = 100.0 * k + 10.0 * s + panel / 1000.0
                    for name, offset in (
                        ("a_stat", 0.0),
                        ("b_stat", 1000.0),
                        ("b_t_funding", 2000.0),
                        ("b_t_gross", 3000.0),
                    ):
                        width = N_A if name == "a_stat" else N_B
                        assert data[name][c, a, :].tolist() == [float(f32(offset + code))] * width, (name, c, a)
                    assert data["a_p_boot"][c, a, :].tolist() == [0.5] * N_A
                    assert data["b_p_sign"][c, a, :].tolist() == [0.5] * N_B
            for s in range(2):
                for a, panel in enumerate(views):
                    code = 10.0 * s + panel / 1000.0
                    for name, offset in (("view_stat", 0.0), ("view_t_funding", 2000.0), ("view_t_gross", 3000.0)):
                        assert data[name][s, a, 0] == f32(offset + code), (name, s, a)
                    assert data["view_p_boot"][s, a, 0] == 0.5


# 4. Hand-made shards: consistency, refusals, the verdict


def _honest_arrays(n_panels: int, n_views: int) -> dict[str, np.ndarray]:
    """Honest hand-made arrays: p of 0.5 and a figure of 0 everywhere, t figures of 0."""
    out: dict[str, np.ndarray] = {}
    for name in (*calibrate_c1m.ARRAYS_A, *calibrate_c1m.ARRAYS_B, *calibrate_c1m.ARRAYS_VIEW):
        shape = calibrate_c1m._array_shape(name, n_panels, n_views)
        is_p = name.endswith(("p_boot", "p_sign"))
        out[name] = np.full(shape, 0.5 if is_p else 0.0)
    return out


def _write_pair(
    out: Path, edit: Any | None = None, *, total: int = 4, draws: int = SMOKE_DRAWS, mode: str = "trial", seed: int = 5
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, total)
        views = calibrate_x1.expected_panels(i, 2, calibrate_x1.view_total(total))
        meta = calibrate_c1m._meta(mode, seed, i, 2, total, draws, "a" * 40)
        arrays = _honest_arrays(len(panels), len(views))
        if edit is not None and i == 0:
            edit(arrays)
        calibrate_c1m.write_shard(out, meta, panels, views, arrays)


def _edit_records(directory: Path, edit: Any, only: int | None = None) -> None:
    for i in range(2):
        if only is not None and i != only:
            continue
        path = directory / f"shard-{i}-of-2.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record), encoding="utf-8")


def test_honest_hand_made_trial_shards_merge(tmp_path: Path) -> None:
    _write_pair(tmp_path / "honest")
    assert calibrate_c1m.merge(tmp_path / "honest")["verdict"] == "trial"

    def edge(arrays: dict[str, np.ndarray]) -> None:
        low = 1 / (SMOKE_DRAWS + 1)
        arrays["a_p_boot"][0, 0, 0] = arrays["a_p_sign"][0, 0, 0] = low
        arrays["a_p_boot"][0, 0, 1] = arrays["a_p_sign"][0, 0, 1] = 1.0
        for name in ("a_p_boot", "a_p_sign", "a_stat"):
            arrays[name][1, 1, 40] = np.nan
        # A t value that is NaN where the figure is finite is allowed (a constant tested funding series).
        arrays["b_t_funding"][2, 0, 40] = np.nan
        arrays["b_t_gross"][2, 0, 41] = np.nan
        arrays["view_t_funding"][0, 0, 0] = np.nan

    _write_pair(tmp_path / "edge", edge)
    result = calibrate_c1m.merge(tmp_path / "edge")
    assert result["verdict"] == "trial"
    row = result["partB"]["combos"][2]["settings"][40]
    assert row["tFundingN"] == 3 and row["tGrossN"] == 4
    assert result["partB"]["combos"][2]["settings"][41]["tGrossN"] == 3
    assert result["view"]["combos"][0]["tFundingN"] == 3 and result["view"]["combos"][0]["tGrossN"] == 4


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
PART_NAMES = {
    "A": ("a_p_boot", "a_p_sign", "a_stat"),
    "B": ("b_p_boot", "b_p_sign", "b_stat"),
    "view": ("view_p_boot", "view_p_sign", "view_stat"),
}


@pytest.mark.parametrize("part", list(PART_NAMES))
@pytest.mark.parametrize("case", list(INCONSISTENT))
def test_merge_refuses_an_inconsistent_p_or_figure(case: str, part: str, tmp_path: Path) -> None:
    out = tmp_path / "bad"
    names = PART_NAMES[part]

    def edit(arrays: dict[str, np.ndarray]) -> None:
        if part == "view":
            # The view has one setting and two combos: the same case at combo 1, panel 2, setting 0.
            INCONSISTENT[case](*(_Cell(arrays[n]) for n in names))
        else:
            INCONSISTENT[case](*(arrays[n] for n in names))

    _write_pair(out, edit)
    where = "view combo 1, panel 2, setting 0" if part == "view" else "combo 1, panel 2, setting 3"
    with pytest.raises(
        CalibrationError, match=rf"shard-0-of-2\.npz holds an inconsistent p value or figure at {where}"
    ):
        calibrate_c1m.merge(out)
    assert not (out / "calibration.json").exists() and not (out / "calibration.md").exists()


class _Cell:
    """A view of an array that maps the index (1, 1, 3) of `INCONSISTENT` to (1, 1, 0) of the view arrays."""

    def __init__(self, array: np.ndarray) -> None:
        self.array = array

    def __setitem__(self, index: tuple[int, int, int], value: float) -> None:
        assert index == (1, 1, 3)
        self.array[1, 1, 0] = value


def test_an_inconsistent_value_reports_the_first_one_by_combo_panel_setting(tmp_path: Path) -> None:
    def two(arrays: dict[str, np.ndarray]) -> None:
        arrays["a_p_boot"][2, 0, 5] = 1.5
        arrays["a_p_boot"][1, 1, 9] = 1.5
        arrays["a_p_boot"][1, 1, 7] = 1.5

    out = tmp_path / "first"
    _write_pair(out, two)
    with pytest.raises(CalibrationError, match="combo 1, panel 2, setting 7"):
        calibrate_c1m.merge(out)


T_CASES = {
    "infinite t_funding": ("b_t_funding", np.inf, False),
    "negative infinite t_gross": ("b_t_gross", -np.inf, False),
    "finite t_funding where the figure is missing": ("b_t_funding", 1.0, True),
    "finite t_gross where the figure is missing": ("b_t_gross", 0.0, True),
    "infinite view t_funding": ("view_t_funding", np.inf, False),
    "finite view t_gross where the figure is missing": ("view_t_gross", 0.0, True),
}


@pytest.mark.parametrize("case", list(T_CASES))
def test_merge_refuses_an_infinite_or_stray_t_funding_or_t_gross(case: str, tmp_path: Path) -> None:
    name, value, missing = T_CASES[case]
    view = name.startswith("view_")
    index = (1, 1, 0) if view else (1, 1, 40)

    def edit(arrays: dict[str, np.ndarray]) -> None:
        if missing:
            prefix = "view_" if view else "b_"
            for n in ("p_boot", "p_sign", "stat", "t_funding", "t_gross"):
                if prefix + n in arrays:
                    arrays[prefix + n][index] = np.nan
        arrays[name][index] = value

    out = tmp_path / "bad"
    _write_pair(out, edit)
    kind = "view combo 1" if view else "combo 1"
    with pytest.raises(
        CalibrationError,
        match=(
            rf"holds a {name} that is infinite or finite where the figure is missing at {kind}, "
            rf"panel 2, setting {index[2]}"
        ),
    ):
        calibrate_c1m.merge(out)
    assert not (out / "calibration.json").exists()


def test_merge_refuses_a_part_b_placebo_figure_that_disagrees_with_part_a(tmp_path: Path) -> None:
    pair = dict(calibrate_c1m.PLACEBO_PAIRS)
    jb = 3
    ja = pair[jb]
    assert calibrate_c1m.SETTINGS_B[jb].is_placebo and calibrate_c1m.SETTINGS_A[ja].is_placebo

    def b_only(arrays: dict[str, np.ndarray]) -> None:
        for n in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
            arrays[n][1, 1, jb] = np.nan

    def a_only(arrays: dict[str, np.ndarray]) -> None:
        for n in ("a_p_boot", "a_p_sign", "a_stat"):
            arrays[n][1, 1, ja] = np.nan

    siblings = [b for b, a in calibrate_c1m.PLACEBO_PAIRS if a == ja]
    assert len(siblings) == 2 and jb in siblings

    def both(arrays: dict[str, np.ndarray]) -> None:
        for sibling in siblings:  # the two funding kinds of one placebo setting share its Part A setting
            for n in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
                arrays[n][1, 1, sibling] = np.nan
        a_only(arrays)

    for edit, label in ((b_only, "b-only"), (a_only, "a-only")):
        out = tmp_path / label
        _write_pair(out, edit)
        with pytest.raises(CalibrationError, match=r"disagrees with Part A's at combo 1, panel 2, setting \d+"):
            calibrate_c1m.merge(out)
    out = tmp_path / "both"
    _write_pair(out, both)
    assert calibrate_c1m.merge(out)["verdict"] == "trial"

    # A printed fdelta setting of Part B may have no figure with nothing in Part A to agree with.
    def printed(arrays: dict[str, np.ndarray]) -> None:
        for n in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
            arrays[n][1, 1, 40] = np.nan

    _write_pair(tmp_path / "printed", printed)
    assert calibrate_c1m.merge(tmp_path / "printed")["verdict"] == "trial"
    assert len(calibrate_c1m.PLACEBO_PAIRS) == 32
    for jb2, ja2 in calibrate_c1m.PLACEBO_PAIRS:
        sb, sa = calibrate_c1m.SETTINGS_B[jb2], calibrate_c1m.SETTINGS_A[ja2]
        assert (sb.direction, sb.L, sb.H, sb.U) == (sa.direction, sa.L, sa.H, sa.U)


def _write_registered(out: Path, rev: Path, edit: Any | None = None, view_value: float = 0.5) -> None:
    commit = rev.read_text(encoding="utf-8").strip()
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, 3_000)
        views = calibrate_x1.expected_panels(i, 2, 500)
        meta = calibrate_c1m._meta("registered", CALIBRATION_SEED, i, 2, 3_000, 500, commit)
        arrays = _honest_arrays(len(panels), len(views))
        arrays["view_p_boot"][:] = arrays["view_p_sign"][:] = view_value
        if edit is not None and i == 0:
            edit(arrays)
        calibrate_c1m.write_shard(out, meta, panels, views, arrays)


def _joint(arrays: dict[str, np.ndarray], part: str, c: int, j: int, n: int) -> None:
    p = "a" if part == "A" else "b"
    arrays[f"{p}_p_boot"][c, :n, j] = 0.005
    arrays[f"{p}_p_sign"][c, :n, j] = 0.005


def _on_every_line(arrays: dict[str, np.ndarray]) -> None:
    """Hand-made counts exactly on each line of both parts, all in shard 0 so that the lines apply to the merged 3,000
    panels and not to a shard's 1,500."""
    arrays["a_p_boot"][0, :74, LEVEL_A] = 0.005  # per null at 0.01 (independent, explore)
    arrays["a_p_sign"][0, :74, LEVEL_A] = 0.005
    arrays["a_p_boot"][0, :285, LEVEL_A2] = 0.04  # per null at 0.05
    _joint(arrays, "A", 1, LEVEL_A, 51)  # the joint line (independent, sealed)
    arrays["a_p_boot"][2, :74, PLACEBO_A] = 0.005  # a stressed placebo setting
    _joint(arrays, "A", 3, OIPX_A, 90)  # the gross joint line (stressed oipx, sealed)
    arrays["a_stat"][2, :, OIPX_A] = 0.75  # a merged mean of 0.375 (shard 1 holds zeros), under the bound
    arrays["a_stat"][3, :, OIPX_A] = -0.75
    for name in ("a_p_boot", "a_p_sign", "a_stat"):
        arrays[name][2, :300, NO_FIGURE_A] = np.nan  # the no-figure line
    arrays["b_p_boot"][2, :74, PLACEBO_B0] = 0.005  # Part B per null at 0.01 (stressed, explore)
    arrays["b_p_sign"][1, :285, PLACEBO_B1] = 0.04  # Part B per null at 0.05
    _joint(arrays, "B", 3, PLACEBO_B0, 51)  # Part B joint line (stressed, sealed)
    arrays["b_p_boot"][0, :74, PLACEBO_B1] = 0.005


ONE_PAST = {
    "A level": (lambda a: a["a_p_boot"].__setitem__((0, 74, LEVEL_A), 0.005), "A", "level", ("independent", "explore")),
    "A level 0.05": (
        lambda a: a["a_p_boot"].__setitem__((0, 285, LEVEL_A2), 0.04),
        "A",
        "level",
        ("independent", "explore"),
    ),
    "A joint": (lambda a: _joint(a, "A", 1, LEVEL_A, 52), "A", "joint", ("independent", "sealed")),
    "A gross joint": (lambda a: _joint(a, "A", 3, OIPX_A, 91), "A", "grossJoint", ("stressed", "sealed")),
    "A mean t": (
        lambda a: a["a_stat"].__setitem__((2, slice(None), OIPX_A), 0.85),
        "A",
        "meanT",
        ("stressed", "explore"),
    ),
    "A no figure": (
        lambda a: [a[n].__setitem__((2, 300, NO_FIGURE_A), np.nan) for n in ("a_p_boot", "a_p_sign", "a_stat")],
        "A",
        "noFigure",
        ("stressed", "explore"),
    ),
    "B level": (lambda a: a["b_p_boot"].__setitem__((2, 74, PLACEBO_B0), 0.005), "B", "level", ("stressed", "explore")),
    "B level 0.05": (
        lambda a: a["b_p_sign"].__setitem__((1, 285, PLACEBO_B1), 0.04),
        "B",
        "level",
        ("independent", "sealed"),
    ),
    "B joint": (lambda a: _joint(a, "B", 3, PLACEBO_B0, 52), "B", "joint", ("stressed", "sealed")),
}


def test_a_registered_merge_on_every_line_passes_and_one_past_each_line_fails(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    on_lines = tmp_path / "on-lines"
    _write_registered(on_lines, rev, _on_every_line)
    result = calibrate_c1m.merge(on_lines)
    assert result["failedChecks"] == [] and result["verdict"] == "PASS"
    md = (on_lines / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: PASS. All 2,968 checks keep their lines" in md and "TRIAL" not in md
    assert (
        md.splitlines()[0]
        == "# SANDBOX, calibration of study C1m on synthetic data, no market data read, nothing charged"
    )
    assert "(bound 0.40)" in md and "(line 90)" in md and "| Per-null counts |" in md and "held" in md
    part_b = md.split("## Part B")[1].split("## View")[0]
    assert part_b.count("The rows are held to 74 at 0.01 and 285 at 0.05, per null (the registered lines).") == 2
    assert (
        part_b.count(
            "The rows are held to 74 at 0.01 and 285 at 0.05, per null, and to 51 for both nulls at 0.01 in the "
            "sealed shape (the registered lines)."
        )
        == 2
    )
    assert "scaled" not in part_b and "t of minus funding" in md
    assert md.count("printed, no line") == 2 * 12 + 4 * 48
    stored = json.loads((on_lines / "calibration.json").read_text(encoding="utf-8"))
    assert stored["verdict"] == "PASS" and stored["failedChecks"] == []
    assert stored["fileSha256"] == calibrate_c1m.file_hashes() and stored["mode"] == "registered"
    for name, (edit, part, check, where) in ONE_PAST.items():

        def both(arrays: dict[str, np.ndarray], edit: Any = edit) -> None:
            _on_every_line(arrays)
            edit(arrays)

        out = tmp_path / name.replace(" ", "-")
        _write_registered(out, rev, both)
        result = calibrate_c1m.merge(out)
        assert result["verdict"] == "FAIL", name
        assert len(result["failedChecks"]) == 1, name
        failure = result["failedChecks"][0]
        assert (failure["part"], failure["check"], (failure["kind"], failure["shape"])) == (part, check, where), name
        text = (out / "calibration.md").read_text(encoding="utf-8")
        assert "Verdict: FAIL. 1 of 2,968 checks fail their lines." in text
        assert f"| {part} | {failure['kind']} | {failure['shape']} |" in text
        assert (out / "calibration.json").is_file()


def test_the_printed_settings_and_the_view_never_move_the_verdict(tmp_path: Path) -> None:
    rev = _revision(tmp_path)

    def printed(arrays: dict[str, np.ndarray]) -> None:
        for j in range(32, 80):
            arrays["b_p_boot"][:, :, j] = 0.005
            arrays["b_p_sign"][:, :, j] = 0.005
            arrays["b_stat"][:, :, j] = 9.0
            arrays["b_t_funding"][:, :, j] = 9.0
            arrays["b_t_gross"][:, :, j] = -9.0
        for name in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
            for j in (FDELTA_B0, FDELTA_B1):
                arrays[name][:, :40, j] = np.nan

    out = tmp_path / "printed"
    _write_registered(out, rev, printed, view_value=0.002)
    result = calibrate_c1m.merge(out)
    assert result["verdict"] == "PASS" and result["failedChecks"] == []
    view = result["view"]
    assert view["panels"] == 500 and view["note"] == "never part of the verdict"
    assert view["combos"][0]["counts"]["studentized-block-bootstrap"]["0.01"] == 500
    assert view["combos"][1]["bothNullsAt0.01"] == 500
    md = (out / "calibration.md").read_text(encoding="utf-8")
    assert md.index("## View, no line") > md.index("## Part B")
    # Shard 0 holds 9 and -9 (1,500 panels), shard 1 holds 0, so a printed setting averages 4.5 over 3,000 panels.
    row = result["partB"]["combos"][0]["settings"][41]
    assert (
        row["scope"] is None and row["tFundingMean"] == pytest.approx(4.5) and row["tGrossMean"] == pytest.approx(-4.5)
    )
    assert (row["tFundingN"], row["tGrossN"]) == (3_000, 3_000)
    nan_row = result["partB"]["combos"][0]["settings"][FDELTA_B0]
    assert nan_row["panelsWithFigure"] == 3_000 - 40 and nan_row["tFundingN"] == 3_000 - 40
    assert nan_row["tFundingMean"] == pytest.approx(9.0 * 1_460 / 2_960)
    with pytest.raises(ValueError, match="combos"):
        calibrate_c1m.failed_checks(
            calibrate_c1m.summarize(
                np.full((2, 3_000, 1), 0.001), np.full((2, 3_000, 1), 0.001), np.zeros((2, 3_000, 1))
            ),
            calibrate_c1m.summarize(*(np.zeros((4, 3_000, 80)) for _ in range(3))),
        )


def test_the_printed_means_of_t_funding_and_t_gross_exclude_nan_and_say_how_many_panels() -> None:
    stat = np.zeros((2, 5, 3))
    stat[0, 4, 0] = np.nan
    values = np.array([1.0, 2.0, np.nan, 3.0, 100.0])
    t = np.broadcast_to(values[None, :, None], (2, 5, 3)).copy()
    t[1, :, 1] = np.nan
    mean, n = calibrate_c1m.mean_over_panels_with_a_figure(stat, t)
    assert mean[0, 0] == pytest.approx(2.0) and n[0, 0] == 3  # panel 2 has a NaN t, panel 4 has no figure
    assert mean[1, 0] == pytest.approx((1 + 2 + 3 + 100) / 4) and n[1, 0] == 4
    assert math.isnan(mean[1, 1]) and n[1, 1] == 0


def test_a_registered_merge_refuses_another_seed_and_panel_count(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    commit = rev.read_text(encoding="utf-8").strip()
    out = tmp_path / "wrong"
    out.mkdir()
    panels = calibrate_x1.expected_panels(0, 1, 10)
    meta = calibrate_c1m._meta("registered", CALIBRATION_SEED, 0, 1, 10, 500, commit)
    calibrate_c1m.write_shard(out, meta, panels, panels, _honest_arrays(10, 10))
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_c1m.merge(out)
    out2 = tmp_path / "wrong-seed"
    out2.mkdir()
    meta = calibrate_c1m._meta("registered", 5, 0, 1, 3_000, 500, commit)
    calibrate_c1m.write_shard(
        out2,
        meta,
        calibrate_x1.expected_panels(0, 1, 3_000),
        calibrate_x1.expected_panels(0, 1, 500),
        _honest_arrays(3_000, 500),
    )
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        calibrate_c1m.merge(out2)
    # A trial that carries a reserved seed is refused as well.
    out3 = tmp_path / "trial-reserved"
    meta = calibrate_c1m._meta("trial", calibrate_c1m.TIMING_SEED, 0, 1, 2, SMOKE_DRAWS, commit)
    out3.mkdir()
    calibrate_c1m.write_shard(out3, meta, [0, 1], [0, 1], _honest_arrays(2, 2))
    with pytest.raises(CalibrationError, match="timing seed"):
        calibrate_c1m.merge(out3)


def test_the_view_has_the_registered_number_of_panels_per_shape_split_over_the_shards() -> None:
    assert calibrate_x1.view_total(3_000) == calibrate_c1m.VIEW_PANELS == 500
    assert calibrate_x1.view_total(20) == 20
    seen = sorted(p for i in range(7) for p in calibrate_x1.expected_panels(i, 7, 500))
    assert seen == list(range(500))


# 5. Provenance: the code digest, the eight files, the environment


def _copy_package(target: Path) -> Path:
    package = Path(calibrate_c1m.__file__).resolve().parent
    shutil.copytree(package, target, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"))
    return target


def test_the_code_digest_covers_the_package_and_follows_the_five_sources_it_names(tmp_path: Path) -> None:
    assert calibrate_c1m.code_digest is calibrate_x1.code_digest
    package = Path(calibrate_c1m.__file__).resolve().parent
    hasher = hashlib.sha256()
    names = []
    for path in sorted(package.rglob("*.py"), key=lambda p: p.relative_to(package).as_posix()):
        rel = path.relative_to(package).as_posix()
        if rel.split("/")[0] == "tests":
            continue
        names.append(rel)
        hasher.update(rel.encode() + b"\x00" + path.read_bytes() + b"\x00")
    hasher.update(calibrate_x1.r4_digest().encode("ascii"))
    assert calibrate_c1m.code_digest() == hasher.hexdigest()
    for name in (*calibrate_c1m.HASHED_FILES, "c1m_features.py", "c1m_declaration.py", "book.py", "synth.py"):
        assert name in names
    assert not any(n.startswith("tests/") for n in names)
    copy = _copy_package(tmp_path / "copy")
    base = calibrate_c1m.code_digest(copy)
    assert base == calibrate_c1m.code_digest()
    seen = {base}
    for name in ("c1m_features.py", "c1m_declaration.py", "book.py", "synth.py", "calibrate_c1m.py"):
        text = (copy / name).read_text(encoding="utf-8")
        (copy / name).write_text(text + "\n# changed\n", encoding="utf-8")
        moved = calibrate_c1m.code_digest(copy)
        assert moved not in seen, name
        seen.add(moved)
        (copy / name).write_text(text, encoding="utf-8")
    assert calibrate_c1m.code_digest(copy) == base


def test_the_recorded_hashes_are_those_of_the_eight_files(tmp_path: Path) -> None:
    assert calibrate_c1m.HASHED_FILES == (
        "book.py",
        "synth.py",
        "calibrate_x1.py",
        "x1_cells.py",
        "c1m_features.py",
        "c1m_cells.py",
        "c1m_declaration.py",
        "calibrate_c1m.py",
    )
    package = Path(calibrate_c1m.__file__).resolve().parent
    hashes = calibrate_c1m.file_hashes()
    assert list(hashes) == list(calibrate_c1m.HASHED_FILES)
    for name, digest in hashes.items():
        assert digest == hashlib.sha256((package / name).read_bytes()).hexdigest()
    copy = _copy_package(tmp_path / "copy")
    assert calibrate_c1m.file_hashes(copy) == hashes
    (copy / "book.py").write_text((copy / "book.py").read_text(encoding="utf-8") + "\n", encoding="utf-8")
    moved = calibrate_c1m.file_hashes(copy)
    assert moved["book.py"] != hashes["book.py"]
    assert {k: v for k, v in moved.items() if k != "book.py"} == {k: v for k, v in hashes.items() if k != "book.py"}


def test_the_environment_names_the_versions() -> None:
    env = calibrate_c1m.environment()
    assert list(env) == ["python", "numpy", "scipy", "pandas", "machine"]
    assert env["numpy"] == np.__version__ and all(isinstance(v, str) and v for v in env.values())
    assert sorted(calibrate_c1m.ENVIRONMENT_KEYS) == sorted(env)


def test_merge_refuses_shards_made_by_other_code_other_files_or_another_environment(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, _ = trial_dirs

    def copy(name: str) -> Path:
        target = tmp_path / name
        shutil.copytree(shards, target)
        return target

    other = copy("other-code")
    _edit_records(other, lambda r: r.update(codeDigest="0" * 64))
    with pytest.raises(CalibrationError, match="the code that made the shards is not the code that merges them"):
        calibrate_c1m.merge(other)
    mixed = copy("mixed-code")
    _edit_records(mixed, lambda r: r.update(codeDigest="1" * 64), only=1)
    with pytest.raises(CalibrationError, match="shard 1 differs from shard 0 in codeDigest"):
        calibrate_c1m.merge(mixed)
    files = copy("other-files")
    _edit_records(files, lambda r: r.update(fileSha256={**r["fileSha256"], "c1m_features.py": "0" * 64}))
    with pytest.raises(CalibrationError, match="the files that made the shards are not the files that merge them"):
        calibrate_c1m.merge(files)
    mixed_files = copy("mixed-files")
    _edit_records(mixed_files, lambda r: r.update(fileSha256={**r["fileSha256"], "book.py": "0" * 64}), only=1)
    with pytest.raises(CalibrationError, match="shard 1 differs from shard 0 in fileSha256"):
        calibrate_c1m.merge(mixed_files)
    env = copy("environments")
    _edit_records(env, lambda r: r.update(environment={**r["environment"], "numpy": "0.0.1"}), only=1)
    with pytest.raises(CalibrationError, match="shard 1 differs from shard 0 in environment"):
        calibrate_c1m.merge(env)
    for target in (other, mixed, files, mixed_files, env):
        assert not (target / "calibration.json").exists() and not (target / "calibration.md").exists()


def test_merge_refuses_shards_without_the_provenance_keys(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    for key in ("codeDigest", "environment", "fileSha256"):
        for only in (None, 1):
            broken = tmp_path / f"no-{key}-{only}"
            shutil.copytree(shards, broken)
            _edit_records(broken, lambda r, key=key: r.pop(key), only=only)
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                calibrate_c1m.merge(broken)
    good_hashes = calibrate_c1m.file_hashes()
    bad_forms = {
        "codeDigest": ["", "A" * 64, "a" * 63, 5, None],
        "environment": [{}, {"python": "3.12"}, "linux", {**calibrate_c1m.environment(), "extra": "x"}, None],
        "fileSha256": [
            {},
            {"book.py": "a" * 64},
            {**good_hashes, "extra.py": "a" * 64},
            {**good_hashes, "book.py": "A" * 64},
            None,
        ],
    }
    for key, values in bad_forms.items():
        for n, value in enumerate(values):
            broken = tmp_path / f"bad-{key}-{n}"
            shutil.copytree(shards, broken)
            _edit_records(broken, lambda r, key=key, value=value: r.update({key: value}))
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                calibrate_c1m.merge(broken)


def test_a_directory_refuses_a_shard_of_other_code_files_or_environment(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    meta = calibrate_c1m._meta("trial", 5, 1, 2, 2, SMOKE_DRAWS, "a" * 40)
    for key, value in (
        ("codeDigest", "b" * 64),
        ("fileSha256", {**meta["fileSha256"], "book.py": "0" * 64}),
        ("environment", {**meta["environment"], "numpy": "0.0.1"}),
    ):
        out = tmp_path / f"dir-{key}"
        out.mkdir()
        (out / "shard-1-of-2.json").write_text(json.dumps({**meta, key: value}), encoding="utf-8")
        with pytest.raises(CalibrationError, match=f"another {key}"):
            calibrate_c1m.run_trial(out, 5, 2, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
        assert not (out / "shard-0-of-2.json").exists()


def test_merge_writes_neither_file_when_either_text_fails(
    trial_dirs: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shards, _ = trial_dirs

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("cannot serialise")

    class JsonThatFails:
        loads = staticmethod(json.loads)
        dumps = staticmethod(refuse)

    for name, attribute, value in (("markdown", "render_markdown", refuse), ("json", "json", JsonThatFails)):
        broken = tmp_path / f"write-{name}"
        shutil.copytree(shards, broken)
        with monkeypatch.context() as patch:
            patch.setattr(calibrate_c1m, attribute, value)
            with pytest.raises(ValueError, match="cannot serialise"):
                calibrate_c1m.merge(broken)
        assert not (broken / "calibration.md").exists() and not (broken / "calibration.json").exists()
        assert calibrate_c1m.merge(broken)["verdict"] == "trial"
        assert (broken / "calibration.md").is_file() and (broken / "calibration.json").is_file()


def test_only_canonical_shard_names_are_read(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    for name, source in (
        ("shard-00-of-2.json", "shard-0-of-2.json"),
        ("shard-0-of-02.json", "shard-0-of-2.json"),
        ("shard-x-of-2.npz", "shard-0-of-2.npz"),
        ("shard-01-of-2.npz", "shard-1-of-2.npz"),
        ("shard-1-of-0.json", "shard-1-of-2.json"),
    ):
        broken = tmp_path / f"name-{name}"
        shutil.copytree(shards, broken)
        shutil.copy(broken / source, broken / name)
        with pytest.raises(CalibrationError, match=f"{name} is not a canonical shard file name"):
            calibrate_c1m.merge(broken)
        assert not (broken / "calibration.json").exists()
    rev = _revision(tmp_path)
    out = tmp_path / "stray"
    out.mkdir()
    (out / "shard-00-of-2.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CalibrationError, match="not a canonical shard file name"):
        calibrate_c1m.run_trial(out, 5, 2, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)


# 6. Copies of X1's private helpers, each tied to its original


def test_publish_and_write_bytes_atomic_are_calibrate_x1s_on_the_same_files(tmp_path: Path) -> None:
    for module, label in ((calibrate_c1m, "mine"), (calibrate_x1, "theirs")):
        target = tmp_path / label / "file.bin"
        target.parent.mkdir()
        module._write_bytes_atomic(target, b"payload")
        assert target.read_bytes() == b"payload"
        assert sorted(p.name for p in target.parent.iterdir()) == ["file.bin"]
        with pytest.raises(CalibrationError, match="file.bin already exists"):
            module._write_bytes_atomic(target, b"other")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in target.parent.iterdir()) == ["file.bin"]
        tmp = target.parent / "t.tmp"
        tmp.write_bytes(b"x")
        final = target.parent / "final.bin"
        module._publish(tmp, final)
        assert final.read_bytes() == b"x" and not tmp.exists()


def test_read_json_and_the_canonical_names_are_calibrate_x1s(tmp_path: Path) -> None:
    good, listy, bad = tmp_path / "g.json", tmp_path / "l.json", tmp_path / "b.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    listy.write_text("[1]", encoding="utf-8")
    bad.write_text("{not json", encoding="utf-8")
    assert calibrate_c1m._read_json(good) == calibrate_x1._read_json(good) == {"a": 1}
    for path in (listy, bad, tmp_path / "missing.json"):
        errors = []
        for module in (calibrate_c1m, calibrate_x1):
            with pytest.raises(CalibrationError) as caught:
                module._read_json(path)
            errors.append(str(caught.value))
        assert errors[0] == errors[1]
    folder = tmp_path / "names"
    folder.mkdir()
    for name in ("shard-1-of-2.json", "shard-0-of-2.json", "shard-0-of-2.npz", "notes.txt"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert calibrate_c1m._canonical_shard_jsons(folder) == calibrate_x1._canonical_shard_jsons(folder)
    (folder / "shard-01-of-2.json").write_text("{}", encoding="utf-8")
    errors = []
    for module in (calibrate_c1m, calibrate_x1):
        with pytest.raises(CalibrationError) as caught:
            module._canonical_shard_jsons(folder)
        errors.append(str(caught.value))
    assert errors[0] == errors[1]


def test_the_p_and_figure_check_is_calibrate_x1s_on_the_same_arrays() -> None:
    names = ("p_boot", "p_sign", "stat")
    ids = [0, 2]
    honest = {n: np.full((4, 2, 3), 0.5 if n != "stat" else 0.0) for n in names}
    calibrate_c1m._check_p_and_figures("f.npz", honest, names, ids, SMOKE_DRAWS)
    calibrate_x1._check_p_and_figures("f.npz", honest, names, ids, SMOKE_DRAWS)
    for case, edit in INCONSISTENT.items():
        arrays = {n: np.full((4, 4, 100), 0.5 if n != "stat" else 0.0) for n in names}
        edit(arrays["p_boot"], arrays["p_sign"], arrays["stat"])
        messages = []
        for module in (calibrate_c1m, calibrate_x1):
            with pytest.raises(CalibrationError) as caught:
                module._check_p_and_figures("f.npz", arrays, names, [0, 1, 2, 3], SMOKE_DRAWS)
            messages.append(str(caught.value))
        assert messages[0] == messages[1], case
    view = {f"view_{n}": a for n, a in honest.items()}
    view["view_p_boot"] = view["view_p_boot"].copy()
    view["view_p_boot"][1, 1, 2] = np.nan
    messages = []
    for module in (calibrate_c1m, calibrate_x1):
        with pytest.raises(CalibrationError) as caught:
            module._check_p_and_figures("f.npz", view, tuple(f"view_{n}" for n in names), ids, SMOKE_DRAWS)
        messages.append(str(caught.value))
    assert messages[0] == messages[1] and "view combo 1, panel 2, setting 2" in messages[0]


def test_num_is_calibrate_x1s_num() -> None:
    for value in (1.5, 0.0, -2.0, math.nan, math.inf, -math.inf, np.float32(3.25)):
        assert calibrate_c1m._num(value) == calibrate_x1._num(value)


def test_the_text_helpers_are_calibrate_x1s_on_the_same_inputs() -> None:
    for value in (None, 0, 1.5, -0.0004, 0.12345, 12345.6789, np.float64(2.5), float("nan")):
        for digits in (0, 1, 3, 5):
            assert calibrate_c1m._fmt(value, digits) == calibrate_x1._fmt(value, digits)
        assert calibrate_c1m._fmt(value) == calibrate_x1._fmt(value)
    for check_value in (None, 0, 3, -2, 74, 0.4, 3.14159, -0.0004, np.float64(1.5), np.float32(1.5), np.int64(7)):
        assert calibrate_c1m._fmt_check_value(check_value) == calibrate_x1._fmt_check_value(check_value)
    rows = [
        {
            "kind": "independent",
            "shape": "explore",
            "null": "studentized-block-bootstrap",
            "count0.01": 3,
            "count0.05": 9,
            "panelSettingsWithFigure": 100,
            "panelSettings": 112,
        },
        {
            "kind": "stressed",
            "shape": "sealed",
            "null": "both nulls",
            "count0.01": 1,
            "panelSettingsWithFigure": 90,
            "panelSettings": 112,
        },
    ]
    assert calibrate_c1m._render_pooled(rows) == calibrate_x1._render_pooled(rows)
    assert calibrate_c1m._render_pooled([]) == calibrate_x1._render_pooled([])


# 7. Timing


def test_timing_prints_seconds_only_on_the_timing_seed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[Any, ...]] = []

    def combo(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        assert not registered
        seen.append(("combo", seed, k, s, p, draws))
        return _fake_combo_result()

    def view(seed: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        assert not registered
        seen.append(("view", seed, s, p, draws))
        return calibrate_c1m.ViewResult(0.5, 0.5, 0.0, 0.0, 0.0)

    monkeypatch.setattr(calibrate_c1m, "compute_combo", combo)
    monkeypatch.setattr(calibrate_c1m, "compute_view", view)
    monkeypatch.setattr(calibrate_c1m, "_peak_memory_mb", lambda: 321.7)
    assert calibrate_c1m.main(["timing", "--panels", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 + 4 + 2 + 3
    assert lines[0] == "timing, panels per kind and shape: 2"
    import re

    names = ["independent explore", "independent sealed", "stressed explore", "stressed sealed"]
    pattern = (
        r"{name}: \d+\.\d\d s per panel, of which inputs and scores \d+\.\d\d, Part A books \d+\.\d\d, "
        r"Part A nulls \d+\.\d\d, Part B books and nulls \d+\.\d\d"
    )
    for line, name in zip(lines[1:5], names, strict=True):
        assert re.fullmatch(pattern.format(name=name), line)
    assert re.fullmatch(r"view explore: \d+\.\d\d s per panel", lines[5])
    assert re.fullmatch(r"view sealed: \d+\.\d\d s per panel", lines[6])
    assert lines[7] == "peak memory: 322 MB in this process"
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d", lines[8])
    assert re.fullmatch(r"projected hours on 6 processes: \d+\.\d", lines[9])
    assert {c[1] for c in seen} == {calibrate_c1m.TIMING_SEED}
    assert len([c for c in seen if c[0] == "combo"]) == 8 and len([c for c in seen if c[0] == "view"]) == 4
    assert {c[-1] for c in seen} == {500}
    assert sorted({(c[2], c[3]) for c in seen if c[0] == "combo"}) == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert not any(any(ch in line for ch in ("p =", "count", "reject")) for line in lines)
    with pytest.raises(CalibrationError):
        calibrate_c1m.timing_lines(0)


def test_timing_projects_three_thousand_panels_of_each_registered_pair_and_500_of_each_view_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter(float(x) for x in range(1_000))
    monkeypatch.setattr(calibrate_c1m.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(
        calibrate_c1m,
        "compute_combo",
        lambda *a, **k: _fake_combo_result(
            {"inputs": 0.25, "scores": 0.5, "a_books": 1.0, "a_nulls": 2.0, "b_books": 3.0, "b_nulls": 4.0}
        ),
    )
    monkeypatch.setattr(
        calibrate_c1m, "compute_view", lambda *a, **k: calibrate_c1m.ViewResult(0.5, 0.5, 0.0, 0.0, 0.0)
    )
    monkeypatch.setattr(calibrate_c1m, "_peak_memory_mb", lambda: 10.0)
    lines = calibrate_c1m.timing_lines(1)
    # Each pair and each view takes one tick of the fake clock per panel, so 1.00 s a panel everywhere.
    assert all("1.00 s per panel" in line for line in lines[1:7])
    assert lines[1].endswith(
        "of which inputs and scores 0.75, Part A books 1.00, Part A nulls 2.00, Part B books and nulls 7.00"
    )
    core_hours = (4 * 3_000 + 2 * 500) / 3600.0
    assert lines[8] == f"projected core-hours of the registered design: {core_hours:.1f}"
    assert lines[9] == f"projected hours on 6 processes: {core_hours / 6:.1f}"


def test_timing_writes_nothing_and_reads_the_peak_memory_in_megabytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(calibrate_c1m, "compute_combo", lambda *a, **k: _fake_combo_result())
    monkeypatch.setattr(
        calibrate_c1m, "compute_view", lambda *a, **k: calibrate_c1m.ViewResult(0.5, 0.5, 0.0, 0.0, 0.0)
    )
    assert calibrate_c1m.main(["timing", "--panels", "1"]) == 0
    assert list(tmp_path.iterdir()) == []
    with monkeypatch.context() as patch:
        patch.setattr(calibrate_c1m.resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=100 * 1024 * 1024))
        patch.setattr(sys, "platform", "darwin")
        assert calibrate_c1m._peak_memory_mb() == pytest.approx(100.0)
        patch.setattr(calibrate_c1m.resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=100 * 1024))
        patch.setattr(sys, "platform", "linux")
        assert calibrate_c1m._peak_memory_mb() == pytest.approx(100.0)
    assert calibrate_c1m._peak_memory_mb() > 0.0


def test_the_peak_memory_reading_is_calibrate_t1s_on_the_same_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    from sandbox import calibrate_t1

    for platform, raw in (("darwin", 321 * 1024 * 1024 + 17), ("linux", 321 * 1024 + 17), ("darwin", 0)):
        with monkeypatch.context() as patch:
            patch.setattr(calibrate_c1m.resource, "getrusage", lambda who, raw=raw: SimpleNamespace(ru_maxrss=raw))
            patch.setattr(sys, "platform", platform)
            assert calibrate_c1m._peak_memory_mb() == calibrate_t1._peak_memory_mb()
    assert calibrate_c1m.resource is calibrate_t1.resource
    assert calibrate_c1m._peak_memory_mb() > 0.0 and calibrate_t1._peak_memory_mb() > 0.0


# 8. The module keeps the sentence about a second, fresh directory


def test_the_docstring_keeps_the_sentence_about_a_second_fresh_directory() -> None:
    doc = " ".join((calibrate_c1m.__doc__ or "").split())
    assert (
        "(Nothing here stops a run in a second, fresh directory: a second attempt is visible only in the handover and "
        "in the commit, and the owner and the research lead must not allow one.)"
    ) in doc
    assert calibrate_c1m.STUDY == "c1m-calibration" and calibrate_c1m.TIMING_SEED == 20_261_213
    assert c1m_declaration.CALIBRATION_SEED == REGISTERED_LITERAL
    assert book.MIN_STAT_DAYS == 30
