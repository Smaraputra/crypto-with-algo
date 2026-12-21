"""Full runs of `horizon/zf1/run_study.py` (Part D2b) on the print-pattern fixtures of `test_horizon_zf1_c_support` with
a random-walk price per print (`test_horizon_zf1_d2b_support`): the result record, the mark, the attempts file, the
printed lines, the registered and struck legs, the number of priced passes, the excluded months and the leak checks.

Each distinct run is made once per process (`@cache`) and read by several tests. The passes go through the memo of the
support module, so the first call of each distinct input runs the real pass. The dense run is marked slow and prints
its wall time (run `pytest -s -m slow`)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import time
from functools import cache
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from horizon.zf1 import density, fields, lock, report, run_study, skeleton
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT
from tests.test_horizon_zf1_c_support import dense, small
from tests.test_horizon_zf1_d2b_support import (
    ATTEMPTS,
    RESULT,
    World,
    install_memo,
    invoke_quiet,
    make_world,
    priced_archive,
    scratch,
    sha_of,
)


@dataclasses.dataclass
class Outcome:
    world: World
    code: int
    out: str
    err: str
    result: bytes | None
    attempts: str
    records_before: list[str]
    records_after: list[str]
    seconds: float

    @property
    def record(self) -> dict[str, Any]:
        assert self.result is not None
        parsed: dict[str, Any] = json.loads(self.result)
        return parsed


def execute(prefix: str, *, spec_passes: int = 1, **world_kwargs: Any) -> Outcome:
    root = scratch(prefix)
    with pytest.MonkeyPatch.context() as patch:
        install_memo(patch)
        world = make_world(root / "w", patch, **world_kwargs)
        patch.setattr(run_study, "SPEC_PASSES", spec_passes)
        before = sorted(os.listdir(world.records))
        started = time.perf_counter()
        code, out, err = invoke_quiet(world)
        seconds = time.perf_counter() - started
        target = world.output / RESULT
        return Outcome(
            world=world,
            code=code,
            out=out,
            err=err,
            result=target.read_bytes() if target.exists() else None,
            attempts=world.attempts_path.read_text("utf-8") if world.attempts_path.exists() else "",
            records_before=before,
            records_after=sorted(os.listdir(world.records)),
            seconds=seconds,
        )


@cache
def small_run() -> Outcome:
    return execute("zf1-d2b-run-")


@cache
def two_pass_run() -> Outcome:
    return execute("zf1-d2b-run2-", spec_passes=2)


@cache
def three_pass_run() -> Outcome:
    return execute("zf1-d2b-run3-", spec_passes=3)


@cache
def leg_m_run() -> Outcome:
    return execute("zf1-d2b-runm-", registered=("M",), struck={"T": "C8"})


@cache
def excluded_run() -> Outcome:
    return execute("zf1-d2b-runx-", excluded=("2026-04",))


def kept_week_count(leg: str) -> int:
    table = density.build_share_table(small().real, non_crypto={})
    return int(table["legs"][leg]["kept_week_count"])


# ---------------------------------------------------------------- the full run on the small fixture


def test_a_full_run_exits_0_and_prints_the_path_the_hash_and_the_caveats() -> None:
    outcome = small_run()
    assert outcome.code == 0 and outcome.err == ""
    assert outcome.result is not None
    lines = outcome.out.splitlines()
    path, sha = lines[0].split("\t")
    assert path == str(outcome.world.output / RESULT)
    assert sha == sha_of(outcome.result)
    assert lines[1:] == list(report.CAVEATS)


def test_the_attempts_file_holds_a_start_a_mark_and_a_written_line_and_the_mark_names_the_file() -> None:
    outcome = small_run()
    records = [json.loads(line) for line in outcome.attempts.splitlines()]
    assert [r["kind"] for r in records] == ["start", "mark", "written"]
    assert outcome.result is not None
    assert records[1]["sha256"] == sha_of(outcome.result)
    assert all(r["utc"].endswith("Z") for r in records)
    assert run_study.result_problems(outcome.world.output) == ()
    assert run_study.attempt_summary(outcome.world.output) == {"attempts": 1, "killed": 0, "ended": 0, "marks": 1}


def test_the_run_writes_nothing_into_the_records_folder() -> None:
    outcome = small_run()
    assert outcome.records_before == outcome.records_after
    assert sorted(os.listdir(outcome.world.output)) == [ATTEMPTS, RESULT]


def test_the_result_record_holds_the_items_of_the_text() -> None:
    outcome = small_run()
    record = outcome.record
    assert record["study"] == lock.STUDY_ID == "horizon-zf1"
    assert record["lock_digest"] == outcome.world.anchor["signature"]["digest"]
    assert record["git_head"] == "a" * 40 and record["git_head_source"] == "attested by environment"
    assert "not verified" in record["git_head_note"]
    assert record["anchor_sha256"] == sha_of(outcome.world.anchor_path.read_bytes())
    assert record["registered_legs"] == ["M", "T"] and record["struck_legs"] == {}
    assert record["excluded_months"] == []
    assert set(record["recovery"]) == {"RECOVERY_M", "RECOVERY_T", "RECOVERY_M_BES", "RECOVERY_T_BES"}
    assert record["S_ref"] == outcome.world.spread_content["S_ref"]
    assert record["SHARE"] == outcome.world.spread_content["SHARE"]
    assert record["LINE"] == lock.LINE
    for leg in ("M", "T"):
        block = record["legs"][leg]
        assert set(block) == {"estimate", "harm", "clauses", "recovery_applied", "verdict"}
        assert block["estimate"]["n"] == kept_week_count(leg)
        assert block["harm"]["h_over_s_ref"] == pytest.approx(block["harm"]["h"] / record["S_ref"])
        assert block["harm"]["h_lo_over_s_ref"] == pytest.approx(block["harm"]["h_lo"] / record["S_ref"])
        assert block["harm"]["h_hi_over_s_ref"] == pytest.approx(block["harm"]["h_hi"] / record["S_ref"])
        assert set(block["clauses"]) == {"x", "y", "z", "failed"}
        assert block["verdict"]["outcome"] in {"PASS", "FAIL", "CANNOT BE DECIDED"}
        assert "series" not in block
    assert set(record["clipped"]) == {"M", "T"} and set(record["outside_eligible"]) == {"M", "T"}
    assert set(record["jumps"]) == {"count", "list"}


def test_a_fraction_of_clause_y_is_written_as_n_over_d_beside_its_float() -> None:
    record = small_run().record
    figures = record["legs"]["M"]["clauses"]["y"]["figure"]
    assert figures is None or all(f is None or (set(f) == {"n/d", "float"} and "/" in f["n/d"]) for f in figures)


def test_the_skeleton_counts_are_those_of_the_frozen_density_record() -> None:
    assert small_run().record["skeleton_counts"] == small().real["skeleton_counts"]


def test_the_reported_views_hold_the_keys_of_the_record_of_part_d2a() -> None:
    reported = small_run().record["reported"]
    assert set(reported) == {"legs", "caveats", "not_registered"}
    assert set(reported["legs"]) == {"M", "T"} and reported["not_registered"] == []
    assert reported["caveats"] == list(report.CAVEATS)
    assert all(isinstance(block, dict) and block for block in reported["legs"].values())


def test_a_thin_view_is_written_n_a_while_the_run_completes() -> None:
    # every amount of the fixture is 0.000111 USD, so the three upper size bands hold no unit
    outcome = small_run()
    assert outcome.code == 0
    assert outcome.result is not None and b'"n/a"' in outcome.result


def test_no_account_id_and_no_price_reaches_a_printed_line_a_log_line_or_the_result() -> None:
    outcome = small_run()
    assert outcome.result is not None
    texts = outcome.out + outcome.err + outcome.attempts + outcome.result.decode("utf-8")
    for account in (ACCOUNT + 1, ACCOUNT + 2):
        assert str(account) not in texts
    table = pq.read_table(priced_archive(small()) / "date=2026-06-15.trades.parquet", columns=["price"])
    for price in table.column("price").to_pylist()[:50]:
        assert str(price) not in texts


def test_a_run_makes_the_same_record_over_one_priced_pass_and_over_three() -> None:
    assert small_run().result is not None
    assert three_pass_run().code == 0
    assert three_pass_run().result == small_run().result


def test_a_run_makes_the_same_record_over_one_priced_pass_and_over_two_the_committed_count() -> None:
    # `run_study.SPEC_PASSES` is 2 since step S16 (lock draft 29, gate 285 note 6): the split of the specs by
    # `specs[i::2]` gives the same result bytes as one pass
    assert run_study.SPEC_PASSES == 2
    assert small_run().result is not None
    assert two_pass_run().code == 0
    assert two_pass_run().result == small_run().result


# ---------------------------------------------------------------- a struck leg, excluded months, the spec list


def test_a_study_with_only_leg_m_registered_judges_no_t_and_writes_nothing_of_it() -> None:
    outcome = leg_m_run()
    assert outcome.code == 0
    record = outcome.record
    assert record["registered_legs"] == ["M"] and record["struck_legs"] == {"T": "C8"}
    assert set(record["legs"]) == {"M"}
    assert set(record["clipped"]) == {"M"} and set(record["outside_eligible"]) == {"M"}
    assert set(record["reported"]["legs"]) == {"M"} and record["reported"]["not_registered"] == ["T"]
    assert record["clipped"]["M"] and all(isinstance(n, int) for n in record["clipped"]["M"].values())


def test_a_run_with_an_excluded_month_gives_the_bracket_to_the_record_and_to_the_views() -> None:
    outcome = excluded_run()
    assert outcome.code == 0
    assert outcome.record["excluded_months"] == ["2026-04"]
    assert outcome.record["reported"]["not_registered"] == []


def test_the_final_spec_list_at_span_first_2025_01_20_holds_18_month_specs_per_leg() -> None:
    codes = {leg: {fields.Z: frozenset(), fields.P: frozenset()} for leg in ("M", "T")}
    specs = report.build_specs(
        registered_legs=("M", "T"),
        d_z_us=300_000,
        d_p_by_fee=(("200", 150_000),),
        span_first=dt.date(2025, 1, 20),
        excluded_codes=codes,
    )
    for leg in ("M", "T"):
        assert sum(1 for spec in specs if spec.name.startswith(f"{leg}.month.")) == 18


def test_run_study_gives_build_specs_the_values_of_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_memo(monkeypatch)
    world = make_world(tmp_path / "w", monkeypatch)
    seen: list[dict[str, Any]] = []
    real = report.build_specs

    def spy(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(report, "build_specs", spy)
    code = run_study.main(world.argv())
    capsys.readouterr()
    assert code == 0 and len(seen) == 2
    for kwargs in seen:
        assert kwargs["span_first"] == lock.SPAN_FIRST
        assert kwargs["d_z_us"] == lock.D_Z
        assert kwargs["d_p_by_fee"] == skeleton.d_p_pairs(lock.D_P)
        assert tuple(kwargs["registered_legs"]) == lock.REGISTERED_LEGS
    assert all(codes == frozenset() for codes in seen[0]["excluded_codes"]["M"].values())


# ---------------------------------------------------------------- the dense fixture, 13 judged weeks


@pytest.mark.slow
def test_the_dense_run_judges_both_legs_over_13_weeks_and_reports_its_wall_time() -> None:
    outcome = execute("zf1-d2b-dense-", pattern=dense())
    print(f"dense run: {outcome.seconds:.1f} s wall time, result {len(outcome.result or b'')} bytes")
    assert outcome.code == 0
    record = outcome.record
    for leg in ("M", "T"):
        assert record["legs"][leg]["estimate"]["n"] == 13
        assert record["legs"][leg]["clauses"]["x"]["held"] is True
    assert run_study.result_problems(outcome.world.output) == ()
