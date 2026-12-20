"""Tests of the command `pattern` (`run.py` and `run_pattern.py`), tests 18 to 23 of the brief.

The three runs of the command (`--workers 1 --amendment 0 --repeat 0`, `--workers 2 --amendment 2 --repeat 0` and
`--workers 1 --amendment 0 --repeat 1`) are made once per module on the small print-pattern fixture, with the
brackets and the seed lists of `lock` replaced by `monkeypatch` in the parent (never by an edit of `lock.py`) and the
seed lists cut to one N null, one W null, one M plant and one T plant. The refusals are tested without a pass: a walk
would fail the test, since each refusal comes before any archive file is opened."""

from __future__ import annotations

import contextlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from horizon.zf1 import checks, data, density, dryrun, lock, run, run_pattern, skeleton
from tests.test_horizon_zf1_a1_skeleton_config import spy_read_day
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, assert_no_account_id, micros
from tests.test_horizon_zf1_a1b_support import D1, D2, fill
from tests.test_horizon_zf1_a2_support import argv_of, assert_path_and_hash_only, run_cli, write_json
from tests.test_horizon_zf1_c_support import (
    SMALL_NULL_SEEDS,
    SMALL_PLANT_M,
    SMALL_PLANT_T,
    Pattern,
    apply_brackets,
    run_hand,
    small,
    small_parts,
    small_tasks,
    write_hand,
)

RETURN_FREE_COLUMNS = [
    "id",
    "market_id",
    "trade_type",
    "is_maker_ask",
    "ask_account_id",
    "bid_account_id",
    "ask_id",
    "bid_id",
    "transaction_time",
    "maker_fee",
    "taker_fee",
]


def records_folder_of(out: Path) -> Path:
    """The empty folder that `pattern_argv` passes as `--records` when none is given: a sibling of `--out`, so no
    listing of `--out` holds it."""
    return out.parent / f"{out.name}-records"


def pattern_argv(
    fixture: Pattern,
    out: Path,
    *,
    workers: str = "1",
    amendment: str = "0",
    repeat: str = "0",
    record: Path | None = None,
    sha: str | None = None,
    records: Path | None = None,
) -> list[str]:
    if records is None:
        records = records_folder_of(out)
        records.mkdir(exist_ok=True)
    options = {
        "--archive-root": str(fixture.archive),
        "--markets": str(fixture.markets),
        "--density-record": str(record or fixture.real_path),
        "--density-record-sha256": sha or fixture.real_sha,
        "--out": str(out),
        "--workers": workers,
        "--amendment": amendment,
        "--repeat": repeat,
        "--records": str(records),
    }
    return argv_of("pattern", options)


