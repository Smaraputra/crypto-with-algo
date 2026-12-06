"""Tests for the command of sandbox.calibrate_xs2 (Part 2: shards, merge, report, timing), on synthetic data only.

No test here computes anything on a reserved seed. The guards are those of the Part 1 test file: an autouse fixture
replaces the four panel functions with guards that raise for any of the five reserved seeds (`CALIBRATION_SEED`,
`MODULE_SEED`, `SIGN_SEED`, `TIMING_SEED`, `TRIAL_SEED` of `xs2_declaration`) and for `registered=True`, a module
fixture refuses any `numpy.random.default_rng` built on a reserved seed, and two AST tests show that no call of the
registered mode lies outside a refusal check or a block that replaces both panel functions with fakes
(`fake_computation`), and that no call at all holds one of the five names or literals in its arguments except inside a
`pytest.raises` block and the one call `check_trial_seed(xs2_declaration.TRIAL_SEED)`. Every seed handed to a function
below is a member of `TEST_SEEDS`. A test of the registered mode runs with `compute_combo` and `compute_view` replaced
by fakes that return hand-made arrays, or reaches a refusal. A test of the timing command replaces the computation by
a fake. The trial runs use the tiny shapes of the Part 1 test file (40 coins, about 400 days) and few draws.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import inspect
import json
import math
import re
import shutil
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import book, calibrate_c1m, calibrate_x1, synth, xs2_declaration
from sandbox import calibrate_xs2 as cal
from sandbox.calibrate_xs2 import CalibrationError

TEST_SEEDS = (4_711, 9_173, 3_141, 2_718)
# The five reserved seeds, by name (the names are not handed to any call below).
FIVE_SEEDS = (
    xs2_declaration.CALIBRATION_SEED,
    xs2_declaration.MODULE_SEED,
    xs2_declaration.SIGN_SEED,
    xs2_declaration.TIMING_SEED,
    xs2_declaration.TRIAL_SEED,
)
FIVE_NAMES = ("CALIBRATION_SEED", "MODULE_SEED", "SIGN_SEED", "TIMING_SEED", "TRIAL_SEED")
FIVE_LITERALS = (20_270_111, 20_270_112, 20_270_113, 20_270_114, 60_341)
SMOKE_PANELS = 4
SMOKE_DRAWS = 20

_REAL_FLOW = cal.synthetic_flow
_REAL_COMBO = cal.compute_combo
_REAL_VIEW_PANEL = cal.view_panel
_REAL_VIEW = cal.compute_view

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
    """Raised by the guard when a test reaches a panel of a reserved seed or of the registered mode."""


@pytest.fixture(autouse=True)
def _block_the_reserved_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed in FIVE_SEEDS)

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


RESERVED_FIRST = frozenset((*FIVE_LITERALS, *xs2_declaration.SEEDS_IN_USE))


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


def _find(signal: str, direction: str = "mom", L: int = 1, H: int = 1, U: int = 100, delay: int = 0) -> int:
    for j, s in enumerate(cal.SETTINGS):
        if (s.signal, s.direction, s.L, s.H, s.U, s.delay) == (signal, direction, L, H, U, delay):
            return j
    raise KeyError(signal)


LEVEL = _find("tbi", L=1, H=1)
LEVEL2 = _find("tbi", L=30, H=28)
GROSS = _find("clv", "rev", L=30, H=28)
PLACEBO_J = _find("placebo", "mom", L=1, H=1, U=30)
NO_FIG = _find("tbi", "mom", L=1, H=1, delay=1)
N_SET = cal.N_SETTINGS


def _revision(tmp_path: Path, name: str = "REVISION", sha: str = "a" * 40) -> Path:
    path = tmp_path / name
    path.write_text(sha + "\n", encoding="utf-8")
    return path


def _fake_combo_result(seconds: dict[str, float] | None = None) -> cal.ComboResult:
    """Honest hand-made figures: p of 0.5 and a figure of 0 everywhere."""
    return cal.ComboResult(
        p_boot=np.full(N_SET, 0.5),
        p_sign=np.full(N_SET, 0.5),
        stat=np.zeros(N_SET),
        seconds=MappingProxyType(seconds or {"flow_and_scores": 0.0, "books": 0.0, "nulls": 0.0}),
    )


def _fake_view_result(value: float = 0.5, stat: float = 0.0) -> cal.ViewResult:
    return cal.ViewResult(p_boot=np.full(2, value), p_sign=np.full(2, value), stat=np.full(2, stat))


class Scenario:
    """Hand-made figures for the fakes: p of 0.5 and a figure of 0 everywhere, with edits by combo, setting and the
    panels (global indices) that carry them."""

    def __init__(self, view_value: float = 0.5) -> None:
        self.edits: list[tuple[int, int, Sequence[int], float | None, float | None, float | None]] = []
        self.view_value = view_value

    def put(
        self,
        c: int,
        j: int,
        panels: Sequence[int],
        *,
        p_boot: float | None = None,
        p_sign: float | None = None,
        stat: float | None = None,
    ) -> Scenario:
        self.edits.append((c, j, panels, p_boot, p_sign, stat))
        return self

    def both(self, c: int, j: int, panels: Sequence[int]) -> Scenario:
        return self.put(c, j, panels, p_boot=0.005, p_sign=0.005)

    def no_figure(self, c: int, j: int, panels: Sequence[int]) -> Scenario:
        return self.put(c, j, panels, p_boot=math.nan, p_sign=math.nan, stat=math.nan)

    def combo(self, k: int, s: int, p: int) -> cal.ComboResult:
        c = calibrate_x1.combo_index(k, s)
        out = _fake_combo_result()
        for ec, j, panels, p_boot, p_sign, stat in self.edits:
            if ec == c and p in panels:
                for array, value in ((out.p_boot, p_boot), (out.p_sign, p_sign), (out.stat, stat)):
                    if value is not None:
                        array[j] = value
        return out

    def view(self) -> cal.ViewResult:
        return _fake_view_result(self.view_value)


@contextlib.contextmanager
def fake_computation(scenario: Scenario | None = None) -> Iterator[list[tuple[Any, ...]]]:
    """Replace `compute_combo` and `compute_view` of the module with fakes that return hand-made arrays and record
    every call. The registered mode is run only inside this block or inside a refusal check."""
    seen: list[tuple[Any, ...]] = []
    plan = scenario or Scenario()

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        seen.append(("combo", seed, kind_index, shape_index, panel_index, draws, registered))
        return plan.combo(kind_index, shape_index, panel_index)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        seen.append(("view", seed, shape_index, panel_index, draws, registered))
        return plan.view()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cal, "compute_combo", combo)
        patch.setattr(cal, "compute_view", view)
        yield seen


# 1. The guards of the reserved seeds


def test_the_guard_of_this_file_stops_a_reserved_panel() -> None:
    for seed in FIVE_SEEDS:
        with pytest.raises(RegisteredRunBlocked):
            cal.synthetic_flow(seed, 0, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_combo(seed, 0, 0, 0, 10)
        with pytest.raises(RegisteredRunBlocked):
            cal.view_panel(seed, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_view(seed, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        cal.synthetic_flow(TEST_SEEDS[0], 0, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_combo(TEST_SEEDS[0], 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.view_panel(TEST_SEEDS[0], 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_view(TEST_SEEDS[0], 0, 0, 10, registered=True)


def test_the_generator_guard_refuses_a_reserved_seed() -> None:
    for seed in RESERVED_FIRST:
        with pytest.raises(RegisteredRunBlocked):
            np.random.default_rng([seed, 0, 0, 0])


def test_the_test_seeds_are_outside_every_register() -> None:
    assert len(set(TEST_SEEDS)) == len(TEST_SEEDS)
    assert not set(TEST_SEEDS) & set(xs2_declaration.SEEDS_IN_USE)
    assert not set(TEST_SEEDS) & set(FIVE_SEEDS)
    assert {777, 778, 779} <= set(xs2_declaration.SEEDS_IN_USE)


def _calls_inside(tree: ast.AST, names: set[str]) -> set[int]:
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


def test_no_test_in_this_file_calls_the_registered_mode_outside_a_refusal_check_or_fakes() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    allowed = _calls_inside(tree, {"raises", "fake_computation"})
    registered_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            kw.arg == "registered" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            for kw in node.keywords
        )
    ]
    assert len(registered_calls) >= 4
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


def _is_the_trial_seed_check(node: ast.Call) -> bool:
    """The one call the brief allows: `check_trial_seed(xs2_declaration.TRIAL_SEED)`, which builds no generator."""
    name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    return (
        name == "check_trial_seed"
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.args[0], ast.Attribute)
        and node.args[0].attr == "TRIAL_SEED"
    )


def test_no_call_in_this_file_holds_a_reserved_seed_in_its_arguments_outside_a_refusal_check() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    inside = _calls_inside(tree, {"raises"})
    offenders: list[int] = []
    checked = 0
    trial_checks = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        checked += 1
        values = [*node.args, *(kw.value for kw in node.keywords)]
        for value in values:
            for part in ast.walk(value):
                named = (isinstance(part, ast.Name) and part.id in FIVE_NAMES) or (
                    isinstance(part, ast.Attribute) and part.attr in FIVE_NAMES
                )
                literal = isinstance(part, ast.Constant) and part.value in FIVE_LITERALS
                if (named or literal) and id(node) not in inside:
                    if _is_the_trial_seed_check(node):
                        trial_checks += 1
                    else:
                        offenders.append(node.lineno)
    assert checked > 300
    assert trial_checks == 1
    assert offenders == [], f"calls with a reserved seed in their arguments at lines {offenders}"


# 2. The registered mode: no options, refusals before any panel, the seed it passes


def test_the_registered_mode_has_no_seed_panel_draws_or_revision_option(tmp_path: Path) -> None:
    params = inspect.signature(cal.run_registered).parameters
    assert set(params) == {"out", "shard_index", "shard_count", "revision_file"}
    never = tmp_path / "never-created"
    for extra in (["--seed", "5"], ["--panels", "3"], ["--draws", "10"], ["--revision-file", "/nonexistent"]):
        code = cal.main(["run", "--mode", "registered", "--out", str(never), "--shard", "0/1", *extra])
        assert code == 2
    assert not never.exists()
    assert cal.main(["run", "--mode", "registered", "--out", str(never)]) == 2
    assert not never.exists()
    for bad in ("0", "2/2", "a/b", "-1/3"):
        with pytest.raises(CalibrationError):
            cal.parse_shard_spec(bad)
    with pytest.raises(CalibrationError, match="--shard needs"):
        cal.run_registered(never, 2, 2, revision_file=_revision(tmp_path))
    assert not never.exists()


def test_the_registered_mode_refuses_before_any_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    with fake_computation() as seen:
        (out / "shard-0-of-2.json").write_text("{}", encoding="utf-8")
        with pytest.raises(CalibrationError, match="already exists"):
            cal.run_registered(out, 0, 2, revision_file=rev)
        (out / "shard-0-of-2.json").unlink()
        (out / "shard-0-of-2.npz").write_bytes(b"x")
        with pytest.raises(CalibrationError, match="already exists"):
            cal.run_registered(out, 0, 2, revision_file=rev)
        (out / "shard-0-of-2.npz").unlink()
        (out / "calibration.json").write_text("{}", encoding="utf-8")
        with pytest.raises(CalibrationError, match="calibration.json exists"):
            cal.run_registered(out, 0, 2, revision_file=rev)
        (out / "calibration.json").unlink()
        (out / "calibration.md").write_text("x", encoding="utf-8")
        with pytest.raises(CalibrationError, match="calibration.json exists"):
            cal.run_registered(out, 0, 2, revision_file=rev)
        (out / "calibration.md").unlink()
        meta = cal._meta("registered", TEST_SEEDS[0], 1, 2, 3_000, 500, "a" * 40)
        meta["seed"] = FIVE_SEEDS[0]
        cases = {
            "of": ("shard-1-of-3.json", {"of": 3}),
            "commit": ("shard-1-of-2.json", {"commit": "b" * 40}),
            "designHash": ("shard-1-of-2.json", {"designHash": "0" * 64}),
            "mode": ("shard-1-of-2.json", {"mode": "trial"}),
            "codeDigest": ("shard-1-of-2.json", {"codeDigest": "b" * 64}),
            "fileSha256": ("shard-1-of-2.json", {"fileSha256": {**meta["fileSha256"], "book.py": "0" * 64}}),
            "environment": ("shard-1-of-2.json", {"environment": {**meta["environment"], "numpy": "0.0.1"}}),
            "study": ("shard-1-of-2.json", {"study": "x1-calibration"}),
            "seed": ("shard-1-of-2.json", {"seed": TEST_SEEDS[1]}),
        }
        for name, patch in cases.values():
            (out / name).write_text(json.dumps({**meta, **patch}), encoding="utf-8")
            with pytest.raises(CalibrationError, match="another run"):
                cal.run_registered(out, 0, 2, revision_file=rev)
            (out / name).unlink()
        assert seen == []
        assert sorted(p.name for p in out.iterdir()) == []


def test_the_registered_mode_reaches_its_first_panel_only_after_the_checks(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "fresh"
    # The guard of this file raises on the first registered panel: the checks passed and nothing was written.
    with pytest.raises(RegisteredRunBlocked):
        cal.run_registered(out, 0, 4, revision_file=rev)
    assert list(out.iterdir()) == []


def test_the_registered_mode_names_a_missing_revision(tmp_path: Path) -> None:
    with pytest.raises(calibrate_x1.RunnerError, match="not named"):
        cal.run_registered(tmp_path / "x", 0, 1, revision_file=tmp_path / "missing")
    (tmp_path / "bad").write_text("not a sha", encoding="utf-8")
    with pytest.raises(calibrate_x1.RunnerError, match="not named"):
        cal.run_trial(tmp_path / "y", TEST_SEEDS[0], 1, revision_file=tmp_path / "bad")
    assert not (tmp_path / "x").exists() and not (tmp_path / "y").exists()


def test_the_registered_mode_passes_the_registered_seed_and_nothing_else(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "registered"
    with fake_computation() as seen:
        path = cal.run_registered(out, 3, 200, revision_file=rev)
    panels = calibrate_x1.expected_panels(3, 200, 3_000)
    views = calibrate_x1.expected_panels(3, 200, 500)
    assert panels == list(range(3, 3_000, 200)) and views == [3, 203, 403]
    combo_calls = [c for c in seen if c[0] == "combo"]
    view_calls = [c for c in seen if c[0] == "view"]
    assert len(combo_calls) == 4 * len(panels) and len(view_calls) == 2 * len(views)
    assert {c[1] for c in seen} == {xs2_declaration.CALIBRATION_SEED}
    assert {c[-1] for c in seen} == {True}
    assert {c[5] for c in combo_calls} == {500} and {c[4] for c in view_calls} == {500}
    assert sorted({(c[2], c[3], c[4]) for c in combo_calls}) == sorted(
        (k, s, p) for k, s in cal.combos() for p in panels
    )
    assert sorted({(c[2], c[3]) for c in view_calls}) == sorted((s, p) for s in (0, 1) for p in views)
    meta = json.loads(path.read_text(encoding="utf-8"))
    assert (meta["mode"], meta["panelsTotal"], meta["draws"], meta["shard"], meta["of"]) == (
        "registered",
        3_000,
        500,
        3,
        200,
    )
    assert meta["seed"] == xs2_declaration.CALIBRATION_SEED
    assert meta["viewPanelsTotal"] == 500 and meta["panels"] == panels and meta["viewPanels"] == views
    assert meta["designHash"] == cal.design_hash(500) and meta["commit"] == "a" * 40
    assert meta["banner"] == cal.BANNER and meta["study"] == "xs2-calibration"
    assert "TRIAL" not in json.dumps(meta)
    # A second run of the same shard, or of any shard once a result exists, is refused before a panel.
    with fake_computation() as again, pytest.raises(CalibrationError, match="already exists"):
        cal.run_registered(out, 3, 200, revision_file=rev)
    assert again == []


def test_the_registered_run_refuses_a_seed_other_than_the_registered_one(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with pytest.raises(CalibrationError, match="registered seed only"):
        cal._run_shard(tmp_path / "other", "registered", TEST_SEEDS[0], 3_000, 500, 0, 1, rev)
    assert not (tmp_path / "other").exists()


def test_the_real_functions_still_refuse_the_registered_seed_without_the_flag() -> None:
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(xs2_declaration.CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW(xs2_declaration.CALIBRATION_SEED, 0, 0, 10)


# 3. The trial: refusals and what is passed


def test_the_trial_refuses_every_reserved_seed_before_any_file_or_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    four = FIVE_SEEDS[:4]
    three_in_use = (777, 778, 779)
    assert set(three_in_use) <= set(xs2_declaration.SEEDS_IN_USE)
    refused = [*four, *three_in_use, *cal.RESERVED_SEEDS]
    for n, seed in enumerate(refused):
        with fake_computation() as seen:
            with pytest.raises(CalibrationError, match="never uses"):
                cal.run_trial(tmp_path / f"t{n}", seed, 1, revision_file=rev)
            code = cal.main(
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
        assert code == 2 and seen == []
        assert not (tmp_path / f"t{n}").exists() and not (tmp_path / f"u{n}").exists()
    # The trial seed passes the check and no panel is computed by the check.
    cal.check_trial_seed(xs2_declaration.TRIAL_SEED)
    assert xs2_declaration.TRIAL_SEED not in cal.RESERVED_SEEDS
    for bad in ({"panels": 0}, {"draws": 0}):
        with pytest.raises(CalibrationError, match="positive"):
            cal.run_trial(tmp_path / "p", TEST_SEEDS[0], **{"panels": 1, **bad}, revision_file=rev)
    for spec in ((1, 1), (-1, 2), (0, 0)):
        with pytest.raises(CalibrationError, match="--shard needs"):
            cal.run_trial(tmp_path / "p", TEST_SEEDS[0], 1, *spec, revision_file=rev)
    assert not (tmp_path / "p").exists()


def test_a_trial_passes_its_own_seed_and_never_the_registered_flag(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with fake_computation() as seen:
        cal.run_trial(tmp_path / "t", TEST_SEEDS[2], 3, 1, 2, draws=77, revision_file=rev)
    assert {c[1] for c in seen} == {TEST_SEEDS[2]} and {c[-1] for c in seen} == {False}
    assert {c[5] for c in seen if c[0] == "combo"} == {77}
    assert sorted({c[4] for c in seen if c[0] == "combo"}) == [1]
    assert sorted({c[3] for c in seen if c[0] == "view"}) == [1]


# 4. A trial of 2 shards, written and merged (also the smoke run of the whole path)


# This fixture is module-scoped and runs real panels before the function-scoped wrapper of the four panel functions
# exists. What covers it: `check_trial_seed` inside the trial mode, the AST test of the seed names and literals, and the
# module-scoped guard on `numpy.random.default_rng` (review note N2 of Part 2).
@pytest.fixture(scope="module")
def trial_dirs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path]]:
    base = tmp_path_factory.mktemp("trial")
    rev = _revision(base)
    shards = base / "shards"
    with tiny_shapes():
        for i in range(2):
            cal.run_trial(shards, TEST_SEEDS[0], SMOKE_PANELS, i, 2, draws=SMOKE_DRAWS, revision_file=rev)
    merged = base / "merged"
    shutil.copytree(shards, merged)
    with tiny_shapes():
        cal.merge(merged)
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
    assert meta0["mode"] == "trial" and meta0["format"] == 1 and meta0["study"] == "xs2-calibration"
    assert meta0["seed"] == TEST_SEEDS[0] and meta0["panels"] == [0, 2] and meta0["viewPanels"] == [0, 2]
    assert meta0["viewPanelsTotal"] == SMOKE_PANELS and meta0["commit"] == "a" * 40
    assert meta0["designHash"] == cal.design_hash(SMOKE_DRAWS) and meta0["draws"] == SMOKE_DRAWS
    assert meta0["codeDigest"] == cal.code_digest() == calibrate_x1.code_digest()
    assert meta0["fileSha256"] == cal.file_hashes()
    assert meta0["environment"] == cal.environment()
    assert sorted(meta0["environment"]) == ["machine", "numpy", "pandas", "python", "scipy"]
    assert meta0["settings"] == 36 and meta0["viewSizes"] == [0.10, 0.02]
    assert "TRIAL" in meta0["banner"] and "verdict" not in meta0
    with np.load(shards / "shard-0-of-2.npz") as data:
        assert sorted(data.files) == sorted(
            ["panels", "view_panels", "p_boot", "p_sign", "stat", "view_p_boot", "view_p_sign", "view_stat"]
        )
        assert data["panels"].tolist() == [0, 2] and data["view_panels"].tolist() == [0, 2]
        assert data["panels"].dtype == data["view_panels"].dtype == np.int64
        assert data["p_boot"].dtype == data["p_sign"].dtype == np.float64 and data["stat"].dtype == np.float32
        assert data["view_p_boot"].dtype == data["view_p_sign"].dtype == np.float64
        assert data["view_stat"].dtype == np.float32
        assert data["p_boot"].shape == data["p_sign"].shape == data["stat"].shape == (4, 2, 36)
        assert data["view_p_boot"].shape == data["view_p_sign"].shape == data["view_stat"].shape == (2, 2, 2)
        finite = np.isfinite(data["p_boot"])
        assert finite.sum() > 100
        low = 1 / (SMOKE_DRAWS + 1)
        assert ((data["p_boot"][finite] >= low) & (data["p_boot"][finite] <= 1.0)).all()
        assert np.array_equal(np.isfinite(data["p_boot"]), np.isfinite(data["stat"]))
        assert np.isfinite(data["view_stat"]).any()
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "trial" and result["mode"] == "trial" and result["study"] == "xs2-calibration"
    assert result["checks"] == {"level": 416, "joint": 52, "grossJoint": 20, "meanT": 40, "noFigure": 144, "all": 672}
    assert result["lines"] == {"0.01": 74, "0.05": 285, "joint": 51, "grossJoint": 90, "meanT": 0.40, "noFigure": 300}
    assert result["panels"] == SMOKE_PANELS and result["viewPanels"] == SMOKE_PANELS
    assert result["fileSha256"] == cal.file_hashes() and sorted(result["fileSha256"]) == sorted(cal.HASHED_FILES)
    assert result["designHash"] == meta0["designHash"] and result["design"]["draws"] == SMOKE_DRAWS
    assert [(c["kind"], c["shape"]) for c in result["combos"]] == [
        ("independent", "explore"),
        ("independent", "sealed"),
        ("stressed", "explore"),
        ("stressed", "sealed"),
    ]
    assert all(len(c["settings"]) == 36 for c in result["combos"])
    scopes = [[r["scope"] for r in c["settings"]] for c in result["combos"]]
    assert scopes[0] == scopes[1] == ["level"] * 36
    assert (
        scopes[2]
        == scopes[3]
        == ["level" if "-placebo-" in r["id"] else "gross" for r in result["combos"][2]["settings"]]
    )
    assert scopes[2].count("gross") == 20 and scopes[2].count("level") == 16
    assert [r["shape"] for r in result["view"]["combos"]] == ["explore", "sealed"]
    assert all(len(r["sizes"]) == 2 for r in result["view"]["combos"])
    assert result["scaledLines"] == {"0.01": 1, "0.05": 1, "joint": 1, "grossJoint": 1, "noFigure": 1}
    assert [e["shape"] for e in result["lean"]] == ["explore", "sealed"]
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert (
        md.splitlines()[0]
        == "# SANDBOX, calibration of study XS2 on synthetic data, no market data read, nothing charged"
    )
    assert "| :--- |" in md and "## View, no line" in md and "## Settings" in md
    assert "## Size of the lean" in md and "## Checks by family" in md
    assert cal.PLACEBO_NOTE in md and "placebo settings of XS2" in md
    assert md.count("printed, no line") == 2 * 20
    assert f"(bound {cal.MEAN_T_BOUND:.2f})" in md and "(line 1)" in md
    assert f"Code digest: {cal.code_digest()}" in md and f"Design hash: {meta0['designHash']}" in md
    assert cal.SOURCE_FILES_LABEL in md
    for name in cal.HASHED_FILES:
        assert f"| {name} | {cal.file_hashes()[name]} |" in md


def test_trial_files_say_trial_and_never_a_verdict(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    for name in ("calibration.json", "calibration.md"):
        text = (merged / name).read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text
        assert "PASS" not in text and "FAIL" not in text
    for path in shards.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text and "PASS" not in text and "FAIL" not in text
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
        assert entry["reasons"] == [reasons_of[entry["check"]]]
        if entry["check"] == "meanT":
            assert entry["count"] is None or abs(entry["count"]) > entry["line"]
        else:
            assert entry["count"] > entry["line"] and entry["line"] == 1
    keys = [(e["kind"], e["shape"], e["setting"], e["check"], e["null"], e["level"]) for e in result["aboveScaledLine"]]
    assert len(keys) == len(set(keys))
    held = md.split("## Settings")[1].split("## View, no line")[0]
    assert held.count("(lines scaled to 4 panels, a trial)") == 4
    assert "(the registered lines)" not in md


def test_the_seconds_of_a_panel_are_never_in_a_data_file(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    for path in (*shards.glob("*.json"), merged / "calibration.json"):
        assert "seconds" not in path.read_text(encoding="utf-8")
    with np.load(shards / "shard-1-of-2.npz") as data:
        assert not any("sec" in n for n in data.files)
    first = _fake_combo_result({"flow_and_scores": 1.5, "books": 2.5, "nulls": 3.5})
    second = _fake_combo_result({"flow_and_scores": 9.0, "books": 9.0, "nulls": 9.0})
    assert all(np.array_equal(getattr(first, n), getattr(second, n)) for n in cal.ARRAY_NAMES)
    assert dict(first.seconds) != dict(second.seconds)


# 5. The shard layout, with fakes that encode their arguments


@contextlib.contextmanager
def _encoding_computation() -> Iterator[None]:
    """Fakes whose figures encode their arguments: `stat` is 100 k + 10 s + panel / 1024 in every setting, and the
    view's `stat` is 10 s + panel / 1024 + size index. Every p value is 0.5. Both encodings are exact in float32."""

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        code = 100.0 * kind_index + 10.0 * shape_index + panel_index / 1024.0
        return cal.ComboResult(
            p_boot=np.full(N_SET, 0.5),
            p_sign=np.full(N_SET, 0.5),
            stat=np.full(N_SET, code),
            seconds=MappingProxyType({"flow_and_scores": 0.0, "books": 0.0, "nulls": 0.0}),
        )

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        base = 10.0 * shape_index + panel_index / 1024.0
        return cal.ViewResult(np.full(2, 0.5), np.full(2, 0.5), np.array([base, base + 1.0]))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cal, "compute_combo", combo)
        patch.setattr(cal, "compute_view", view)
        yield


