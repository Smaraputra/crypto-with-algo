"""Tests for the merge, the report, the verdict and the file hashes of sandbox.calibrate_as1 (part 2), on hand-made
arrays only. They are tests 8 to 10, 12 and 16 of section 7.2 of build brief 62h, with the ties of the copied helpers to
`calibrate_xs2`.

No test here computes a panel. The autouse guards of the command file are copied: the four panel functions raise for any
seed of `as1_declaration.OWN_SEEDS` or `as1_declaration.SEEDS_IN_USE` and for `registered=True`, and no generator is
built on a reserved seed. The registered seeds are replaced by test seeds of this file's block before a registered run
is written or merged. The scan of the seed literals reads the two Part 2 test files with `ast`, takes only the integer
constants whose type is exactly `int`, skips the one module level `SEED_BLOCKS` assignment of a file, holds every other
integer to the reserved set, and every integer at or above 10 ** 4 to the block of that file.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import math
import re
import shutil
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import as1_declaration as decl
from sandbox import calibrate_as1 as cal
from sandbox import calibrate_c1m, calibrate_xs2, synth
from sandbox.calibrate_as1 import CalibrationError

# The seed blocks of the four test files of AS1's calibration (R4). Both Part 2 files hold the same table (F4).
SEED_BLOCKS = {
    "test_sandbox_calibrate_as1.py": (49290, 49309),
    "test_sandbox_calibrate_as1_rules.py": (49310, 49319),
    "test_sandbox_calibrate_as1_command.py": (49320, 49334),
    "test_sandbox_calibrate_as1_merge.py": (49335, 49349),
}
SEED_RUN = 49335
SEED_RUN_VIEW = 49336
SEED_TRIAL = 49337
SEED_OTHER = 49338
THRESHOLD = 10**4
DRAWS = 8
SHA = "a" * 40
HERE = Path(__file__).resolve().parent
SOURCE = Path(cal.__file__).resolve()
PART_1_FILES = ("test_sandbox_calibrate_as1.py", "test_sandbox_calibrate_as1_rules.py")
PART_2_FILES = ("test_sandbox_calibrate_as1_command.py", "test_sandbox_calibrate_as1_merge.py")
RESERVED_FIRST = frozenset((*decl.OWN_SEEDS, *decl.SEEDS_IN_USE))
CHANCE_LITERAL = (
    "Chances of failing by sampling alone (n = 3, XS2 draft 3 case B): about 0.010 if both nulls sit at their nominal "
    "level, about 0.022 if each null sits at 1.5 times nominal with the joint rate at nominal."
)
# The settings the tests edit, by their index in `cal.SETTINGS`.
# CHOICE: the indices are this file's own pick (`GROSS` is the twelfth real setting of the kind stressed).
LEVEL = 0
LEVEL_2 = 1
GROSS = 11
NO_FIGURE = 24
PLACEBO_J = 30

_REAL_FLOW = cal.synthetic_flow
_REAL_COMBO = cal.compute_combo
_REAL_VIEW_PANEL = cal.view_panel
_REAL_VIEW = cal.compute_view

# G1: the two tiny rows of the shape table, as in the other test files. The design hash covers the table.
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


@pytest.fixture
def registered_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_seeds(monkeypatch, calibration=SEED_RUN, view=SEED_RUN_VIEW)


def _full(total: int) -> dict[str, np.ndarray]:
    """Honest hand-made arrays of a whole run: p of 0.5 and a figure of 0 everywhere."""
    views = cal.view_total(total)
    return {
        name: np.full(cal._array_shape(name, total, views), 0.5 if name.endswith(("p_boot", "p_sign")) else 0.0)
        for name in (*cal.ARRAY_NAMES, *cal.VIEW_ARRAY_NAMES)
    }


def _both(full: dict[str, np.ndarray], c: int, j: int, panels: Any) -> None:
    full["p_boot"][c, list(panels), j] = 0.005
    full["p_sign"][c, list(panels), j] = 0.005


def _no_figure(full: dict[str, np.ndarray], c: int, j: int, panels: Any) -> None:
    for name in ("p_boot", "p_sign", "stat"):
        full[name][c, list(panels), j] = np.nan


def _write_run(
    out: Path,
    full: dict[str, np.ndarray],
    *,
    mode: str,
    seed: int,
    view_seed: int,
    total: int,
    draws: int,
) -> None:
    """Two shards of one run, cut from the arrays of the whole run by panel index."""
    out.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        panels = cal.expected_panels(i, 2, total)
        views = cal.expected_panels(i, 2, cal.view_total(total))
        meta = cal._meta(mode, seed, view_seed, i, 2, total, draws, SHA)
        arrays = {name: full[name][:, views if name.startswith("view_") else panels, :] for name in full}
        cal.write_shard(out, meta, panels, views, arrays)


def _trial(out: Path, full: dict[str, np.ndarray] | None = None, *, view_seed: int = SEED_TRIAL) -> Path:
    _write_run(out, full or _full(4), mode="trial", seed=SEED_TRIAL, view_seed=view_seed, total=4, draws=DRAWS)
    return out


def _registered(out: Path, full: dict[str, np.ndarray], *, view_seed: int = SEED_RUN_VIEW) -> Path:
    _write_run(out, full, mode="registered", seed=SEED_RUN, view_seed=view_seed, total=3_000, draws=500)
    return out


def _edit_record(directory: Path, index: int, edit: Any) -> None:
    path = directory / f"shard-{index}-of-2.json"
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
    _edit_record(directory, index, lambda r: r.update({"npzSha256": hashlib.sha256(npz.read_bytes()).hexdigest()}))


def _refused(directory: Path, message: str) -> None:
    with pytest.raises(CalibrationError, match=message):
        cal.merge(directory)
    assert not (directory / "calibration.json").exists() and not (directory / "calibration.md").exists()


def _result(full: dict[str, np.ndarray], mode: str = "registered", total: int = 3_000) -> dict[str, Any]:
    """The result of hand-made arrays of a whole run, without files."""
    seed, view_seed = (SEED_RUN, SEED_RUN_VIEW) if mode == "registered" else (SEED_TRIAL, SEED_TRIAL)
    record = cal._meta(mode, seed, view_seed, 0, 1, total, 500, SHA)
    return cal.build_result(record, full)


# 8. The merge


def test_the_merge_recomputes_every_count_from_the_data_files(registered_seeds: None, tmp_path: Path) -> None:
    full = _full(3_000)
    full["p_boot"][0, :5, LEVEL] = 0.005
    full["p_sign"][0, 10:17, LEVEL] = 0.04
    _both(full, 3, GROSS, [3, 8])
    _no_figure(full, 2, 3, [1, 2, 5, 9])
    full["stat"][1, :30, LEVEL] = 1.0
    full["view_p_boot"][1, :3, 1] = 0.005
    out = _registered(tmp_path / "run", full)
    result = cal.merge(out)
    assert cal.SETTINGS[GROSS].setting_id == "as1cal-ats-L30-mom-H28-U100-q5-d0"
    stored = json.loads((out / "calibration.json").read_text(encoding="utf-8"))
    assert stored == json.loads(json.dumps(result))
    combos = stored["combos"]
    assert [(c["kind"], c["shape"]) for c in combos] == [
        ("independent", "explore"),
        ("independent", "sealed"),
        ("stressed", "explore"),
        ("stressed", "sealed"),
    ]
    row = combos[0]["settings"][LEVEL]
    assert row["counts"]["studentized-block-bootstrap"] == {"0.01": 5, "0.05": 5}
    assert row["counts"]["book-sign-flip"] == {"0.01": 0, "0.05": 7} and row["bothNullsAt0.01"] == 0
    gross = combos[3]["settings"][GROSS]
    assert gross["scope"] == "gross" and gross["bothNullsAt0.01"] == 2
    empty = combos[2]["settings"][3]
    assert (empty["noFigure"], empty["panelsWithFigure"]) == (4, 2_996)
    assert combos[1]["settings"][LEVEL]["statMean"] == pytest.approx(30 / 3_000)
    view = stored["view"]["combos"][1]["sizes"][1]
    assert view["counts"]["studentized-block-bootstrap"]["0.01"] == 3
    assert stored["verdict"] == "PASS" and stored["failedChecks"] == []
    assert (stored["seed"], stored["viewSeed"]) == (SEED_RUN, SEED_RUN_VIEW)
    md_bytes = (out / "calibration.md").read_bytes()
    assert stored["calibrationMdSha256"] == hashlib.sha256(md_bytes).hexdigest()
    assert stored["calibrationMdSha256"] not in md_bytes.decode("utf-8")
    records = [(out / f"shard-{i}-of-2.json").read_bytes() for i in range(2)]
    assert stored["shardRecordSha256"] == sorted(hashlib.sha256(r).hexdigest() for r in records)
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        cal.merge(out)


def test_the_merge_refuses_a_missing_a_duplicated_and_a_changed_shard(tmp_path: Path) -> None:
    good = _trial(tmp_path / "good")
    missing = tmp_path / "missing"
    shutil.copytree(good, missing)
    (missing / "shard-1-of-2.json").unlink()
    _refused(missing, "missing shards")
    empty = tmp_path / "empty"
    empty.mkdir()
    _refused(empty, "no shard")
    copied = tmp_path / "copied"
    shutil.copytree(good, copied)
    shutil.copy(copied / "shard-0-of-2.npz", copied / "shard-1-of-2.npz")
    _refused(copied, "does not match its record")
    doubled = tmp_path / "doubled"
    shutil.copytree(good, doubled)
    _rewrite_npz(doubled, 1, lambda c: {**c, "panels": np.array([0, 2], dtype=np.int64)})
    _edit_record(doubled, 1, lambda r: r.update({"panels": [0, 2]}))
    _refused(doubled, "exactly its panels")
    modified = tmp_path / "modified"
    shutil.copytree(good, modified)
    with open(modified / "shard-0-of-2.npz", "ab") as handle:
        handle.write(b"x")
    _refused(modified, "does not match its record")
    assert cal.merge(good)["verdict"] == "trial"


def test_the_merge_refuses_shards_of_different_runs(tmp_path: Path) -> None:
    good = _trial(tmp_path / "good")
    for key, value in (
        ("designHash", "0" * 64),
        ("seed", SEED_OTHER),
        ("viewSeed", SEED_OTHER),
        ("commit", "b" * 40),
        ("codeDigest", "0" * 64),
        ("fileSha256", {**cal.file_hashes(), "book.py": "0" * 64}),
    ):
        mixed = tmp_path / f"mixed-{key}"
        shutil.copytree(good, mixed)
        _edit_record(mixed, 1, lambda r, key=key, value=value: r.update({key: value}))
        _refused(mixed, f"shard 1 differs from shard 0 in {key}")


def test_the_merge_refuses_a_data_file_of_another_name_dtype_shape_or_panel_list(tmp_path: Path) -> None:
    good = _trial(tmp_path / "good")
    doubled = np.array([1, 1], dtype=np.int64)
    cases: dict[str, tuple[Any, str]] = {
        "extra": (lambda c: {**c, "extra": np.zeros(1)}, "does not hold exactly the arrays"),
        "missing": (lambda c: {k: v for k, v in c.items() if k != "view_stat"}, "does not hold exactly the arrays"),
        "renamed": (
            lambda c: {("seconds" if k == "stat" else k): v for k, v in c.items()},
            "does not hold exactly the arrays",
        ),
        "stat64": (lambda c: {**c, "stat": c["stat"].astype(np.float64)}, "stat of shard 1 has the wrong dtype"),
        "boot32": (lambda c: {**c, "p_boot": c["p_boot"].astype(np.float32)}, "p_boot of shard 1 has the wrong dtype"),
        "panels32": (lambda c: {**c, "panels": c["panels"].astype(np.int32)}, "panels of shard 1 has the wrong dtype"),
        "width": (lambda c: {**c, "p_sign": c["p_sign"][:, :, :45]}, "p_sign of shard 1 has the wrong shape"),
        "combos": (lambda c: {**c, "stat": c["stat"][:3]}, "stat of shard 1 has the wrong shape"),
        "view-width": (
            lambda c: {**c, "view_p_sign": c["view_p_sign"][:, :, :1]},
            "view_p_sign of shard 1 has the wrong shape",
        ),
        "reversed": (lambda c: {**c, "panels": c["panels"][::-1].copy()}, "exactly its panels"),
        "views": (lambda c: {**c, "view_panels": doubled}, "exactly its view panels"),
    }
    for label, (edit, message) in cases.items():
        broken = tmp_path / label
        shutil.copytree(good, broken)
        _rewrite_npz(broken, 1, edit)
        _refused(broken, message)


def test_the_merge_refuses_both_records_of_another_provenance_format_study_design_or_seed(tmp_path: Path) -> None:
    good = _trial(tmp_path / "good")
    hashes, env = cal.file_hashes(), cal.environment()
    for n, (key, value, message) in enumerate(
        (
            ("codeDigest", None, "no valid codeDigest"),
            ("codeDigest", "A" * 64, "no valid codeDigest"),
            ("codeDigest", "0" * 64, "the code that made the shards is not the code that merges them"),
            ("environment", {}, "no valid environment"),
            ("environment", {**env, "extra": "x"}, "no valid environment"),
            ("fileSha256", None, "no valid fileSha256"),
            ("fileSha256", {k: v for k, v in hashes.items() if k != "xs2_features.py"}, "no valid fileSha256"),
            ("fileSha256", {**hashes, "book.py": "A" * 64}, "no valid fileSha256"),
            ("format", 2, "format 2"),
            ("study", "xs2-calibration", "another study"),
            ("mode", "other", "unknown mode"),
            ("designHash", "0" * 64, "the design hash of the shards is not the design of this code"),
            ("viewPanelsTotal", 3, "the view panels of the shards are not those of this code"),
            ("seed", decl.CALIBRATION_SEED, "never uses the registered seed"),
        )
    ):
        broken = tmp_path / f"both-{n}"
        shutil.copytree(good, broken)
        for i in range(2):
            _edit_record(broken, i, lambda r, key=key, value=value: r.update({key: value}))
        _refused(broken, message)
    for name, source, message in (
        ("shard-01-of-2.json", "shard-0-of-2.json", "is not a canonical shard file name"),
        ("shard-x-of-2.npz", "shard-0-of-2.npz", "is not a canonical shard file name"),
        ("shard-1-of-3.json", "shard-1-of-2.json", "names another shard than its file"),
    ):
        broken = tmp_path / f"name-{name}"
        shutil.copytree(good, broken)
        shutil.copy(broken / source, broken / name)
        _refused(broken, message)


@pytest.mark.parametrize(
    ("name", "value"),
    [("p_boot", 1.5), ("p_sign", -0.5), ("p_boot", 0.0), ("p_sign", np.nan), ("stat", np.nan)],
)
def test_the_merge_refuses_a_p_outside_its_range_or_a_missing_figure(tmp_path: Path, name: str, value: float) -> None:
    full = _full(4)
    full[name][1, 2, 3] = value
    out = _trial(tmp_path / "bad", full)
    _refused(out, r"shard-0-of-2\.npz holds an inconsistent p value or figure at combo 1, panel 2, setting 3")


def test_the_merge_refuses_a_registered_run_on_another_view_seed(registered_seeds: None, tmp_path: Path) -> None:
    out = _registered(tmp_path / "view", _full(3_000), view_seed=SEED_OTHER)
    _refused(out, "registered shards must carry the registered seed, view seed, panels and draws")


@pytest.mark.parametrize(
    ("seed", "total", "draws"), [(SEED_OTHER, 3_000, 500), (SEED_RUN, 10, 500), (SEED_RUN, 3_000, DRAWS)]
)
def test_the_merge_refuses_a_registered_run_on_another_seed_panel_count_or_draws(
    registered_seeds: None, tmp_path: Path, seed: int, total: int, draws: int
) -> None:
    out = tmp_path / "run"
    _write_run(out, _full(total), mode="registered", seed=seed, view_seed=SEED_RUN_VIEW, total=total, draws=draws)
    _refused(out, "registered shards must carry the registered seed, view seed, panels and draws")


def test_the_merge_refuses_a_trial_whose_common_view_seed_is_not_its_seed(tmp_path: Path) -> None:
    out = _trial(tmp_path / "trial", view_seed=SEED_OTHER)
    _refused(out, "the view seed of a trial is its seed")


def test_the_merge_writes_neither_file_when_a_text_fails_and_writes_the_json_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = _trial(tmp_path / "good")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("cannot serialise")

    class JsonThatFails:
        loads = staticmethod(json.loads)
        dumps = staticmethod(refuse)

    for name, attribute, value in (("markdown", "render_markdown", refuse), ("json", "json", JsonThatFails)):
        broken = tmp_path / f"write-{name}"
        shutil.copytree(good, broken)
        with monkeypatch.context() as patch:
            patch.setattr(cal, attribute, value)
            with pytest.raises(ValueError, match="cannot serialise"):
                cal.merge(broken)
        assert not (broken / "calibration.md").exists() and not (broken / "calibration.json").exists()
    written: list[str] = []
    real_write = cal._write_bytes_atomic

    def write(final: Path, data: bytes) -> None:
        written.append(final.name)
        real_write(final, data)

    monkeypatch.setattr(cal, "_write_bytes_atomic", write)
    cal.merge(good)
    assert written == ["calibration.md", "calibration.json"]


# 9. The report text


def test_the_report_of_a_pass_and_its_fixed_texts(registered_seeds: None) -> None:
    result = _result(_full(3_000))
    md = cal.render_markdown(result)
    assert md.splitlines()[0] == f"# {cal.BANNER}"
    assert "Study AS1 (activity states), signals `avol`, `ats` and `vret`." in md
    assert f"Design hash: {result['designHash']}" in md
    verdict = (
        "Verdict: PASS. All 832 checks keep their lines: 496 per-null checks, 62 joint checks, 30 gross joint checks, "
        "60 mean t checks and 184 no figure checks."
    )
    assert verdict in md and "Verdict: FAIL" not in md
    assert cal.CHANCE_TEXT == CHANCE_LITERAL and result["chanceText"] == CHANCE_LITERAL
    assert md.count(CHANCE_LITERAL) == 1 and md.index(CHANCE_LITERAL) > md.index(verdict)
    assert f"Seed: {SEED_RUN}. View seed: {SEED_RUN_VIEW}. Panels per kind and shape: 3000." in md
    assert "lags (3, 4, 5)" in md and "lags of 63 days and more" in md
    assert cal.PLACEBO_NOTE in md and cal.LEAN_SENTENCE in md and md.count(cal.MOM_MEAN_LABEL) == 2


def test_the_three_copied_texts_are_those_of_xs2_with_the_stated_changes() -> None:
    assert cal.PLACEBO_NOTE == calibrate_xs2.PLACEBO_NOTE.replace(
        "the placebo settings of XS2", "the placebo settings of AS1"
    ).replace("`xs2cal-placebo-...`", "`as1cal-placebo-...`")
    assert cal.LEAN_SENTENCE == calibrate_xs2.LEAN_SENTENCE.replace(
        "the ten `mom` settings", "the fifteen `mom` settings"
    ).replace("all twenty real settings", "all thirty real settings")
    assert cal.MOM_MEAN_LABEL == (
        "mean over the fifteen `mom` settings (each `rev` setting is its mirror, with minus the same figure)"
    )
    for text in (cal.PLACEBO_NOTE, cal.LEAN_SENTENCE, cal.MOM_MEAN_LABEL):
        assert not any(word in text for word in ("XS2", "xs2cal", "ten `mom`", "twenty"))


def test_the_report_of_three_failures_names_each_failed_check(registered_seeds: None) -> None:
    full = _full(3_000)
    full["p_boot"][0, :75, LEVEL] = 0.005
    full["p_sign"][0, :75, PLACEBO_J] = 0.005
    full["p_boot"][2, :75, PLACEBO_J + 1] = 0.005
    result = _result(full)
    md = cal.render_markdown(result)
    assert result["verdict"] == "FAIL" and len(result["failedChecks"]) == 3
    assert "Verdict: FAIL. 3 of 832 checks fail their lines." in md and "Verdict: PASS" not in md
    assert md.count(CHANCE_LITERAL) == 1 and md.index(CHANCE_LITERAL) > md.index("Verdict: FAIL")
    for kind, j, null in (
        ("independent", LEVEL, "studentized-block-bootstrap"),
        ("independent", PLACEBO_J, "book-sign-flip"),
        ("stressed", PLACEBO_J + 1, "studentized-block-bootstrap"),
    ):
        row = f"| {kind} | explore | {cal.SETTINGS[j].setting_id} | level | {null} | 0.01 | 75 | 74 |"
        assert row in md, row


def test_the_report_of_a_trial_holds_its_banner_and_no_verdict() -> None:
    result = _result(_full(4), mode="trial", total=4)
    md = cal.render_markdown(result)
    assert result["verdict"] == "trial" and result["chanceText"] == CHANCE_LITERAL
    assert "TRIAL, not the registered calibration" in md
    line = "Verdict: none, this is a trial."
    assert line in md and md.index(CHANCE_LITERAL) > md.index(line) and md.count(CHANCE_LITERAL) == 1
    assert "Verdict: PASS" not in md and "Verdict: FAIL" not in md
    assert f"Seed: {SEED_TRIAL}. View seed: {SEED_TRIAL}." in md


# 10. The verdict, every line on both sides


def _on_every_line() -> dict[str, np.ndarray]:
    """Hand-made counts exactly on each line. A mean t of exactly 0.40 is 1,200 panels of 1.0 among 3,000."""
    # CHOICE: the mean is built from 1.0 and 0.0, not from a constant 0.40 in every panel, because `stat` is stored as
    # float32 and a stored 0.40 reads back above the bound.
    full = _full(3_000)
    full["p_boot"][0, :74, LEVEL] = 0.005
    full["p_boot"][0, :285, LEVEL_2] = 0.04
    _both(full, 1, LEVEL, range(51))
    _both(full, 3, GROSS, range(90))
    full["stat"][2, :1_200, GROSS] = 1.0
    _no_figure(full, 2, NO_FIGURE, range(300))
    return full


def test_every_count_on_its_line_passes(registered_seeds: None, tmp_path: Path) -> None:
    result = cal.merge(_registered(tmp_path / "on-lines", _on_every_line()))
    assert result["failedChecks"] == [] and result["verdict"] == "PASS"
    assert result["combos"][0]["settings"][LEVEL]["counts"]["studentized-block-bootstrap"]["0.01"] == 74
    assert result["combos"][1]["settings"][LEVEL]["bothNullsAt0.01"] == 51
    assert result["combos"][3]["settings"][GROSS]["bothNullsAt0.01"] == 90
    assert result["combos"][2]["settings"][GROSS]["statMean"] == 0.40
    assert result["combos"][2]["settings"][NO_FIGURE]["noFigure"] == 300


@pytest.mark.parametrize(
    ("case", "check", "combo", "setting"),
    [
        ("level", "level", 0, LEVEL),
        ("level 0.05", "level", 0, LEVEL_2),
        ("joint", "joint", 1, LEVEL),
        ("gross joint", "grossJoint", 3, GROSS),
        ("mean t", "meanT", 2, GROSS),
        ("no figure", "noFigure", 2, NO_FIGURE),
    ],
)
def test_one_past_each_line_fails_and_names_that_check(
    registered_seeds: None, case: str, check: str, combo: int, setting: int
) -> None:
    full = _on_every_line()
    if case == "level":
        full["p_boot"][0, 74, LEVEL] = 0.005
    elif case == "level 0.05":
        full["p_boot"][0, 285, LEVEL_2] = 0.04
    elif case == "joint":
        _both(full, 1, LEVEL, [51])
    elif case == "gross joint":
        _both(full, 3, GROSS, [90])
    elif case == "mean t":
        full["stat"][2, :1_230, GROSS] = 1.0
    else:
        _no_figure(full, 2, NO_FIGURE, [300])
    result = _result(full)
    assert result["verdict"] == "FAIL" and len(result["failedChecks"]) == 1
    failure = result["failedChecks"][0]
    kind, shape = result["combos"][combo]["kind"], result["combos"][combo]["shape"]
    assert (failure["check"], failure["kind"], failure["shape"], failure["setting"]) == (
        check,
        kind,
        shape,
        cal.SETTINGS[setting].setting_id,
    )


# 12. The file hashes


def test_the_hashed_files_are_the_eleven_and_their_hashes_are_of_the_files() -> None:
    assert cal.HASHED_FILES == (
        "book.py",
        "costs.py",
        "synth.py",
        "calibrate_x1.py",
        "calibrate_c1m.py",
        "x1_cells.py",
        "xs2_features.py",
        "as1_features.py",
        "as1_cells.py",
        "as1_declaration.py",
        "calibrate_as1.py",
    )
    hashes = cal.file_hashes()
    assert list(hashes) == list(cal.HASHED_FILES) and len(hashes) == 11
    for name, digest in hashes.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert digest == hashlib.sha256((SOURCE.parent / name).read_bytes()).hexdigest()


def test_a_hashed_file_that_changes_between_the_shard_and_the_merge_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _trial(tmp_path / "files")
    changed = {**cal.file_hashes(), "as1_cells.py": "0" * 64}
    monkeypatch.setattr(cal, "file_hashes", lambda package_dir=None: dict(changed))
    _refused(out, "the files that made the shards are not the files that merge them")


# The copied helpers, each tied to its original in calibrate_xs2 on the same inputs (ruling R1)


def test_the_file_helpers_are_those_of_xs2(tmp_path: Path) -> None:
    for module, label in ((cal, "mine"), (calibrate_xs2, "theirs")):
        target = tmp_path / label / "file.bin"
        target.parent.mkdir()
        module._write_bytes_atomic(target, b"payload")
        with pytest.raises(CalibrationError, match="file.bin already exists"):
            module._write_bytes_atomic(target, b"other")
        assert target.read_bytes() == b"payload" and sorted(p.name for p in target.parent.iterdir()) == ["file.bin"]
        tmp = target.parent / "t.tmp"
        tmp.write_bytes(b"x")
        module._publish(tmp, target.parent / "final.bin")
        assert (target.parent / "final.bin").read_bytes() == b"x" and not tmp.exists()
    good, listy, bad = tmp_path / "g.json", tmp_path / "l.json", tmp_path / "b.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    listy.write_text("[1]", encoding="utf-8")
    bad.write_text("{not json", encoding="utf-8")
    assert cal._read_json(good) == calibrate_xs2._read_json(good) == {"a": 1}
    for path in (listy, bad, tmp_path / "missing.json"):
        errors = []
        for module in (cal, calibrate_xs2):
            with pytest.raises(CalibrationError) as caught:
                module._read_json(path)
            errors.append(str(caught.value))
        assert errors[0] == errors[1]
    folder = tmp_path / "names"
    folder.mkdir()
    for name in ("shard-1-of-2.json", "shard-0-of-2.json", "shard-0-of-2.npz", "notes.txt"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert cal._canonical_shard_jsons(folder) == calibrate_xs2._canonical_shard_jsons(folder)
    (folder / "shard-01-of-2.json").write_text("{}", encoding="utf-8")
    errors = []
    for module in (cal, calibrate_xs2):
        with pytest.raises(CalibrationError) as caught:
            module._canonical_shard_jsons(folder)
        errors.append(str(caught.value))
    assert errors[0] == errors[1]


def test_the_p_and_figure_check_is_that_of_xs2() -> None:
    names = ("p_boot", "p_sign", "stat")
    honest = {n: np.full((4, 2, 3), 0.5 if n != "stat" else 0.0) for n in names}
    for module in (cal, calibrate_xs2):
        module._check_p_and_figures("f.npz", honest, names, [0, 2], DRAWS)
    for name, value in (("p_boot", 0.0), ("p_sign", 1.5), ("stat", math.nan), ("p_boot", math.inf)):
        arrays = {n: a.copy() for n, a in honest.items()}
        arrays[name][1, 1, 2] = value
        errors = []
        for module in (cal, calibrate_xs2):
            with pytest.raises(CalibrationError) as caught:
                module._check_p_and_figures("f.npz", arrays, names, [0, 2], DRAWS)
            errors.append(str(caught.value))
        assert errors[0] == errors[1]


def test_the_smallest_p_is_accepted_and_one_below_it_and_a_bad_view_p_are_refused(tmp_path: Path) -> None:
    low = 1.0 / (DRAWS + 1)
    full = _full(4)
    full["p_boot"][0, 0, 0], full["p_sign"][0, 0, 0] = low, 1.0
    _no_figure(full, 1, 5, [0])
    result = cal.merge(_trial(tmp_path / "edge", full))
    assert result["verdict"] == "trial" and result["combos"][1]["settings"][5]["noFigure"] == 1
    for n, (name, value) in enumerate(
        (("p_boot", low * (1 - 1e-9)), ("p_sign", low * (1 - 1e-9)), ("p_sign", 1.0000001))
    ):
        full = _full(4)
        full[name][1, 2, 3] = value
        _refused(_trial(tmp_path / f"below-{n}", full), "figure at combo 1, panel 2, setting 3")
    full = _full(4)
    for name in cal.ARRAY_NAMES:
        full[name][1, 2, 3] = np.inf
    _refused(_trial(tmp_path / "infinite", full), "figure at combo 1, panel 2, setting 3")
    full = _full(4)
    full["view_p_boot"][1, 2, 1] = 0.0
    _refused(_trial(tmp_path / "view", full), "figure at view combo 1, panel 2, setting 1")


def test_the_text_helpers_and_tables_are_those_of_xs2() -> None:
    for value in (1.5, 0.0, -2.0, math.nan, math.inf, -math.inf, np.float32(3.25)):
        assert cal._num(value) == calibrate_xs2._num(value)
    for value in (None, 0, 1.5, -0.0004, 0.12345, 12345.6789, np.float64(2.5)):
        assert cal._fmt(value) == calibrate_xs2._fmt(value)
        assert cal._fmt(value, 1) == calibrate_xs2._fmt(value, 1)
    for value in (None, 0, 3, -2, 74, 0.4, 3.14159, np.float64(1.5), np.float32(1.5), np.int64(7)):
        assert cal._fmt_check_value(value) == calibrate_xs2._fmt_check_value(value)
    for mean in (None, 0.0, -0.4125, 1.23456):
        for n in (0, 1, 2_996):
            assert cal._fmt_with_n(mean, n) == calibrate_xs2._fmt_with_n(mean, n)
    failure = {
        "kind": "independent",
        "shape": "explore",
        "setting": "s",
        "check": "level",
        "null": "book-sign-flip",
        "level": 0.01,
        "count": 75,
        "line": 74,
        "noFigure": 3,
        "reasons": ["count above the line"],
    }
    other = {**failure, "check": "meanT", "level": None, "count": None, "line": 0.4}
    for rows in ([failure, other], []):
        assert cal._render_check_table(rows, "Line") == calibrate_xs2._render_check_table(rows, "Line")
    for scaled in (False, True):
        lines_of_run = {"0.01": 74, "0.05": 285, "joint": 51, "grossJoint": 90, "noFigure": 300}
        lines_of_run |= {"panels": 3_000, "scaled": scaled}
        for stressed in (False, True):
            assert cal._held_sentence(lines_of_run, stressed) == calibrate_xs2._held_sentence(lines_of_run, stressed)


def test_the_row_and_family_tables_are_those_of_xs2(registered_seeds: None) -> None:
    result = _result(_on_every_line())
    lines_of_run = {**result["lines"], "panels": 3_000, "scaled": False}
    for combo in result["combos"]:
        assert cal._render_combo(combo, lines_of_run) == calibrate_xs2._render_combo(combo, lines_of_run)
    assert cal._family_table(result) == calibrate_xs2._family_table(result)
    values = np.full((2, 4, 2), 0.5)
    summary = cal.summarize(values, values, np.zeros((2, 4, 2)), 2)
    assert cal._view_rows(summary) == calibrate_xs2._view_rows(summary)
    for kind in cal.KINDS:
        for setting in cal.SETTINGS:
            assert cal.scope_of(kind, setting) == calibrate_xs2.scope_of(kind, setting)


def test_the_view_never_moves_the_verdict_and_every_report_table_is_that_of_xs2(registered_seeds: None) -> None:
    full = _on_every_line()
    full["view_p_boot"][0, :3, 0] = 0.005
    full["view_p_sign"][0, 1:6, 0] = 0.005
    full["view_stat"][0, :, 0] = 0.5
    for name in cal.VIEW_ARRAY_NAMES:
        full[name][1, :7, 0] = np.nan
    full["view_p_boot"][1, :, 1] = full["view_p_sign"][1, :, 1] = 0.005
    for mode, verdict in (("registered", "PASS"), ("trial", "trial")):
        result = _result(full, mode=mode)
        assert result["verdict"] == verdict
        mine = cal.render_markdown(result)
        for row in (
            "| explore | 0.10 | 500 | 3 | 5 | 2 | 0.500 |",
            "| sealed | 0.10 | 493 | 0 | 0 | 0 | 0.000 |",
            "| sealed | 0.02 | 500 | 500 | 500 | 500 | 0.000 |",
        ):
            assert row in mine, row
        hashes = dict.fromkeys(calibrate_xs2.HASHED_FILES, "0" * 64)
        theirs = calibrate_xs2.render_markdown({**result, "fileSha256": hashes})
        theirs = theirs.replace(calibrate_xs2.MOM_MEAN_LABEL, cal.MOM_MEAN_LABEL)
        tables = [
            [line for line in md.split("## Checks by family")[1].splitlines() if line.startswith("|")]
            for md in (mine, theirs)
        ]
        assert len(tables[0]) > 4 * 46 and tables[0] == tables[1]


def test_the_lean_is_the_mean_of_the_fifteen_mom_figures() -> None:
    p, stat = np.full((4, 3, 46), 0.5), np.zeros((4, 3, 46))
    moms = [j for j, s in enumerate(cal.SETTINGS) if not s.is_placebo and s.direction == "mom"]
    revs = [j for j, s in enumerate(cal.SETTINGS) if not s.is_placebo and s.direction == "rev"]
    assert len(moms) == len(revs) == 15
    for n, (mom, rev) in enumerate(zip(moms, revs, strict=True)):
        stat[2, :, mom], stat[2, :, rev] = 0.1 * (n + 1), -0.1 * (n + 1)
    stat[2, 1, moms[0]] = np.nan
    explore, sealed = cal._lean_rows(cal.summarize(p, p, stat))
    assert (explore["shape"], sealed["shape"]) == ("explore", "sealed")
    assert [r["id"] for r in explore["settings"]] == [cal.SETTINGS[j].setting_id for j in moms]
    assert [r["statMean"] for r in explore["settings"]] == pytest.approx([0.1 * (n + 1) for n in range(15)])
    assert explore["meanOverMomSettings"] == pytest.approx(0.8) and explore["momSettingsWithAMean"] == 15
    assert explore["settings"][0]["panelsWithFigure"] == 2 and sealed["meanOverMomSettings"] == 0.0


def test_the_peak_memory_reading_is_that_of_c1m(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cal.resource is calibrate_c1m.resource
    for platform, raw in (("darwin", 321 * 1024 * 1024 + 17), ("linux", 321 * 1024 + 17), ("darwin", 0)):
        with monkeypatch.context() as patch:
            patch.setattr(cal.resource, "getrusage", lambda who, raw=raw: SimpleNamespace(ru_maxrss=raw))
            patch.setattr(sys, "platform", platform)
            assert cal._peak_memory_mb() == calibrate_c1m._peak_memory_mb()
    assert cal._peak_memory_mb() > 0.0


# 16. Source rules on the module and the two Part 2 test files, and the seed literals (G5, E1, F4, F5, H3, H4)


_HORIZONTAL_RULE = re.compile(r"^\s*(#\s*)?[-_=]{3,}\s*$")


@pytest.mark.parametrize("path", [SOURCE, *(HERE / name for name in PART_2_FILES)], ids=lambda p: p.name)
def test_the_text_rules_hold_in_the_module_and_in_each_part_2_test_file(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert all(ord(ch) < 128 for ch in text), "ASCII only, no emoji and no long dash"
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            assert ";" not in tok.string, f"{path.name}:{tok.start[0]} holds a semicolon in a comment"
    nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, nodes):
            doc = ast.get_docstring(node, clean=False)
            assert not doc or ";" not in doc, f"{path.name} holds a semicolon in a docstring"
    for number, line in enumerate(text.splitlines(), start=1):
        assert not _HORIZONTAL_RULE.match(line), f"{path.name}:{number} is a horizontal rule"
        assert len(line) <= 120, f"{path.name}:{number} is longer than 120 characters"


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


def test_every_integer_of_the_part_2_test_files_is_unreserved_and_every_large_one_lies_in_its_block() -> None:
    for name in PART_2_FILES:
        assert _read_blocks(name) == SEED_BLOCKS, name
        text = (HERE / name).read_text(encoding="utf-8")
        assert _problems(text, name, SEED_BLOCKS) == [], name
        large = [v for v, _ in _int_constants(ast.parse(text)) if v >= THRESHOLD]
        assert large and all(decl.TEST_SEED_FLOOR <= v for v in large), name


def test_the_seed_blocks_of_the_four_files_are_contiguous_unreserved_and_those_of_part_1() -> None:
    ordered = sorted(SEED_BLOCKS.values())
    assert all(type(v) is int for pair in ordered for v in pair)
    assert ordered[0][0] >= decl.TEST_SEED_FLOOR
    for (_, previous_last), (next_first, _) in zip(ordered, ordered[1:], strict=False):
        assert next_first == previous_last + 1
    assert [last - first + 1 for first, last in ordered] == [20, 10, 15, 15]
    for first, last in ordered:
        for value in range(first, last + 1):
            assert not decl.seed_is_reserved(value) and value not in decl.OWN_SEEDS, value
    for name in PART_1_FILES:
        table = _read_blocks(name)
        assert table == {other: SEED_BLOCKS[other] for other in PART_1_FILES}, name


def test_no_constant_of_the_module_is_a_reserved_seed() -> None:
    for value, line in _int_constants(ast.parse(SOURCE.read_text(encoding="utf-8"))):
        assert value not in RESERVED_FIRST and not decl.seed_is_reserved(value), f"line {line} holds {value}"