def patch_seeds(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(lock, "NULL_SEEDS", dict(SMALL_NULL_SEEDS))
    patch.setattr(lock, "PLANT_M_SEEDS", SMALL_PLANT_M)
    patch.setattr(lock, "PLANT_T_SEEDS", SMALL_PLANT_T)


def invoke(argv: list[str]) -> tuple[int, str, str]:
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        code = run.main(argv)
    return code, out.getvalue(), err.getvalue()


@dataclass(frozen=True, eq=False)
class Runs:
    brackets: dict[str, Any]
    folder_a: Path
    folder_b: Path
    folder_c: Path
    a: tuple[int, str, str]
    b: tuple[int, str, str]
    c: tuple[int, str, str]


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Runs:
    fixture = small()
    folder_a = tmp_path_factory.mktemp("pattern-a")
    folder_b = tmp_path_factory.mktemp("pattern-b")
    folder_c = tmp_path_factory.mktemp("pattern-c")
    with pytest.MonkeyPatch.context() as patch:
        apply_brackets(patch, fixture.brackets)
        patch_seeds(patch)
        brackets = run_pattern.check_brackets()
        a = invoke(pattern_argv(fixture, folder_a, workers="1", amendment="0", repeat="0"))
        b = invoke(pattern_argv(fixture, folder_b, workers="2", amendment="2", repeat="0"))
        c = invoke(pattern_argv(fixture, folder_c, workers="1", amendment="0", repeat="1"))
    return Runs(brackets, folder_a, folder_b, folder_c, a, b, c)


def envelope_of(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


# ---------------------------------------------------------------- 18: the columns


def test_every_walk_reads_exactly_the_return_free_columns_and_no_price_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = spy_read_day(monkeypatch)
    root = tmp_path / "archive"
    write_hand(root, [fill(D1, 1, micros(D1, 12), None, market=1), fill(D2, 2, micros(D2, 12), None, market=2)])
    result = run_hand(root, tmp_path)
    assert len(result.files) == 4 and len(calls) == 4
    for _day, columns in calls:
        assert columns == RETURN_FREE_COLUMNS == skeleton.read_columns(checks.Columns())
        assert not set(columns) & {"price", "size", "usdc_amount"}
    # data.read_day reads `wanted`: the argument plus the block time, once (brief item 1, gate 188 finding 3).
    assert list(dict.fromkeys([*RETURN_FREE_COLUMNS, data.BLOCK_TIME])) == [*RETURN_FREE_COLUMNS, "timestamp"]


def test_the_parquet_reader_is_asked_for_the_timestamp_alone_or_the_return_free_columns_and_the_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gate 189 finding 1: the assertion above rebuilds the expression of `data.read_day`, so it would still pass if
    # `read_day` asked for another column. This one records what reaches the reader of the Parquet file itself.
    asked: list[list[str]] = []
    real = pq.ParquetFile.read_row_group

    def recording(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> Any:
        asked.append(list(columns))
        return real(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", recording)
    root = tmp_path / "archive"
    write_hand(root, [fill(D1, 1, micros(D1, 12), None, market=1), fill(D2, 2, micros(D2, 12), None, market=2)])
    run_hand(root, tmp_path)
    assert asked
    allowed = ([data.BLOCK_TIME], [*RETURN_FREE_COLUMNS, data.BLOCK_TIME])
    assert [columns for columns in asked if columns not in allowed] == []
    assert allowed[0] in asked and allowed[1] in asked


def test_a_planted_seed_reads_no_price_column_in_any_of_its_four_walks(monkeypatch: pytest.MonkeyPatch) -> None:
    # The unplanted and planted spread walks, the producer thread's walk and the priced pass (gate 188 finding 3).
    task = small_tasks()[2]
    assert task.plant == "M"
    calls = spy_read_day(monkeypatch)
    dryrun.run_seed(task)
    assert len(calls) == 4 * len(task.days)
    for _day, columns in calls:
        assert columns == RETURN_FREE_COLUMNS
        assert not set(columns) & {"price", "size", "usdc_amount"}


def test_the_brackets_of_the_fixture_are_the_brackets_the_command_reads(runs: Runs) -> None:
    assert runs.brackets == small().brackets
    assert runs.brackets["REGISTERED_LEGS"] == ["M", "T"]


# ---------------------------------------------------------------- 19: the refusals, one test each


def refused(capsys: pytest.CaptureFixture[str], argv: list[str], text: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def opened(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an archive file was opened")

    monkeypatch.setattr(data, "read_day", opened)
    code, stdout, stderr = run_cli(capsys, argv)
    assert code == 2, stderr
    assert stdout == ""
    assert text in stderr, stderr
    assert stderr.count("\n") == 1  # one line, and it holds no value of the data
    assert str(ACCOUNT) not in stderr


@pytest.mark.parametrize("name", run_pattern.NEEDED_BRACKETS)
def test_a_bracket_that_is_none_is_refused_by_name(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, none=[name])
    patch_seeds(monkeypatch)
    refused(capsys, pattern_argv(fixture, tmp_path), f"the bracket {name} is not filled", monkeypatch)


def test_no_registered_leg_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, REGISTERED_LEGS=())
    refused(capsys, pattern_argv(fixture, tmp_path), "no leg is registered", monkeypatch)


def test_a_density_record_whose_sha256_differs_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    refused(capsys, pattern_argv(fixture, tmp_path, sha="0" * 64), "sha256 differs", monkeypatch)


@pytest.mark.parametrize("field", ["study", "stage", "check"])
def test_a_density_record_of_another_study_stage_or_check_is_refused(
    field: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    envelope = envelope_of(fixture.real_path)
    envelope[field] = "something else"
    record = tmp_path / "other.json"
    sha = write_json(record, envelope)
    refused(
        capsys,
        pattern_argv(fixture, tmp_path, record=record, sha=sha),
        "not a stage B envelope of the check C5",
        monkeypatch,
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("d_z_us", 300_001),
        ("d_p_by_fee", {"200": 1}),
        ("event_rule", "market"),
        ("span_first", "2026-06-22"),
        ("excluded_months", ["2025-02"]),
        ("fee_sets", {}),
        ("clock_column", "timestamp"),
        ("maker_fee_column", "taker_fee"),
        ("first_day", "2026-06-13"),
        ("markets_sha256", "0" * 64),
        ("stale_us", 1),
    ],
)
def test_a_density_record_whose_parameters_differ_is_refused(
    key: str, value: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    envelope = envelope_of(fixture.real_path)
    assert envelope["result"]["parameters"][key] != value
    envelope["result"]["parameters"][key] = value
    record = tmp_path / "other.json"
    sha = write_json(record, envelope)
    refused(
        capsys,
        pattern_argv(fixture, tmp_path, record=record, sha=sha),
        "parameters differ from the dry run's own parameters",
        monkeypatch,
    )


def test_the_three_ignored_parameters_do_not_count() -> None:
    fixture = small()
    envelope = envelope_of(fixture.real_path)
    assert {"package_digest", "sets_sha256", "spread_record_sha256"} == set(density.IGNORED_PARAMETERS)
    for key in ("package_digest", "sets_sha256", "spread_record_sha256"):
        envelope["result"]["parameters"][key] = "f" * 64
    path = fixture.root / "ignored.json"
    sha = write_json(path, envelope)
    record = run_pattern.read_real_record(
        path,
        sha,
        study="horizon-zf1",
        stage=run.STAGE_B,
        check=run.DENSITY_CHECK,
        config=fixture.config,
        days=fixture.days,
        markets_sha256=fixture.markets_sha,
        package_digest="p" * 64,
    )
    assert record["entries"] == fixture.real["entries"]


@pytest.mark.parametrize(("amendment", "name"), [("0", "horizon_zf1_dryrun.json"), ("3", "horizon_zf1_dryrun_a3.json")])
def test_an_existing_record_is_never_overwritten(
    amendment: str, name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    (tmp_path / name).write_text("kept")
    refused(
        capsys,
        pattern_argv(fixture, tmp_path, amendment=amendment),
        "exists already, a record is never overwritten",
        monkeypatch,
    )
    assert (tmp_path / name).read_text() == "kept"
    assert sorted(p.name for p in tmp_path.iterdir()) == [name]


def test_an_out_that_is_not_a_folder_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    refused(capsys, pattern_argv(fixture, tmp_path / "missing"), "--out is not an existing folder", monkeypatch)


@pytest.mark.parametrize("workers", ["0", "7", "-1"])
def test_workers_outside_one_to_six_is_a_usage_error(
    workers: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run.main(pattern_argv(small(), tmp_path, workers=workers))
    assert stopped.value.code == 2
    assert capsys.readouterr().out == ""


def test_every_option_of_the_command_is_required(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    argv = pattern_argv(small(), tmp_path)
    for i in range(1, len(argv), 2):
        shorter = argv[:i] + argv[i + 2 :]
        with pytest.raises(SystemExit) as stopped:
            run.main(shorter)
        assert stopped.value.code == 2
        assert argv[i] in capsys.readouterr().err


# ---------------------------------------------------------------- 20 to 23: the two runs


def test_one_worker_and_two_workers_give_equal_result_bytes_and_both_equal_the_in_process_seeds(runs: Runs) -> None:
    for code, _stdout, stderr in (runs.a, runs.b):
        assert (code, stderr) == (0, "")
    one = envelope_of(runs.folder_a / "horizon_zf1_dryrun.json")
    two = envelope_of(runs.folder_b / "horizon_zf1_dryrun_a2.json")
    assert json.dumps(one["result"], sort_keys=True) == json.dumps(two["result"], sort_keys=True)
    assembled = dryrun.build_result(
        list(small_parts()),
        null_seeds=SMALL_NULL_SEEDS,
        plant_m_seeds=SMALL_PLANT_M,
        plant_t_seeds=SMALL_PLANT_T,
        brackets=runs.brackets,
        package_digest=run.package_digest(),
    )
    assert json.dumps(assembled, sort_keys=True) == json.dumps(one["result"], sort_keys=True)
    assert [p["seed"] for p in one["result"]["seeds"]] == [1, 27, 21, 24]


def test_stdout_is_one_line_the_path_a_tab_and_the_sha256_of_the_file(runs: Runs) -> None:
    for (_code, stdout, _stderr), folder, name in (
        (runs.a, runs.folder_a, "horizon_zf1_dryrun.json"),
        (runs.b, runs.folder_b, "horizon_zf1_dryrun_a2.json"),
    ):
        assert_path_and_hash_only(stdout, folder / name)


def test_no_account_id_reaches_the_record_stdout_or_stderr(runs: Runs) -> None:
    texts = [
        (runs.folder_a / "horizon_zf1_dryrun.json").read_text(),
        (runs.folder_b / "horizon_zf1_dryrun_a2.json").read_text(),
        runs.a[1],
        runs.a[2],
        runs.b[1],
        runs.b[2],
    ]
    for text in texts:
        assert_no_account_id(text)


def test_amendment_2_writes_the_a2_name_and_the_envelope_has_the_stage_the_check_and_a_run_block(runs: Runs) -> None:
    assert sorted(p.name for p in runs.folder_a.iterdir()) == ["horizon_zf1_dryrun.json"]
    assert sorted(p.name for p in runs.folder_b.iterdir()) == ["horizon_zf1_dryrun_a2.json"]
    fixture = small()
    for folder, name, workers, amendment in (
        (runs.folder_a, "horizon_zf1_dryrun.json", 1, 0),
        (runs.folder_b, "horizon_zf1_dryrun_a2.json", 2, 2),
    ):
        envelope = envelope_of(folder / name)
        assert (envelope["study"], envelope["stage"], envelope["check"]) == ("horizon-zf1", "C", "rule 11")
        assert envelope["arguments"] == {
            "archive_root": "archive",
            "markets": "markets.json",
            "density_record": "density.json",
            "density_record_sha256": fixture.real_sha,
            "markets_sha256": fixture.markets_sha,
            "out": folder.name,
            "workers": workers,
            "amendment": amendment,
            "repeat": 0,
            "records": records_folder_of(folder).name,
            "record": name,
        }
        block = envelope["run"]
        assert set(block) == {
            "platform",
            "max_rss_unit",
            "shared_pass_seconds",
            "seed_seconds",
            "max_rss_self",
            "max_rss_children",
            "cgroup_memory_peak",
            "omp_num_threads",
        }
        assert block["max_rss_unit"] in ("KiB", "bytes")
        assert block["shared_pass_seconds"] > 0
        assert sorted(block["seed_seconds"]) == ["1", "21", "24", "27"]
        assert all(seconds > 0 for seconds in block["seed_seconds"].values())
        assert block["max_rss_self"] > 0 and block["max_rss_children"] > 0
        assert block["cgroup_memory_peak"] is None or isinstance(block["cgroup_memory_peak"], int)
        assert block["omp_num_threads"] is None or isinstance(block["omp_num_threads"], str)
        assert "run" not in envelope["result"]


def test_a_record_that_appears_during_the_run_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gate 189 finding 2 (b): every refusal above is caught at the start of the command. The second check of `run.py`
    # runs after the hours of the pass, so the command is wrapped: it runs, then a record appears under the name.
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    patch_seeds(monkeypatch)
    real = run_pattern.command

    def appearing(*args: Any, **kwargs: Any) -> Any:
        outcome = real(*args, **kwargs)
        outcome[0].write_text("kept")
        return outcome

    monkeypatch.setattr(run_pattern, "command", appearing)
    code, stdout, stderr = run_cli(capsys, pattern_argv(fixture, tmp_path, workers="1", amendment="0"))
    assert code == 2, stderr
    assert stdout == ""
    assert "exists already, a record is never overwritten" in stderr, stderr
    assert (tmp_path / "horizon_zf1_dryrun.json").read_text() == "kept"


def test_a_second_run_with_the_same_amendment_refuses_and_leaves_the_record_as_it_was(
    runs: Runs, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    patch_seeds(monkeypatch)
    path = runs.folder_b / "horizon_zf1_dryrun_a2.json"
    before = path.read_bytes()
    refused(
        capsys,
        pattern_argv(fixture, runs.folder_b, workers="1", amendment="2"),
        "exists already, a record is never overwritten",
        monkeypatch,
    )
    assert path.read_bytes() == before


# ---------------------------------------------------------------- Part D1a: the record names, --records, legs, plant


@pytest.mark.parametrize(
    ("amendment", "repeat", "name"),
    [
        (0, 0, "horizon_zf1_dryrun.json"),
        (0, 1, "horizon_zf1_dryrun_r1.json"),
        (0, 12, "horizon_zf1_dryrun_r12.json"),
        (2, 0, "horizon_zf1_dryrun_a2.json"),
    ],
)
def test_record_name_builds_the_three_forms(amendment: int, repeat: int, name: str) -> None:
    assert run_pattern.record_name(amendment, repeat) == name


@pytest.mark.parametrize(
    ("amendment", "repeat", "text"),
    [
        (1, 1, "--amendment and --repeat are not both above 0"),
        (2, 3, "--amendment and --repeat are not both above 0"),
        (-1, 0, "--amendment and --repeat are not below 0"),
        (0, -1, "--amendment and --repeat are not below 0"),
        (-1, -1, "--amendment and --repeat are not below 0"),
    ],
)
def test_record_name_refuses_both_above_zero_and_a_negative_with_a_fixed_text(
    amendment: int, repeat: int, text: str
) -> None:
    with pytest.raises(run_pattern.DataError) as caught:
        run_pattern.record_name(amendment, repeat)
    assert str(caught.value) == text


def test_repeat_1_writes_the_r1_name_and_records_the_repeat_and_the_records_folder(runs: Runs) -> None:
    code, stdout, stderr = runs.c
    assert (code, stderr) == (0, "")
    name = "horizon_zf1_dryrun_r1.json"
    assert sorted(p.name for p in runs.folder_c.iterdir()) == [name]
    assert_path_and_hash_only(stdout, runs.folder_c / name)
    envelope = envelope_of(runs.folder_c / name)
    arguments = envelope["arguments"]
    assert (arguments["amendment"], arguments["repeat"], arguments["record"]) == (0, 1, name)
    assert arguments["records"] == records_folder_of(runs.folder_c).name
    # the name carries no part of the result, and the command writes nothing into `--records`
    plain = envelope_of(runs.folder_a / "horizon_zf1_dryrun.json")
    assert json.dumps(plain["result"], sort_keys=True) == json.dumps(envelope["result"], sort_keys=True)
    for folder in (runs.folder_a, runs.folder_b, runs.folder_c):
        assert list(records_folder_of(folder).iterdir()) == []


@pytest.mark.parametrize(
    ("amendment", "repeat", "name"),
    [
        ("0", "0", "horizon_zf1_dryrun.json"),
        ("0", "2", "horizon_zf1_dryrun_r2.json"),
        ("3", "0", "horizon_zf1_dryrun_a3.json"),
    ],
)
def test_a_record_name_that_exists_in_records_is_refused_with_no_archive_file_opened(
    amendment: str,
    repeat: str,
    name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    records = tmp_path / "records"
    records.mkdir()
    (records / name).write_text("kept")
    out = tmp_path / "out"
    out.mkdir()
    refused(
        capsys,
        pattern_argv(fixture, out, amendment=amendment, repeat=repeat, records=records),
        "exists already in --records, a record is never overwritten",
        monkeypatch,
    )
    assert (records / name).read_text() == "kept"
    assert list(out.iterdir()) == []


def test_a_repeat_record_that_exists_in_out_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    (tmp_path / "horizon_zf1_dryrun_r2.json").write_text("kept")
    refused(
        capsys,
        pattern_argv(fixture, tmp_path, repeat="2"),
        "the dry run record exists already, a record is never overwritten",
        monkeypatch,
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["horizon_zf1_dryrun_r2.json"]


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_a_records_that_is_not_a_folder_is_refused(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    records = tmp_path / "records"
    if kind == "file":
        records.write_text("not a folder")
    out = tmp_path / "out"
    out.mkdir()
    refused(
        capsys,
        pattern_argv(fixture, out, records=records),
        "--records is not an existing folder",
        monkeypatch,
    )


def test_both_an_amendment_and_a_repeat_above_zero_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    refused(
        capsys,
        pattern_argv(fixture, tmp_path, amendment="1", repeat="1"),
        "--amendment and --repeat are not both above 0",
        monkeypatch,
    )


def test_a_repeat_below_zero_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets)
    refused(capsys, pattern_argv(fixture, tmp_path, repeat="-1"), "--repeat is below 0", monkeypatch)


def test_a_disagreement_of_the_legs_is_refused_with_its_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, REGISTERED_LEGS=("M",))
    monkeypatch.setattr(lock, "STRUCK_LEGS", {"M": "C4"})
    refused(
        capsys,
        pattern_argv(fixture, tmp_path),
        "the legs of the lock disagree (leg M is both registered and struck; leg T is neither registered nor struck), "
        "the dry run cannot start",
        monkeypatch,
    )


def test_both_legs_struck_keep_the_text_of_the_empty_registration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, REGISTERED_LEGS=())
    monkeypatch.setattr(lock, "STRUCK_LEGS", {"M": "C4", "T": "C8"})
    refused(capsys, pattern_argv(fixture, tmp_path), "no leg is registered, the dry run cannot start", monkeypatch)


def test_a_struck_leg_that_agrees_with_the_registered_leg_does_not_stop_the_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apply_brackets(monkeypatch, small().brackets, REGISTERED_LEGS=("M",))
    monkeypatch.setattr(lock, "STRUCK_LEGS", {"T": "C8"})
    assert run_pattern.check_brackets()["REGISTERED_LEGS"] == ["M"]


@pytest.mark.parametrize(
    "override",
    [
        {"D_Z": 150_000},  # the plant is not before the zero-fee hold
        {"PLANT_T_LEAD_US": 300_000},  # the same, from the plant's side
        {"PLANT_T_LEAD_US": 150_000},  # the plant is not after the longest premium hold
    ],
)
def test_a_taker_plant_outside_the_holds_is_refused_with_the_plant_text(
    override: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, **override)
    assert "PLANT_T_LEAD_US" in lock.hold_problems()
    refused(
        capsys,
        pattern_argv(fixture, tmp_path),
        "the taker plant is not between the longest premium hold and the zero-fee hold, the dry run cannot start",
        monkeypatch,
    )


@pytest.mark.parametrize("hold_map", [{"200": 140_000}, {"196": 140_000}, {"200": 150_000, "196": 140_000}])
def test_a_hold_map_that_disagrees_with_rule_6_is_refused_with_its_own_text(
    hold_map: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = small()
    apply_brackets(monkeypatch, fixture.brackets, D_P=hold_map)
    assert "D_P" in lock.hold_problems()
    refused(
        capsys,
        pattern_argv(fixture, tmp_path),
        "the hold map D_P disagrees with rule 6 of the lock, the dry run cannot start",
        monkeypatch,
    )


def test_a_view_hold_that_disagrees_does_not_stop_the_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    # the map of the fixture holds 150 ms for "200", while the view of the lock reads the shortest hold of rule 6
    apply_brackets(monkeypatch, small().brackets)
    assert lock.hold_problems() == ("VIEW_T_HOLDS_US",)
    assert run_pattern.check_brackets()["D_P"] == {"200": 150_000}
    monkeypatch.setattr(lock, "VIEW_T_HOLDS_US", (300_000, 150_000))
    assert lock.hold_problems() == ()
