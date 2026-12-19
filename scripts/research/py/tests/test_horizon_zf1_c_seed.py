"""Tests of the seed runs and of the record of Part C (`dryrun.run_seed`, `priced_pass`, `check_pattern`,
`eligible_difference`, `build_result`), tests 13 to 17 of the brief. All in-process: the producer and the consumer are
called directly, and the walks that a test does not need are replaced (`monkeypatch` on `dryrun` and `accumulate`).

The small and the dense print-pattern fixtures are those of `test_horizon_zf1_c_support` (their sizes are stated in
that module). The dense test carries `@pytest.mark.slow`: it runs six planted seeds and a null seed over 94 day files.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, density, dryrun, estimate, lock, run_pattern
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_a1_skeleton_support import TYPES, make_config
from tests.test_horizon_zf1_a2_support import COUNTS, assert_native, make_parameters, make_tally
from tests.test_horizon_zf1_c_support import (
    DENSE_NULL_SEEDS,
    DENSE_PLANT_M,
    DENSE_PLANT_T,
    HAND_DAYS,
    PRINTS_PER_FILE,
    SMALL_NULL_SEEDS,
    SMALL_PLANT_M,
    SMALL_PLANT_T,
    dense,
    density_eligible,
    leg_figures,
    make_part,
    small,
    small_parts,
    small_tasks,
    stub_pass_result,
    tasks_of,
)

PRODUCER = "zf1-dryrun-producer"
FAIL = estimate.OUTCOME_FAIL


def stub_task(tmp_path: Path) -> dryrun.SeedTask:
    """A task that no walk will read: the archive is not opened, the tally is a hand-made one."""
    tally = make_tally([{"week": 20_000, "market": 1, "judged": 10, "covered": 9}])
    return dryrun.SeedTask(
        archive_root=tmp_path,
        types=dict(TYPES),
        symbols={1: "BTC", 2: "ETH"},
        days=tuple(HAND_DAYS),
        config=make_config(tmp_path),
        brackets={},
        package_digest="p" * 64,
        markets_sha256="m" * 64,
        registered_legs=("M", "T"),
        shared=dryrun.SharedPass(tally=tally, counts=dict(COUNTS)),
        real_eligible=frozenset(),
        seed=1,
        setting="N",
        plant=None,
    )


def no_producer_left() -> None:
    assert [t for t in threading.enumerate() if t.name == PRODUCER] == []


def empty_file() -> accumulate.FilePrices:
    return accumulate.FilePrices(
        market=np.zeros(0, dtype=np.int64),
        id=np.zeros(0, dtype=np.int64),
        value=np.zeros(0, dtype=np.float64),
        value_null=np.zeros(0, dtype=bool),
        amount=np.zeros(0, dtype=np.float64),
        amount_null=np.zeros(0, dtype=bool),
    )


def fake_pass(result: Any = None, *, ask: bool = False) -> Any:
    """A replacement of `accumulate.run_pass`: it asks the source for the first day when `ask`, else returns
    `result`."""

    def run_pass(archive_root: Any, types: Any, days: Any, config: Any, *, eligible: Any, source: Any) -> Any:
        if ask:
            return source(days[0])
        return result

    return run_pass


def good_producer(task: dryrun.SeedTask, plants: Any, feed: Any) -> None:
    feed.digest, feed.min_price, feed.counts = "d" * 64, 5.0, dict(COUNTS)
    feed.put(dryrun._EndItem())


# ---------------------------------------------------------------- 13: the checks that tie a seed to the shared pass


def test_a_priced_pass_whose_tally_and_counts_equal_the_shared_ones_returns_the_producers_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)
    monkeypatch.setattr(dryrun, "_produce", good_producer)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(task.shared.tally, COUNTS)))
    out = dryrun.priced_pass(task, {}, None)
    assert out.digest == "d" * 64 and out.min_price == 5.0
    no_producer_left()


def test_a_priced_pass_whose_tally_differs_from_the_shared_one_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)
    altered = dataclasses.replace(task.shared.tally, judged_prints=task.shared.tally.judged_prints + 1)
    monkeypatch.setattr(dryrun, "_produce", good_producer)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(altered, COUNTS)))
    with pytest.raises(DataError, match="^tally differs$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_counts_that_differ_from_the_shared_ones_raise_for_the_pass_and_for_the_producer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)
    monkeypatch.setattr(dryrun, "_produce", good_producer)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(task.shared.tally, {"files_read": 2})))
    with pytest.raises(DataError, match="^counts differ$"):
        dryrun.priced_pass(task, {}, None)

    def other_counts(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        feed.digest, feed.min_price, feed.counts = "d" * 64, 5.0, {"files_read": 3}
        feed.put(dryrun._EndItem())

    monkeypatch.setattr(dryrun, "_produce", other_counts)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(task.shared.tally, COUNTS)))
    with pytest.raises(DataError, match="^counts differ$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_a_seed_whose_two_generations_differ_raises_generation_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)
    record = {"S_ref": 10.0, "market_weeks": []}
    monkeypatch.setattr(dryrun, "spread_pass", lambda task_, plants: dryrun._SpreadPass(record, "a" * 64, 1.0))
    monkeypatch.setattr(
        dryrun,
        "priced_pass",
        lambda task_, eligible, plants: dryrun.PricedPass(None, "b" * 64, 1.0),  # type: ignore[arg-type]
    )
    with pytest.raises(DataError, match="^generation differs$"):
        dryrun.run_seed(task)


def test_every_seed_builds_its_density_from_the_shared_tally_and_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    # Test 13's first sentence (gate 188 finding 9): the density of a seed is built on the tally of the shared pass.
    task = small_tasks()[0]
    seen: list[bool] = []
    real = density.build_density

    def wrapper(tally: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(tally is task.shared.tally and kwargs.get("counts") is task.shared.counts)
        return real(tally, *args, **kwargs)

    monkeypatch.setattr(density, "build_density", wrapper)
    dryrun.run_seed(task)
    assert seen == [True]


def test_the_pattern_check_accepts_its_own_tally_and_names_every_changed_entry(tmp_path: Path) -> None:
    tally = make_tally(
        [
            {"week": 20_000, "market": 1, "judged": 10, "covered": 9},
            {"week": 20_000, "market": 2, "judged": 5, "covered": 5},
        ]
    )
    shared = dryrun.SharedPass(tally=tally, counts=dict(COUNTS))
    record = density.build_density(
        tally, {}, perp_symbols={1: "BTC", 2: "ETH"}, parameters=make_parameters(), counts=dict(COUNTS)
    )
    dryrun.check_pattern(shared, record)
    changes = {
        "judged_prints": lambda r: r["entries"][0].__setitem__("judged_prints", 11),
        "covered": lambda r: r["entries"][1].__setitem__("covered", 4),
        "market": lambda r: r["entries"][0].__setitem__("market_id", 9),
        "week": lambda r: r["entries"][0].__setitem__("week_start", "2000-01-03"),
        "cells": lambda r: r["entries"][0]["legs"]["M"].__setitem__("cells", 1),
        "weight": lambda r: r["entries"][0]["legs"]["T"].__setitem__("W", 0.5),
        "units": lambda r: r["entries"][0]["legs"]["M"]["units_by_class"].__setitem__("Z", 1),
        "defined": lambda r: r["entries"][0]["legs"]["M"].__setitem__("n_def_z", 1),
        "undefined": lambda r: r["entries"][1]["legs"]["T"].__setitem__("n_undef_p", 1),
        "a leg": lambda r: r["entries"][0]["legs"].pop("T"),
        "a field": lambda r: r["entries"][0].pop("judged_prints"),
        "an entry": lambda r: r["entries"].pop(),
    }
    for change in changes.values():
        bad = copy.deepcopy(record)
        change(bad)
        with pytest.raises(DataError, match="^pattern differs from the density record$"):
            dryrun.check_pattern(shared, bad)
    with pytest.raises(DataError, match="^pattern differs from the density record$"):
        dryrun.check_pattern(shared, {})


# ---------------------------------------------------------------- 15: the producer and the consumer


def test_a_producer_that_is_out_of_step_stops_the_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = stub_task(tmp_path)

    def wrong_day(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        feed.put(dryrun._FileItem(day=dt.date(2000, 1, 1), prices=empty_file()))

    def end_first(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        feed.put(dryrun._EndItem())

    monkeypatch.setattr(accumulate, "run_pass", fake_pass(ask=True))
    for producer in (wrong_day, end_first):
        monkeypatch.setattr(dryrun, "_produce", producer)
        with pytest.raises(DataError, match="^generation out of step$"):
            dryrun.priced_pass(task, {}, None)
        no_producer_left()


def test_a_file_more_than_the_pass_asked_for_is_out_of_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = stub_task(tmp_path)

    def extra(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        feed.put(dryrun._FileItem(day=HAND_DAYS[0], prices=empty_file()))
        feed.put(dryrun._EndItem())

    monkeypatch.setattr(dryrun, "_produce", extra)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(task.shared.tally, COUNTS)))
    with pytest.raises(DataError, match="^generation out of step$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_a_failure_the_producer_reports_after_a_clean_pass_stops_the_seed_and_names_its_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gate 189 finding 2 (a): the pass ends without asking for a file, and the item after it is a `_FailItem`, which
    # must not read as "out of step".
    task = stub_task(tmp_path)

    def failing(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        feed.put(dryrun._FailItem("DataError"))

    monkeypatch.setattr(dryrun, "_produce", failing)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(stub_pass_result(task.shared.tally, COUNTS)))
    with pytest.raises(DataError, match="^generation stopped: DataError$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_an_error_of_the_producer_stops_the_seed_and_names_its_class_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)

    class Broken:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("a value of the data 9000000000001")

    monkeypatch.setattr(dryrun, "Generator", Broken)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(ask=True))
    with pytest.raises(DataError, match="^generation stopped: RuntimeError$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_a_producer_that_dies_without_enqueuing_is_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = stub_task(tmp_path)

    def silent(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        return None

    monkeypatch.setattr(dryrun, "_produce", silent)
    monkeypatch.setattr(accumulate, "run_pass", fake_pass(ask=True))
    with pytest.raises(DataError, match="^generation stopped$"):
        dryrun.priced_pass(task, {}, None)
    no_producer_left()


def test_a_consumer_error_of_any_kind_stops_the_producer_and_leaves_no_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = stub_task(tmp_path)

    class Boom(BaseException):
        pass

    def endless(task_: dryrun.SeedTask, plants: Any, feed: Any) -> None:
        try:
            while True:
                feed.put(dryrun._EndItem())
        except dryrun._Stopped:
            return

    def run_pass(*args: Any, **kwargs: Any) -> Any:
        raise Boom

    before = set(threading.enumerate())
    monkeypatch.setattr(dryrun, "_produce", endless)
    monkeypatch.setattr(accumulate, "run_pass", run_pass)
    with pytest.raises(Boom):
        dryrun.priced_pass(task, {}, None)
    assert set(threading.enumerate()) <= before
    no_producer_left()


# ---------------------------------------------------------------- 16: the eligible difference


def test_the_eligible_difference_is_counted_both_ways() -> None:
    dry = {(1, 5), (2, 5), (3, 6)}
    real = {(1, 5), (2, 5), (4, 6), (5, 6)}
    assert dryrun.eligible_difference(dry, real) == (1, 2)
    assert dryrun.eligible_difference(real, dry) == (2, 1)
    assert dryrun.eligible_difference(dry, dry) == (0, 0)
    assert dryrun.eligible_difference(set(), real) == (0, 4)


# ---------------------------------------------------------------- the four seeds of the small fixture


def test_the_four_seeds_of_the_small_fixture_have_the_recorded_shape() -> None:
    parts = small_parts()
    assert [(p["seed"], p["setting"], p["plant"]) for p in parts] == [
        (1, "N", None),
        (27, "W", None),
        (21, "N", "M"),
        (24, "N", "T"),
    ]
    real = density_eligible(small())
    assert len(real) > 0
    for part in parts:
        assert_native(part)
        json.dumps(part, allow_nan=False)
        # the dry run reads the same pattern as the real record, so the eligible sets are equal
        assert (part["eligible_count"], part["dry_only"], part["real_only"]) == (len(real), 0, 0)
        assert set(part["legs"]) == {"M", "T"}
        for leg in ("M", "T"):
            figures = part["legs"][leg]
            assert figures["n"] == 2  # two kept weeks, so clause (x) of rule 9 fails on 12
            assert figures["clause_x"] == 2 and figures["clause_x_held"] is False
            assert figures["lo"] <= figures["theta"] <= figures["hi"]
            assert figures["excludes_zero"] == (figures["lo"] > 0 or figures["hi"] < 0)
            assert set(figures["clipped"]) == {"Z", "P"}
    assert [("bes" in p) for p in parts] == [False, False, True, True]
    for part in parts[2:]:
        assert part["bes"]["n"] == 2 and isinstance(part["bes"]["h"], float)


def test_the_spread_summary_of_a_null_seed_is_near_twice_the_half_spread() -> None:
    for part in small_parts()[:2]:
        spread = part["spread"]
        assert spread["market_weeks_measured"] == 6 and spread["market_weeks_measured_judged"] == 4
        assert spread["S_ref"] > 0
        assert len(spread["ratios"]) == 4
        assert spread["ratio_p05"] <= spread["ratio_median"] <= spread["ratio_p95"]
        assert 0.9 < spread["ratio_median"] < 1.1
        assert spread["min_price"]["spread"] > 0 and spread["min_price"]["priced"] > 0
        assert "unplanted_S_ref" not in spread


def test_a_planted_seed_records_the_unplanted_spread_it_took_its_size_from() -> None:
    for task, part in zip(small_tasks()[2:], small_parts()[2:], strict=True):
        unplanted = dryrun.spread_pass(task, None)
        spread = part["spread"]
        assert spread["unplanted_S_ref"] == float(unplanted.record["S_ref"])
        assert spread["star_ratio_median"] is not None and spread["star_ratio_median"] > 0
        assert set(spread["min_price"]) == {"spread", "spread_unplanted", "priced"}


def test_the_star_ratio_runs_over_every_market_week_measured_in_both_records_and_the_ratios_over_judged_weeks(
    tmp_path: Path,
) -> None:
    # Gate 189 finding 2 (c). Two measured market-weeks, the second of a week that is not judged. The star ratios are
    # 0.9 / 0.45 = 2 and 1.5 / 0.375 = 4, so their median is 3 when both rows count and 2 when only the judged one does.
    task = stub_task(tmp_path)

    def row(market: int, star: float, judged: bool) -> dict[str, Any]:
        return {
            "market_id": market,
            "week_start": "2025-01-20",
            "S_kv": 0.6,
            "S_star_kv": star,
            "judged_week": judged,
            "minutes": 10,
        }

    planted = dryrun._SpreadPass({"S_ref": 1.0, "market_weeks": [row(1, 0.9, True), row(2, 1.5, False)]}, "a" * 64, 1.0)
    unplanted = dryrun._SpreadPass(
        {"S_ref": 1.0, "market_weeks": [row(1, 0.45, True), row(2, 0.375, False)]}, "b" * 64, 1.0
    )
    summary = dryrun._spread_summary(task, planted, unplanted)
    assert summary["market_weeks_measured"] == 2 and summary["market_weeks_measured_judged"] == 1
    assert len(summary["ratios"]) == 1
    assert summary["ratio_reason"] is None
    assert summary["star_ratio_median"] == pytest.approx(3.0)
    assert summary["star_ratio_reason"] is None
    # on the small fixture of the support module the ratios of the judged weeks and the star ratio both exist
    for part in small_parts():
        assert part["spread"]["ratio_reason"] is None


def test_the_small_fixture_has_the_size_the_support_module_states() -> None:
    fixture = small()
    assert len(fixture.days) == 17 and fixture.days[0] == dt.date(2026, 6, 14)
    assert fixture.prints == 17 * PRINTS_PER_FILE == 1_239_300


def test_a_planted_seed_of_a_leg_that_is_not_registered_is_not_run(tmp_path: Path) -> None:
    task = dataclasses.replace(stub_task(tmp_path), registered_legs=("M",), plant="T", seed=24)
    assert dryrun.run_seed(task) == {"seed": 24, "not_run": "leg not registered"}


# ---------------------------------------------------------------- 14: the dense test


@pytest.mark.slow
def test_dense_fixture_the_planted_legs_read_fail_with_a_factor_above_half_and_a_null_seed_does_not() -> None:
    fixture = dense()
    tasks = tasks_of("dense", DENSE_NULL_SEEDS, DENSE_PLANT_M, DENSE_PLANT_T)
    outcomes = run_pattern.run_pool(tasks, 3)
    parts = [part for part, _seconds in outcomes]
    by_seed = {part["seed"]: part for part in parts}
    for seed in DENSE_PLANT_M:
        assert by_seed[seed]["legs"]["M"]["verdict"] == FAIL, seed
    for seed in DENSE_PLANT_T:
        assert by_seed[seed]["legs"]["T"]["verdict"] == FAIL, seed
    assert all(by_seed[1]["legs"][leg]["verdict"] != FAIL for leg in ("M", "T"))
    result = dryrun.build_result(
        parts,
        null_seeds=DENSE_NULL_SEEDS,
        plant_m_seeds=DENSE_PLANT_M,
        plant_t_seeds=DENSE_PLANT_T,
        brackets=fixture.brackets,
        package_digest="p" * 64,
    )
    for leg in ("M", "T"):
        assert result["planted"][leg]["passed"] is True
        assert result["planted"][leg]["factor"] > lock.RECOVERY_MIN
        assert result["planted"][leg]["below_min"] is False
    assert result["null"]["M"]["N"]["passed"] is True and result["null"]["T"]["N"]["passed"] is True


# ---------------------------------------------------------------- 17: the record and its item 8 texts

TEXT_NULL = "null runs did not pass: the lock is not registered as written, the cause goes to the owner"
TEXT_RECOVERY = (
    "recovery factor below 0.5: the leg is CANNOT BE DECIDED by clause (z), the owner is told before signing"
)
TEXT_PLANTED = (
    "planted runs did not pass with a factor of 0.5 or more: the lock is not registered as written, the cause goes to "
    "the owner"
)
TEXT_PASSED = "null runs passed and planted runs passed"
NULL_SEEDS = {"N": (1, 2, 3), "W": (27,)}


def seed_parts(
    *,
    excluding: tuple[bool, bool, bool, bool] = (False, False, False, False),
    legs: tuple[str, ...] = ("M", "T"),
    planted_verdict: str = FAIL,
    planted_h: float = 0.17,
    bes_h: float = 0.17,
) -> list[dict[str, Any]]:
    parts = [
        make_part(
            seed,
            setting,
            None,
            legs={leg: leg_figures(excludes_zero=flag, sd=1.0 + seed) for leg in legs},
            ratios=(1.0, 1.5),
        )
        for (seed, setting), flag in zip(((1, "N"), (2, "N"), (3, "N"), (27, "W")), excluding, strict=True)
    ]
    for leg, seed in (("M", 21), ("T", 24)):
        if leg not in legs:
            parts.append({"seed": seed, "not_run": "leg not registered"})
            continue
        figures = {
            name: leg_figures(verdict=planted_verdict, h=planted_h) if name == leg else leg_figures() for name in legs
        }
        parts.append(make_part(seed, "N", leg, legs=figures, bes_h=bes_h))
    return parts


def result_of(parts: list[dict[str, Any]]) -> dict[str, Any]:
    return dryrun.build_result(
        parts,
        null_seeds=NULL_SEEDS,
        plant_m_seeds=(21,),
        plant_t_seeds=(24,),
        brackets={"SPAN_FIRST": "2026-06-15"},
        package_digest="p" * 64,
    )


def test_item_8_is_decided_in_the_order_of_the_brief_and_each_text_is_exact() -> None:
    # 1. the null runs did not pass: three of the three N seeds exclude zero, and at most 2 may
    assert lock.NULL_MAX_EXCLUDING == {"N": 2, "W": 1}
    failing = result_of(seed_parts(excluding=(True, True, True, False), planted_h=0.05))
    assert failing["item_8"] == {"M": TEXT_NULL, "T": TEXT_NULL}  # even with a factor below 0.5: the null comes first
    assert failing["null"]["M"]["N"]["excluding_zero"] == 3 and failing["null"]["M"]["N"]["passed"] is False
    assert failing["null"]["M"]["W"]["passed"] is True and failing["null"]["M"]["passed"] is False
    # a FAIL among the null seeds fails them too
    parts = seed_parts()
    parts[0]["legs"]["M"]["verdict"] = FAIL
    assert result_of(parts)["item_8"]["M"] == TEXT_NULL and result_of(parts)["item_8"]["T"] == TEXT_PASSED
    # 2. the nulls pass (the limits are 2 and 1) and the factor is 0.05 / 0.20 = 0.25
    low = result_of(
        seed_parts(excluding=(True, True, False, True), planted_h=0.05, planted_verdict="CANNOT BE DECIDED")
    )
    assert low["item_8"] == {"M": TEXT_RECOVERY, "T": TEXT_RECOVERY}
    assert low["planted"]["M"]["factor"] == pytest.approx(0.25) and low["planted"]["M"]["below_min"] is True
    assert low["planted"]["M"]["line_over_factor"] == pytest.approx(lock.LINE / 0.25)
    # the factor of BTC, ETH and SOL alone is reported and decides nothing (clause (z) reads the pooled factor)
    bes = result_of(seed_parts(bes_h=0.05))
    assert bes["planted"]["M"]["below_min"] is False and bes["planted"]["M"]["below_min_bes"] is True
    assert bes["item_8"] == {"M": TEXT_PASSED, "T": TEXT_PASSED}
    # 3. the factor is 0.85 but the planted seed does not read FAIL
    undecided = result_of(seed_parts(planted_verdict="CANNOT BE DECIDED"))
    assert undecided["item_8"] == {"M": TEXT_PLANTED, "T": TEXT_PLANTED}
    assert undecided["planted"]["M"]["passed"] is False
    # 4. everything passes
    good = result_of(seed_parts())
    assert good["item_8"] == {"M": TEXT_PASSED, "T": TEXT_PASSED}
    assert good["planted"]["M"]["passed"] is True and good["planted"]["M"]["below_min"] is False
    assert good["planted"]["M"]["factor"] == pytest.approx(0.85)
    assert good["planted"]["M"]["line_over_factor"] == pytest.approx(lock.LINE / 0.85)
    assert good["planted"]["M"]["factor_bes"] == pytest.approx(0.85)


def test_a_factor_that_is_not_positive_has_no_line_over_factor_and_an_n_a_h_has_no_factor() -> None:
    zero = result_of(seed_parts(planted_h=0.0))
    assert zero["planted"]["M"]["factor"] == 0.0 and zero["planted"]["M"]["line_over_factor"] is None
    unknown = result_of(seed_parts(bes_h=None))  # type: ignore[arg-type]
    assert unknown["planted"]["M"]["factor_bes"] is None and unknown["planted"]["M"]["below_min_bes"] is None
    assert unknown["item_8"]["M"] == TEXT_PASSED


def test_an_unregistered_leg_gets_no_text_and_the_record_is_plain_json() -> None:
    result = result_of(seed_parts(legs=("M",)))
    assert set(result["item_8"]) == {"M"} and set(result["null"]) == {"M"} and set(result["planted"]) == {"M"}
    assert result["item_8"]["M"] == TEXT_PASSED
    assert [p.get("not_run") for p in result["seeds"] if "not_run" in p] == ["leg not registered"]
    both = result_of(seed_parts())
    json.dumps(both, allow_nan=False)
    assert_native(both)
    assert both["seed_lists"] == {
        "null": {"N": [1, 2, 3], "W": [27]},
        "plant_m": [21],
        "plant_t": [24],
    }
    assert both["brackets"] == {"SPAN_FIRST": "2026-06-15"} and both["package_digest"] == "p" * 64
    # the seeds are the parts in the order given
    assert [p["seed"] for p in both["seeds"]] == [1, 2, 3, 27, 21, 24]


def test_the_null_sd_and_the_spread_distance_are_pooled_per_setting() -> None:
    result = result_of(seed_parts())
    block = result["null"]["M"]["N"]
    assert block["seeds"] == [1, 2, 3] and block["sd"] == [2.0, 3.0, 4.0] and block["sd_mean"] == 3.0
    assert result["null"]["M"]["W"]["sd"] == [28.0]
    assert result["spread_distance"]["N"] == {"count": 6, "median": 1.25, "p05": 1.0, "p95": 1.5}
    assert result["spread_distance"]["W"]["count"] == 2
    # a setting with no seed in the parts is an empty block that does not pass
    thin = dryrun.build_result(
        seed_parts()[:3],
        null_seeds=NULL_SEEDS,
        plant_m_seeds=(21,),
        plant_t_seeds=(24,),
        brackets={},
        package_digest="p",
    )
    assert thin["null"]["M"]["W"]["passed"] is False and thin["spread_distance"]["W"]["count"] == 0


def test_the_small_fixture_defines_the_seed_lists_the_tests_use() -> None:
    assert (SMALL_NULL_SEEDS, SMALL_PLANT_M, SMALL_PLANT_T) == ({"N": (1,), "W": (27,)}, (21,), (24,))
