"""Tests of the arguments, the attempts file and the ten refusals of `horizon/zf1/run_study.py` (Part D2b, lock draft
16, rule 12 and the brief's sections 2 and 3). A refusal exits 2, writes its start line and its `end` line, writes
nothing else, prints one stderr line that names the stage and the error class, and (for refusals 1 to 6) opens no data
file. Refusal 7 hashes the day files of the archive, as `check_anchor` does, so the data-file spy stops at refusal 6."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import data, lock, run_study
from tests.test_horizon_zf1_c_support import small
from tests.test_horizon_zf1_d2b_support import (
    ATTEMPTS,
    RESULT,
    World,
    copy_archive,
    forbid_data_files,
    invoke,
    make_world,
    mark_line,
    priced_archive,
    start_line,
    write_attempts,
)

EDIT = Callable[[World, pytest.MonkeyPatch], dict[str, Any]]


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return make_world(tmp_path / "world", monkeypatch)


def assert_refused(
    world: World, capsys: pytest.CaptureFixture[str], stage: str, error: str = "StudyStop", **overrides: Any
) -> str:
    """Exit 2, nothing on stdout, one stderr line with the stage and the class, a start line and an end line, and the
    result file of the output folder as it was before the call (absent, or the bytes a scenario placed there)."""
    result = world.output / RESULT
    before = result.read_bytes() if result.exists() else None
    code, out, err = invoke(world, capsys, **overrides)
    assert code == 2
    assert out == ""
    assert err.startswith(f"horizon-zf1 run: stage={stage} error={error}")
    assert err.count("\n") == 1
    assert world.kinds()[-2:] == ["start", "end"]
    end = world.end()
    assert (end["stage"], end["exit"], end["error"]) == (stage, 2, error)
    assert (result.read_bytes() if result.exists() else None) == before
    return err


# ---------------------------------------------------------------- refusals 1 to 6: no data file is opened


def r1_other_output(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "OUTPUT_PATH", str(world.root / "elsewhere"))
    return {}


def r1_no_output(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "OUTPUT_PATH", None)
    return {}


def r2_none(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "REGISTERED_LEGS", None)
    return {}


def r2_empty(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "REGISTERED_LEGS", ())
    return {}


def r2_both_registered_and_struck(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "STRUCK_LEGS", {"M": "C4"})
    return {}


def r3_unfilled(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "S_REF", None)
    return {}


def r3_placeholder(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "__doc__", "a text with a placeholder [still to fill]")
    return {}


def r3_hold(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "VIEW_T_HOLDS_US", (1, 2))
    return {}


def r3_month_form(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "EXCLUDED_MONTHS", ("2026-13",))
    return {}


def r3_span_not_monday(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "SPAN_FIRST", dt.date(2026, 6, 16))
    return {}


def r4_git_above(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(run_study, "_git_above", lambda folder: True)
    return {}


def r4_bad_head(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setenv("HORIZON_GIT_HEAD", "xyz")
    return {}


def r4_upper_case_head(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setenv("HORIZON_GIT_HEAD", "A" * 40)
    return {}


def r4_no_head(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.delenv("HORIZON_GIT_HEAD")
    return {}


def r4_not_clean(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setenv("HORIZON_TREE_CLEAN", "0")
    return {}


def r5_result_in_output(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    (world.output / RESULT).write_text("{}\n")
    return {}


def r5_result_in_records(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    (world.records / RESULT).write_text("{}\n")
    return {}


def r5_mark_in_output(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    write_attempts(world, start_line(), mark_line())
    return {}


def r5_mark_in_records(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    (world.records / ATTEMPTS).write_text(json.dumps(start_line()) + "\n" + json.dumps(mark_line()) + "\n")
    return {}


def r5_unreadable_records_attempts(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    (world.records / ATTEMPTS).write_text("not json\n")
    return {}


def r5_mismatch_record(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    (world.records / run_study.MISMATCH_NAME).write_text("{}\n")
    return {}


def r6_other_archive(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(lock, "ARCHIVE_PATH", str(world.root / "other"))
    return {}


def r6_anchor_elsewhere(world: World, patch: pytest.MonkeyPatch) -> dict[str, Any]:
    elsewhere = world.root / "anchor_copy.json"
    shutil.copyfile(world.anchor_path, elsewhere)
    return {"anchor": elsewhere}


SCENARIOS_1_TO_6: dict[str, tuple[str, EDIT]] = {
    "1 other output": ("output", r1_other_output),
    "1 no output path": ("output", r1_no_output),
    "2 none": ("legs", r2_none),
    "2 empty": ("legs", r2_empty),
    "2 registered and struck": ("legs", r2_both_registered_and_struck),
    "3 unfilled": ("brackets", r3_unfilled),
    "3 placeholder": ("brackets", r3_placeholder),
    "3 hold": ("brackets", r3_hold),
    "3 month form": ("brackets", r3_month_form),
    "3 span not a monday": ("brackets", r3_span_not_monday),
    "4 git above": ("tree", r4_git_above),
    "4 bad head": ("tree", r4_bad_head),
    "4 upper case head": ("tree", r4_upper_case_head),
    "4 no head": ("tree", r4_no_head),
    "4 tree not clean": ("tree", r4_not_clean),
    "5 result in output": ("first run", r5_result_in_output),
    "5 result in records": ("first run", r5_result_in_records),
    "5 mark in output": ("first run", r5_mark_in_output),
    "5 mark in records": ("first run", r5_mark_in_records),
    "5 unreadable records attempts": ("first run", r5_unreadable_records_attempts),
    "5 mismatch record": ("first run", r5_mismatch_record),
    "6 other archive": ("archive", r6_other_archive),
    "6 anchor elsewhere": ("archive", r6_anchor_elsewhere),
}


@pytest.mark.parametrize("name", sorted(SCENARIOS_1_TO_6))
def test_refusals_1_to_6_write_a_start_and_an_end_line_and_open_no_data_file(
    name: str, world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stage, edit = SCENARIOS_1_TO_6[name]
    overrides = edit(world, monkeypatch)
    touched = forbid_data_files(monkeypatch, world.archive)
    err = assert_refused(world, capsys, stage, **overrides)
    assert touched == []
    assert str(world.archive) not in err


def test_the_refusals_come_in_the_order_of_the_brief(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # refusal 1 and refusal 2 both apply: the first is the one reported
    monkeypatch.setattr(lock, "OUTPUT_PATH", None)
    monkeypatch.setattr(lock, "REGISTERED_LEGS", None)
    assert_refused(world, capsys, "output")


# ---------------------------------------------------------------- the attempts file


def test_a_first_attempt_creates_the_file_and_writes_the_start_line_first(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lock, "REGISTERED_LEGS", None)
    assert not world.attempts_path.exists()
    assert_refused(world, capsys, "legs")
    first, end = world.attempts()
    assert first["kind"] == "start" and first["study"] == "horizon-zf1"
    assert first["utc"].endswith("Z") and len(first["utc"]) == len("2026-12-20T00:00:00Z")
    assert set(end) == {"kind", "utc", "exit", "stage", "error"}


def test_an_attempts_file_is_opened_without_following_a_link(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    target = world.root / "target.txt"
    target.write_text("keep\n")
    os.symlink(target, world.attempts_path)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=output error=StudyStop\n"
    assert target.read_text() == "keep\n"


def test_a_missing_output_folder_exits_2_and_writes_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = invoke(world, capsys, output=world.root / "nowhere")
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=output error=StudyStop\n"
    assert not (world.root / "nowhere").exists()
    assert world.attempts() == []


def test_an_argument_error_exits_2_and_writes_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    code = run_study.main(["--output", str(world.output)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "required" in captured.err
    assert not world.attempts_path.exists()
    assert run_study.main([]) == 2
    capsys.readouterr()


def test_a_second_invocation_while_the_first_holds_the_lock_exits_2_and_writes_nothing(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    fd = os.open(world.attempts_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, out, err = invoke(world, capsys)
    finally:
        os.close(fd)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.attempts_path.read_bytes() == b""


def test_a_torn_last_line_refuses_the_run_with_no_start_line(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    torn = b'{"kind": "start", "utc": "2026-12-20T00:00:00Z", "study": "horizon-zf1"}\n{"kind": "sta'
    world.attempts_path.write_bytes(torn)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.attempts_path.read_bytes() == torn


def test_an_oserror_of_the_second_open_is_the_torn_line_refusal(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_open = os.open
    seen: list[int] = []

    def fail_on_read_only(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if (flags & os.O_ACCMODE) == os.O_RDONLY and str(path).endswith(ATTEMPTS):
            seen.append(flags)
            raise OSError("second open")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", fail_on_read_only)
    code, out, err = invoke(world, capsys)
    assert seen and (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.attempts_path.read_bytes() == b""


def test_an_oserror_of_fstat_is_the_torn_line_refusal(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(fd: int) -> Any:
        raise OSError("fstat")

    monkeypatch.setattr(os, "fstat", failing)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.attempts_path.read_bytes() == b""


def test_a_second_descriptor_that_names_another_file_is_the_same_refusal(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = os.fstat
    calls = {"n": 0}

    class Other:
        st_dev = 1
        st_ino = 2
        st_size = 0

    def fstat(fd: int) -> Any:
        calls["n"] += 1
        return real(fd) if calls["n"] == 1 else Other()

    monkeypatch.setattr(os, "fstat", fstat)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.attempts_path.read_bytes() == b""


def test_every_line_of_the_attempts_file_is_fsynced(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    synced: list[int] = []
    real = os.fsync

    def counting(fd: int) -> None:
        synced.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", counting)
    monkeypatch.setattr(lock, "REGISTERED_LEGS", None)
    assert_refused(world, capsys, "legs")
    assert len(synced) == 2  # the start line and the end line


# ---------------------------------------------------------------- refusals 7 to 10


def test_a_missing_anchor_is_a_dataerror_of_the_first_step_of_refusal_7(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.anchor_path.unlink()
    assert_refused(world, capsys, "anchor", "DataError")


def test_an_anchor_that_check_anchor_refuses_is_refusal_7(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.anchor["study_id"] = "another-study"
    world.write_anchor()
    err = assert_refused(world, capsys, "anchor", "AnchorError")
    assert "another-study" not in err


def test_a_day_file_that_is_missing_or_changed_is_refused_by_the_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = copy_archive(priced_archive(small()))
    world = make_world(tmp_path / "w", monkeypatch, archive=archive)
    path = archive / "date=2026-06-20" / "trades.parquet"
    original = path.read_bytes()
    path.unlink()
    err = assert_refused(world, capsys, "anchor", "AnchorError")
    assert "file=date=2026-06-20/trades.parquet" in err
    path.write_bytes(original[: len(original) // 2])
    assert_refused(world, capsys, "anchor", "AnchorError")
    assert world.kinds() == ["start", "end", "start", "end"]


def test_a_second_archive_root_that_holds_no_day_file_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    other = world.root / "other_archive"
    other.mkdir()
    monkeypatch.setattr(lock, "ARCHIVE_PATH", str(other))
    assert_refused(world, capsys, "anchor", "AnchorError", archive_root=other)


def test_the_anchor_hash_taken_twice_must_agree(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = data.sha256_file
    seen: list[str] = []

    def second_differs(path: Any) -> str:
        value = real(path)
        if Path(path) == world.anchor_path:
            seen.append(value)
            if len(seen) == 2:
                return "0" * 64
        return value

    monkeypatch.setattr(data, "sha256_file", second_differs)
    assert_refused(world, capsys, "anchor")
    assert len(seen) == 2


@pytest.mark.parametrize("field_name", ["density_record_sha256", "spread_record_sha256", "markets_sha256"])
def test_a_record_that_differs_from_the_second_read_of_the_anchor_is_refusal_8(
    field_name: str, world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = lock.load_anchor
    calls = {"n": 0}

    def second_differs(path: Any) -> dict[str, Any]:
        loaded = real(path)
        calls["n"] += 1
        if calls["n"] == 2:
            loaded[field_name] = "0" * 64
        return loaded

    monkeypatch.setattr(lock, "load_anchor", second_differs)
    assert_refused(world, capsys, "anchor")
    assert calls["n"] == 2


def test_a_density_record_that_is_not_a_stage_b_envelope_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def break_envelope(envelope: dict[str, Any]) -> None:
        envelope["check"] = "another check"

    world = make_world(tmp_path / "w", monkeypatch, density_edit=break_envelope)
    assert_refused(world, capsys, "anchor")


def test_sets_that_differ_from_the_fee_sets_of_the_lock_are_refusal_9(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": {"P": ["21"]}, "taker": {"P": ["20"]}})
    assert_refused(world, capsys, "sets")


def test_fee_sets_that_parse_sets_refuses_are_refusal_9(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lock, "FEE_SETS", {"maker": 1})
    assert_refused(world, capsys, "sets", "DataError")


def test_a_parameter_of_the_density_record_that_differs_from_the_lock_is_refusal_10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def other_hold(envelope: dict[str, Any]) -> None:
        envelope["result"]["parameters"]["d_z_us"] += 1

    world = make_world(tmp_path / "w", monkeypatch, density_edit=other_hold)
    assert_refused(world, capsys, "parameters")


def test_a_parameter_that_the_record_does_not_hold_is_refusal_10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def drop(envelope: dict[str, Any]) -> None:
        del envelope["result"]["parameters"]["event_rule"]

    world = make_world(tmp_path / "w", monkeypatch, density_edit=drop)
    assert_refused(world, capsys, "parameters")


def test_the_three_ignored_parameters_may_differ_and_every_refusal_then_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def other_digests(envelope: dict[str, Any]) -> None:
        for name in ("package_digest", "sets_sha256", "spread_record_sha256"):
            envelope["result"]["parameters"][name] = "f" * 64

    world = make_world(tmp_path / "w", monkeypatch, density_edit=other_digests)
    reached: list[str] = []

    def study(args: Any, state: Any, frozen: Any) -> int:
        reached.append(state.stage)
        return 7

    monkeypatch.setattr(run_study, "_study", study)
    code, out, err = invoke(world, capsys)
    assert (code, out, err) == (7, "", "")
    assert reached == ["parameters"]
    assert world.kinds() == ["start"]
