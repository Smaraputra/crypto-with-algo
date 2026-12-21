"""The stops of `horizon/zf1/run_study.py` (Part D2b, rule 9 item 3 and rule 12): a stop before the mark exits 1, writes
an `end` line and no mark, and prints and writes no value of the data. A failure after the mark exits 1 with the stage
word only, is the first real run, and allows no rerun. Also the readers of the attempts file (`result_problems`,
`attempt_summary`), the killed attempt, the one archive root and one `types` mapping, and the exit code of each stage.

STOP TABLE, through `run_study` (the module that raises it, and the test below that shows it):
- a day file missing or changed (lock.check_anchor): the refusal 7 tests of the refusals file (stage anchor).
- a column absent (data.require_columns, prices): `column absent in a day file` and `price column absent` below.
- a required field null (skeleton): `null is_maker_ask`.
- a block time after HARD_LAST (data): `block time after HARD_LAST`.
- a clock six hours from the block time, a duplicate id (skeleton): `clock six hours away`, `duplicate id`.
- a recomputed count differs from the frozen record (run_study): `test_the_recount_stops...`.
- a price at or below zero (accumulate): `price at or below zero`. A price beyond 2**53 (prices): `price beyond 2**53`.
- the spread record's sha256 differs from the anchor: a refusal here (refusals file, stage anchor), a stop in the text.
- S_ref at or below zero (estimate): `test_s_ref_at_or_below_zero...`.
- a value of U_v, theta, r or SE not finite (estimate.NonFiniteStop): `test_a_constant_price_gives_a_non_finite...`.
- a check of the run's own consistency (run_study, accumulate): the tests of pass 2 and of the judge below."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from horizon.zf1 import accumulate, data, density, estimate, fields, lock, prices, report, run_study, skeleton
from tests.test_horizon_zf1_c_support import small
from tests.test_horizon_zf1_d2b_run import small_run
from tests.test_horizon_zf1_d2b_support import (
    ATTEMPTS,
    RESULT,
    Call,
    World,
    all_file_texts,
    changed,
    install_memo,
    invoke,
    make_world,
    mark_line,
    replaced,
    sha_of,
    start_line,
    variant,
    write_attempts,
)

EXPECTED_STAGES = (
    "arguments",
    "output",
    "legs",
    "brackets",
    "tree",
    "first run",
    "archive",
    "anchor",
    "sets",
    "parameters",
    "accounts",
    "pass 1",
    "recount",
    "pass 2",
    "judge",
    "views",
    "render",
    "mark",
    "result write",
)
REFUSAL_WORDS = EXPECTED_STAGES[:10]


@pytest.fixture()
def memo(monkeypatch: pytest.MonkeyPatch) -> list[Call]:
    return install_memo(monkeypatch)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call]) -> World:
    return make_world(tmp_path / "world", monkeypatch)


def stop_line(stage: str, error: str) -> str:
    return (
        rf"horizon-zf1 run: stage={re.escape(stage)} error={error}"
        r"( file=date=\d{4}-\d{2}-\d{2}\.trades\.parquet)?( column=[a-z_]+)?\n"
    )


def assert_stop(world: World, capsys: pytest.CaptureFixture[str], stage: str, error: str, **overrides: Any) -> str:
    """Exit 1, nothing on stdout, one fixed stderr line (the stage, the class and at most a day name and a column name),
    an `end` line, no mark line and no result record."""
    code, out, err = invoke(world, capsys, **overrides)
    assert code == 1 and out == ""
    assert re.fullmatch(stop_line(stage, error), err), err
    assert world.kinds()[-2:] == ["start", "end"] and "mark" not in world.kinds()
    end = world.end()
    assert (end["stage"], end["exit"], end["error"]) == (stage, 1, error)
    assert not (world.output / RESULT).exists()
    return err


def floats_of(value: Any) -> list[float]:
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        return [f for inner in value.values() for f in floats_of(inner)]
    if isinstance(value, list):
        return [f for inner in value for f in floats_of(inner)]
    return []


def computed_values() -> list[str]:
    """The text of every float of a complete record of the same study that is long enough not to occur by chance."""
    record = small_run().record
    return sorted({repr(f) for f in floats_of(record["legs"]) + floats_of(record["reported"]) if len(repr(f)) >= 8})


def assert_no_value(world: World, out: str, err: str) -> None:
    text = out + err + all_file_texts(world.output)
    leaked = [value for value in computed_values() if value in text]
    assert leaked == []


# ---------------------------------------------------------------- the stages and their exit codes


def test_the_stage_words_are_the_fixed_words_of_the_brief() -> None:
    assert run_study.STAGES == EXPECTED_STAGES


def test_the_exit_code_of_each_stage() -> None:
    codes = {stage: run_study.exit_code(stage) for stage in run_study.STAGES}
    assert codes == {stage: 2 if stage in REFUSAL_WORDS else 1 for stage in EXPECTED_STAGES}
    assert run_study.REFUSAL_STAGES == frozenset(REFUSAL_WORDS)


# ---------------------------------------------------------------- the stops of the passes


def test_a_dataerror_of_the_account_pass_names_the_file_and_the_column_and_nothing_else(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*args: Any, **kwargs: Any) -> Any:
        raise data.DataError(
            "date=2026-06-15.trades.parquet: column(s) ['maker_fee'] absent, the file's columns are [123456, 7777]"
        )

    monkeypatch.setattr(skeleton, "collect_accounts", failing)
    err = assert_stop(world, capsys, "accounts", "DataError")
    expected = "horizon-zf1 run: stage=accounts error=DataError file=date=2026-06-15.trades.parquet column=maker_fee\n"
    assert err == expected
    assert "123456" not in err + all_file_texts(world.output)


def test_the_detail_of_a_stop_line_names_a_flat_day_file_and_nothing_else() -> None:
    flat = data.DataError("date=2026-06-15.trades.parquet: missing")
    assert run_study._detail(flat, run_study.ARCHIVE) == " file=date=2026-06-15.trades.parquet"
    fold = data.DataError("date=2026-06-15.parquet: missing")
    assert run_study._detail(fold, run_study.ARCHIVE) == ""
    old_shape = data.DataError("date=2026-06-15/trades.parquet: missing")
    assert run_study._detail(old_shape, run_study.ARCHIVE) == ""


def test_an_error_that_is_not_a_dataerror_prints_its_class_only(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = accumulate.run_pass

    def failing(root: Any, types: Any, days: Any, config: Any, **kwargs: Any) -> Any:
        if kwargs.get("source") is None:
            raise ValueError("a value 777 and date=2026-06-15.trades.parquet column(s) ['price']")
        return real(root, types, days, config, **kwargs)

    monkeypatch.setattr(accumulate, "run_pass", failing)
    err = assert_stop(world, capsys, "pass 1", "ValueError")
    assert err == "horizon-zf1 run: stage=pass 1 error=ValueError\n"
    assert "777" not in all_file_texts(world.output)


def test_the_cause_and_the_context_of_an_error_are_never_read(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*args: Any, **kwargs: Any) -> Any:
        try:
            raise data.DataError("date=2026-06-15.trades.parquet: column(s) ['price'] absent")
        except data.DataError as inner:
            raise ValueError("secret 424242") from inner

    monkeypatch.setattr(skeleton, "collect_accounts", failing)
    err = assert_stop(world, capsys, "accounts", "ValueError")
    assert err == "horizon-zf1 run: stage=accounts error=ValueError\n"


def test_the_recount_stops_when_a_count_of_the_density_rule_differs_from_the_frozen_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    def bump(envelope: dict[str, Any]) -> None:
        envelope["result"]["entries"][0]["judged_prints"] += 1

    world = make_world(tmp_path / "w", monkeypatch, density_edit=bump)
    err = assert_stop(world, capsys, "recount", "StudyStop")
    assert err == "horizon-zf1 run: stage=recount error=StudyStop\n"


def test_an_eligible_market_week_with_no_spread_value_is_a_fixed_stop_not_a_keyerror(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = density.eligible_market_weeks
    extra = (987_654, fields.day_number(dt.date(2026, 6, 1)))
    monkeypatch.setattr(density, "eligible_market_weeks", lambda record: real(record) | {extra})
    assert_stop(world, capsys, "pass 2", "StudyStop")


def test_the_offsets_of_the_final_specs_must_equal_the_provisional_extras(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = report.view_offsets
    calls = {"n": 0}

    def second_differs(specs: Any, *, d_z_us: int, d_p_by_fee: Any) -> Any:
        calls["n"] += 1
        found = real(specs, d_z_us=d_z_us, d_p_by_fee=d_p_by_fee)
        return found if calls["n"] == 1 else ((), ())

    monkeypatch.setattr(report, "view_offsets", second_differs)
    assert_stop(world, capsys, "pass 2", "StudyStop")
    assert calls["n"] == 2


def priced_call(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[int, accumulate.PassResult], accumulate.PassResult]
) -> None:
    """Replace the result of the n-th priced pass (1-based) by `change(n, result)`, on top of the memo."""
    inner = accumulate.run_pass
    seen = {"n": 0}

    def wrapper(root: Any, types: Any, days: Any, config: Any, **kwargs: Any) -> Any:
        result = inner(root, types, days, config, **kwargs)
        if kwargs.get("source") is None:
            return result
        seen["n"] += 1
        return change(seen["n"], result)

    monkeypatch.setattr(accumulate, "run_pass", wrapper)


def test_a_priced_pass_that_is_not_the_whole_study_stops_with_passes_differ(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    priced_call(monkeypatch, lambda n, result: replaced(result, complete=False))
    assert_stop(world, capsys, "pass 2", "StudyStop")


def test_a_priced_pass_whose_counts_differ_from_pass_1_stops(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def other_counts(n: int, result: accumulate.PassResult) -> accumulate.PassResult:
        counts = dataclasses.replace(result.skeleton_counts, files_read=result.skeleton_counts.files_read + 1)
        return replaced(result, skeleton_counts=counts)

    priced_call(monkeypatch, other_counts)
    assert_stop(world, capsys, "pass 2", "StudyStop")


def test_a_later_priced_pass_whose_judged_figures_differ_from_the_first_stops(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_study, "SPEC_PASSES", 2)

    def other_outside(n: int, result: accumulate.PassResult) -> accumulate.PassResult:
        if n == 1:
            return result
        assert result.outside_eligible is not None
        return replaced(result, outside_eligible={leg: n + 1 for leg, n in result.outside_eligible.items()})

    priced_call(monkeypatch, other_outside)
    assert_stop(world, capsys, "pass 2", "StudyStop")


def test_a_view_that_two_priced_passes_both_compute_is_a_stop(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_study, "SPEC_PASSES", 2)
    first: dict[str, Any] = {}

    def repeat_views(n: int, result: accumulate.PassResult) -> accumulate.PassResult:
        if n == 1:
            first["views"] = result.views
            return result
        return replaced(result, views=first["views"])

    priced_call(monkeypatch, repeat_views)
    assert_stop(world, capsys, "pass 2", "StudyStop")


def test_judged_cells_that_differ_from_the_density_record_stop_at_pass_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    def more_cells(envelope: dict[str, Any]) -> None:
        for entry in envelope["result"]["entries"]:
            row = entry["legs"]["M"]
            if entry["eligible"] and row["n_def_z"] + row["n_def_p"] + row["n_undef_z"] + row["n_undef_p"] > 0:
                row["cells"] += 1
                return
        raise AssertionError("the fixture holds no eligible entry with a unit")

    world = make_world(tmp_path / "w", monkeypatch, density_edit=more_cells)
    monkeypatch.setattr(density, "density_problems", lambda frozen, recomputed: ())
    assert_stop(world, capsys, "pass 2", "StudyStop")


# ---------------------------------------------------------------- the stops of the judgement and the views


def test_a_constant_price_gives_a_non_finite_week_value_and_no_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(tmp_path / "w", monkeypatch, priced=False)
    err = assert_stop(world, capsys, "judge", "NonFiniteStop")
    assert err == "horizon-zf1 run: stage=judge error=NonFiniteStop\n"
    # repeatable: a second run is another attempt, not refused
    err = assert_stop(world, capsys, "judge", "NonFiniteStop")
    assert world.kinds() == ["start", "end", "start", "end"]
    assert run_study.attempt_summary(world.output) == {"attempts": 2, "killed": 0, "ended": 2, "marks": 0}
    assert run_study.result_problems(world.output) == ("no mark",)


def test_s_ref_at_or_below_zero_stops_at_the_judge_before_any_statistic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(tmp_path / "w", monkeypatch, s_ref=-1.0)
    assert_stop(world, capsys, "judge", "ValueError")


def test_the_kept_weeks_of_a_leg_must_equal_those_of_the_density_record(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = estimate.judge_leg

    def one_week_short(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        series = dataclasses.replace(result.series, weeks=result.series.weeks[:-1])
        return dataclasses.replace(result, series=series)

    monkeypatch.setattr(estimate, "judge_leg", one_week_short)
    assert_stop(world, capsys, "judge", "StudyStop")


def test_a_failure_of_the_views_prints_and_writes_no_value(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = computed_values()

    def failing(**kwargs: Any) -> Any:
        raise ValueError(f"values {values[0]} {values[-1]}")

    monkeypatch.setattr(report, "build_views", failing)
    err = assert_stop(world, capsys, "views", "ValueError")
    assert err == "horizon-zf1 run: stage=views error=ValueError\n"
    assert_no_value(world, "", err)


def test_a_rendering_failure_is_a_stop_before_the_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = computed_values()

    def failing(record: Any) -> bytes:
        raise ValueError("render " + values[0])

    monkeypatch.setattr(run_study, "_render", failing)
    err = assert_stop(world, capsys, "render", "ValueError")
    assert_no_value(world, "", err)
    assert run_study.result_problems(world.output) == ("no mark",)


def test_a_figure_that_is_not_finite_makes_the_rendering_fail_and_no_mark_is_written(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def with_nan(**kwargs: Any) -> Any:
        return {"legs": {}, "caveats": [], "not_registered": [], "figure": float("nan")}

    monkeypatch.setattr(report, "build_views", with_nan)
    assert_stop(world, capsys, "render", "ValueError")


def test_a_stop_forced_after_every_statistic_exists_leaves_no_value_anywhere(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = computed_values()

    def failing(folder: Path) -> None:
        raise OSError("recheck " + values[0])

    monkeypatch.setattr(run_study, "_recheck", failing)
    err = assert_stop(world, capsys, "mark", "OSError")
    assert_no_value(world, "", err)


# ---------------------------------------------------------------- the re-check before the mark


def plant_after_render(monkeypatch: pytest.MonkeyPatch, plant: Callable[[World], None], world: World) -> None:
    real = run_study._render

    def render(record: Any) -> bytes:
        raw = real(record)
        plant(world)
        return raw

    monkeypatch.setattr(run_study, "_render", render)


def test_a_result_file_that_appears_before_the_mark_stops_the_run_with_no_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plant_after_render(monkeypatch, lambda w: (w.output / RESULT).write_text("{}\n"), world)
    code, out, err = invoke(world, capsys)
    assert code == 1 and out == ""
    assert err == "horizon-zf1 run: stage=mark error=StudyStop\n"
    assert world.kinds() == ["start", "end"]
    assert (world.output / RESULT).read_text() == "{}\n"


def test_a_mark_line_that_appears_before_the_mark_stops_the_run_with_no_second_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def plant(w: World) -> None:
        with open(w.attempts_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(mark_line()) + "\n")

    plant_after_render(monkeypatch, plant, world)
    code, out, err = invoke(world, capsys)
    assert code == 1 and out == ""
    assert err == "horizon-zf1 run: stage=mark error=StudyStop\n"
    assert world.kinds().count("mark") == 1


def test_an_attempts_file_that_read_attempts_refuses_at_the_recheck_is_the_same_stop(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def plant(w: World) -> None:
        with open(w.attempts_path, "a", encoding="utf-8") as handle:
            handle.write("not json\n")

    plant_after_render(monkeypatch, plant, world)
    code, out, err = invoke(world, capsys)
    assert code == 1 and out == ""
    assert err == "horizon-zf1 run: stage=mark error=StudyStop\n"
    assert run_study.result_problems(world.output) == ("attempts file unreadable",)


# ---------------------------------------------------------------- a failure after the mark


def test_a_failure_of_the_result_write_exits_1_with_the_stage_word_only_and_allows_no_rerun(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(target: Path, raw: bytes) -> None:
        raise OSError("disk 9876")

    monkeypatch.setattr(run_study, "_write_once", failing)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (1, "")
    assert err == "horizon-zf1 run: stage=result write\n"
    assert world.kinds() == ["start", "mark"]
    assert run_study.result_problems(world.output) == ("no result",)
    assert "9876" not in all_file_texts(world.output)
    assert run_study.attempt_summary(world.output) == {"attempts": 1, "killed": 0, "ended": 0, "marks": 1}


def test_after_a_failure_after_the_mark_the_next_invocation_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(tmp_path / "w", monkeypatch)
    real = run_study._write_once

    def failing(target: Path, raw: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(run_study, "_write_once", failing)
    assert invoke(world, capsys)[0] == 1
    monkeypatch.setattr(run_study, "_write_once", real)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (2, "")
    assert err == "horizon-zf1 run: stage=first run error=StudyStop\n"
    assert world.kinds() == ["start", "mark", "start", "end"]
    assert not (world.output / RESULT).exists()


def test_a_truncated_result_record_reads_as_no_result_by_its_sha256(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = run_study._write_once
    monkeypatch.setattr(run_study, "_write_once", lambda target, raw: real(target, raw[: len(raw) // 2]))
    code, out, err = invoke(world, capsys)
    assert (code, out) == (1, "")
    assert err == "horizon-zf1 run: stage=result write\n"
    assert (world.output / RESULT).exists()
    assert run_study.result_problems(world.output) == ("no result",)
    assert world.kinds() == ["start", "mark"]


def test_a_failure_of_the_written_line_prints_nothing_and_leaves_the_result(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = run_study._append

    def failing(fd: int, record: Any) -> None:
        if record["kind"] == "written":
            raise OSError("written")
        real(fd, record)

    monkeypatch.setattr(run_study, "_append", failing)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (1, "")
    assert err == "horizon-zf1 run: stage=result write\n"
    assert run_study.result_problems(world.output) == ()
    assert world.kinds() == ["start", "mark"]


def test_a_failure_to_write_the_mark_is_treated_as_a_failure_after_the_mark(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = run_study._append

    def failing(fd: int, record: Any) -> None:
        if record["kind"] == "mark":
            raise OSError("mark")
        real(fd, record)

    monkeypatch.setattr(run_study, "_append", failing)
    code, out, err = invoke(world, capsys)
    assert (code, out) == (1, "")
    assert err == "horizon-zf1 run: stage=mark\n"
    assert world.kinds() == ["start"]
    assert not (world.output / RESULT).exists()


# ---------------------------------------------------------------- the readers of the attempts file


def test_result_problems_gives_each_of_its_words(tmp_path: Path) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    attempts = folder / ATTEMPTS
    assert run_study.result_problems(folder) == ("attempts file unreadable",)  # missing
    attempts.write_text("")
    assert run_study.result_problems(folder) == ("attempts file unreadable",)  # empty
    attempts.write_text(json.dumps(start_line()) + "\n")
    assert run_study.result_problems(folder) == ("no mark",)
    raw = b'{"a": 1}\n'
    sha = sha_of(raw)
    attempts.write_text(json.dumps(start_line()) + "\n" + json.dumps(mark_line(sha)) + "\n")
    assert run_study.result_problems(folder) == ("no result",)
    (folder / RESULT).write_bytes(b'{"a": 2}\n')
    assert run_study.result_problems(folder) == ("no result",)
    (folder / RESULT).write_bytes(raw)
    assert run_study.result_problems(folder) == ()
    attempts.write_text(json.dumps(mark_line(sha)) + "\n" + json.dumps(mark_line(sha)) + "\n")
    assert run_study.result_problems(folder) == ("attempts file unreadable",)
    attempts.write_text(json.dumps({"kind": "mark", "utc": "2026-12-20T00:00:00Z"}) + "\n")
    assert run_study.result_problems(folder) == ("attempts file unreadable",)


def test_attempt_summary_counts_a_killed_attempt(tmp_path: Path) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    lines = [
        start_line(),
        {"kind": "end", "utc": "2026-12-20T00:00:00Z", "exit": 2, "stage": "legs", "error": "StudyStop"},
        start_line(),
        start_line(),
        mark_line(),
        {"kind": "written", "utc": "2026-12-20T00:00:00Z"},
        start_line(),
    ]
    (folder / ATTEMPTS).write_text("".join(json.dumps(line) + "\n" for line in lines))
    assert run_study.attempt_summary(folder) == {"attempts": 4, "killed": 2, "ended": 1, "marks": 1}


def test_a_killed_attempt_is_not_a_first_real_run(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_attempts(world, start_line())
    reached: list[str] = []

    def study(args: Any, state: Any, frozen: Any) -> int:
        reached.append(state.stage)
        return 0

    monkeypatch.setattr(run_study, "_study", study)
    code, out, err = invoke(world, capsys)
    assert code == 0 and reached == ["parameters"]
    assert run_study.attempt_summary(world.output) == {"attempts": 2, "killed": 2, "ended": 0, "marks": 0}


def test_a_refused_invocation_after_a_killed_attempt_counts_both(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_attempts(world, start_line())
    monkeypatch.setattr(lock, "REGISTERED_LEGS", ())
    assert invoke(world, capsys)[0] == 2
    assert run_study.attempt_summary(world.output) == {"attempts": 2, "killed": 1, "ended": 1, "marks": 0}


# ---------------------------------------------------------------- one archive root, one types mapping


def test_one_archive_root_and_one_types_mapping_reach_every_pass_and_the_price_source(
    world: World, memo: list[Call], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}
    real_check = lock.check_anchor
    real_class = prices.ArchivePrices

    def check(anchor: Any, *, archive_root: Any, **kwargs: Any) -> Any:
        seen["check"] = archive_root
        return real_check(anchor, archive_root=archive_root, **kwargs)

    class Spy(real_class):  # type: ignore[valid-type, misc]
        __slots__ = ()

        def __init__(self, checked: Any, archive_root: Any, types: Any) -> None:
            seen["prices"] = (archive_root, types)
            super().__init__(checked, archive_root, types)

    monkeypatch.setattr(lock, "check_anchor", check)
    monkeypatch.setattr(prices, "ArchivePrices", Spy)
    code, out, err = invoke(world, capsys)
    assert code == 0, err
    # pass 1 (no price source), then one priced pass per `SPEC_PASSES` (2 since step S16), each with the price source
    assert run_study.SPEC_PASSES == 2
    assert [call.name for call in memo] == ["collect_accounts", "run_pass"] + ["run_pass"] * run_study.SPEC_PASSES
    root, types = seen["prices"]
    assert root is seen["check"]
    assert all(call.root is root and call.types is types for call in memo)
    assert memo[1].source is None
    assert all(isinstance(call.source, Spy) for call in memo[2:])
    assert len({id(call.source) for call in memo[2:]}) == 1


def test_a_study_with_the_archive_in_another_folder_reads_only_that_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_horizon_zf1_d2b_support import copy_archive, priced_archive

    copy = copy_archive(priced_archive(small()))
    world = make_world(tmp_path / "w", monkeypatch, archive=copy)
    code, out, err = invoke(world, capsys)
    assert code == 0, err
    assert {str(call.root) for call in memo} == {str(copy)}


# ---------------------------------------------------------------- the stops of the lower modules, through run_study

DEFECT_DAY = dt.date(2026, 6, 20)


def drop_column(name: str) -> Callable[[pa.Table], pa.Table]:
    return lambda table: table.drop([name])


def set_value(name: str, row: int, value: Any) -> Callable[[pa.Table], pa.Table]:
    return lambda table: changed(table, name, row, value)


def shift_clock(table: pa.Table) -> pa.Table:
    old = table.column("transaction_time")[10].as_py()
    return changed(table, "transaction_time", 10, old + 7 * 3600 * 10**6)


def repeat_id(table: pa.Table) -> pa.Table:
    return changed(table, "id", 11, table.column("id")[10].as_py())


def late_block_time(table: pa.Table) -> pa.Table:
    return changed(table, "timestamp", 3, int(dt.datetime(2026, 7, 1, tzinfo=dt.UTC).timestamp() * 1000))


DEFECTS: dict[str, tuple[dt.date, Callable[[pa.Table], pa.Table], str]] = {
    "column absent in a day file": (DEFECT_DAY, drop_column("maker_fee"), "accounts"),
    "null is_maker_ask": (DEFECT_DAY, set_value("is_maker_ask", 5, None), "accounts"),
    "clock six hours away": (DEFECT_DAY, shift_clock, "accounts"),
    "duplicate id": (DEFECT_DAY, repeat_id, "accounts"),
    "block time after HARD_LAST": (dt.date(2026, 6, 30), late_block_time, "accounts"),
    "price column absent": (DEFECT_DAY, drop_column("price"), "pass 2"),
    "price at or below zero": (DEFECT_DAY, set_value("price", 10, 0), "pass 2"),
    "price beyond 2**53": (DEFECT_DAY, set_value("price", 10, 2**60), "pass 2"),
}


@pytest.mark.parametrize("name", sorted(DEFECTS))
def test_a_defect_of_a_day_file_is_a_stop_that_names_at_most_a_file_and_a_column(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memo: list[Call], capsys: pytest.CaptureFixture[str]
) -> None:
    day, edit, stage = DEFECTS[name]
    world = make_world(tmp_path / "w", monkeypatch, archive=variant(small(), day, edit))
    err = assert_stop(world, capsys, stage, "DataError")
    assert err.count(" ") <= 8
    if name == "column absent in a day file":
        assert err.endswith("file=date=2026-06-20.trades.parquet column=maker_fee\n")
    if name == "price column absent":
        assert err.endswith("column=price\n")
    assert os.path.getsize(world.attempts_path) < 1000
    assert_no_value(world, "", err)
