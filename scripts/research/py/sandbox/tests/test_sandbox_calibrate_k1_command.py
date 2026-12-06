"""Tests for the command of sandbox.calibrate_k1, Part 2: shards, merge, result, report, trial figure, timing. SANDBOX,
exploration, no claim.

Synthetic data only. The only seed value any test builds a generator from, or hands to a function that computes
anything, is 20261201, either as the purpose `Purpose.TEST` or as the first element of a list. A module-scoped guard
refuses any other seed at the four places where a K1 panel is drawn. The registered, trial and timing purposes appear
in tests 62 and 63 only, in a table of integers and inside `pytest.raises` blocks that fail before anything is
computed or written (test 61 checks this file with `ast`). The only panels this file builds are the two shards of the
fixture (two panels of each of the 14 kind and shape pairs, `draws=20`) and the two panel calls of test 67. Every other
test works on copies of the fixture's files or on hand-made arrays.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import inspect
import json
import math
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import calibrate_c1m, calibrate_k1, calibrate_x1, calibrate_xs2
from sandbox.calibrate_k1 import CalibrationError, Purpose

T = Purpose.TEST
DRAWS = 20
COMMIT = "0123456789abcdef0123456789abcdef01234567"
PARTS = calibrate_k1.PARTS
BLOCKS = calibrate_k1.BLOCKS
SHAPES = calibrate_k1.SHAPES
TEST_SEED = calibrate_k1.TEST_SEED
TEST_ROW = {part: calibrate_k1.seed_of(part, T) for part in PARTS}
ZEROS = "0" * 64
LINES_PER_BLOCK = {"x1": 8, "c1m-A": 18, "c1m-B0": 4, "c1m-B1": 4, "xs2": 6}
COMBOS_PER_BLOCK = {"x1": 6, "c1m-A": 4, "c1m-B0": 4, "c1m-B1": 4, "xs2": 4}


# Guards and fixtures


@pytest.fixture(autouse=True, scope="module")
def _only_the_test_seed() -> Any:
    """Refuse any seed other than the test seed at the four places where a K1 panel is drawn."""

    def guarded(real: Any) -> Any:
        def wrapper(seed: int, *args: Any, **kwargs: Any) -> Any:
            if seed != TEST_SEED:
                raise AssertionError("a test reached a seed other than the test seed")
            return real(seed, *args, **kwargs)

        return wrapper

    with pytest.MonkeyPatch.context() as patch:
        for module, name in (
            (calibrate_k1, "_main_generator"),
            (calibrate_k1, "_null_generator"),
            (calibrate_c1m, "synthetic_inputs"),
            (calibrate_xs2, "synthetic_flow"),
        ):
            patch.setattr(module, name, guarded(getattr(module, name)))
        yield


@pytest.fixture(scope="module")
def run_files(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    """ONE test run of two shards (2 panels of each of the 14 kind and shape pairs), merged once on a copy."""
    root = tmp_path_factory.mktemp("k1-command")
    revision = root / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    run = root / "run"
    for index in (0, 1):
        calibrate_k1.run_shard(run, T, index, 2, panels=2, draws=DRAWS, revision_file=revision)
    merged = root / "merged"
    shutil.copytree(run, merged)
    result = calibrate_k1.merge(merged)
    return SimpleNamespace(root=root, revision=revision, run=run, merged=merged, result=result)


@pytest.fixture(scope="module")
def merged_arrays(run_files: SimpleNamespace) -> SimpleNamespace:
    record, arrays = calibrate_k1.load_shards(run_files.merged)
    summaries = {
        block: calibrate_k1.summarize_block(
            block, arrays[f"{block}.p_boot"], arrays[f"{block}.p_sign"], arrays[f"{block}.stat"]
        )
        for block in BLOCKS
    }
    return SimpleNamespace(record=record, arrays=arrays, summaries=summaries)


# Helpers


def _is_purpose(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Purpose") or (
        isinstance(node, ast.Attribute) and node.attr == "Purpose"
    )


def _callee(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _copy_run(run_files: SimpleNamespace, tmp_path: Path) -> Path:
    target = tmp_path / "copy"
    shutil.copytree(run_files.run, target)
    return target


def _edit_records(folder: Path, edit: Any) -> None:
    """Apply `edit(record)` to every shard record of a folder."""
    for path in sorted(folder.glob("shard-*-of-2.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _edit_npz(folder: Path, index: int, edit: Any) -> None:
    """Rewrite the data file of a shard after `edit(arrays)` and bring the sha256 of its record up to date."""
    json_path, npz_path = calibrate_x1.shard_paths(folder, index, 2)
    with np.load(npz_path) as data:
        arrays = {name: np.array(data[name]) for name in data.files}
    edit(arrays)
    np.savez(npz_path, **arrays)
    record = json.loads(json_path.read_text(encoding="utf-8"))
    record["npzSha256"] = hashlib.sha256(npz_path.read_bytes()).hexdigest()
    json_path.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _load_npz(folder: Path, index: int) -> dict[str, np.ndarray]:
    _, npz_path = calibrate_x1.shard_paths(folder, index, 2)
    with np.load(npz_path) as data:
        return {name: np.array(data[name]) for name in data.files}


def _level_checks(block: str, kind: str, shape: str, null: str, level: float) -> list[calibrate_k1.Check]:
    """The level checks of a block, kind, shape, null and level, in the order of `CHECKS`."""
    found = [
        c
        for c in calibrate_k1.CHECKS
        if (c.block, c.kind, c.shape, c.check, c.null, c.level) == (block, kind, shape, "level", null, level)
    ]
    assert found
    return found


def _hand_arrays(panels: int) -> dict[str, np.ndarray]:
    """The 35 arrays of a run of `panels` panels, made by hand: every p value 1.0, `stat` and `line_mean` 0.0 and
    `with_figure` equal to n on a line that is run, NaN and zero on a line that is not run in its kind."""
    out: dict[str, np.ndarray] = {}
    for block in BLOCKS:
        spec = calibrate_k1.BLOCK_OF[block]
        lines = calibrate_k1.LINES_OF[block]
        shape = (len(spec.kinds) * len(SHAPES), panels, len(lines))
        fields = {
            "p_boot": np.ones(shape),
            "p_sign": np.ones(shape),
            "stat": np.zeros(shape),
            "line_mean": np.zeros(shape),
            "arm_mean": np.full(shape, np.nan),
            "with_figure": np.zeros(shape, dtype=np.int64),
            "arm_with_figure": np.zeros(shape, dtype=np.int64),
        }
        for c in range(shape[0]):
            kind = spec.kinds[c // len(SHAPES)]
            for i, line in enumerate(lines):
                if calibrate_k1.scope_of(line, kind) == "notRun":
                    for name in ("p_boot", "p_sign", "stat", "line_mean"):
                        fields[name][c, :, i] = np.nan
                else:
                    fields["with_figure"][c, :, i] = line.n
        for name, arr in fields.items():
            out[f"{block}.{name}"] = arr
    return out


def _reject(arrays: dict[str, np.ndarray], check: calibrate_k1.Check, where: Any) -> None:
    """Make the panels `where` reject at `check` (a level check at half its level, a joint check in both nulls)."""
    combo, line = calibrate_k1._position(check)
    names = ("p_boot", "p_sign")
    if check.check == "level":
        assert check.level is not None
        names = ("p_boot",) if check.null == "bootstrap" else ("p_sign",)
        arrays[f"{check.block}.{names[0]}"][combo, where, line] = check.level / 2
        return
    for name in names:
        arrays[f"{check.block}.{name}"][combo, where, line] = 0.005


def _record_of(mode: str, panels: int, draws: int) -> dict[str, Any]:
    """A shard record made by hand, with the test seeds, for `build_result` (no shard file is written)."""
    return {
        "mode": mode,
        "draws": draws,
        "panelsTotal": panels,
        "designHash": calibrate_k1.design_hash(draws),
        "designTexts": {part: list(calibrate_k1.DESIGN_TEXTS[part]) for part in PARTS},
        "commit": COMMIT,
        "codeDigest": ZEROS,
        "fileSha256": calibrate_k1.file_hashes(),
        "environment": calibrate_x1.environment(),
        "seeds": dict(TEST_ROW),
    }


def _row(result: dict[str, Any], block: str, kind: str, shape: str, line_id: str) -> dict[str, Any]:
    for combo in result["blocks"][block]["combos"]:
        if (combo["kind"], combo["shape"]) == (kind, shape):
            return next(row for row in combo["lines"] if row["calLine"] == line_id)
    raise AssertionError("no such row")


def _rates_at(per_null: float, others: float | None = None) -> dict[tuple[str, str], float]:
    """Every group at its floor (the gross joint group at 0), the two per-null groups at 0.01 at `per_null`. With
    `others` given, the joint and the 0.05 groups are at `others`."""
    rates = {}
    for part in PARTS:
        for group in calibrate_k1.TRIAL_GROUPS:
            rate = calibrate_k1.GROUP_FLOOR[group]
            if group in ("bootstrap001", "sign001"):
                rate = per_null
            elif others is not None and group != "grossJoint":
                rate = others
            rates[(part, group)] = rate
    return rates


# 61 to 65: source rules, seeds and refusals


def test_61_source_rules() -> None:
    own = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    functions = {n.name: n for n in own.body if isinstance(n, ast.FunctionDef)}
    inside = set()
    for name, node in functions.items():
        if name.startswith(("test_62_", "test_63_")):
            inside |= {id(n) for n in ast.walk(node)}
    inside_62 = {id(n) for n in ast.walk(next(f for name, f in functions.items() if name.startswith("test_62_")))}
    rng_calls = [n for n in ast.walk(own) if isinstance(n, ast.Call) and _callee(n) == "default_rng"]
    assert len(rng_calls) == 1
    for call in rng_calls:
        assert len(call.args) == 1 and not call.keywords
        arg = call.args[0]
        assert isinstance(arg, ast.List) and arg.elts
        first = arg.elts[0]
        assert isinstance(first, ast.Constant) and first.value == 20261201 and type(first.value) is int
    for call in (n for n in ast.walk(own) if isinstance(n, ast.Call)):
        for kw in call.keywords:
            assert not (kw.arg == "registered" and isinstance(kw.value, ast.Constant) and kw.value.value is True)
        assert not _is_purpose(call.func)
    assert not any(isinstance(n, ast.Subscript) and _is_purpose(n.value) for n in ast.walk(own))
    restricted = [
        n
        for n in ast.walk(own)
        if isinstance(n, ast.Attribute) and n.attr in ("REGISTERED", "TRIAL", "TIMING") and _is_purpose(n.value)
    ]
    assert len(restricted) == 8
    assert all(id(n) in inside for n in restricted)
    big = {
        n.value
        for n in ast.walk(own)
        if isinstance(n, ast.Constant)
        and type(n.value) is int
        and id(n) not in inside_62
        and len(str(abs(n.value))) >= 5
    }
    assert big == {20261201}


def test_62_seed_rows(run_files: SimpleNamespace) -> None:
    table = {
        Purpose.REGISTERED: {"x1": 20270125, "c1m": 20270129, "xs2": 20270131},
        Purpose.TRIAL: {"x1": 60351, "c1m": 60353, "xs2": 60355},
        Purpose.TEST: {"x1": 20261201, "c1m": 20261201, "xs2": 20261201},
    }
    for purpose, row in table.items():
        assert {part: calibrate_k1.seed_of(part, purpose) for part in PARTS} == row
    assert TEST_ROW == table[Purpose.TEST]
    # the panels and draws a record of each mode must carry, and the seeds of another mode refused (constants only)
    panels_of = {"registered": calibrate_k1.REGISTERED_PANELS, "trial": calibrate_k1.TRIAL_PANELS}
    draws = calibrate_k1.REGISTERED_DRAWS
    for purpose, row in table.items():
        mode = calibrate_k1.MODE_OF[purpose]
        for other_row in table.values():
            if other_row != row:
                with pytest.raises(CalibrationError, match=f"seeds of the {mode} shards"):
                    calibrate_k1._check_mode_record(mode, dict(other_row), panels_of.get(mode, 2), draws)
        if mode not in panels_of:
            calibrate_k1._check_mode_record(mode, dict(row), 7, 3)
            continue
        calibrate_k1._check_mode_record(mode, dict(row), panels_of[mode], draws)
        cases = ((panels_of[mode] - 1, draws), (panels_of[mode] + 1, draws), (panels_of[mode], draws - 1))
        for total, n_draws in cases:
            with pytest.raises(CalibrationError, match="must carry"):
                calibrate_k1._check_mode_record(mode, dict(row), total, n_draws)
    for index in (0, 1):
        json_path = calibrate_x1.shard_paths(run_files.run, index, 2)[0]
        assert json.loads(json_path.read_text(encoding="utf-8"))["seeds"] == table[Purpose.TEST]


def test_63_run_shard_refusals(tmp_path: Path) -> None:
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    other = tmp_path / "OTHER"
    other.write_text(COMMIT + "\n", encoding="utf-8")
    options = {"panels": ("--panels", 2), "draws": ("--draws", 20), "revision_file": ("--revision-file", other)}
    count = 0
    for purpose in (Purpose.REGISTERED, Purpose.TRIAL):
        for name, (flag, value) in options.items():
            target = tmp_path / f"out-{count}"
            count += 1
            with pytest.raises(CalibrationError, match=rf"the {purpose.value} mode has no .*{flag}"):
                calibrate_k1.run_shard(target, purpose, 0, 1, **{name: value})
            assert not target.exists()
    target = tmp_path / "out-timing"
    with pytest.raises(CalibrationError, match="timing"):
        calibrate_k1.run_shard(target, Purpose.TIMING, 0, 1)
    assert not target.exists()
    not_a_purpose: Any = "test"
    with pytest.raises(CalibrationError, match="Purpose"):
        calibrate_k1.run_shard(target, not_a_purpose, 0, 1, panels=2, draws=DRAWS, revision_file=revision)
    for panels, draws in ((None, DRAWS), (2, None), (0, DRAWS), (2, 0), (True, DRAWS), (2, True), (2.0, DRAWS)):
        target = tmp_path / f"out-test-{count}"
        count += 1
        with pytest.raises(CalibrationError, match="panels and draws"):
            calibrate_k1.run_shard(target, T, 0, 1, panels=panels, draws=draws, revision_file=revision)
        assert not target.exists()
    for purpose in (Purpose.REGISTERED, Purpose.TRIAL, T, Purpose.TIMING):
        for index, shards in ((0, 0), (-1, 2), (2, 2), (True, 2), (0, True), (1.0, 2)):
            target = tmp_path / f"out-shard-{count}"
            count += 1
            extra: dict[str, Any] = {"panels": 2, "draws": DRAWS, "revision_file": revision} if purpose is T else {}
            message = "timing purpose" if purpose.value == "timing" else "--shard needs"
            with pytest.raises(CalibrationError, match=message):
                calibrate_k1.run_shard(target, purpose, index, shards, **extra)
            assert not target.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["OTHER", "REVISION"]


def _run_parser() -> argparse.ArgumentParser:
    sub = next(a for a in calibrate_k1.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    return sub.choices["run"]


def test_64_command_line_options() -> None:
    parser = calibrate_k1.build_parser()
    strings = sorted(s for action in _run_parser()._actions for s in action.option_strings)
    assert strings == sorted(["--mode", "--out", "--shard", "-h", "--help"])
    base = ["run", "--mode", "trial", "--out", "d"]
    for extra in (
        ["--seed", "1"],
        ["--panels", "2"],
        ["--draws", "2"],
        ["--revision-file", "r"],
        ["--part", "x1"],
    ):
        with pytest.raises(SystemExit) as caught:
            parser.parse_args(base + extra)
        assert caught.value.code == 2
    with pytest.raises(SystemExit) as caught:
        parser.parse_args(["run", "--mode", "test", "--out", "d"])
    assert caught.value.code == 2
    with pytest.raises(SystemExit) as caught:
        calibrate_k1.main(["run", "--mode", "registered", "--out", "d", "--shard", "0/1", "--seed", "1"])
    assert caught.value.code == 2
    assert parser.parse_args(["run", "--mode", "trial", "--out", "d"]).shard is None


def test_65_registered_needs_a_shard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a generator or a panel was built")

    for name in ("_main_generator", "_null_generator", "panel_x1", "panel_c1m", "panel_xs2"):
        monkeypatch.setattr(calibrate_k1, name, boom)
    target = tmp_path / "x"
    assert calibrate_k1.main(["run", "--mode", "registered", "--out", str(target)]) == 2
    assert "--shard" in capsys.readouterr().err
    assert not target.exists()
    assert calibrate_k1.main(["run", "--mode", "trial", "--out", str(target), "--shard", "3/2"]) == 2
    assert "--shard needs" in capsys.readouterr().err
    assert not target.exists()


# 66 to 68: the shard files


def test_66_shard_files(run_files: SimpleNamespace) -> None:
    folder = run_files.run
    assert sorted(p.name for p in folder.iterdir()) == [
        "shard-0-of-2.json",
        "shard-0-of-2.npz",
        "shard-1-of-2.json",
        "shard-1-of-2.npz",
    ]
    assert len(calibrate_k1.ARRAY_NAMES) == 35
    assert calibrate_k1.ARRAY_FIELDS == (
        "p_boot",
        "p_sign",
        "stat",
        "line_mean",
        "arm_mean",
        "with_figure",
        "arm_with_figure",
    )
    for index in (0, 1):
        arrays = _load_npz(folder, index)
        assert sorted(arrays) == sorted(calibrate_k1.SHARD_DTYPES)
        assert arrays["panels"].tolist() == [index]
        for name, arr in arrays.items():
            assert arr.dtype == calibrate_k1.SHARD_DTYPES[name], name
            if name != "panels":
                block = name.partition(".")[0]
                assert arr.shape == (COMBOS_PER_BLOCK[block], 1, LINES_PER_BLOCK[block]), name
        json_path, npz_path = calibrate_x1.shard_paths(folder, index, 2)
        record = json.loads(json_path.read_text(encoding="utf-8"))
        assert sorted(record) == sorted(
            [
                "format",
                "study",
                "mode",
                "banner",
                "seeds",
                "shard",
                "of",
                "panelsTotal",
                "draws",
                "designHash",
                "designTexts",
                "commit",
                "codeDigest",
                "fileSha256",
                "environment",
                "panels",
                "npzSha256",
                "blocks",
                "checks",
            ]
        )
        assert record["npzSha256"] == hashlib.sha256(npz_path.read_bytes()).hexdigest()
        assert record["mode"] == "test" and record["format"] == calibrate_k1.SHARD_FORMAT == 1
        assert record["study"] == calibrate_k1.STUDY
        assert record["banner"] == f"{calibrate_k1.BANNER}. TEST, no trial and no registered run"
        assert record["seeds"] == TEST_ROW and record["draws"] == DRAWS and record["panelsTotal"] == 2
        assert record["shard"] == index and record["of"] == 2 and record["panels"] == [index]
        assert record["commit"] == COMMIT
        assert record["designHash"] == calibrate_k1.design_hash(DRAWS)
        assert record["designTexts"] == {part: list(calibrate_k1.DESIGN_TEXTS[part]) for part in PARTS}
        assert record["blocks"] == LINES_PER_BLOCK and record["checks"] == 758 == calibrate_k1.N_CHECKS
        assert record["fileSha256"] == calibrate_k1.file_hashes()
        assert record["codeDigest"] == calibrate_x1.code_digest()


def test_67_a_shard_equals_the_panel_functions(run_files: SimpleNamespace) -> None:
    arrays = _load_npz(run_files.run, 0)
    n_shapes = len(SHAPES)
    x1 = calibrate_k1.panel_x1(T, 1, 1, 0, DRAWS)
    xs2 = calibrate_k1.panel_xs2(T, 0, 1, 0, DRAWS)
    for block, combo, result in (("x1", 1 * n_shapes + 1, x1), ("xs2", 0 * n_shapes + 1, xs2)):
        for field in calibrate_k1.ARRAY_FIELDS:
            stored = arrays[f"{block}.{field}"][combo, 0, :]
            expected = np.asarray(getattr(result, field)).astype(calibrate_k1.SHARD_DTYPES[f"{block}.{field}"])
            np.testing.assert_array_equal(stored, expected, err_msg=f"{block} {field}")


def test_68_check_directory(run_files: SimpleNamespace, tmp_path: Path) -> None:
    folder = _copy_run(run_files, tmp_path)
    record0 = json.loads(calibrate_x1.shard_paths(folder, 0, 2)[0].read_text(encoding="utf-8"))
    record1 = json.loads(calibrate_x1.shard_paths(folder, 1, 2)[0].read_text(encoding="utf-8"))
    with pytest.raises(CalibrationError, match="already exists"):
        calibrate_k1.check_directory(folder, record0)
    with pytest.raises(CalibrationError, match="calibration.json exists"):
        calibrate_k1.check_directory(run_files.merged, record1)
    for path in calibrate_x1.shard_paths(folder, 1, 2):
        path.unlink()
    calibrate_k1.check_directory(folder, record1)
    for key, value in (("draws", DRAWS + 5), ("commit", "1" * 40), ("seeds", {part: 1 for part in PARTS})):
        with pytest.raises(CalibrationError, match=f"another {key}"):
            calibrate_k1.check_directory(folder, {**record1, key: value})


# 69 and 70: refusals of the merge


def _case_missing(folder: Path) -> None:
    for path in calibrate_x1.shard_paths(folder, 1, 2):
        path.unlink()


def _case_changed_data(folder: Path) -> None:
    npz = calibrate_x1.shard_paths(folder, 0, 2)[1]
    npz.write_bytes(npz.read_bytes() + b"x")


def _case_name(folder: Path) -> None:
    source = calibrate_x1.shard_paths(folder, 0, 2)[0]
    (folder / "shard-00-of-2.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def _both(field: str, edit: Any) -> Any:
    return lambda folder: _edit_records(folder, lambda record: edit(record, field))


def _drop_array(arrays: dict[str, np.ndarray]) -> None:
    del arrays["xs2.arm_mean"]


def _wrong_dtype(arrays: dict[str, np.ndarray]) -> None:
    arrays["x1.with_figure"] = arrays["x1.with_figure"].astype(np.int32)


def _wrong_shape(arrays: dict[str, np.ndarray]) -> None:
    arrays["c1m-A.p_boot"] = arrays["c1m-A.p_boot"][:, :, :-1]


def _panel_twice(arrays: dict[str, np.ndarray]) -> None:
    arrays["panels"] = np.array([0], dtype=np.int64)


def test_69_load_shards_refusals(run_files: SimpleNamespace, tmp_path: Path) -> None:
    def set_value(value: Any) -> Any:
        return lambda record, field: record.__setitem__(field, value)

    def set_text(record: dict[str, Any], field: str) -> None:
        record["designTexts"]["x1"][1] = ZEROS

    def set_file(record: dict[str, Any], field: str) -> None:
        record["fileSha256"]["book.py"] = ZEROS

    def set_seed(record: dict[str, Any], field: str) -> None:
        record["seeds"]["x1"] = TEST_ROW["x1"] + 1

    cases = (
        ("a missing shard", _case_missing, r"missing shards \[1\] of 2"),
        ("a changed data file", _case_changed_data, "does not match its record"),
        ("another designHash", _both("designHash", set_value(ZEROS)), "design hash of the shards"),
        ("other designTexts", _both("designTexts", set_text), "design texts of the shards"),
        ("another codeDigest", _both("codeDigest", set_value(ZEROS)), "code that made the shards"),
        ("other fileSha256", _both("fileSha256", set_file), "files that made the shards"),
        ("seeds that are not the test seed", _both("seeds", set_seed), "seeds of the test shards"),
        ("mode registered on test files", _both("mode", set_value("registered")), "seeds of the registered shards"),
        ("an unknown mode", _both("mode", set_value("weird")), "unknown mode"),
        ("a non-canonical file name", _case_name, "not a canonical shard file name"),
        ("an array missing", lambda f: _edit_npz(f, 0, _drop_array), "does not hold exactly the arrays"),
        ("a wrong dtype", lambda f: _edit_npz(f, 0, _wrong_dtype), "wrong dtype"),
        ("a wrong shape", lambda f: _edit_npz(f, 0, _wrong_shape), "wrong shape"),
        ("a panel twice", lambda f: _edit_npz(f, 1, _panel_twice), "does not hold exactly its panels"),
    )
    for number, (label, edit, message) in enumerate(cases):
        folder = tmp_path / f"case-{number}"
        shutil.copytree(run_files.run, folder)
        edit(folder)
        with pytest.raises(CalibrationError, match=message):
            calibrate_k1.load_shards(folder)
        assert not (folder / "calibration.json").exists(), label
    (tmp_path / "empty").mkdir()
    with pytest.raises(CalibrationError, match="no shard in the directory"):
        calibrate_k1.load_shards(tmp_path / "empty")


def test_70_block_figure_refusals(run_files: SimpleNamespace, tmp_path: Path) -> None:
    x1_line = calibrate_k1.LINES_OF["x1"][0].line_id
    b0_line = calibrate_k1.LINES_OF["c1m-B0"][0].line_id
    drifting_combo = calibrate_k1.BLOCK_OF["x1"].kinds.index("drifting") * len(SHAPES)
    not_run = next(
        i for i, line in enumerate(calibrate_k1.LINES_OF["x1"]) if calibrate_k1.scope_of(line, "drifting") == "notRun"
    )
    not_run_line = calibrate_k1.LINES_OF["x1"][not_run].line_id

    def finite_stat_nan_p(arrays: dict[str, np.ndarray]) -> None:
        arrays["x1.stat"][0, 0, 0] = 0.4375
        arrays["x1.p_boot"][0, 0, 0] = np.nan
        arrays["x1.p_sign"][0, 0, 0] = 0.4375

    def p_too_small(arrays: dict[str, np.ndarray]) -> None:
        arrays["x1.stat"][0, 0, 0] = 0.4375
        arrays["x1.p_boot"][0, 0, 0] = 0.0013
        arrays["x1.p_sign"][0, 0, 0] = 0.4375

    def infinite(arrays: dict[str, np.ndarray]) -> None:
        arrays["x1.line_mean"][0, 0, 0] = np.inf

    def count_above_n(arrays: dict[str, np.ndarray]) -> None:
        arrays["x1.with_figure"][0, 0, 0] = 4321

    def value_on_unrun_line(arrays: dict[str, np.ndarray]) -> None:
        arrays["x1.line_mean"][drifting_combo, 0, not_run] = 0.3125

    def arm_without_arm(arrays: dict[str, np.ndarray]) -> None:
        arrays["c1m-B0.arm_mean"][0, 0, 0] = 0.3125

    cases = (
        (finite_stat_nan_p, "x1", 0, x1_line, "0.4375", "figure and p values not finite together"),
        (p_too_small, "x1", 0, x1_line, "0.0013", "a p value outside its range"),
        (infinite, "x1", 0, x1_line, None, "an infinite value"),
        (count_above_n, "x1", 0, x1_line, "4321", "a count outside its range"),
        (value_on_unrun_line, "x1", drifting_combo, not_run_line, "0.3125", "a value on a line that is not run"),
        (arm_without_arm, "c1m-B0", 0, b0_line, "0.3125", "an arm figure in a block or kind with no arm"),
    )
    for number, (edit, block, combo, line_id, value, rule) in enumerate(cases):
        folder = tmp_path / f"figure-{number}"
        shutil.copytree(run_files.run, folder)
        _edit_npz(folder, 0, edit)
        with pytest.raises(CalibrationError) as caught:
            calibrate_k1.load_shards(folder)
        message = str(caught.value)
        assert f"block {block}, combo {combo}, panel 0, line {line_id}" in message, message
        assert "shard-0-of-2.npz" in message
        assert value is None or value not in message
        assert f"({rule})" in message, message


# 71 and 72: the merge and the counts


def test_71_merge(run_files: SimpleNamespace, tmp_path: Path, capsys: Any) -> None:
    folder = run_files.merged
    result = run_files.result
    assert (folder / "calibration.json").is_file() and (folder / "calibration.md").is_file()
    assert result["verdict"] == "test" and "trial" not in result and "failedChecks" not in result
    assert json.loads((folder / "calibration.json").read_text(encoding="utf-8")) == json.loads(json.dumps(result))
    report = (folder / "calibration.md").read_text(encoding="utf-8")
    assert report.startswith("# " + calibrate_k1.BANNER)
    assert report.splitlines()[0] == "# " + result["banner"]
    with pytest.raises(CalibrationError, match="nothing is overwritten"):
        calibrate_k1.merge(folder)
    copy = _copy_run(run_files, tmp_path)
    assert calibrate_k1.main(["merge", "--out", str(copy)]) == 0
    assert f"merged: {copy / 'calibration.json'} (verdict test)" in capsys.readouterr().out
    assert calibrate_k1.main(["merge", "--out", str(copy)]) == 2
    assert "nothing is overwritten" in capsys.readouterr().err
    assert result["mode"] == "test" and result["panels"] == 2 and result["draws"] == DRAWS
    assert result["seeds"] == TEST_ROW and result["checks"]["total"] == 758
    assert sorted(result["scaledLines"]) == ["0.01", "0.05", "grossJoint", "joint", "noFigure"]
    assert result["scaledLines"]["0.01"] == calibrate_x1.scaled_line(calibrate_k1.LINES[0.01], 2) == 1


def test_72_counts_from_the_data(run_files: SimpleNamespace, merged_arrays: SimpleNamespace) -> None:
    arrays, summaries, result = merged_arrays.arrays, merged_arrays.summaries, run_files.result
    assert merged_arrays.record["mode"] == "test"
    checked = 0
    for check in calibrate_k1.CHECKS:
        if calibrate_k1.group_of(check) is None:
            continue
        rejections = calibrate_k1.check_rejections(check, arrays)
        assert rejections.dtype == bool and rejections.shape == (2,)
        assert int(rejections.sum()) == calibrate_k1.check_value(check, summaries), check
        checked += 1
    assert checked == 570
    # three checks by hand: a level check, a joint check and a no figure check
    for block, kind, shape, line_id in (
        ("x1", "independent", "sealed", calibrate_k1.LINES_OF["x1"][0].line_id),
        ("c1m-A", "independent", "sealed", calibrate_k1.LINES_OF["c1m-A"][0].line_id),
        ("xs2", "stressed", "explore", calibrate_k1.LINES_OF["xs2"][0].line_id),
    ):
        spec = calibrate_k1.BLOCK_OF[block]
        combo = spec.kinds.index(kind) * len(SHAPES) + SHAPES.index(shape)
        index = next(i for i, line in enumerate(calibrate_k1.LINES_OF[block]) if line.line_id == line_id)
        p_boot, p_sign = (
            arrays[f"{block}.{name}"][combo, :, index].astype(np.float64) for name in ("p_boot", "p_sign")
        )
        stat = arrays[f"{block}.stat"][combo, :, index].astype(np.float64)
        row = _row(result, block, kind, shape, line_id)
        assert row["scope"] != "notRun"
        figure = np.isfinite(stat)
        tol = calibrate_k1.TOLERANCE
        assert row["counts"][calibrate_k1.NULL_NAMES["bootstrap"]]["0.05"] == int(
            np.sum(figure & (p_boot <= 0.05 + tol))
        )
        assert row["counts"][calibrate_k1.NULL_NAMES["sign"]]["0.01"] == int(np.sum(figure & (p_sign <= 0.01 + tol)))
        assert row["bothAt001"] == int(np.sum(figure & (p_boot <= 0.01 + tol) & (p_sign <= 0.01 + tol)))
        assert row["noFigure"] == int(np.sum(~figure)) and row["panelsWithFigure"] == int(np.sum(figure))
        with_figure = arrays[f"{block}.with_figure"][combo, :, index]
        assert row["panelsBelowN"] == int(np.sum(with_figure < row["n"]))
        if calibrate_k1._has_arm(spec, kind):
            arm_with = arrays[f"{block}.arm_with_figure"][combo, :, index]
            assert row["armPanelsBelowN"] == int(np.sum(arm_with < row["n"]))
    for block, combos in result["arm"]["blocks"].items():
        spec = calibrate_k1.BLOCK_OF[block]
        for combo in combos:
            c = spec.kinds.index(combo["kind"]) * len(SHAPES) + SHAPES.index(combo["shape"])
            for row in combo["lines"]:
                i = next(j for j, ln in enumerate(calibrate_k1.LINES_OF[block]) if ln.line_id == row["calLine"])
                own = arrays[f"{block}.line_mean"][c, :, i].astype(np.float64)
                arm = arrays[f"{block}.arm_mean"][c, :, i].astype(np.float64)
                differs = np.isfinite(own) & np.isfinite(arm) & (own * arm < 0)
                assert row["signDiffers"] == int(differs.sum())
                assert row["panelsWithBoth"] == int((np.isfinite(own) & np.isfinite(arm)).sum())
    assert result["arm"]["note"] == calibrate_k1.ARM_NOTE
    assert sorted(result["arm"]["blocks"]) == ["c1m-A", "x1", "xs2"]


# 73: the registered path on hand-made arrays


def test_73_registered_path_by_hand() -> None:
    panels = calibrate_k1.REGISTERED_PANELS
    draws = calibrate_k1.REGISTERED_DRAWS
    check = _level_checks("x1", "independent", "sealed", "bootstrap", 0.01)[0]
    smallest = 1 / (draws + 1)
    for count, verdict in ((75, "FAIL"), (74, "PASS")):
        arrays = _hand_arrays(panels)
        combo, line = calibrate_k1._position(check)
        arrays["x1.p_boot"][combo, :count, line] = smallest
        record = _record_of("registered", panels, draws)
        result = calibrate_k1.build_result(record, arrays)
        assert result["verdict"] == verdict and result["mode"] == "registered"
        assert "scaledLines" not in result and "trial" not in result
        json.dumps(result, allow_nan=False)
        report = calibrate_k1.render_markdown(result)
        assert f"Verdict: {verdict}." in report
        if verdict == "PASS":
            assert result["failedChecks"] == [] and "None." in report
            continue
        assert len(result["failedChecks"]) == 1
        failed = result["failedChecks"][0]
        assert (failed["block"], failed["kind"], failed["shape"], failed["calLine"]) == (
            "x1",
            "independent",
            "sealed",
            check.line_id,
        )
        assert (failed["check"], failed["level"], failed["count"], failed["line"]) == ("level", 0.01, 75, 74)
        assert f"| x1 | x1 | independent | sealed | {check.line_id} | level |" in report
    assert result["banner"] == calibrate_k1.BANNER
    assert calibrate_k1.verdict_of(result["failedChecks"]) == "PASS"


# 74 to 78: groups, tails, the figure and the pooled rates


def test_74_groups() -> None:
    groups = calibrate_k1.TRIAL_GROUPS
    assert groups == ("bootstrap001", "sign001", "bootstrap005", "sign005", "joint", "grossJoint")
    expected = {
        "x1": (24, 24, 24, 24, 12, 6),
        "c1m": (84, 84, 84, 84, 42, 2),
        "xs2": (16, 16, 16, 16, 8, 4),
    }
    for part, counts in expected.items():
        found = tuple(
            sum(1 for c in calibrate_k1.CHECKS if c.part == part and calibrate_k1.group_of(c) == group)
            for group in groups
        )
        assert found == counts
    for check in calibrate_k1.CHECKS:
        group = calibrate_k1.group_of(check)
        if check.check == "level":
            assert group == f"{check.null}{'001' if check.level == 0.01 else '005'}"
        elif check.check in ("joint", "grossJoint"):
            assert group == check.check
        else:
            assert group is None
    assert calibrate_k1.GROUP_LINE == {
        "bootstrap001": 74,
        "sign001": 74,
        "bootstrap005": 285,
        "sign005": 285,
        "joint": 51,
        "grossJoint": 90,
    }
    assert calibrate_k1.TRIAL_QUESTION_COUNT == {
        "bootstrap001": 16,
        "sign001": 16,
        "bootstrap005": 64,
        "sign005": 64,
        "joint": 16,
        "grossJoint": 11,
    }
    assert calibrate_k1.TRIAL_STATED_COUNT == {"bootstrap005": 47, "sign005": 47, "grossJoint": 9}
    assert calibrate_k1.GROUP_FLOOR == {
        "bootstrap001": 0.01,
        "sign001": 0.01,
        "bootstrap005": 0.05,
        "sign005": 0.05,
        "joint": 0.01,
        "grossJoint": 0.0,
    }
    assert (calibrate_k1.TRIAL_FIGURE_THRESHOLD, calibrate_k1.TRIAL_MEAN_T_STATED) == (0.12, 0.30)
    assert calibrate_k1.TRIAL_MEAN_T_FACTOR == 1.175 and calibrate_k1.TRIAL_PANELS == 500
    assert calibrate_k1.TRIAL_DESIGNS == {
        "x1,c1m,xs2": ("x1", "c1m", "xs2"),
        "x1,c1m": ("x1", "c1m"),
        "x1,xs2": ("x1", "xs2"),
        "x1": ("x1",),
    }


def test_75_binomial_tail_above() -> None:
    tail = calibrate_k1.binomial_tail_above
    assert tail(0, 2, 0.5) == pytest.approx(0.75)
    assert tail(1, 2, 0.5) == pytest.approx(0.25)
    assert tail(0, 2, 0.1) == pytest.approx(0.19)
    assert tail(1, 2, 0.1) == pytest.approx(0.01)
    assert tail(2, 2, 0.5) == 0.0 and tail(5, 2, 0.5) == 0.0
    assert tail(-1, 2, 0.5) == 1.0
    assert tail(0, 2, 0.0) == 0.0 and tail(1, 500, 0.0) == 0.0
    assert tail(0, 2, 1.0) == 1.0 and tail(499, 500, 1.0) == 1.0
    for bad in ((0, 0, 0.5), (0, 2, 1.5), (0, 2, -0.1), (0.5, 2, 0.5), (True, 2, 0.5), (0, True, 0.5)):
        with pytest.raises(ValueError):
            tail(*bad)  # type: ignore[arg-type]
    pins = (
        (16, 500, 0.01, 1.73005e-5),
        (64, 500, 0.075, 1.26113e-5),
        (47, 500, 0.05, 1.61013e-5),
        (11, 500, 0.015, 0.0776947),
        (90, 3000, 0.025, 0.0379976),
        (90, 3000, 0.03, 0.472002),
        (74, 3000, 0.018, 0.00363524),
        (51, 3000, 0.01, 0.000154828),
    )
    for k, n, p, value in pins:
        assert tail(k, n, p) == pytest.approx(value, rel=1e-4), (k, n, p)


def test_76_trial_figure() -> None:
    designs = ("x1", "x1,c1m", "x1,xs2", "x1,c1m,xs2")
    parts = {label: calibrate_k1.TRIAL_DESIGNS[label] for label in designs}
    nominal = _rates_at(0.01)
    assert [calibrate_k1.trial_figure(nominal, parts[label]) for label in designs] == pytest.approx(
        [0.00186, 0.00833, 0.00309, 0.00955], abs=1e-5
    )
    assert [calibrate_k1.trial_figure(_rates_at(0.018), parts[label]) for label in designs] == pytest.approx(
        [0.16194, 0.54842, 0.25506, 0.59859], abs=1e-4
    )
    assert [calibrate_k1.trial_figure(_rates_at(0.016), parts[label]) for label in designs] == pytest.approx(
        [0.00972, 0.04301, 0.01615, 0.04923], abs=1e-4
    )
    per_null_only = _rates_at(0.018, others=0.0)
    assert calibrate_k1.trial_figure(per_null_only, ("x1",)) == pytest.approx(0.16038, abs=1e-4)
    assert calibrate_k1.trial_figure(per_null_only, ("x1", "c1m")) == pytest.approx(0.54463, abs=1e-4)
    assert calibrate_k1.trial_figure(per_null_only, ("x1", "c1m", "xs2")) == pytest.approx(0.59472, abs=1e-4)
    assert calibrate_k1.trial_figure(_rates_at(0.0, others=0.0), ("x1",)) == 0.0
    # the gross joint checks count at their rate: six X1 checks at 0.03 against a line of 90 of 3,000
    gross_tail = calibrate_k1.binomial_tail_above(90, calibrate_k1.REGISTERED_PANELS, 0.03)
    with_gross = {**nominal, **{(part, "grossJoint"): 0.03 for part in PARTS}}
    expected = 1 - (1 - calibrate_k1.trial_figure(nominal, ("x1",))) * (1 - gross_tail) ** 6
    assert calibrate_k1.trial_figure(with_gross, ("x1",)) == pytest.approx(expected, rel=1e-9)
    for bad in ("x1", ("nope",)):
        with pytest.raises(ValueError):
            calibrate_k1.trial_figure(nominal, bad)


def _indicator(where: Any, panels: int) -> np.ndarray:
    out = np.zeros(panels)
    out[where] = 1.0
    return out


def _expected_error(x: np.ndarray, checks: int) -> float:
    """Ruling 149: the standard error of a pooled rate from the sample variance of the number of rejecting checks of
    each panel, within one kind and shape."""
    panels = len(x)
    return math.sqrt(panels * float(np.var(x, ddof=1)) / (checks * panels) ** 2)


def test_77_pooled_rate_and_its_standard_error() -> None:
    panels = calibrate_k1.TRIAL_PANELS
    x1_checks = _level_checks("x1", "independent", "explore", "bootstrap", 0.01)
    first, second = x1_checks[0], x1_checks[1]
    null_name = calibrate_k1.NULL_NAMES["bootstrap"]
    errors = []
    for where in (slice(0, 50), np.r_[0:5, 50:95]):
        arrays = _hand_arrays(panels)
        _reject(arrays, first, slice(0, 50))
        _reject(arrays, second, where)
        row = calibrate_k1.pooled_rate("x1", "bootstrap001", arrays)
        assert row["checks"] == 24 and row["panelChecks"] == 24 * panels and row["rejections"] == 100
        assert row["rate"] == pytest.approx(100 / (24 * panels))
        assert row["largest"] == {
            "count": 50,
            "calLine": first.line_id,
            "kind": "independent",
            "shape": "explore",
            "null": null_name,
        }
        assert row["used"] == pytest.approx(0.01) and row["usedLow"] == pytest.approx(0.01)
        x = _indicator(slice(0, 50), panels) + _indicator(where, panels)
        assert row["standardError"] == pytest.approx(_expected_error(x, 24), rel=1e-12)
        errors.append(row["standardError"])
    # the two cases differ in their covariance, so their errors differ
    same = _indicator(slice(0, 50), panels) * 2
    apart = _indicator(slice(0, 50), panels) + _indicator(np.r_[0:5, 50:95], panels)
    assert _expected_error(same, 24) > _expected_error(apart, 24)
    # ruling 149: the clustered variance of the first case is exactly twice that of the second
    assert errors[0] ** 2 == pytest.approx(2 * errors[1] ** 2, rel=1e-12)
    # the clusters are kind and shape pairs: two checks in two shapes of one kind, or in two kinds of one shape,
    # are two clusters, so the variance is that of two separate indicators
    one = _indicator(slice(0, 50), panels)
    two_clusters = math.sqrt(2 * panels * float(np.var(one, ddof=1)) / (24 * panels) ** 2)
    pairs = (
        (("independent", "explore"), ("independent", "sealed")),
        (("independent", "explore"), ("drifting", "explore")),
    )
    for (kind_a, shape_a), (kind_b, shape_b) in pairs:
        arrays = _hand_arrays(panels)
        _reject(arrays, _level_checks("x1", kind_a, shape_a, "bootstrap", 0.01)[0], slice(0, 50))
        _reject(arrays, _level_checks("x1", kind_b, shape_b, "bootstrap", 0.01)[0], slice(0, 50))
        row = calibrate_k1.pooled_rate("x1", "bootstrap001", arrays)
        assert row["rejections"] == 100
        assert row["standardError"] == pytest.approx(two_clusters, rel=1e-12)
    # C1m: a check of block c1m-A and one of block c1m-B0 share the panels of a kind and shape
    arrays = _hand_arrays(panels)
    a = _level_checks("c1m-A", "independent", "explore", "bootstrap", 0.01)[0]
    b = _level_checks("c1m-B0", "independent", "explore", "bootstrap", 0.01)[0]
    _reject(arrays, a, slice(0, 50))
    _reject(arrays, b, slice(0, 50))
    row = calibrate_k1.pooled_rate("c1m", "bootstrap001", arrays)
    assert row["checks"] == 84 and row["rejections"] == 100 and row["largest"]["count"] == 50
    assert row["standardError"] == pytest.approx(_expected_error(same, 84), rel=1e-12)
    for bad in (("nope", "joint"), ("x1", "nope")):
        with pytest.raises(ValueError):
            calibrate_k1.pooled_rate(*bad, arrays)
    # check_rejections on hand-made arrays: no rejection without a figure, the joint check at 0.01 in both nulls,
    # and every count equal to the count of summarize_block
    arrays = _hand_arrays(panels)
    level = _level_checks("x1", "independent", "sealed", "bootstrap", 0.01)[0]
    key = ("x1", "independent", "sealed", level.line_index, "joint")
    joint = next(c for c in calibrate_k1.CHECKS if (c.block, c.kind, c.shape, c.line_index, c.check) == key)
    combo, line = calibrate_k1._position(level)
    arrays["x1.p_boot"][combo, 0:20, line] = 0.005
    arrays["x1.p_sign"][combo, 0:20, line] = 0.03
    arrays["x1.p_sign"][combo, 15:20, line] = 0.005
    arrays["x1.stat"][combo, 0:5, line] = np.nan
    assert int(calibrate_k1.check_rejections(level, arrays).sum()) == 15
    assert int(calibrate_k1.check_rejections(joint, arrays).sum()) == 5
    summaries = {
        block: calibrate_k1.summarize_block(
            block, arrays[f"{block}.p_boot"], arrays[f"{block}.p_sign"], arrays[f"{block}.stat"]
        )
        for block in BLOCKS
    }
    for check in calibrate_k1.CHECKS:
        if calibrate_k1.group_of(check) is not None:
            assert int(calibrate_k1.check_rejections(check, arrays).sum()) == calibrate_k1.check_value(check, summaries)


def test_78_floors() -> None:
    panels = calibrate_k1.TRIAL_PANELS
    entry = calibrate_k1.trial_entry(_hand_arrays(panels))
    assert len(entry["rates"]) == 18
    for row in entry["rates"]:
        assert row["rate"] == 0.0 and row["rejections"] == 0 and row["standardError"] == 0.0
        floor = calibrate_k1.GROUP_FLOOR[row["group"]]
        assert row["used"] == floor and row["usedLow"] == floor and row["usedHigh"] == floor
        assert row["usedLow"] >= 0.0
    gross = [row for row in entry["rates"] if row["group"] == "grossJoint"]
    assert len(gross) == 3 and all(row["used"] == 0.0 and row["usedLow"] == 0.0 for row in gross)
    # a level group above its floor uses its own rate, and the low and high rates follow the standard error
    arrays = _hand_arrays(panels)
    for check in calibrate_k1.CHECKS:
        if calibrate_k1.group_of(check) == "bootstrap001" and check.part == "x1":
            _reject(arrays, check, slice(0, 15))
    row = calibrate_k1.pooled_rate("x1", "bootstrap001", arrays)
    assert row["rate"] == pytest.approx(15 / panels) and row["used"] == row["rate"]
    assert row["standardError"] > 0.0
    assert row["usedLow"] == pytest.approx(max(row["rate"] - 2 * row["standardError"], 0.01))
    assert row["usedHigh"] == pytest.approx(min(row["rate"] + 2 * row["standardError"], 1.0))
    assert row["usedLow"] <= row["used"] <= row["usedHigh"]


# 79 and 80: the triggers


def _expected_trigger(
    trigger: str, check: calibrate_k1.Check, group: str | None, value: Any, threshold: Any
) -> dict[str, Any]:
    return {
        "trigger": trigger,
        "part": check.part,
        "block": check.block,
        "calLine": check.line_id,
        "kind": check.kind,
        "shape": check.shape,
        "group": group,
        "value": value,
        "threshold": threshold,
        "reason": None,
    }


def _expected_stated(check: calibrate_k1.Check, group: str | None, value: Any, threshold: Any) -> dict[str, Any]:
    return {
        "part": check.part,
        "block": check.block,
        "calLine": check.line_id,
        "kind": check.kind,
        "shape": check.shape,
        "group": group,
        "value": value,
        "threshold": threshold,
    }


def test_79_triggers() -> None:
    panels = calibrate_k1.TRIAL_PANELS
    x1_check = _level_checks("x1", "independent", "explore", "bootstrap", 0.01)[0]
    c1m_check = _level_checks("c1m-A", "independent", "explore", "bootstrap", 0.01)[0]
    x1_05 = _level_checks("x1", "independent", "explore", "bootstrap", 0.05)[0]
    gross = next(c for c in calibrate_k1.CHECKS if c.check == "grossJoint")
    two = list(calibrate_k1.TRIAL_OPTIONS_X1_ONLY)
    five = list(calibrate_k1.TRIAL_OPTIONS_ALL)
    assert len(two) == 2 and len(five) == 5

    def entry_with(check: calibrate_k1.Check, count: int) -> dict[str, Any]:
        arrays = _hand_arrays(panels)
        _reject(arrays, check, slice(0, count))
        return calibrate_k1.trial_entry(arrays)

    none = calibrate_k1.trial_entry(_hand_arrays(panels))
    assert none["triggers"] == [] and none["stated"] == [] and none["options"] == [] and none["question"] is False
    assert sorted(none) == sorted(["figure", "perPart", "rates", "triggers", "stated", "question", "options", "note"])
    # a single check at 17 of 500 in group bootstrap001 of an X1 line sends the question, two options
    got = entry_with(x1_check, 17)
    assert got["triggers"] == [_expected_trigger("singleCheck", x1_check, "bootstrap001", 17, 16)]
    assert got["stated"] == [] and got["options"] == two and got["question"] is True
    # the same count on a C1m line gives the five options
    got = entry_with(c1m_check, 17)
    assert got["triggers"] == [_expected_trigger("singleCheck", c1m_check, "bootstrap001", 17, 16)]
    assert got["options"] == five and got["stated"] == [] and got["question"] is True
    # 16 of 500 sends none
    got = entry_with(x1_check, 16)
    assert got["triggers"] == [] and got["options"] == [] and got["question"] is False
    # a 0.05 check at 48 is stated and not a trigger, at 65 it is both
    got = entry_with(x1_05, 48)
    assert got["triggers"] == [] and got["stated"] == [_expected_stated(x1_05, "bootstrap005", 48, 47)]
    assert got["options"] == [] and got["question"] is False
    got = entry_with(x1_05, 47)
    assert got["triggers"] == [] and got["stated"] == [] and got["options"] == []
    got = entry_with(x1_05, 64)
    assert got["triggers"] == [] and got["stated"] == [_expected_stated(x1_05, "bootstrap005", 64, 47)]
    assert got["options"] == [] and got["question"] is False
    got = entry_with(x1_05, 65)
    assert got["triggers"] == [_expected_trigger("singleCheck", x1_05, "bootstrap005", 65, 64)]
    assert got["stated"] == [_expected_stated(x1_05, "bootstrap005", 65, 47)] and got["options"] == two
    # a gross joint check at 10 is stated, at 12 a trigger
    got = entry_with(gross, 10)
    assert got["triggers"] == [] and got["stated"] == [_expected_stated(gross, "grossJoint", 10, 9)]
    assert got["options"] == [] and got["question"] is False
    got = entry_with(gross, 9)
    assert got["triggers"] == [] and got["stated"] == [] and got["options"] == []
    got = entry_with(gross, 11)
    assert got["triggers"] == [] and got["stated"] == [_expected_stated(gross, "grossJoint", 11, 9)]
    got = entry_with(gross, 12)
    assert got["triggers"] == [_expected_trigger("singleCheck", gross, "grossJoint", 12, 11)]
    assert got["stated"] == [_expected_stated(gross, "grossJoint", 12, 9)]
    assert gross.part == "x1" and got["options"] == two and got["question"] is True
    # a figure above 0.12 with no single check: every per-null 0.01 check rejects on 9 panels, the two nulls on
    # disjoint panels so that no joint check rejects
    arrays = _hand_arrays(panels)
    for check in calibrate_k1.CHECKS:
        group = calibrate_k1.group_of(check)
        if group == "bootstrap001":
            _reject(arrays, check, slice(0, 9))
        elif group == "sign001":
            _reject(arrays, check, slice(9, 18))
    got = calibrate_k1.trial_entry(arrays)
    point = got["figure"]["x1,c1m,xs2"]["point"]
    assert point == pytest.approx(calibrate_k1.trial_figure(_rates_at(0.018), PARTS), rel=1e-9)
    assert point > calibrate_k1.TRIAL_FIGURE_THRESHOLD
    assert len(got["triggers"]) == 1
    only = got["triggers"][0]
    assert only["trigger"] == "figure" and only["threshold"] == 0.12 and only["value"] == point
    assert all(only[key] is None for key in ("part", "block", "calLine", "kind", "shape", "group", "reason"))
    assert got["stated"] == [] and got["options"] == five and got["question"] is True


def _mean_t_values(mean: float) -> np.ndarray:
    z = np.random.default_rng([20261201, 80]).standard_normal(calibrate_k1.TRIAL_PANELS)
    return mean + (z - z.mean()) / z.std(ddof=1)


def test_80_mean_t_rule() -> None:
    panels = calibrate_k1.TRIAL_PANELS
    check = next(c for c in calibrate_k1.CHECKS if c.check == "meanT")
    combo, line = calibrate_k1._position(check)
    assert check.part == "x1"

    def arrays_with(values: np.ndarray) -> dict[str, np.ndarray]:
        arrays = _hand_arrays(panels)
        arrays[f"{check.block}.stat"][combo, :, line] = values
        return arrays

    got = calibrate_k1.mean_t_trial(check, arrays_with(_mean_t_values(0.35)))
    assert got["count"] == panels and got["mean"] == pytest.approx(0.35) and got["sd"] == pytest.approx(1.0)
    assert got["bound"] == pytest.approx(0.343, abs=1e-3)
    assert got["question"] is True and got["stated"] is True and got["reason"] is None
    got = calibrate_k1.mean_t_trial(check, arrays_with(_mean_t_values(0.33)))
    assert got["question"] is False and got["stated"] is True
    got = calibrate_k1.mean_t_trial(check, arrays_with(_mean_t_values(-0.29)))
    assert got["question"] is False and got["stated"] is False
    got = calibrate_k1.mean_t_trial(check, arrays_with(_mean_t_values(-0.35)))
    assert got["mean"] == pytest.approx(-0.35) and got["question"] is True and got["stated"] is True
    # the whole entry for a mean of 0.35: one trigger of the X1 part, stated as well, two options
    entry = calibrate_k1.trial_entry(arrays_with(_mean_t_values(0.35)))
    assert len(entry["triggers"]) == 1
    trigger = entry["triggers"][0]
    assert (trigger["trigger"], trigger["part"], trigger["group"], trigger["reason"]) == ("meanT", "x1", None, None)
    assert trigger["value"] == pytest.approx(0.35) and trigger["threshold"] == pytest.approx(0.343, abs=1e-3)
    assert entry["stated"] == [_expected_stated(check, None, trigger["value"], 0.30)]
    assert entry["options"] == list(calibrate_k1.TRIAL_OPTIONS_X1_ONLY)
    # a line with one finite value sends the question with its reason and is never stated
    thin = np.full(panels, np.nan)
    thin[0] = 0.1
    got = calibrate_k1.mean_t_trial(check, arrays_with(thin))
    assert got["count"] == 1 and got["mean"] is None and got["sd"] is None and got["bound"] is None
    assert got["question"] is True and got["stated"] is False
    assert got["reason"] == "fewer than two panels with a figure"
    entry = calibrate_k1.trial_entry(arrays_with(thin))
    assert entry["triggers"] == [
        {**_expected_trigger("meanT", check, None, None, None), "reason": "fewer than two panels with a figure"}
    ]
    assert entry["stated"] == []
    assert entry["options"] == list(calibrate_k1.TRIAL_OPTIONS_X1_ONLY) and entry["question"] is True


# 81 and 82: the trial result and the report


def test_81_trial_result_by_hand() -> None:
    panels = calibrate_k1.TRIAL_PANELS
    result = calibrate_k1.build_result(_record_of("trial", panels, calibrate_k1.REGISTERED_DRAWS), _hand_arrays(panels))
    assert result["verdict"] == "trial" and result["mode"] == "trial"
    assert "failedChecks" not in result and sorted(result["scaledLines"]) == sorted(
        ["0.01", "0.05", "grossJoint", "joint", "noFigure"]
    )
    trial = result["trial"]
    assert sorted(trial) == sorted(["figure", "perPart", "rates", "triggers", "stated", "question", "options", "note"])
    assert sorted(trial["figure"]) == sorted(["x1,c1m,xs2", "x1,c1m", "x1,xs2", "x1"])
    assert sorted(trial["perPart"]) == sorted(PARTS) and len(trial["rates"]) == 18
    assert [(r["part"], r["group"]) for r in trial["rates"]] == [
        (part, group) for part in PARTS for group in calibrate_k1.TRIAL_GROUPS
    ]
    assert trial["question"] is False and trial["options"] == [] and trial["note"] == calibrate_k1.TRIAL_NOTE
    assert result["aboveScaledLine"] == []
    json.dumps(result, allow_nan=False)
    report = calibrate_k1.render_markdown(result)
    assert report.startswith("# " + calibrate_k1.BANNER + ". " + calibrate_k1.TRIAL_BANNER)
    assert "Trial of 500 panels: no verdict." in report and "## Trial figure" in report
    assert "The threshold is 0.12" in report and calibrate_k1.TRIAL_NOTE in report
    assert calibrate_k1.TRIAL_FIGURE_NOTE in report and "A question goes to the owner: no." in report
    wrong = _record_of("trial", 499, calibrate_k1.REGISTERED_DRAWS)
    with pytest.raises(CalibrationError, match="exactly 500 panels"):
        calibrate_k1.build_result(wrong, _hand_arrays(499))
    with pytest.raises(ValueError, match="exactly 500 panels"):
        calibrate_k1.trial_entry(_hand_arrays(499))


def test_82_report_of_the_fixture(run_files: SimpleNamespace) -> None:
    report = (run_files.merged / "calibration.md").read_text(encoding="utf-8")
    assert report.splitlines()[0] == "# " + calibrate_k1.BANNER + ". TEST, no trial and no registered run"
    assert "Test run: no verdict." in report and "Checks in all: 758." in report
    for name in BLOCKS:
        for line in calibrate_k1.LINES_OF[name]:
            assert line.line_id in report, line.line_id
    scopes = {
        calibrate_k1.scope_of(line, kind)
        for name in BLOCKS
        for line in calibrate_k1.LINES_OF[name]
        for kind in calibrate_k1.BLOCK_OF[name].kinds
    }
    assert {"level", "gross", "notRun"} <= scopes
    sentences = {
        "gross": calibrate_k1.GROSS_SENTENCE,
        "none": calibrate_k1.NONE_SENTENCE,
        "notRun": calibrate_k1.NOT_RUN_SENTENCE,
    }
    assert calibrate_k1.GROSS_SENTENCE == (
        "Gross-checked (mean tested t at most 0.40 in absolute value in each shape, both nulls together in at most 90 "
        "of 3,000 sealed panels, per-null counts printed with no line)"
    )
    assert calibrate_k1.NONE_SENTENCE == "printed, held to the no-figure line only"
    assert calibrate_k1.NOT_RUN_SENTENCE == "not run in this kind"
    for scope, sentence in sentences.items():
        assert (sentence in report) == (scope in scopes), scope
    assert calibrate_k1.ARM_SENTENCE in report
    assert calibrate_k1.ARM_SENTENCE == (
        "The arm's mean net is printed with no line, together with a count of panels in which its sign differs from "
        "its delay-0 line's."
    )
    assert calibrate_k1.LIMITS_TEXT in report and "## Limits" in report
    assert "Part A runs at zero funding as A2.3 requires." in calibrate_k1.LIMITS_TEXT
    assert calibrate_k1.LIMITS_TEXT.count(". ") == 3 and calibrate_k1.LIMITS_TEXT.endswith("market result.")
    assert "| n/a |" in report
    assert calibrate_k1.HASHED_FILES_SENTENCE in report
    for name, sha in calibrate_k1.file_hashes().items():
        assert f"| {name} | {sha} |" in report
    for dash in ("\u2014", "\u2013", "\u2012", "\u2015"):
        assert dash not in report
    assert "---" not in [line.strip() for line in report.splitlines()]
    assert not re.search(
        r"[+]\d", "\n".join(line for line in report.splitlines() if not line.startswith("Environment"))
    )
    seeds = ", ".join(f"{part} {TEST_ROW[part]}" for part in PARTS)
    assert f"Seeds: {seeds}." in report and f"Commit: {COMMIT}" in report


# 83 to 85: hashed files, the copied helpers and the timing


def test_83_hashed_files() -> None:
    names = calibrate_k1.HASHED_FILES
    assert names[:7] == (
        "k1_seeds.py",
        "k1_rules.py",
        "calibrate_k1.py",
        "book.py",
        "costs.py",
        "synth.py",
        "calibrate_x1.py",
    )
    assert len(set(names)) == len(names)
    for name in (*calibrate_c1m.HASHED_FILES, *calibrate_xs2.HASHED_FILES):
        assert name in names
    for name in names:
        assert (calibrate_k1.PACKAGE_DIR / name).is_file()
    assert calibrate_k1.file_hashes() == {
        name: hashlib.sha256((calibrate_k1.PACKAGE_DIR / name).read_bytes()).hexdigest() for name in names
    }
    assert list(calibrate_k1.file_hashes()) == list(names)
    assert calibrate_k1.PACKAGE_DIR == Path(calibrate_x1.__file__).resolve().parent


def test_84_copied_helpers_are_calibrate_x1s(tmp_path: Path) -> None:
    for name in ("_publish", "_write_bytes_atomic", "_read_json", "_canonical_shard_jsons"):
        mine, theirs = getattr(calibrate_k1, name), getattr(calibrate_x1, name)
        assert inspect.getsource(mine) == inspect.getsource(theirs), name
    assert calibrate_k1.SHARD_RE is calibrate_x1.SHARD_RE and calibrate_k1.SHARD_NPZ_RE is calibrate_x1.SHARD_NPZ_RE
    for module, label in ((calibrate_k1, "mine"), (calibrate_x1, "theirs")):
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
    good, listy, bad = tmp_path / "g.json", tmp_path / "l.json", tmp_path / "b.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    listy.write_text("[1]", encoding="utf-8")
    bad.write_text("{not json", encoding="utf-8")
    assert calibrate_k1._read_json(good) == calibrate_x1._read_json(good) == {"a": 1}
    for path in (listy, bad, tmp_path / "missing.json"):
        errors = []
        for module in (calibrate_k1, calibrate_x1):
            with pytest.raises(CalibrationError) as caught:
                module._read_json(path)
            errors.append(str(caught.value))
        assert errors[0] == errors[1]
    folder = tmp_path / "names"
    folder.mkdir()
    for name in ("shard-1-of-2.json", "shard-0-of-2.json", "shard-0-of-2.npz", "notes.txt"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert calibrate_k1._canonical_shard_jsons(folder) == calibrate_x1._canonical_shard_jsons(folder)
    (folder / "shard-01-of-2.json").write_text("{}", encoding="utf-8")
    errors = []
    for module in (calibrate_k1, calibrate_x1):
        with pytest.raises(CalibrationError) as caught:
            module._canonical_shard_jsons(folder)
        errors.append(str(caught.value))
    assert errors[0] == errors[1]


def test_85_timing_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a panel was built")

    for name in ("panel_x1", "panel_c1m", "panel_xs2"):
        monkeypatch.setattr(calibrate_k1, name, boom)
    for bad in (0, -1, True, 2.0):
        with pytest.raises(CalibrationError, match="--panels"):
            calibrate_k1.timing_lines(bad)  # type: ignore[arg-type]
    calls: list[tuple[str, Any, int, int, int, int]] = []
    clock = [0.0]

    def fake(label: str, result: Any, cost: float) -> Any:
        def call(purpose: Any, k: int, s: int, p: int, draws: int) -> Any:
            calls.append((label, purpose, k, s, p, draws))
            clock[0] += cost
            return result

        return call

    # a fake clock: a panel of x1 costs 3.6 s, of c1m 7.2 s and of xs2 1.8 s, so every projection is known
    monkeypatch.setattr(calibrate_k1, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    monkeypatch.setattr(calibrate_k1, "_peak_memory_mb", lambda: 123.4)
    monkeypatch.setattr(calibrate_k1, "panel_x1", fake("x1", None, 3.6))
    monkeypatch.setattr(calibrate_k1, "panel_c1m", fake("c1m", None, 7.2))
    monkeypatch.setattr(calibrate_k1, "panel_xs2", fake("xs2", None, 1.8))
    lines = calibrate_k1.timing_lines(2)
    expected_seconds = ["3.60 s per panel"] * 6 + ["7.20 s per panel"] * 4 + ["1.80 s per panel"] * 4
    assert [line.rsplit(": ", 1)[1] for line in lines[1:15]] == expected_seconds
    assert lines[15:] == [
        "peak memory: 123 MB in this process",
        "projected core-hours of the registered design: 48.0 core-hours",
        "projected core-hours of the trial: 8.0 core-hours",
        "projected hours of the registered design on 6 processes: 8.0 hours",
    ]
    assert len(lines) == 19
    assert lines[0] == (
        "timing on the timing seed shared by the three parts (the panels of one index are the same draws in each part, "
        "which changes no second), panels per kind and shape: 2"
    )
    expected = [
        f"{part} {kind} {shape}"
        for part, block in (("x1", "x1"), ("c1m", "c1m-A"), ("xs2", "xs2"))
        for kind in calibrate_k1.BLOCK_OF[block].kinds
        for shape in SHAPES
    ]
    assert len(expected) == 14
    for line, name in zip(lines[1:15], expected, strict=True):
        assert re.fullmatch(re.escape(name) + r": \d+\.\d\d s per panel", line), line
    assert re.fullmatch(r"peak memory: \d+ MB in this process", lines[15])
    assert re.fullmatch(r"projected core-hours of the registered design: \d+\.\d core-hours", lines[16])
    assert re.fullmatch(r"projected core-hours of the trial: \d+\.\d core-hours", lines[17])
    assert calibrate_k1.TIMING_PROCESSES == 6
    assert re.fullmatch(r"projected hours of the registered design on 6 processes: \d+\.\d hours", lines[18])
    suffixes = (" s per panel", " MB", " core-hours", " hours", " processes")
    for line in lines[1:]:
        for match in re.finditer(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", line):
            assert line[match.end() :].startswith(suffixes), line
    for match in re.finditer(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", lines[0]):
        assert match.end() == len(lines[0])
    assert len(calls) == (6 + 4 + 4) * 2
    assert {call[1].value for call in calls} == {"timing"}
    assert {call[5] for call in calls} == {calibrate_k1.REGISTERED_DRAWS}
    assert [call[0] for call in calls[:2]] == ["x1", "x1"] and [call[4] for call in calls[:2]] == [0, 1]
    assert sorted({call[0] for call in calls}) == ["c1m", "x1", "xs2"]
