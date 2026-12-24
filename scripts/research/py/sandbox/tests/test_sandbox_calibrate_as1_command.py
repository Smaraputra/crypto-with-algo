"""Tests for the command of sandbox.calibrate_as1 (part 2: the command line, shards, runners and timing), on synthetic
data only. They are tests 1 to 7, 11 and 13 to 15 of section 7.2 of build brief 62h.

No test here computes anything on a reserved seed. An autouse fixture replaces the four panel functions with guards that
raise for any seed of `as1_declaration.OWN_SEEDS` or `as1_declaration.SEEDS_IN_USE` and for `registered=True`, and a
second autouse fixture of module scope refuses any generator whose first seed is reserved. A test of the registered mode
runs with `compute_combo` and `compute_view` replaced by fakes that return hand-made arrays, or reaches a refusal or the
guard. A test of the timing command replaces the computation by a fake. The one real trial uses the tiny shapes of this
file, 2 panels and 8 draws. Every seed this file hands to a function lies in its own block (`SEED_BLOCKS`), and the
registered seeds are read from the declaration and replaced by test seeds before a runner sees them.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import math
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pytest

from sandbox import as1_declaration as decl
from sandbox import calibrate_as1 as cal
from sandbox import calibrate_x1, runner, synth
from sandbox.calibrate_as1 import CalibrationError

# The seed blocks of the four test files of AS1's calibration (R4). Both Part 2 files hold the same table (F4).
SEED_BLOCKS = {
    "test_sandbox_calibrate_as1.py": (49290, 49309),
    "test_sandbox_calibrate_as1_rules.py": (49310, 49319),
    "test_sandbox_calibrate_as1_command.py": (49320, 49334),
    "test_sandbox_calibrate_as1_merge.py": (49335, 49349),
}
SEED_WRITE = 49320
SEED_CAL = 49321
SEED_VIEW = 49322
SEED_TIMING = 49323
SEED_TRIAL = 49324
SEED_TIMED = 49325
SEED_OTHER_VIEW = 49326
SEED_REFUSAL_CAL = 49327
SEED_REFUSAL_VIEW = 49328
SEED_REFUSAL_OTHER = 49329
SEED_DIGEST = 49330
SEED_SCALED = 49331
SEED_MAIN = 49332
SEED_ENCODED = 49333
THRESHOLD = 10**4
DRAWS = 8
SMOKE_PANELS = 2
SHA = "a" * 40
SOURCE = Path(cal.__file__).resolve()
RESERVED_FIRST = frozenset((*decl.OWN_SEEDS, *decl.SEEDS_IN_USE))
N_SET = cal.N_SETTINGS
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

# G1: the two tiny rows of the shape table, as in the Part 1 files.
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


@pytest.fixture(autouse=True)
def _tiny_shapes_everywhere() -> Iterator[None]:
    """The design hash covers the shape table, so every test (the merges too) sees the same tiny table."""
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


def _revision(tmp_path: Path, name: str = "REVISION", sha: str = SHA) -> Path:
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


def _fake_view_result() -> cal.ViewResult:
    return cal.ViewResult(p_boot=np.full(2, 0.5), p_sign=np.full(2, 0.5), stat=np.zeros(2))


@contextlib.contextmanager
def fake_computation(seconds: dict[str, float] | None = None) -> Iterator[list[tuple[Any, ...]]]:
    """Replace `compute_combo` and `compute_view` of the module with fakes that return hand-made arrays and record every
    call. The registered mode is run only inside this block or inside a refusal check."""
    seen: list[tuple[Any, ...]] = []

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        seen.append(("combo", seed, kind_index, shape_index, panel_index, draws, registered))
        return _fake_combo_result(seconds)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        seen.append(("view", seed, shape_index, panel_index, draws, registered))
        return _fake_view_result()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cal, "compute_combo", combo)
        patch.setattr(cal, "compute_view", view)
        yield seen


def _hand_arrays(n_panels: int, n_views: int) -> dict[str, np.ndarray]:
    return {
        name: np.full(cal._array_shape(name, n_panels, n_views), 0.5 if name.endswith(("p_boot", "p_sign")) else 0.0)
        for name in (*cal.ARRAY_NAMES, *cal.VIEW_ARRAY_NAMES)
    }


# 1. The command line


def test_the_parser_has_the_three_subcommands_and_their_options() -> None:
    parser = cal.build_parser()
    trial = parser.parse_args(
        ["run", "--mode", "trial", "--out", "o", "--seed", "1", "--panels", "2", "--draws", "3", "--shard", "0/1"]
    )
    assert (trial.command, trial.mode, trial.seed, trial.panels, trial.draws, trial.shard) == (
        "run",
        "trial",
        1,
        2,
        3,
        "0/1",
    )
    assert parser.parse_args(["run", "--mode", "trial", "--out", "o", "--revision-file", "r"]).revision_file == "r"
    assert parser.parse_args(["merge", "--out", "o"]).command == "merge"
    assert parser.parse_args(["timing", "--panels", "4"]).panels == 4
    for argv in (["bogus"], [], ["run", "--out", "o"], ["merge"], ["timing"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_the_registered_mode_refuses_every_seed_panel_draws_and_revision_option_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    never = tmp_path / "never"
    base = ["run", "--mode", "registered", "--shard", "0/1", "--out", str(never)]
    for option, value in (
        ("--seed", "49320"),
        ("--panels", "3"),
        ("--draws", "10"),
        ("--revision-file", "/nonexistent"),
    ):
        with fake_computation() as seen:
            assert cal.main([*base, option, value]) == 2
        assert seen == []
        assert f"the registered mode has no {option} option" in capsys.readouterr().err
    assert not never.exists()


def test_no_add_argument_call_holds_the_word_explore_or_seal() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    calls = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
    ]
    assert len(calls) == 9
    for call in calls:
        segment = ast.get_source_segment(text, call)
        assert segment is not None
        assert not re.search(r"explore|seal", segment, flags=re.IGNORECASE), segment


# 2. The shard spec


def test_the_shard_spec_is_x1s_and_the_panels_split_over_six_shards() -> None:
    assert cal.parse_shard_spec is calibrate_x1.parse_shard_spec
    assert cal.parse_shard_spec("0/6") == (0, 6)
    for bad in ("6/6", "-1/6", "a/b", "0/0"):
        with pytest.raises(CalibrationError):
            cal.parse_shard_spec(bad)
    panels = [cal.expected_panels(i, 6, cal.REGISTERED_PANELS) for i in range(6)]
    assert [len(p) for p in panels] == [500] * 6 and sum(len(p) for p in panels) == 3_000
    assert sorted(p for part in panels for p in part) == list(range(3_000))
    assert cal.view_total(cal.REGISTERED_PANELS) == 500
    views = [cal.expected_panels(i, 6, cal.view_total(cal.REGISTERED_PANELS)) for i in range(6)]
    assert [len(v) for v in views] == [84, 84, 83, 83, 83, 83]
    assert sorted(p for part in views for p in part) == list(range(500))


# 3. Writing a shard


def test_a_shard_is_written_data_first_with_the_stated_arrays_and_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_seeds(monkeypatch, calibration=SEED_WRITE, view=SEED_VIEW)
    written: list[str] = []
    real_publish = cal._publish

    def publish(tmp: Path, final: Path) -> None:
        written.append(final.name)
        real_publish(tmp, final)

    monkeypatch.setattr(cal, "_publish", publish)
    meta = cal._meta("registered", cal.CALIBRATION_SEED, cal.VIEW_SEED, 0, 1, 2, DRAWS, SHA)
    path = cal.write_shard(tmp_path, meta, [0, 1], [0, 1], _hand_arrays(2, 2))
    assert written == ["shard-0-of-1.npz", "shard-0-of-1.json"] and path.name == "shard-0-of-1.json"
    with np.load(tmp_path / "shard-0-of-1.npz") as data:
        assert sorted(data.files) == sorted(
            ["panels", "view_panels", "p_boot", "p_sign", "stat", "view_p_boot", "view_p_sign", "view_stat"]
        )
        for name in ("panels", "view_panels"):
            assert data[name].dtype == np.int64 and data[name].tolist() == [0, 1]
        for name in ("p_boot", "p_sign"):
            assert data[name].dtype == np.float64 and data[name].shape == (4, 2, 46)
        assert data["stat"].dtype == np.float32 and data["stat"].shape == (4, 2, 46)
        for name in ("view_p_boot", "view_p_sign"):
            assert data[name].dtype == np.float64 and data[name].shape == (2, 2, 2)
        assert data["view_stat"].dtype == np.float32 and data["view_stat"].shape == (2, 2, 2)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["shard"], record["of"], record["seed"], record["viewSeed"]) == (0, 1, SEED_WRITE, SEED_VIEW)
    assert record["npzSha256"] == hashlib.sha256((tmp_path / "shard-0-of-1.npz").read_bytes()).hexdigest()
    assert record["designHash"] == cal.design_hash(DRAWS) and record["codeDigest"] == calibrate_x1.code_digest()
    assert record["fileSha256"] == cal.file_hashes() and len(record["fileSha256"]) == 11
    assert record["environment"] == cal.environment() and record["study"] == "as1-calibration"
    assert record["settings"] == 46 and record["viewSizes"] == [0.10, 0.02]
    with pytest.raises(ValueError, match="exactly"):
        cal.write_shard(tmp_path / "x", meta, [0, 1], [0, 1], {})
    bad = _hand_arrays(2, 2)
    bad["p_boot"] = bad["p_boot"][:, :, :45]
    with pytest.raises(ValueError, match="p_boot must have shape"):
        cal.write_shard(tmp_path / "y", meta, [0, 1], [0, 1], bad)


# 4. The registered mode


def test_the_registered_mode_passes_the_module_seeds_to_every_panel_of_its_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_seeds(monkeypatch, calibration=SEED_CAL, view=SEED_VIEW, timing=SEED_TIMING)
    rev = _revision(tmp_path)
    with fake_computation() as seen:
        path = cal.run_registered(tmp_path / "out", 3, 200, revision_file=rev)
    panels = list(range(3, 3_000, 200))
    views = [3, 203, 403]
    combos = [c for c in seen if c[0] == "combo"]
    view_calls = [c for c in seen if c[0] == "view"]
    assert len(combos) == 4 * len(panels) and len(view_calls) == 2 * len(views)
    assert {c[1] for c in combos} == {SEED_CAL} and {c[1] for c in view_calls} == {SEED_VIEW}
    assert {c[-1] for c in seen} == {True}
    assert {c[5] for c in combos} == {500} and {c[4] for c in view_calls} == {500}
    assert sorted((c[2], c[3], c[4]) for c in combos) == sorted((k, s, p) for k, s in cal.combos() for p in panels)
    assert sorted((c[2], c[3]) for c in view_calls) == sorted((s, p) for s in (0, 1) for p in views)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["mode"], record["seed"], record["viewSeed"]) == ("registered", SEED_CAL, SEED_VIEW)
    assert (record["panelsTotal"], record["viewPanelsTotal"], record["draws"]) == (3_000, 500, 500)
    assert record["panels"] == panels and record["viewPanels"] == views and record["commit"] == SHA
    assert "TRIAL" not in record["banner"]


def test_the_registered_mode_under_the_real_seeds_stops_at_the_guard_before_any_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "fresh"
    with pytest.raises(RegisteredRunBlocked):
        cal.run_registered(out, 0, 4, revision_file=rev)
    assert list(out.iterdir()) == []


def test_the_registered_mode_refuses_another_seed_or_view_seed_before_any_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_seeds(monkeypatch, calibration=SEED_REFUSAL_CAL, view=SEED_REFUSAL_VIEW)
    rev = _revision(tmp_path)
    out = tmp_path / "other"
    with fake_computation() as seen:
        with pytest.raises(CalibrationError, match="registered seed only"):
            cal._run_shard(out, "registered", SEED_REFUSAL_OTHER, SEED_REFUSAL_VIEW, 3_000, 500, 0, 1, rev)
        with pytest.raises(CalibrationError, match="registered view seed only"):
            cal._run_shard(out, "registered", SEED_REFUSAL_CAL, SEED_REFUSAL_OTHER, 3_000, 500, 0, 1, rev)
        with pytest.raises(CalibrationError, match="--shard needs"):
            cal.run_registered(out, 2, 2, revision_file=rev)
    assert seen == [] and not out.exists()


# 5. The registered mode refuses a folder of another run


def test_the_registered_mode_refuses_a_folder_that_holds_a_shard_or_a_result_of_another_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_seeds(monkeypatch, calibration=SEED_REFUSAL_CAL, view=SEED_REFUSAL_VIEW)
    rev = _revision(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    meta = cal._meta("registered", SEED_REFUSAL_CAL, SEED_REFUSAL_VIEW, 1, 2, 3_000, 500, SHA)
    with fake_computation() as seen:
        for key, value in (
            ("designHash", "0" * 64),
            ("seed", SEED_REFUSAL_OTHER),
            ("viewSeed", SEED_REFUSAL_OTHER),
            ("commit", "b" * 40),
            ("mode", "trial"),
        ):
            record = out / "shard-1-of-2.json"
            record.write_text(json.dumps({**meta, key: value}), encoding="utf-8")
            with pytest.raises(CalibrationError, match=f"another {key}, this directory belongs to another run"):
                cal.run_registered(out, 0, 2, revision_file=rev)
            assert sorted(p.name for p in out.iterdir()) == ["shard-1-of-2.json"]
            record.unlink()
        for name in ("calibration.json", "calibration.md"):
            (out / name).write_text("x", encoding="utf-8")
            with pytest.raises(CalibrationError, match="calibration.json exists"):
                cal.run_registered(out, 0, 2, revision_file=rev)
            (out / name).unlink()
    assert seen == [] and list(out.iterdir()) == []


def test_the_registered_mode_refuses_a_folder_that_holds_a_trial_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_seeds(monkeypatch, calibration=SEED_REFUSAL_CAL, view=SEED_REFUSAL_VIEW)
    rev = _revision(tmp_path)
    out = tmp_path / "trial-first"
    with fake_computation():
        cal.run_trial(out, SEED_TRIAL, 2, 1, 2, draws=DRAWS, revision_file=rev)
    before = sorted(p.name for p in out.iterdir())
    with fake_computation() as seen, pytest.raises(CalibrationError, match="another run"):
        cal.run_registered(out, 0, 2, revision_file=rev)
    assert seen == [] and sorted(p.name for p in out.iterdir()) == before


def test_a_folder_refuses_a_second_run_of_a_shard_and_every_other_provenance(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "twice"
    with fake_computation():
        cal.run_trial(out, SEED_TRIAL, 2, 0, 2, draws=DRAWS, revision_file=rev)
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    with fake_computation() as seen:
        with pytest.raises(CalibrationError, match="already exists, nothing is overwritten"):
            cal.run_trial(out, SEED_TRIAL, 2, 0, 2, draws=DRAWS, revision_file=rev)
        assert {p.name: p.read_bytes() for p in out.iterdir()} == before
        # A data file without its record blocks the shard as well.
        (out / "shard-0-of-2.json").unlink()
        with pytest.raises(CalibrationError, match="already exists, nothing is overwritten"):
            cal.run_trial(out, SEED_TRIAL, 2, 0, 2, draws=DRAWS, revision_file=rev)
        meta = cal._meta("trial", SEED_TRIAL, SEED_TRIAL, 1, 2, 2, DRAWS, SHA)
        for key, value in (
            ("format", 2),
            ("study", "xs2-calibration"),
            ("of", 3),
            ("codeDigest", "b" * 64),
            ("fileSha256", {**meta["fileSha256"], "book.py": "0" * 64}),
            ("environment", {**meta["environment"], "numpy": "0.0.1"}),
            ("panelsTotal", 3),
            ("viewPanelsTotal", 3),
            ("draws", DRAWS + 1),
        ):
            folder = tmp_path / f"other-{key}"
            folder.mkdir()
            (folder / "shard-1-of-2.json").write_text(json.dumps({**meta, key: value}), encoding="utf-8")
            with pytest.raises(CalibrationError, match=f"another {key}, this directory belongs to another run"):
                cal.run_trial(folder, SEED_TRIAL, 2, 0, 2, draws=DRAWS, revision_file=rev)
            assert [p.name for p in folder.iterdir()] == ["shard-1-of-2.json"]
    assert seen == []


def test_a_missing_or_malformed_revision_is_refused_before_the_folder(tmp_path: Path) -> None:
    bad = _revision(tmp_path, name="BAD", sha="not a sha")
    with fake_computation() as seen:
        for revision in (tmp_path / "missing", bad):
            with pytest.raises(runner.RunnerError, match="not named"):
                cal.run_registered(tmp_path / "x", 0, 1, revision_file=revision)
            with pytest.raises(runner.RunnerError, match="not named"):
                cal.run_trial(tmp_path / "x", SEED_TRIAL, 1, revision_file=revision)
    assert seen == [] and not (tmp_path / "x").exists()


# 6. The trial mode


def test_the_trial_refuses_every_reserved_seed_before_any_file_or_panel(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    small = sorted(v for v in decl.SEEDS_IN_USE if v < THRESHOLD)
    assert len(small) >= 4
    refused = (
        decl.CALIBRATION_SEED,
        decl.VIEW_SEED,
        decl.MODULE_SEED,
        decl.SIGN_SEED,
        decl.CALIBRATION_TIMING_SEED,
        decl.STUDY_TIMING_SEED,
        decl.SEEDS_IN_USE[0],
        decl.RESERVED_BLOCK[0],
        *small,
    )
    for n, seed in enumerate(refused):
        with fake_computation() as seen:
            with pytest.raises(CalibrationError, match="never uses"):
                cal.run_trial(tmp_path / f"t{n}", seed, 1, revision_file=rev)
            argv = ["run", "--mode", "trial", "--seed", str(seed), "--panels", "1", "--out", str(tmp_path / f"u{n}")]
            assert cal.main([*argv, "--revision-file", str(rev)]) == 2
        assert seen == []
        assert not (tmp_path / f"t{n}").exists() and not (tmp_path / f"u{n}").exists()
    for bad in ({"panels": 0}, {"draws": 0}):
        with pytest.raises(CalibrationError, match="positive"):
            cal.run_trial(tmp_path / "p", SEED_TRIAL, **{"panels": 1, **bad}, revision_file=rev)
    for spec in ((1, 1), (-1, 2), (0, 0)):
        with pytest.raises(CalibrationError, match="--shard needs"):
            cal.run_trial(tmp_path / "p", SEED_TRIAL, 1, *spec, revision_file=rev)
    assert not (tmp_path / "p").exists()


def test_the_trial_checks_its_seed_before_any_panel_and_passes_it_to_the_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real_check = cal.check_trial_seed

    def check(seed: int) -> None:
        order.append("check")
        real_check(seed)

    monkeypatch.setattr(cal, "check_trial_seed", check)
    rev = _revision(tmp_path)
    with fake_computation() as seen:
        monkeypatch.setattr(cal, "read_commit", lambda path: order.append("commit") or SHA)
        cal.run_trial(tmp_path / "t", SEED_TRIAL, 3, 1, 2, draws=DRAWS, revision_file=rev)
    assert order[0] == "check" and order.index("commit") > order.index("check")
    assert {c[1] for c in seen} == {SEED_TRIAL} and {c[-1] for c in seen} == {False}
    assert [c[1] for c in seen if c[0] == "view"] == [SEED_TRIAL] * 2
    assert {c[4] for c in seen if c[0] == "combo"} == {1} and {c[3] for c in seen if c[0] == "view"} == {1}
    record = json.loads((tmp_path / "t" / "shard-1-of-2.json").read_text(encoding="utf-8"))
    assert (record["mode"], record["seed"], record["viewSeed"]) == ("trial", SEED_TRIAL, SEED_TRIAL)
    assert "TRIAL" in record["banner"] and "verdict" not in record


def test_a_trial_refuses_a_view_seed_that_is_not_its_seed_before_anything(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "other"
    with (
        fake_computation() as seen,
        pytest.raises(CalibrationError, match="view seed of a trial is its seed") as caught,
    ):
        cal._run_shard(out, "trial", SEED_TRIAL, SEED_OTHER_VIEW, 2, DRAWS, 0, 1, rev)
    assert not isinstance(caught.value, runner.RunnerError)
    assert seen == [] and not out.exists()


def test_a_real_trial_of_two_panels_writes_and_merges_without_a_verdict(tmp_path: Path) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "real"
    cal.run_trial(out, SEED_TRIAL, SMOKE_PANELS, draws=DRAWS, revision_file=rev)
    record = json.loads((out / "shard-0-of-1.json").read_text(encoding="utf-8"))
    assert (record["mode"], record["seed"], record["panelsTotal"]) == ("trial", SEED_TRIAL, SMOKE_PANELS)
    with np.load(out / "shard-0-of-1.npz") as data:
        assert data["p_boot"].shape == (4, 2, 46) and data["view_stat"].shape == (2, 2, 2)
        finite = np.isfinite(data["p_boot"])
        assert finite.sum() > 0 and np.array_equal(finite, np.isfinite(data["stat"]))
        low = 1.0 / (DRAWS + 1)
        assert ((data["p_boot"][finite] >= low) & (data["p_boot"][finite] <= 1.0)).all()
    result = cal.merge(out)
    assert result["verdict"] == "trial" and "failedChecks" not in result and "aboveScaledLine" in result
    assert result["scaledLines"] == {"0.01": 1, "0.05": 1, "joint": 1, "grossJoint": 1, "noFigure": 1}
    for name in ("calibration.json", "calibration.md"):
        text = (out / name).read_text(encoding="utf-8")
        assert "TRIAL, not the registered calibration" in text
        assert "Verdict: PASS" not in text and "Verdict: FAIL" not in text


def test_a_shard_files_each_array_under_its_own_name_combo_panel_and_view_shape_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fakes encode their arguments in exact binary fractions, so a swapped name, combo, panel or size shows."""

    def combo(seed: int, k: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        code = (10 * k + s) / 128 + p / 8_192
        return cal.ComboResult(
            p_boot=np.full(N_SET, 0.25 + code),
            p_sign=np.full(N_SET, 0.75 - code),
            stat=np.full(N_SET, 100.0 * k + 10.0 * s + p / 1_024),
            seconds=MappingProxyType({"flow_and_scores": 0.0, "books": 0.0, "nulls": 0.0}),
        )

    def view(seed: int, s: int, p: int, draws: int, *, registered: bool = False) -> Any:
        code = s / 16 + p / 8_192 + np.array([0.0, 1 / 64])
        stat = 10.0 * s + p / 1_024 + np.array([0.0, 1.0])
        return cal.ViewResult(p_boot=0.25 + code, p_sign=0.75 - code, stat=stat)

    monkeypatch.setattr(cal, "compute_combo", combo)
    monkeypatch.setattr(cal, "compute_view", view)
    rev = _revision(tmp_path)
    out = tmp_path / "encoded"
    for i in range(2):
        cal.run_trial(out, SEED_ENCODED, 7, i, 2, draws=DRAWS, revision_file=rev)
    with np.load(out / "shard-1-of-2.npz") as data:
        assert data["panels"].tolist() == data["view_panels"].tolist() == [1, 3, 5]
        assert data["stat"][2, 1, 0] == 100.0 + 3 / 1_024 and data["view_stat"][1, 2, 1] == 11.0 + 5 / 1_024
    _, arrays = cal.load_shards(out)
    for c, (k, s) in enumerate(((0, 0), (0, 1), (1, 0), (1, 1))):
        for p in range(7):
            code = (10 * k + s) / 128 + p / 8_192
            assert (arrays["p_boot"][c, p] == 0.25 + code).all(), (c, p)
            assert (arrays["p_sign"][c, p] == 0.75 - code).all(), (c, p)
            assert (arrays["stat"][c, p] == 100.0 * k + 10.0 * s + p / 1_024).all(), (c, p)
    for s in range(2):
        for p in range(7):
            for z in range(2):
                code = s / 16 + p / 8_192 + z / 64
                assert arrays["view_p_boot"][s, p, z] == 0.25 + code
                assert arrays["view_p_sign"][s, p, z] == 0.75 - code
                assert arrays["view_stat"][s, p, z] == 10.0 * s + p / 1_024 + z


# 7. The scaled lines of 500 panels


def test_the_scaled_lines_of_a_trial_of_500_panels(tmp_path: Path) -> None:
    lines = (cal.LINES[0.01], cal.LINES[0.05], cal.JOINT_LINE, cal.GROSS_JOINT_LINE, cal.NO_FIGURE_LINE)
    assert [cal.scaled_line(line, 500) for line in lines] == [13, 48, 9, 15, 50]
    assert [math.ceil(line * 500 / 3_000) for line in lines] == [13, 48, 9, 15, 50]
    rev = _revision(tmp_path)
    with fake_computation():
        cal.run_trial(tmp_path / "t500", SEED_SCALED, 500, draws=DRAWS, revision_file=rev)
    result = cal.merge(tmp_path / "t500")
    assert result["scaledLines"] == {"0.01": 13, "0.05": 48, "joint": 9, "grossJoint": 15, "noFigure": 50}
    md = (tmp_path / "t500" / "calibration.md").read_text(encoding="utf-8")
    assert md.count("held to 13 at 0.01 and 48 at 0.05, per null, and to 9 for both nulls at 0.01") == 4
    assert md.count("are held to 15 for both nulls at 0.01 in the sealed shape") == 2
    assert md.count("Every row is held to 50 panels without a figure.") == 4


# 11. Timing


def test_timing_prints_seconds_and_peak_memory_only_on_the_timing_seed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    patch_seeds(monkeypatch, timing=SEED_TIMED)
    monkeypatch.setattr(cal, "_peak_memory_mb", lambda: 321.7)
    monkeypatch.chdir(tmp_path)
    with fake_computation({"flow_and_scores": 0.25, "books": 0.5, "nulls": 1.0}) as seen:
        lines = cal.timing_lines(2)
    assert len(lines) == 1 + 4 + 2 + 3
    assert lines[0] == "timing, panels per kind and shape: 2"
    names = ["independent explore", "independent sealed", "stressed explore", "stressed sealed"]
    pattern = r"{name}: \d+\.\d\d s per panel, of which flow_and_scores 0\.25, books 0\.50, nulls 1\.00"
    for line, name in zip(lines[1:5], names, strict=True):
        assert re.fullmatch(pattern.format(name=name), line), line
    assert re.fullmatch(r"view explore: \d+\.\d\d s per panel", lines[5])
    assert re.fullmatch(r"view sealed: \d+\.\d\d s per panel", lines[6])
    assert lines[7] == "peak memory: 322 MB in this process"
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d", lines[8])
    assert re.fullmatch(r"projected hours on 6 processes: \d+\.\d", lines[9])
    assert {c[1] for c in seen} == {SEED_TIMED} and {c[-1] for c in seen} == {False}
    assert len([c for c in seen if c[0] == "combo"]) == 8 and len([c for c in seen if c[0] == "view"]) == 4
    assert {c[5] for c in seen if c[0] == "combo"} == {500} and {c[4] for c in seen if c[0] == "view"} == {500}
    assert not any(word in line for line in lines for word in ("p =", "p value", "count", "reject", "stat"))
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(CalibrationError, match="positive"):
        cal.timing_lines(0)


def test_timing_projects_3000_panels_of_each_pair_and_500_of_each_view_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_seeds(monkeypatch, timing=SEED_TIMED)
    ticks = iter(float(x) for x in range(1_000))
    monkeypatch.setattr(cal.time, "perf_counter", lambda: next(ticks))
    with fake_computation({"flow_and_scores": 0.25, "books": 1.0, "nulls": 2.0}):
        lines = cal.timing_lines(4)
    # Each pair and each view shape takes one tick of the fake clock for its 4 panels, so 0.25 s per panel everywhere.
    assert all("0.25 s per panel" in line for line in lines[1:7])
    core_hours = 0.25 * (4 * 3_000 + 2 * 500) / 3_600
    assert lines[8] == f"projected core-hours of the registered design: {core_hours:.1f}"
    assert lines[9] == f"projected hours on 6 processes: {core_hours / 6:.1f}"


# 13. The code digest


def test_the_record_holds_the_code_digest_and_the_merge_refuses_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rev = _revision(tmp_path)
    out = tmp_path / "digest"
    with fake_computation():
        cal.run_trial(out, SEED_DIGEST, 2, draws=DRAWS, revision_file=rev)
    record = json.loads((out / "shard-0-of-1.json").read_text(encoding="utf-8"))
    assert record["codeDigest"] == calibrate_x1.code_digest()
    assert cal.code_digest is calibrate_x1.code_digest
    copy = tmp_path / "package"
    shutil.copytree(SOURCE.parent, copy, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"))
    assert cal.code_digest(copy) == cal.code_digest()
    with open(copy / "calibrate_as1.py", "a", encoding="utf-8") as handle:
        handle.write("\n# changed\n")
    assert cal.code_digest(copy) != cal.code_digest()
    with monkeypatch.context() as patch:
        patch.setattr(cal, "code_digest", lambda: "f" * 64)
        with pytest.raises(CalibrationError, match="the code that made the shards is not the code that merges them"):
            cal.merge(out)
    assert not (out / "calibration.json").exists() and not (out / "calibration.md").exists()


# 14. No real data, the command included


def test_the_module_names_no_loader_no_token_and_takes_no_other_path() -> None:
    text = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(text)
    for token in ("EXPLORE_END", "explore_end", "exploreEnd"):
        assert token not in text
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    assert not names & set(LOADERS) and not names & {"pulls", "measures", "environ", "getenv"}
    allowed_members = {"as1_declaration", "as1_features", "book", "calibrate_x1", "synth"}
    allowed_names = {
        "sandbox.calibrate_c1m": {"Ar1", "ar1_matrix"},
        "sandbox.runner": {"REVISION_FILE", "RunnerError", "read_commit"},
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            members = {alias.name for alias in node.names}
            if module == "sandbox":
                assert members <= allowed_members, members
            elif module.startswith("sandbox") and module != "sandbox.calibrate_x1":
                assert members <= allowed_names[module], (module, members)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path":
            assert not any(isinstance(arg, ast.Constant) for arg in node.args), node.lineno
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not node.value.startswith(("/", "~")), node.value
    options = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
    }
    assert options == {"--mode", "--out", "--shard", "--seed", "--panels", "--draws", "--revision-file"}
    assert cal.read_commit is runner.read_commit and cal.REVISION_FILE is runner.REVISION_FILE
    assert cal.RunnerError is runner.RunnerError


# 15. main


def test_main_times_runs_a_trial_and_merges_it_and_refuses_a_registered_run_without_its_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    patch_seeds(monkeypatch, timing=SEED_TIMED)
    rev = _revision(tmp_path)
    out = tmp_path / "cli"
    trial = ["run", "--mode", "trial", "--seed", str(SEED_MAIN), "--panels", "1", "--draws", str(DRAWS)]
    with fake_computation():
        assert cal.main(["timing", "--panels", "1"]) == 0
        assert cal.main([*trial, "--out", str(out), "--revision-file", str(rev)]) == 0
        assert cal.main(["merge", "--out", str(out)]) == 0
        printed = capsys.readouterr().out
        assert "shard written:" in printed and "verdict trial" in printed
        assert cal.main(["merge", "--out", str(out)]) == 2
        assert cal.main(["run", "--mode", "trial", "--out", str(tmp_path / "none")]) == 2
        with pytest.raises(SystemExit) as caught:
            cal.main(["run", "--mode", "registered", "--shard", "0/1"])
        assert caught.value.code != 0
        assert cal.main(["run", "--mode", "registered", "--out", str(tmp_path / "none")]) == 2
        assert "--shard <i>/<n> is required" in capsys.readouterr().err
    assert not (tmp_path / "none").exists()
    assert (out / "calibration.json").is_file() and (out / "calibration.md").is_file()