def test_a_shard_stores_each_panel_under_its_combo_its_panel_row_and_its_view_shape_and_size(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    total, count = 7, 2
    with _encoding_computation():
        for i in range(count):
            cal.run_trial(tmp_path / "enc", TEST_SEEDS[3], total, i, count, draws=SMOKE_DRAWS, revision_file=rev)
    f32 = np.float32
    grid = cal.combos()
    assert len(grid) == 4 and len({cal.combo_index(k, s) for k, s in grid}) == 4
    for i in range(count):
        panels = calibrate_x1.expected_panels(i, count, total)
        views = calibrate_x1.expected_panels(i, count, calibrate_x1.view_total(total))
        assert len(panels) >= 3 and len(views) >= 3
        with np.load(tmp_path / "enc" / f"shard-{i}-of-{count}.npz") as data:
            assert data["panels"].tolist() == panels and data["view_panels"].tolist() == views
            for c, (k, s) in enumerate(grid):
                assert cal.combo_index(k, s) == c
                for a, panel in enumerate(panels):
                    code = 100.0 * k + 10.0 * s + panel / 1024.0
                    assert data["stat"][c, a, :].tolist() == [float(f32(code))] * N_SET, (c, a)
                    assert data["p_boot"][c, a, :].tolist() == [0.5] * N_SET
                    assert data["p_sign"][c, a, :].tolist() == [0.5] * N_SET
            for s in range(2):
                for a, panel in enumerate(views):
                    code = 10.0 * s + panel / 1024.0
                    assert data["view_stat"][s, a, :].tolist() == [float(f32(code)), float(f32(code + 1.0))], (s, a)
                    assert data["view_p_boot"][s, a, :].tolist() == [0.5, 0.5]
    # Both shards merge, and the merged arrays are in panel order whatever the shard of a panel.
    record, arrays = cal.load_shards(tmp_path / "enc")
    assert record["panelsTotal"] == total
    for c, (k, s) in enumerate(grid):
        for panel in range(total):
            assert arrays["stat"][c, panel, 0] == f32(100.0 * k + 10.0 * s + panel / 1024.0)
    for s in range(2):
        for panel in range(total):
            assert arrays["view_stat"][s, panel, 1] == f32(10.0 * s + panel / 1024.0 + 1.0)


def test_the_view_has_the_registered_number_of_panels_per_shape_split_over_the_shards() -> None:
    assert calibrate_x1.view_total(3_000) == cal.VIEW_PANELS == 500
    assert calibrate_x1.view_total(20) == 20
    seen = sorted(p for i in range(7) for p in calibrate_x1.expected_panels(i, 7, 500))
    assert seen == list(range(500))


# 6. The merge recomputes every count from the data files


def _tally(
    arrays: dict[str, list[np.ndarray]], names: tuple[str, ...], c: int, j: int
) -> tuple[dict[tuple[str, float], int], int, int, list[float]]:
    """Counts of one setting of one combo from the shard arrays, in plain loops over the panels."""
    tallies = {("boot", 0.01): 0, ("boot", 0.05): 0, ("sign", 0.01): 0, ("sign", 0.05): 0}
    no_figure = both = 0
    stats: list[float] = []
    for p in range(SMOKE_PANELS):
        shard, pos = p % 2, p // 2
        pb, ps, st = (float(arrays[n][shard][c, pos, j]) for n in names)
        if math.isnan(st):
            no_figure += 1
            continue
        stats.append(st)
        for level in (0.01, 0.05):
            tallies[("boot", level)] += pb <= level + 1e-12
            tallies[("sign", level)] += ps <= level + 1e-12
        both += (pb <= 0.01 + 1e-12) and (ps <= 0.01 + 1e-12)
    return tallies, no_figure, both, stats


def _shard_arrays(shards: Path) -> dict[str, list[np.ndarray]]:
    names = (*cal.ARRAY_NAMES, *cal.VIEW_ARRAY_NAMES)
    arrays: dict[str, list[np.ndarray]] = {name: [] for name in names}
    seen: list[int] = []
    for i in range(2):
        with np.load(shards / f"shard-{i}-of-2.npz") as data:
            seen += data["panels"].tolist()
            for name in arrays:
                arrays[name].append(np.asarray(data[name]))
    assert sorted(seen) == list(range(SMOKE_PANELS))
    return arrays


def test_the_merge_recomputes_the_counts_from_the_data_files(trial_dirs: tuple[Path, Path]) -> None:
    shards, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    arrays = _shard_arrays(shards)
    for c in range(4):
        for j, setting in enumerate(cal.SETTINGS):
            row = result["combos"][c]["settings"][j]
            assert row["id"] == setting.setting_id
            tallies, no_figure, both, stats = _tally(arrays, cal.ARRAY_NAMES, c, j)
            assert row["noFigure"] == no_figure and row["panelsWithFigure"] == SMOKE_PANELS - no_figure
            boot = row["counts"]["studentized-block-bootstrap"]
            sign = row["counts"]["book-sign-flip"]
            assert (boot["0.01"], boot["0.05"]) == (tallies[("boot", 0.01)], tallies[("boot", 0.05)])
            assert (sign["0.01"], sign["0.05"]) == (tallies[("sign", 0.01)], tallies[("sign", 0.05)])
            assert row["bothNullsAt0.01"] == both
            if stats:
                assert row["statMean"] == pytest.approx(float(np.mean(stats)))
            else:
                assert row["statMean"] is None
            if len(stats) > 1:
                assert row["statSd"] == pytest.approx(float(np.std(stats, ddof=1)))
    for s, entry in enumerate(result["view"]["combos"]):
        for z, row in enumerate(entry["sizes"]):
            tallies, no_figure, both, stats = _tally(arrays, cal.VIEW_ARRAY_NAMES, s, z)
            assert row["size"] == cal.VIEW_SIZES[z]
            assert row["noFigure"] == no_figure and row["panelsWithFigure"] == SMOKE_PANELS - no_figure
            assert row["bothNullsAt0.01"] == both
            boot = row["counts"]["studentized-block-bootstrap"]
            sign = row["counts"]["book-sign-flip"]
            assert (boot["0.01"], boot["0.05"]) == (tallies[("boot", 0.01)], tallies[("boot", 0.05)])
            assert (sign["0.01"], sign["0.05"]) == (tallies[("sign", 0.01)], tallies[("sign", 0.05)])
            assert row["statMean"] == pytest.approx(float(np.mean(stats)))


# 7. The merge's refusals


def _write_pair(
    out: Path,
    edit: Any | None = None,
    *,
    total: int = 4,
    draws: int = SMOKE_DRAWS,
    mode: str = "trial",
    seed: int = TEST_SEEDS[2],
    meta_edit: Any | None = None,
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, total)
        views = calibrate_x1.expected_panels(i, 2, calibrate_x1.view_total(total))
        meta = cal._meta(mode, seed, i, 2, total, draws, "a" * 40)
        if meta_edit is not None:
            meta_edit(meta)
        arrays = _honest_arrays(len(panels), len(views))
        if edit is not None and i == 0:
            edit(arrays)
        cal.write_shard(out, meta, panels, views, arrays)


def _honest_arrays(n_panels: int, n_views: int) -> dict[str, np.ndarray]:
    """Honest hand-made arrays: p of 0.5 and a figure of 0 everywhere."""
    out: dict[str, np.ndarray] = {}
    for name in (*cal.ARRAY_NAMES, *cal.VIEW_ARRAY_NAMES):
        out[name] = np.full(
            cal._array_shape(name, n_panels, n_views), 0.5 if name.endswith(("p_boot", "p_sign")) else 0.0
        )
    return out


def _edit_records(directory: Path, edit: Any, only: int | None = None) -> None:
    for i in range(2):
        if only is not None and i != only:
            continue
        path = directory / f"shard-{i}-of-2.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record), encoding="utf-8")


def _rewrite_npz(directory: Path, index: int, edit: Any) -> None:
    """Rewrite one data file with `edit` applied to its contents, and update the record's hash of it."""
    npz = directory / f"shard-{index}-of-2.npz"
    with np.load(npz) as data:
        contents = {name: np.asarray(data[name]) for name in data.files}
    contents = edit(contents)
    with open(npz, "wb") as handle:
        np.savez(handle, **contents)
    path = directory / f"shard-{index}-of-2.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["npzSha256"] = hashlib.sha256(npz.read_bytes()).hexdigest()
    path.write_text(json.dumps(record), encoding="utf-8")


def test_merge_refuses_a_missing_shard(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "missing"
    shutil.copytree(shards, broken)
    (broken / "shard-1-of-2.json").unlink()
    with pytest.raises(CalibrationError, match="missing shards"):
        cal.merge(broken)
    assert not (broken / "calibration.json").exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(CalibrationError, match="no shard"):
        cal.merge(empty)


def test_merge_refuses_a_duplicated_panel(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    for key, message in (("panels", "exactly its panels"), ("view_panels", "exactly its view panels")):
        broken = tmp_path / f"duplicate-{key}"
        shutil.copytree(shards, broken)
        _rewrite_npz(broken, 1, lambda c, key=key: {**c, key: np.array([0, 0], dtype=np.int64)})
        _edit_records(
            broken, lambda r, key=key: r.update({("panels" if key == "panels" else "viewPanels"): [0, 0]}), only=1
        )
        with pytest.raises(CalibrationError, match=message):
            cal.merge(broken)
    # Two shards that claim the same panels (a shard repeated under another number) are refused as well.
    swapped = tmp_path / "swapped"
    shutil.copytree(shards, swapped)
    shutil.copy(swapped / "shard-0-of-2.npz", swapped / "shard-1-of-2.npz")
    with pytest.raises(CalibrationError, match="does not match its record"):
        cal.merge(swapped)


def test_merge_refuses_shards_of_another_format_study_or_count(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    old = tmp_path / "format-0"
    shutil.copytree(shards, old)
    _edit_records(old, lambda r: r.update({"format": 2}))
    with pytest.raises(CalibrationError, match="format 2"):
        cal.merge(old)
    mixed = tmp_path / "mixed"
    shutil.copytree(shards, mixed)
    _edit_records(mixed, lambda r: r.update({"format": 2}), only=1)
    with pytest.raises(CalibrationError, match="format 2"):
        cal.merge(mixed)
    other_n = tmp_path / "other-n"
    shutil.copytree(shards, other_n)
    shutil.copy(other_n / "shard-1-of-2.json", other_n / "shard-1-of-3.json")
    with pytest.raises(CalibrationError, match="different n|names another shard"):
        cal.merge(other_n)
    edited = tmp_path / "edit-study"
    shutil.copytree(shards, edited)
    _edit_records(edited, lambda r: r.update({"study": "c1m-calibration"}))
    with pytest.raises(CalibrationError, match="another study"):
        cal.merge(edited)


def test_merge_refuses_another_commit_another_design_hash_changed_data_and_an_overwrite(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, merged = trial_dirs
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        cal.merge(merged)
    (tmp_path / "md-only").mkdir()
    shutil.copytree(shards, tmp_path / "md-only", dirs_exist_ok=True)
    (tmp_path / "md-only" / "calibration.md").write_text("x", encoding="utf-8")
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        cal.merge(tmp_path / "md-only")
    tampered = tmp_path / "tampered"
    shutil.copytree(shards, tampered)
    with open(tampered / "shard-0-of-2.npz", "ab") as handle:
        handle.write(b"x")
    with pytest.raises(CalibrationError, match="does not match its record"):
        cal.merge(tampered)
    assert not (tampered / "calibration.json").exists()
    other = tmp_path / "other-commit"
    shutil.copytree(shards, other)
    _edit_records(other, lambda r: r.update({"commit": "b" * 40}), only=1)
    with pytest.raises(CalibrationError, match="differs from shard 0 in commit"):
        cal.merge(other)
    for key, value, message in (
        ("designHash", "0" * 64, "design hash of the shards"),
        ("codeDigest", "0" * 64, "the code that made the shards is not the code that merges them"),
        (
            "fileSha256",
            {**cal.file_hashes(), "costs.py": "0" * 64},
            "the files that made the shards are not the files that merge them",
        ),
    ):
        edited = tmp_path / f"edit-{key}"
        shutil.copytree(shards, edited)
        _edit_records(edited, lambda r, key=key, value=value: r.update({key: value}))
        with pytest.raises(CalibrationError, match=message):
            cal.merge(edited)
        assert not (edited / "calibration.json").exists() and not (edited / "calibration.md").exists()
    for key, value in (
        ("codeDigest", "1" * 64),
        ("fileSha256", {**cal.file_hashes(), "book.py": "1" * 64}),
        ("environment", {**cal.environment(), "numpy": "0.0.1"}),
    ):
        mixed = tmp_path / f"mixed-{key}"
        shutil.copytree(shards, mixed)
        _edit_records(mixed, lambda r, key=key, value=value: r.update({key: value}), only=1)
        with pytest.raises(CalibrationError, match=f"shard 1 differs from shard 0 in {key}"):
            cal.merge(mixed)


def test_merge_refuses_a_data_file_of_another_name_shape_or_dtype(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, _ = trial_dirs
    cases = {
        "extra name": (lambda c: {**c, "extra": np.zeros(1)}, "does not hold exactly the arrays"),
        "missing name": (
            lambda c: {k: v for k, v in c.items() if k != "view_stat"},
            "does not hold exactly the arrays",
        ),
        "renamed array": (
            lambda c: {("seconds" if k == "stat" else k): v for k, v in c.items()},
            "does not hold exactly the arrays",
        ),
        "stat as float64": (
            lambda c: {**c, "stat": c["stat"].astype(np.float64)},
            "stat of shard 1 has the wrong dtype",
        ),
        "p_boot as float32": (
            lambda c: {**c, "p_boot": c["p_boot"].astype(np.float32)},
            "p_boot of shard 1 has the wrong dtype",
        ),
        "view_stat as float64": (
            lambda c: {**c, "view_stat": c["view_stat"].astype(np.float64)},
            "view_stat of shard 1 has the wrong dtype",
        ),
        "panels as int32": (
            lambda c: {**c, "panels": c["panels"].astype(np.int32)},
            "panels of shard 1 has the wrong dtype",
        ),
        "wrong setting width": (
            lambda c: {**c, "p_sign": c["p_sign"][:, :, :35]},
            "p_sign of shard 1 has the wrong shape",
        ),
        "wrong view width": (
            lambda c: {**c, "view_p_sign": c["view_p_sign"][:, :, :1]},
            "view_p_sign of shard 1 has the wrong shape",
        ),
        "wrong combo count": (lambda c: {**c, "stat": c["stat"][:3]}, "stat of shard 1 has the wrong shape"),
    }
    for label, (edit, message) in cases.items():
        broken = tmp_path / label.replace(" ", "-")
        shutil.copytree(shards, broken)
        _rewrite_npz(broken, 1, edit)
        with pytest.raises(CalibrationError, match=message):
            cal.merge(broken)
        assert not (broken / "calibration.json").exists(), label


def test_merge_refuses_shards_without_the_provenance_keys(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    for key in ("codeDigest", "environment", "fileSha256"):
        for only in (None, 1):
            broken = tmp_path / f"no-{key}-{only}"
            shutil.copytree(shards, broken)
            _edit_records(broken, lambda r, key=key: r.pop(key), only=only)
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                cal.merge(broken)
    good_hashes = cal.file_hashes()
    bad_forms = {
        "codeDigest": ["", "A" * 64, "a" * 63, 5, None],
        "environment": [{}, {"python": "3.12"}, "linux", {**cal.environment(), "extra": "x"}, None],
        "fileSha256": [
            {},
            {"book.py": "a" * 64},
            {**good_hashes, "extra.py": "a" * 64},
            {**good_hashes, "book.py": "A" * 64},
            {k: v for k, v in good_hashes.items() if k != "costs.py"},
            None,
        ],
    }
    for key, values in bad_forms.items():
        for n, value in enumerate(values):
            broken = tmp_path / f"bad-{key}-{n}"
            shutil.copytree(shards, broken)
            _edit_records(broken, lambda r, key=key, value=value: r.update({key: value}))
            with pytest.raises(CalibrationError, match=f"no valid {key}"):
                cal.merge(broken)


def test_a_directory_refuses_a_shard_of_other_code_files_or_environment(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    meta = cal._meta("trial", TEST_SEEDS[0], 1, 2, 2, SMOKE_DRAWS, "a" * 40)
    for key, value in (
        ("codeDigest", "b" * 64),
        ("fileSha256", {**meta["fileSha256"], "book.py": "0" * 64}),
        ("environment", {**meta["environment"], "numpy": "0.0.1"}),
    ):
        out = tmp_path / f"dir-{key}"
        out.mkdir()
        (out / "shard-1-of-2.json").write_text(json.dumps({**meta, key: value}), encoding="utf-8")
        with pytest.raises(CalibrationError, match=f"another {key}"):
            cal.run_trial(out, TEST_SEEDS[0], 2, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
        assert not (out / "shard-0-of-2.json").exists()


def test_a_trial_directory_refuses_a_second_run_of_the_same_shard(
    trial_dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    shards, _ = trial_dirs
    rev = _revision(tmp_path)
    with fake_computation() as seen:
        with pytest.raises(CalibrationError, match="already exists"):
            cal.run_trial(shards, TEST_SEEDS[0], SMOKE_PANELS, 0, 2, draws=SMOKE_DRAWS, revision_file=rev)
        with pytest.raises(CalibrationError, match="another run"):
            cal.run_trial(shards, TEST_SEEDS[1], SMOKE_PANELS, 0, 3, draws=SMOKE_DRAWS, revision_file=rev)
    assert seen == []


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
            cal.merge(broken)
        assert not (broken / "calibration.json").exists()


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
            patch.setattr(cal, attribute, value)
            with pytest.raises(ValueError, match="cannot serialise"):
                cal.merge(broken)
        assert not (broken / "calibration.md").exists() and not (broken / "calibration.json").exists()
        assert cal.merge(broken)["verdict"] == "trial"
        assert (broken / "calibration.md").is_file() and (broken / "calibration.json").is_file()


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
    "p_sign below 1 over draws plus 1": lambda pb, ps, st: ps.__setitem__((1, 1, 3), 0.004),
    "negative p": lambda pb, ps, st: pb.__setitem__((1, 1, 3), -0.5),
    "infinite p": lambda pb, ps, st: pb.__setitem__((1, 1, 3), np.inf),
    "infinite figure with infinite p": lambda pb, ps, st: (
        pb.__setitem__((1, 1, 3), np.inf),
        ps.__setitem__((1, 1, 3), np.inf),
        st.__setitem__((1, 1, 3), np.inf),
    ),
}
PART_NAMES = {"main": cal.ARRAY_NAMES, "view": cal.VIEW_ARRAY_NAMES}


class _Cell:
    """A view of an array that maps the index (1, 1, 3) of `INCONSISTENT` to (1, 1, 0) of the view arrays."""

    def __init__(self, array: np.ndarray) -> None:
        self.array = array

    def __setitem__(self, index: tuple[int, int, int], value: float) -> None:
        assert index == (1, 1, 3)
        self.array[1, 1, 0] = value


@pytest.mark.parametrize("part", list(PART_NAMES))
@pytest.mark.parametrize("case", list(INCONSISTENT))
def test_merge_refuses_an_inconsistent_p_or_figure(case: str, part: str, tmp_path: Path) -> None:
    out = tmp_path / "bad"
    names = PART_NAMES[part]

    def edit(arrays: dict[str, np.ndarray]) -> None:
        if part == "view":
            INCONSISTENT[case](*(_Cell(arrays[n]) for n in names))
        else:
            INCONSISTENT[case](*(arrays[n] for n in names))

    _write_pair(out, edit)
    where = "view combo 1, panel 2, setting 0" if part == "view" else "combo 1, panel 2, setting 3"
    with pytest.raises(
        CalibrationError, match=rf"shard-0-of-2\.npz holds an inconsistent p value or figure at {where}"
    ):
        cal.merge(out)
    assert not (out / "calibration.json").exists() and not (out / "calibration.md").exists()


def test_honest_hand_made_trial_shards_merge_and_an_edge_p_is_accepted(tmp_path: Path) -> None:
    _write_pair(tmp_path / "honest")
    assert cal.merge(tmp_path / "honest")["verdict"] == "trial"

    def edge(arrays: dict[str, np.ndarray]) -> None:
        low = 1 / (SMOKE_DRAWS + 1)
        arrays["p_boot"][0, 0, 0] = arrays["p_sign"][0, 0, 0] = low
        arrays["p_boot"][0, 0, 1] = arrays["p_sign"][0, 0, 1] = 1.0
        for name in ("p_boot", "p_sign", "stat"):
            arrays[name][1, 1, 5] = np.nan

    _write_pair(tmp_path / "edge", edge)
    result = cal.merge(tmp_path / "edge")
    assert result["verdict"] == "trial"
    assert result["combos"][1]["settings"][5]["noFigure"] == 1


def test_a_registered_merge_refuses_another_seed_panel_count_or_draws_and_a_reserved_trial_seed(tmp_path: Path) -> None:
    _write_pair(tmp_path / "registered-small", mode="registered", seed=TEST_SEEDS[0], total=10, draws=500)
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        cal.merge(tmp_path / "registered-small")
    out = tmp_path / "registered-other-seed"
    out.mkdir()
    for i in range(2):
        panels = calibrate_x1.expected_panels(i, 2, 3_000)
        views = calibrate_x1.expected_panels(i, 2, 500)
        meta = cal._meta("registered", TEST_SEEDS[0], i, 2, 3_000, 500, "a" * 40)
        cal.write_shard(out, meta, panels, views, _honest_arrays(len(panels), len(views)))
    with pytest.raises(CalibrationError, match="registered shards must carry"):
        cal.merge(out)
    # A trial shard that carries a reserved seed (the record is edited, no computation is made) is refused.
    for n, reserved in enumerate((FIVE_SEEDS[0], FIVE_SEEDS[3], 777)):
        _write_pair(
            tmp_path / f"trial-reserved-{n}", meta_edit=lambda meta, reserved=reserved: meta.update(seed=reserved)
        )
        with pytest.raises(CalibrationError, match="never uses"):
            cal.merge(tmp_path / f"trial-reserved-{n}")


# 8. Every line, both sides: a registered merge of hand-made shards written through the registered mode with fakes


def _registered_dir(tmp_path: Path, name: str, scenario: Scenario) -> Path:
    """Both shards of the registered run, computed by fakes that return the scenario's hand-made figures."""
    rev = _revision(tmp_path, name=f"REVISION-{name}")
    out = tmp_path / name
    with fake_computation(scenario):
        for i in range(2):
            cal.run_registered(out, i, 2, revision_file=rev)
    return out


def _on_every_line() -> Scenario:
    """Hand-made counts exactly on each line of the five families. Global panel indices, so the lines apply to the
    merged 3,000 panels."""
    plan = Scenario()
    plan.put(0, LEVEL, range(74), p_boot=0.005, p_sign=0.005)  # per null at 0.01 (independent, explore)
    plan.put(0, LEVEL2, range(285), p_boot=0.04)  # per null at 0.05
    plan.both(1, LEVEL, range(51))  # the joint line (independent, sealed)
    plan.put(2, PLACEBO_J, range(74), p_boot=0.005)  # a stressed placebo setting, per null
    plan.both(3, GROSS, range(90))  # the gross joint line (stressed real setting, sealed)
    plan.put(2, GROSS, range(0, 3_000, 2), stat=0.75)  # a merged mean of 0.375, under the bound
    plan.put(3, GROSS, range(0, 3_000, 2), stat=-0.75)
    plan.no_figure(2, NO_FIG, range(300))  # the no-figure line
    return plan


ONE_PAST = {
    "level": (lambda p: p.put(0, LEVEL, [74], p_boot=0.005), "level", ("independent", "explore"), LEVEL),
    "level 0.05": (lambda p: p.put(0, LEVEL2, [285], p_boot=0.04), "level", ("independent", "explore"), LEVEL2),
    "level sign": (
        lambda p: p.put(2, PLACEBO_J, range(100, 175), p_sign=0.005),
        "level",
        ("stressed", "explore"),
        PLACEBO_J,
    ),
    "joint": (lambda p: p.both(1, LEVEL, [51]), "joint", ("independent", "sealed"), LEVEL),
    "gross joint": (lambda p: p.both(3, GROSS, [90]), "grossJoint", ("stressed", "sealed"), GROSS),
    "mean t": (lambda p: p.put(2, GROSS, range(0, 3_000, 2), stat=0.85), "meanT", ("stressed", "explore"), GROSS),
    "no figure": (lambda p: p.no_figure(2, NO_FIG, [300]), "noFigure", ("stressed", "explore"), NO_FIG),
}


def test_a_registered_merge_on_every_line_passes_and_one_past_each_line_fails(tmp_path: Path) -> None:
    result = cal.merge(_registered_dir(tmp_path, "on-lines", _on_every_line()))
    assert result["failedChecks"] == [] and result["verdict"] == "PASS"
    md = (tmp_path / "on-lines" / "calibration.md").read_text(encoding="utf-8")
    assert "Verdict: PASS. All 672 checks keep their lines: 416 per-null checks, 52 joint checks" in md
    assert "TRIAL" not in md and "(the registered lines)" in md and "scaled" not in md
    assert (
        md.splitlines()[0]
        == "# SANDBOX, calibration of study XS2 on synthetic data, no market data read, nothing charged"
    )
    assert "(bound 0.40)" in md and "(line 90)" in md and "(line 51)" in md and "| Per-null counts |" in md
    stored = json.loads((tmp_path / "on-lines" / "calibration.json").read_text(encoding="utf-8"))
    assert stored["verdict"] == "PASS" and stored["failedChecks"] == [] and stored["mode"] == "registered"
    assert stored["fileSha256"] == cal.file_hashes() and stored["seed"] == xs2_declaration.CALIBRATION_SEED
    assert stored["panels"] == 3_000 and stored["viewPanels"] == 500 and stored["draws"] == 500
    assert stored["checks"]["all"] == 672
    for name, (edit, check, where, j) in ONE_PAST.items():
        plan = _on_every_line()
        edit(plan)
        out = _registered_dir(tmp_path, name.replace(" ", "-"), plan)
        result = cal.merge(out)
        assert result["verdict"] == "FAIL", name
        assert len(result["failedChecks"]) == 1, name
        failure = result["failedChecks"][0]
        assert (failure["check"], (failure["kind"], failure["shape"]), failure["setting"]) == (
            check,
            where,
            cal.SETTINGS[j].setting_id,
        ), name
        text = (out / "calibration.md").read_text(encoding="utf-8")
        assert "Verdict: FAIL. 1 of 672 checks fail their lines." in text
        assert f"| {failure['kind']} | {failure['shape']} | {failure['setting']} | {check} |" in text
        family_row = next(
            line for line in text.splitlines() if line.startswith(f"| {check} |") and "Failing" not in line
        )
        assert family_row.endswith("| 1 |"), name
        assert (out / "calibration.json").is_file()


def test_the_view_never_moves_the_verdict_and_is_reported_under_view_no_line(tmp_path: Path) -> None:
    plan = _on_every_line()
    plan.view_value = 0.002
    out = _registered_dir(tmp_path, "view", plan)
    result = cal.merge(out)
    assert result["verdict"] == "PASS" and result["failedChecks"] == []
    view = result["view"]
    assert view["panels"] == 500 and view["note"] == "never part of the verdict" and view["title"] == "View, no line"
    for entry in view["combos"]:
        for row in entry["sizes"]:
            assert row["counts"]["studentized-block-bootstrap"]["0.01"] == 500
            assert row["counts"]["book-sign-flip"]["0.01"] == 500 and row["bothNullsAt0.01"] == 500
            assert row["panelsWithFigure"] == 500
    md = (out / "calibration.md").read_text(encoding="utf-8")
    assert md.index("## View, no line") > md.index("## Settings")
    section = md.split("## View, no line")[1].split("## Size of the lean")[0]
    assert (
        len([line for line in section.splitlines() if line.startswith("| explore") or line.startswith("| sealed")]) == 4
    )
    assert "never enters the verdict" in section


def test_a_summary_with_the_wrong_combos_or_settings_is_refused_by_the_lines() -> None:
    with pytest.raises(ValueError, match="combos"):
        cal.failed_checks(cal.summarize(*(np.full((2, 3_000, 36), v) for v in (0.5, 0.5, 0.0)), 36))
    with pytest.raises(ValueError, match="settings"):
        cal.failed_checks(cal.summarize(*(np.full((4, 3_000, 2), v) for v in (0.5, 0.5, 0.0)), 2))


# 9. The report against the result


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


def _counts(row: dict[str, Any]) -> list[str]:
    boot = row["counts"]["studentized-block-bootstrap"]
    sign = row["counts"]["book-sign-flip"]
    return [
        str(row["panelsWithFigure"]),
        str(row["noFigure"]),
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
    scaled = result["scaledLines"]
    # A level-checked row of a sealed combo (independent, sealed).
    combo = result["combos"][1]
    assert (combo["kind"], combo["shape"]) == ("independent", "sealed")
    row = _differing([r for r in combo["settings"] if r["scope"] == "level"], "statMean", "statSd")
    cells = _md_rows(md, "Settings", "independent, sealed", row["id"])
    assert len(cells) == 1
    assert cells[0] == [
        row["id"],
        *_counts(row),
        f"{row['bothNullsAt0.01']} (line {scaled['joint']})",
        _f3(row["statMean"]),
        _f3(row["statSd"]),
        "held",
    ]
    # A gross-checked row of the stressed sealed combo (bound and line printed beside the figures).
    combo = result["combos"][3]
    row = _differing([r for r in combo["settings"] if r["scope"] == "gross"], "statMean", "statSd")
    cells = _md_rows(md, "Settings", "stressed, sealed", row["id"])
    assert len(cells) == 1
    assert cells[0] == [
        row["id"],
        *_counts(row),
        f"{row['bothNullsAt0.01']} (line {scaled['grossJoint']})",
        f"{_f3(row['statMean'])} (bound 0.40)",
        _f3(row["statSd"]),
        "printed, no line",
    ]
    # A level-checked placebo row of the stressed explore combo: no line beside the joint count.
    combo = result["combos"][2]
    row = _differing([r for r in combo["settings"] if r["scope"] == "level"], "statMean", "statSd")
    cells = _md_rows(md, "Settings", "stressed, explore", row["id"])
    assert len(cells) == 1
    assert cells[0] == [
        row["id"],
        *_counts(row),
        str(row["bothNullsAt0.01"]),
        _f3(row["statMean"]),
        _f3(row["statSd"]),
        "held",
    ]
    # The view, one row per shape and size.
    for entry in result["view"]["combos"]:
        for row in entry["sizes"]:
            boot = row["counts"]["studentized-block-bootstrap"]
            sign = row["counts"]["book-sign-flip"]
            cells = [c for c in _md_rows(md, cal.VIEW_TITLE, None, entry["shape"]) if c[1] == f"{row['size']:.2f}"]
            assert len(cells) == 1
            assert cells[0] == [
                entry["shape"],
                f"{row['size']:.2f}",
                str(row["panelsWithFigure"]),
                str(boot["0.01"]),
                str(sign["0.01"]),
                str(row["bothNullsAt0.01"]),
                _f3(row["statMean"]),
            ]
    # The lean: a setting row and the mean over the ten `mom` settings.
    for entry in result["lean"]:
        first = entry["settings"][0]
        rows = _md_rows(md, "Size of the lean", None, entry["shape"])
        assert rows[0] == [entry["shape"], first["id"], f"{_f3(first['statMean'])} (n {first['panelsWithFigure']})"]
        mean_row = [r for r in rows if r[1].startswith("mean over")]
        assert mean_row == [
            [
                entry["shape"],
                cal.MOM_MEAN_LABEL,
                f"{_f3(entry['meanOverMomSettings'])} (n {entry['momSettingsWithAMean']} settings)",
            ]
        ]
        assert len(rows) == 11
    assert "mean over the settings" not in md and "over all twenty" in md


def test_the_report_words_name_their_lines(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    md = (merged / "calibration.md").read_text(encoding="utf-8")
    assert cal.SOURCE_FILES_LABEL in md and "at the commit of the run" not in md
    explore = (
        "The level-checked rows are held to 1 at 0.01 and 1 at 0.05, per null, and to 1 for both nulls at 0.01 in the "
        "sealed shape (lines scaled to 4 panels, a trial)."
    )
    assert md.count(explore) == 4
    assert md.count("The gross-checked rows (the real settings of this kind) are held to 1 for both nulls") == 2
    assert md.count("Every row is held to 1 panels without a figure.") == 4
    family = [line for line in md.splitlines() if line.startswith("| level |") or line.startswith("| meanT |")]
    assert any("416" in line for line in family) and any("| 40 |" in line for line in family)
    assert "| joint | 52 |" in md and "| grossJoint | 20 |" in md and "| noFigure | 144 |" in md


def test_the_lean_is_the_mean_of_the_ten_mom_figures_and_no_mean_over_all_twenty(trial_dirs: tuple[Path, Path]) -> None:
    _, merged = trial_dirs
    result = json.loads((merged / "calibration.json").read_text(encoding="utf-8"))
    for entry, c in zip(result["lean"], (2, 3), strict=True):
        gross_rows = [r for r in result["combos"][c]["settings"] if r["scope"] == "gross"]
        mom_means = [r["statMean"] for r in gross_rows if "-mom-" in r["id"] and r["statMean"] is not None]
        rev_means = [r["statMean"] for r in gross_rows if "-rev-" in r["id"] and r["statMean"] is not None]
        assert len(gross_rows) == 20 and len(mom_means) == 10 and len(rev_means) == 10
        assert [r["id"] for r in entry["settings"]] == [r["id"] for r in gross_rows if "-mom-" in r["id"]]
        assert [r["statMean"] for r in entry["settings"]] == mom_means
        assert entry["meanOverMomSettings"] == pytest.approx(float(np.mean(mom_means)))
        assert sorted(rev_means) == pytest.approx(sorted(-m for m in mom_means))
        assert abs(entry["meanOverMomSettings"]) > 1e-9, "the figure of the trial is not the zero of a mean over all"
        assert sorted(entry) == ["meanOverMomSettings", "momSettingsWithAMean", "settings", "shape"]
    assert "meanOverSettings" not in json.dumps(result) and "meanOverAll" not in json.dumps(result)


def test_the_mom_mean_of_hand_made_figures() -> None:
    p = np.full((4, 3, 36), 0.5)
    stat = np.zeros((4, 3, 36))
    moms = [j for j, s in enumerate(cal.SETTINGS) if not s.is_placebo and s.direction == "mom"]
    revs = [j for j, s in enumerate(cal.SETTINGS) if not s.is_placebo and s.direction == "rev"]
    assert len(moms) == len(revs) == 10
    for n, j in enumerate(moms):
        stat[2, :, j] = 0.1 * (n + 1)
    for n, j in enumerate(revs):
        stat[2, :, j] = -0.1 * (n + 1)
    stat[2, 1, moms[0]] = np.nan
    summary = cal.summarize(p, p, stat)
    lean = cal._lean_rows(summary)
    entry = next(e for e in lean if e["shape"] == "explore")
    assert [r["statMean"] for r in entry["settings"]] == pytest.approx([0.1 * (n + 1) for n in range(10)])
    assert entry["meanOverMomSettings"] == pytest.approx(0.55) and entry["momSettingsWithAMean"] == 10
    assert entry["settings"][0]["panelsWithFigure"] == 3 - 1
    other = next(e for e in lean if e["shape"] == "sealed")
    assert other["meanOverMomSettings"] == 0.0


# 10. Provenance: the code digest, the ten files, the environment


def _copy_package(target: Path) -> Path:
    package = Path(cal.__file__).resolve().parent
    shutil.copytree(package, target, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"))
    return target


def test_the_code_digest_is_the_package_digest_of_x1() -> None:
    assert cal.code_digest is calibrate_x1.code_digest
    package = Path(cal.__file__).resolve().parent
    hasher = hashlib.sha256()
    names = []
    for path in sorted(package.rglob("*.py"), key=lambda p: p.relative_to(package).as_posix()):
        rel = path.relative_to(package).as_posix()
        if rel.split("/")[0] == "tests":
            continue
        names.append(rel)
        hasher.update(rel.encode() + b"\x00" + path.read_bytes() + b"\x00")
    hasher.update(calibrate_x1.r4_digest().encode("ascii"))
    assert cal.code_digest() == hasher.hexdigest()
    for name in (*cal.HASHED_FILES, "xs2_declaration.py", "calibrate_xs2.py"):
        assert name in names
    assert not any(n.startswith("tests/") for n in names)


def test_the_recorded_hashes_are_those_of_the_ten_files(tmp_path: Path) -> None:
    assert cal.HASHED_FILES == (
        "book.py",
        "costs.py",
        "synth.py",
        "calibrate_x1.py",
        "calibrate_c1m.py",
        "x1_cells.py",
        "xs2_features.py",
        "xs2_cells.py",
        "xs2_declaration.py",
        "calibrate_xs2.py",
    )
    package = Path(cal.__file__).resolve().parent
    assert (package / "costs.py").is_file()
    hashes = cal.file_hashes()
    assert list(hashes) == list(cal.HASHED_FILES)
    for name, digest in hashes.items():
        assert digest == hashlib.sha256((package / name).read_bytes()).hexdigest()
    copy = _copy_package(tmp_path / "copy")
    assert cal.file_hashes(copy) == hashes
    assert cal.code_digest(copy) == cal.code_digest()
    base = cal.code_digest(copy)
    seen = {base}
    for name in ("costs.py", "xs2_cells.py", "calibrate_xs2.py", "book.py"):
        text = (copy / name).read_text(encoding="utf-8")
        (copy / name).write_text(text + "\n# changed\n", encoding="utf-8")
        moved = cal.file_hashes(copy)
        assert moved[name] != hashes[name]
        assert {k: v for k, v in moved.items() if k != name} == {k: v for k, v in hashes.items() if k != name}
        assert cal.code_digest(copy) not in seen
        seen.add(cal.code_digest(copy))
        (copy / name).write_text(text, encoding="utf-8")
    assert cal.code_digest(copy) == base


def test_the_environment_names_the_versions() -> None:
    env = cal.environment()
    assert list(env) == ["python", "numpy", "scipy", "pandas", "machine"]
    assert env["numpy"] == np.__version__ and all(isinstance(v, str) and v for v in env.values())
    assert sorted(cal.ENVIRONMENT_KEYS) == sorted(env)


def test_the_design_hash_follows_the_runs_draws() -> None:
    assert cal.design_hash(20) != cal.design_hash(30) and cal.design_hash(20) == cal.design_hash(20)
    assert cal.design(30)["draws"] == 30


# 11. Timing


def test_timing_prints_seconds_only_on_the_timing_seed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[Any, ...]] = []

    def combo(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        assert not registered
        seen.append(("combo", seed, k, s, p, draws))
        return _fake_combo_result({"flow_and_scores": 0.25, "books": 0.5, "nulls": 1.0})

    def view(seed: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        assert not registered
        seen.append(("view", seed, s, p, draws))
        return _fake_view_result()

    monkeypatch.setattr(cal, "compute_combo", combo)
    monkeypatch.setattr(cal, "compute_view", view)
    monkeypatch.setattr(cal, "_peak_memory_mb", lambda: 321.7)
    assert cal.main(["timing", "--panels", "2"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 + 4 + 2 + 3
    assert lines[0] == "timing, panels per kind and shape: 2"
    names = ["independent explore", "independent sealed", "stressed explore", "stressed sealed"]
    pattern = r"{name}: \d+\.\d\d s per panel, of which flow and scores 0\.25, books 0\.50, nulls 1\.00"
    for line, name in zip(lines[1:5], names, strict=True):
        assert re.fullmatch(pattern.format(name=name), line), line
    assert re.fullmatch(r"view explore: \d+\.\d\d s per panel", lines[5])
    assert re.fullmatch(r"view sealed: \d+\.\d\d s per panel", lines[6])
    assert lines[7] == "peak memory: 322 MB in this process"
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d", lines[8])
    assert re.fullmatch(r"projected hours on 6 processes: \d+\.\d", lines[9])
    assert {c[1] for c in seen} == {xs2_declaration.TIMING_SEED}
    assert len([c for c in seen if c[0] == "combo"]) == 8 and len([c for c in seen if c[0] == "view"]) == 4
    assert {c[-1] for c in seen} == {500}
    assert sorted({(c[2], c[3]) for c in seen if c[0] == "combo"}) == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert sorted({(c[2], c[3]) for c in seen if c[0] == "view"}) == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert not any(any(ch in line for ch in ("p =", "count", "reject")) for line in lines)
    with pytest.raises(CalibrationError):
        cal.timing_lines(0)


def test_timing_projects_three_thousand_panels_of_each_registered_pair_and_500_of_each_view_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter(float(x) for x in range(1_000))
    monkeypatch.setattr(cal.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(
        cal,
        "compute_combo",
        lambda *a, **k: _fake_combo_result({"flow_and_scores": 0.25, "books": 1.0, "nulls": 2.0}),
    )
    monkeypatch.setattr(cal, "compute_view", lambda *a, **k: _fake_view_result())
    monkeypatch.setattr(cal, "_peak_memory_mb", lambda: 10.0)
    lines = cal.timing_lines(1)
    # Each pair and each view takes one tick of the fake clock per panel, so 1.00 s a panel everywhere.
    assert all("1.00 s per panel" in line for line in lines[1:7])
    assert lines[1].endswith("of which flow and scores 0.25, books 1.00, nulls 2.00")
    core_hours = (4 * 3_000 + 2 * 500) / 3600.0
    assert lines[8] == f"projected core-hours of the registered design: {core_hours:.1f}"
    assert lines[9] == f"projected hours on 6 processes: {core_hours / 6:.1f}"


def test_timing_writes_nothing_and_reads_the_peak_memory_in_megabytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cal, "compute_combo", lambda *a, **k: _fake_combo_result())
    monkeypatch.setattr(cal, "compute_view", lambda *a, **k: _fake_view_result())
    assert cal.main(["timing", "--panels", "1"]) == 0
    assert list(tmp_path.iterdir()) == []
    with monkeypatch.context() as patch:
        patch.setattr(cal.resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=100 * 1024 * 1024))
        patch.setattr(sys, "platform", "darwin")
        assert cal._peak_memory_mb() == pytest.approx(100.0)
        patch.setattr(cal.resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=100 * 1024))
        patch.setattr(sys, "platform", "linux")
        assert cal._peak_memory_mb() == pytest.approx(100.0)
    assert cal._peak_memory_mb() > 0.0


# 12. The command line


def test_the_command_line_runs_a_trial_of_one_shard_and_merges_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "cli"
    args = [
        "run",
        "--mode",
        "trial",
        "--seed",
        str(TEST_SEEDS[1]),
        "--panels",
        "1",
        "--draws",
        "20",
        "--out",
        str(out),
        "--revision-file",
        str(rev),
    ]
    assert cal.main(args) == 0
    assert cal.main(["merge", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "shard written:" in printed and "verdict trial" in printed
    assert (out / "calibration.json").is_file() and (out / "calibration.md").is_file()
    assert cal.main(["merge", "--out", str(out)]) == 2
    assert cal.main(["run", "--mode", "trial", "--out", str(tmp_path / "none")]) == 2
    assert not (tmp_path / "none").exists()
    with pytest.raises(SystemExit) as caught:
        cal.main(["bogus"])
    assert caught.value.code != 0
    with pytest.raises(SystemExit) as caught:
        cal.main([])
    assert caught.value.code != 0


# 13. The copied helpers, each tied to its original on the same inputs


def test_publish_and_write_bytes_atomic_are_calibrate_x1s_on_the_same_files(tmp_path: Path) -> None:
    for module, label in ((cal, "mine"), (calibrate_x1, "theirs")):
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
    assert cal._read_json(good) == calibrate_x1._read_json(good) == {"a": 1}
    for path in (listy, bad, tmp_path / "missing.json"):
        errors = []
        for module in (cal, calibrate_x1):
            with pytest.raises(CalibrationError) as caught:
                module._read_json(path)
            errors.append(str(caught.value))
        assert errors[0] == errors[1]
    folder = tmp_path / "names"
    folder.mkdir()
    for name in ("shard-1-of-2.json", "shard-0-of-2.json", "shard-0-of-2.npz", "notes.txt"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert cal._canonical_shard_jsons(folder) == calibrate_x1._canonical_shard_jsons(folder)
    (folder / "shard-01-of-2.json").write_text("{}", encoding="utf-8")
    errors = []
    for module in (cal, calibrate_x1):
        with pytest.raises(CalibrationError) as caught:
            module._canonical_shard_jsons(folder)
        errors.append(str(caught.value))
    assert errors[0] == errors[1]


def test_the_p_and_figure_check_is_calibrate_x1s_on_the_same_arrays() -> None:
    names = ("p_boot", "p_sign", "stat")
    ids = [0, 2]
    honest = {n: np.full((4, 2, 3), 0.5 if n != "stat" else 0.0) for n in names}
    cal._check_p_and_figures("f.npz", honest, names, ids, SMOKE_DRAWS)
    calibrate_x1._check_p_and_figures("f.npz", honest, names, ids, SMOKE_DRAWS)
    for case, edit in INCONSISTENT.items():
        arrays = {n: np.full((4, 4, 100), 0.5 if n != "stat" else 0.0) for n in names}
        edit(arrays["p_boot"], arrays["p_sign"], arrays["stat"])
        messages = []
        for module in (cal, calibrate_x1):
            with pytest.raises(CalibrationError) as caught:
                module._check_p_and_figures("f.npz", arrays, names, [0, 1, 2, 3], SMOKE_DRAWS)
            messages.append(str(caught.value))
        assert messages[0] == messages[1], case
    view = {f"view_{n}": a for n, a in honest.items()}
    view["view_p_boot"] = view["view_p_boot"].copy()
    view["view_p_boot"][1, 1, 2] = np.nan
    messages = []
    for module in (cal, calibrate_x1):
        with pytest.raises(CalibrationError) as caught:
            module._check_p_and_figures("f.npz", view, tuple(f"view_{n}" for n in names), ids, SMOKE_DRAWS)
        messages.append(str(caught.value))
    assert messages[0] == messages[1] and "view combo 1, panel 2, setting 2" in messages[0]


def test_num_and_the_text_helpers_are_calibrate_x1s_on_the_same_inputs() -> None:
    for value in (1.5, 0.0, -2.0, math.nan, math.inf, -math.inf, np.float32(3.25)):
        assert cal._num(value) == calibrate_x1._num(value)
    for value in (None, 0, 1.5, -0.0004, 0.12345, 12345.6789, np.float64(2.5), float("nan")):
        for digits in (0, 1, 3, 5):
            assert cal._fmt(value, digits) == calibrate_x1._fmt(value, digits)
        assert cal._fmt(value) == calibrate_x1._fmt(value)
    for check_value in (None, 0, 3, -2, 74, 0.4, 3.14159, -0.0004, np.float64(1.5), np.float32(1.5), np.int64(7)):
        assert cal._fmt_check_value(check_value) == calibrate_x1._fmt_check_value(check_value)
    rows = [
        {
            "kind": "independent",
            "shape": "explore",
            "setting": "xs2cal-tbi-L1-mom-H1-U100-q5-d0",
            "check": "level",
            "null": "studentized-block-bootstrap",
            "level": 0.01,
            "count": 75,
            "line": 74,
            "noFigure": 3,
            "reasons": ["count above the line"],
        },
        {
            "kind": "stressed",
            "shape": "sealed",
            "setting": "xs2cal-clv-L30-rev-H28-U100-q5-d0",
            "check": "meanT",
            "null": "mean tested t",
            "level": None,
            "count": 0.4123,
            "line": 0.4,
            "noFigure": 0,
            "reasons": ["mean t above the bound", "second reason"],
        },
        {
            "kind": "stressed",
            "shape": "sealed",
            "setting": "xs2cal-clv-L30-rev-H28-U100-q5-d0",
            "check": "meanT",
            "null": "mean tested t",
            "level": None,
            "count": None,
            "line": 0.4,
            "noFigure": 5,
            "reasons": ["mean t above the bound"],
        },
    ]
    for name in ("Line", "Scaled line"):
        assert cal._render_check_table(rows, name) == calibrate_x1._render_check_table(rows, name)
        assert cal._render_check_table([], name) == calibrate_x1._render_check_table([], name)


def test_the_peak_memory_reading_is_calibrate_c1ms_on_the_same_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cal.resource is calibrate_c1m.resource
    for platform, raw in (("darwin", 321 * 1024 * 1024 + 17), ("linux", 321 * 1024 + 17), ("darwin", 0)):
        with monkeypatch.context() as patch:
            patch.setattr(cal.resource, "getrusage", lambda who, raw=raw: SimpleNamespace(ru_maxrss=raw))
            patch.setattr(sys, "platform", platform)
            assert cal._peak_memory_mb() == calibrate_c1m._peak_memory_mb()
    assert cal._peak_memory_mb() > 0.0 and calibrate_c1m._peak_memory_mb() > 0.0


# 14. The module keeps the sentence about a second, fresh directory


def test_the_docstring_keeps_the_sentence_about_a_second_fresh_directory_and_describes_the_command() -> None:
    doc = " ".join((cal.__doc__ or "").split())
    assert (
        "(Nothing here stops a run in a second, fresh directory: a second attempt is visible only in the handover and "
        "in the commit, and the owner and the research lead must not allow one.)"
    ) in doc
    for word in ("run --mode registered", "run --mode trial", "merge --out DIR", "timing --panels N", "HASHED_FILES"):
        assert word in doc
    assert cal.STUDY == "xs2-calibration" and book.MIN_STAT_DAYS == 30
    assert xs2_declaration.CALIBRATION_SEED == FIVE_LITERALS[0] == 20_270_111


# The tests added by the code review of Part 2 (edits E1 to E9 of its report).


def test_each_column_of_the_settings_table_shows_its_own_field(tmp_path: Path) -> None:
    """Hand-made figures with a distinct value in every column of one level-checked row of the sealed combo."""
    plan = _on_every_line()
    plan.put(1, LEVEL2, range(0, 6), p_boot=0.005)
    plan.put(1, LEVEL2, range(6, 15), p_boot=0.04)
    plan.put(1, LEVEL2, range(3, 13), p_sign=0.005)
    plan.put(1, LEVEL2, range(13, 33), p_sign=0.04)
    plan.put(1, LEVEL2, range(0, 1_000), stat=1.0)
    plan.no_figure(1, LEVEL2, range(100, 104))
    out = _registered_dir(tmp_path, "columns", plan)
    result = cal.merge(out)
    row = result["combos"][1]["settings"][LEVEL2]
    boot = row["counts"]["studentized-block-bootstrap"]
    sign = row["counts"]["book-sign-flip"]
    hand = (2_996, 4, 6, 15, 10, 30, 3)
    assert (
        row["panelsWithFigure"],
        row["noFigure"],
        boot["0.01"],
        boot["0.05"],
        sign["0.01"],
        sign["0.05"],
        row["bothNullsAt0.01"],
    ) == hand
    md = (out / "calibration.md").read_text(encoding="utf-8")
    cells = _md_rows(md, "Settings", "independent, sealed", row["id"])
    assert cells == [
        [row["id"], *(str(v) for v in hand[:6]), "3 (line 51)", _f3(row["statMean"]), _f3(row["statSd"]), "held"]
    ]
    held = (
        "The level-checked rows are held to 74 at 0.01 and 285 at 0.05, per null, and to 51 for both nulls at 0.01 in "
        "the sealed shape (the registered lines)."
    )
    assert md.count(held) == 4
    assert "| level | 416 | 74 at 0.01 and 285 at 0.05, per null, level-checked settings | 0 |" in md
    assert "| joint | 52 | 51, both nulls at 0.01, sealed shape, level-checked settings | 0 |" in md


def test_each_column_of_the_view_table_shows_its_own_field(tmp_path: Path) -> None:
    rev = _revision(tmp_path)

    def combo(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        return _fake_combo_result()

    def view(seed: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        p_boot, p_sign, stat = np.full(2, 0.5), np.full(2, 0.5), np.zeros(2)
        for z in range(2):
            if p < 2 + z + 2 * s:
                p_boot[z] = 0.005
            if 1 <= p < 7 + z + 2 * s:
                p_sign[z] = 0.005
            stat[z] = 0.01 * p + z
            if p >= 18:
                p_boot[z] = p_sign[z] = stat[z] = np.nan
        return cal.ViewResult(p_boot=p_boot, p_sign=p_sign, stat=stat)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cal, "compute_combo", combo)
        patch.setattr(cal, "compute_view", view)
        cal.run_trial(tmp_path / "v", TEST_SEEDS[1], 20, revision_file=rev)
    result = cal.merge(tmp_path / "v")
    md = (tmp_path / "v" / "calibration.md").read_text(encoding="utf-8")
    for s, entry in enumerate(result["view"]["combos"]):
        for z, row in enumerate(entry["sizes"]):
            hand = (18, 2 + z + 2 * s, 6 + z + 2 * s, 1 + z + 2 * s)
            boot = row["counts"]["studentized-block-bootstrap"]["0.01"]
            sign = row["counts"]["book-sign-flip"]["0.01"]
            assert (row["panelsWithFigure"], boot, sign, row["bothNullsAt0.01"]) == hand
            cells = [c for c in _md_rows(md, cal.VIEW_TITLE, None, entry["shape"]) if c[1] == f"{row['size']:.2f}"]
            assert cells == [[entry["shape"], f"{row['size']:.2f}", *(str(v) for v in hand), _f3(row["statMean"])]]


def test_the_scaled_lines_of_a_trial_of_500_panels(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with fake_computation():
        cal.run_trial(tmp_path / "t500", TEST_SEEDS[1], 500, draws=SMOKE_DRAWS, revision_file=rev)
    result = cal.merge(tmp_path / "t500")
    assert result["scaledLines"] == {"0.01": 13, "0.05": 48, "joint": 9, "grossJoint": 15, "noFigure": 50}
    md = (tmp_path / "t500" / "calibration.md").read_text(encoding="utf-8")
    assert md.count("held to 13 at 0.01 and 48 at 0.05, per null, and to 9 for both nulls at 0.01") == 4
    assert md.count("are held to 15 for both nulls at 0.01 in the sealed shape") == 2
    assert md.count("Every row is held to 50 panels without a figure.") == 4
    assert "| level | 416 | 13 at 0.01 and 48 at 0.05, per null, level-checked settings | 0 |" in md


@contextlib.contextmanager
def _encoding_with_distinct_p() -> Iterator[None]:
    def combo(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        code = (10 * k + s) / 128 + p / 8_192
        return cal.ComboResult(
            p_boot=np.full(N_SET, 0.25 + code),
            p_sign=np.full(N_SET, 0.75 - code),
            stat=np.full(N_SET, 0.0),
            seconds=MappingProxyType({"flow_and_scores": 0.0, "books": 0.0, "nulls": 0.0}),
        )

    def view(seed: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        code = s / 16 + p / 8_192 + np.array([0.0, 1 / 64])
        return cal.ViewResult(p_boot=0.25 + code, p_sign=0.75 - code, stat=np.zeros(2))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cal, "compute_combo", combo)
        patch.setattr(cal, "compute_view", view)
        yield


def test_p_boot_and_p_sign_are_each_filed_under_their_own_name(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    with _encoding_with_distinct_p():
        for i in range(2):
            cal.run_trial(tmp_path / "pp", TEST_SEEDS[3], 7, i, 2, draws=SMOKE_DRAWS, revision_file=rev)
    _, arrays = cal.load_shards(tmp_path / "pp")
    for c, (k, s) in enumerate(cal.combos()):
        for p in range(7):
            code = (10 * k + s) / 128 + p / 8_192
            assert arrays["p_boot"][c, p, 0] == 0.25 + code and arrays["p_sign"][c, p, 0] == 0.75 - code
    for s in range(2):
        for p in range(7):
            for z in range(2):
                code = s / 16 + p / 8_192 + z / 64
                assert arrays["view_p_boot"][s, p, z] == 0.25 + code
                assert arrays["view_p_sign"][s, p, z] == 0.75 - code


def test_a_data_file_whose_panel_list_alone_is_wrong_is_refused(trial_dirs: tuple[Path, Path], tmp_path: Path) -> None:
    shards, _ = trial_dirs
    broken = tmp_path / "reversed"
    shutil.copytree(shards, broken)
    _rewrite_npz(broken, 0, lambda c: {**c, "panels": c["panels"][::-1].copy()})
    with pytest.raises(CalibrationError, match="exactly its panels"):
        cal.merge(broken)


def test_the_registered_mode_names_the_option_it_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    never = tmp_path / "never"
    for option, value in (("--seed", "5"), ("--panels", "3"), ("--draws", "10"), ("--revision-file", "/x")):
        assert cal.main(["run", "--mode", "registered", "--out", str(never), "--shard", "0/1", option, value]) == 2
        assert f"the registered mode has no {option} option" in capsys.readouterr().err
    assert not never.exists()


def test_a_p_just_below_one_over_draws_plus_one_is_refused_by_both_copies() -> None:
    names = ("p_boot", "p_sign", "stat")
    arrays = {n: np.full((4, 2, 3), 0.5 if n != "stat" else 0.0) for n in names}
    arrays["p_sign"][2, 1, 1] = (1.0 / (SMOKE_DRAWS + 1)) * (1 - 1e-9)
    for module in (cal, calibrate_x1):
        with pytest.raises(CalibrationError, match="inconsistent"):
            module._check_p_and_figures("f.npz", arrays, names, [0, 2], SMOKE_DRAWS)


def test_a_registered_merge_refuses_other_draws_or_panels_with_the_registered_seed(tmp_path: Path) -> None:
    for label, total, draws in (("draws", 3_000, 20), ("panels", 10, 500)):
        out = tmp_path / label
        _write_pair(
            out,
            mode="registered",
            seed=TEST_SEEDS[0],
            total=total,
            draws=draws,
            meta_edit=lambda meta: meta.update(seed=FIVE_SEEDS[0]),
        )
        with pytest.raises(CalibrationError, match="registered shards must carry"):
            cal.merge(out)


def test_fmt_with_n_is_calibrate_c1ms_on_the_same_inputs() -> None:
    for mean in (None, 0.0, -0.4125, 1.23456, np.float64(2.5)):
        for n in (0, 1, 2_996):
            assert cal._fmt_with_n(mean, n) == calibrate_c1m._fmt_with_n(mean, n)
