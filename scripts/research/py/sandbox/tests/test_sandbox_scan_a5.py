"""Tests for the module selection line of Amendment 5 in `sandbox.scan` (build brief 38).

SANDBOX, exploration, no claim. Three kinds of test. The registry and its check (`check_selection`, `module_count`)
run on the registry of the scan and on copies of its entries. Item 2 runs on hand-picked moments and on seeded
synthetic series, and the module line is compared with values that the test computes from `statistics.NormalDist` and
`math`, not from `r4.stats`. The scan runs end to end on the synthetic M1 run of `test_sandbox_scan.py`, whose
helpers are imported and whose run is rebuilt here, once with its registry entry opted into the module line and once
as a signed study.

Seeds: 38,000 to 38,999 only, each written out as a literal (no seed is ever the result of an arithmetic operation),
and no seed of `sandbox/k1_seeds.py` or `sandbox/ab1_declaration.py`. The map:

    38,001            the six synthetic series of item 2
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import hashlib
import inspect
import json
import math
import re
import shutil
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np
import pytest
import test_sandbox_m1_atlas as m1t
import test_sandbox_scan as base

from r4 import stats as r4_stats
from sandbox import ab1_declaration, scan
from sandbox.studies import m1_atlas

SEVEN = frozenset(
    {
        "m1_atlas",
        "x1_cross_section",
        "t1_time_series",
        "c1m_carry_positioning",
        "xs2_flow_activity",
        "k1_combinations",
        "ab1_absorption_retest",
    }
)
SIGNED_KEYS = [
    "observedSharpe",
    "benchmark",
    "sharpeMinusBenchmark",
    "probability",
    "minProbability",
    "numTrials",
    "days",
    "skewness",
    "kurtosis",
    "lam",
    "varianceOfTrialSharpes",
    "programCount",
    "probabilityAtProgramCount",
    "benchmarkAtProgramCount",
    "programCountNote",
]
MODULE_KEYS = [
    "selection",
    "z",
    "line",
    "moduleCount",
    "moduleLevel",
    "moduleFloor",
    "neighbours",
    "place",
    "radicand",
    "signedNote",
]
TRIALS = 5_954
PROGRAM_COUNT = 4_500
LENGTH = 1_767


def module_of(count: int = 200, neighbours: tuple[str, ...] = (), place: int = 1) -> scan.ModuleLine:
    return scan.ModuleLine(count=count, level=0.05, neighbours=neighbours, place=place)


def series_of_six() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(38_001)
    noise = rng.normal(0.0, 0.01, 600)
    auto = np.empty(600)
    previous = 0.0
    for index in range(600):
        previous = 0.9 * previous + noise[index]
        auto[index] = previous + 0.0005
    return {
        "normal": rng.normal(0.001, 0.02, 600),
        "positive skew": rng.exponential(0.02, 600) - 0.018,
        "negative skew": 0.022 - rng.exponential(0.02, 600),
        "fat tails": rng.standard_t(3, 600) * 0.01 + 0.0005,
        "strong positive autocorrelation": auto,
        "length one": np.array([0.01]),
    }


def same_number(left: Any, right: Any) -> bool:
    if isinstance(left, float) and isinstance(right, float) and math.isnan(left) and math.isnan(right):
        return True
    return bool(left == right)


def assert_same_item(left: scan.Item, right: scan.Item) -> None:
    assert left.outcome == right.outcome and left.note == right.note
    assert list(left.figure) == list(right.figure)
    assert left.as_json() == right.as_json()  # NaN is null in both, every other number is equal


def expected_line(count: int = 200, level: float = 0.05) -> float:
    return NormalDist().inv_cdf(1.0 - level / count)


def expected_z(sharpe: float, length: int, skewness: float, kurtosis: float, lam: float) -> tuple[float, float]:
    radicand = 1.0 - skewness * sharpe + ((kurtosis - 1.0) / 4.0) * sharpe**2
    z = sharpe * math.sqrt(length - 1) / math.sqrt(radicand * lam) if radicand > 0 else math.nan
    return radicand, z


def replaced(name: str, **changes: Any) -> scan.StudySpec:
    """A copy of M1's entry with new fields, under a name, a logged name and record ids of its own. Its cells and
    counts are not meant to be scanned."""
    m1 = scan.STUDIES["m1_atlas"]
    cells = tuple(
        dataclasses.replace(
            cell,
            record_id=f"{name}-{cell.record_id}",
            arm_id=f"{name}-{cell.arm_id}",
            baseline_id=f"{name}-{cell.baseline_id}",
        )
        for cell in m1.cells
    )
    fields = {"name": name, "logged_name": f"sandbox.studies.{name}", "cells": cells, **changes}
    return dataclasses.replace(m1, **fields)


def registry_with(**entries: scan.StudySpec) -> dict[str, scan.StudySpec]:
    registry = dict(scan.STUDIES)
    registry.update(entries)
    return registry


# 1. The seven registered studies


def test_the_seven_registered_studies_run_under_the_signed_line() -> None:
    assert scan.SIGNED_ONLY == SEVEN
    assert SEVEN <= set(scan.STUDIES)
    for name in SEVEN:
        spec = scan.STUDIES[name]
        assert spec.selection == scan.SELECTION_SIGNED == "signed", name
        assert spec.neighbours == () and spec.place is None, name
        assert scan.module_line(spec, scan.STUDIES) is None, name
    scan.check_selection(scan.STUDIES)


def test_the_new_fields_of_a_study_have_signed_defaults_and_come_last() -> None:
    fields = dataclasses.fields(scan.StudySpec)

    # Amendment 6 (A6.6 item 2) added `centered` after the three fields of Amendment 5.
    assert [f.name for f in fields[-4:-1]] == ["selection", "neighbours", "place"]
    assert [f.default for f in fields[-4:-1]] == ["signed", (), None]
    assert [f.name for f in fields[-5:-4]] == ["reader"]
    assert fields[-1].name == "centered" and fields[-1].default is None


# 2. item_2 keeps its figures


def test_item_2_and_item_2_from_moments_take_no_module_argument() -> None:
    assert list(inspect.signature(scan.item_2).parameters) == ["drift_free", "trials", "program_count"]
    assert list(inspect.signature(scan.item_2_from_moments).parameters) == [
        "sharpe",
        "length",
        "skewness",
        "kurtosis",
        "lam",
        "trials",
        "program_count",
    ]


def test_item_2_keeps_its_fifteen_figures_in_order_and_its_short_series() -> None:
    for name, series in series_of_six().items():
        item, order = scan.item_2(series, TRIALS, PROGRAM_COUNT)

        if len(series) < 2:
            assert item.outcome == "fail" and item.figure == {"days": 1} and order is None, name
            assert item.note == "the drift-free series is shorter than 2 days"
        else:
            assert list(item.figure) == SIGNED_KEYS, name
            assert order == item.figure["sharpeMinusBenchmark"], name


# 3. item_2_from_moments


def test_item_2_from_moments_returns_the_item_that_item_2_computes_from_the_printed_moments() -> None:
    for name, series in series_of_six().items():
        if len(series) < 2:
            continue
        direct, direct_order = scan.item_2(series, TRIALS, PROGRAM_COUNT)
        printed = direct.figure
        # The moments that `item_2` hands on are the ones `r4_stats` gives for the series, each in its own place.
        assert printed["days"] == len(series), name
        assert same_number(printed["observedSharpe"], r4_stats.per_period_sharpe(series)), name
        assert same_number(printed["skewness"], r4_stats.sample_skewness(series)), name
        assert same_number(printed["kurtosis"], r4_stats.sample_kurtosis(series)), name
        assert same_number(printed["lam"], r4_stats.long_run_variance_factor(series)), name

        moments, moments_order = scan.item_2_from_moments(
            printed["observedSharpe"],
            printed["days"],
            printed["skewness"],
            printed["kurtosis"],
            printed["lam"],
            TRIALS,
            PROGRAM_COUNT,
        )

        assert_same_item(direct, moments)
        assert same_number(direct_order, moments_order), name


def test_item_2_from_moments_keeps_the_probability_that_is_not_a_number() -> None:
    item, order = scan.item_2_from_moments(2.0, LENGTH, 3.0, 1.0, 1.0, TRIALS, PROGRAM_COUNT)

    assert item.outcome == "fail" and item.note == "the probability is not a number, so the cell does not qualify"
    assert math.isnan(item.figure["probability"]) and math.isfinite(order)


def test_item_2_from_moments_refuses_a_series_under_two_days() -> None:
    with pytest.raises(scan.ScanError, match="at least 2 days"):
        scan.item_2_from_moments(0.1, 1, 0.0, 3.0, 1.0, TRIALS, PROGRAM_COUNT)


# 4. z and the module item


def written_out_z(sharpe: float, length: int, skewness: float, kurtosis: float, lam: float) -> float:
    """z of A5.2 with the radicand written out, `math` alone."""
    radicand = 1 - skewness * sharpe + (kurtosis - 1) / 4 * sharpe**2
    return sharpe * math.sqrt(length - 1) / math.sqrt(radicand * lam)


@pytest.mark.parametrize(
    ("case", "sharpe", "skewness", "kurtosis", "lam"),
    [
        ("normal", 0.06, 0.0, 3.0, 1.0),
        ("positive skew, radicand below 1", 0.085, 1.2, 6.0, 1.0),
        ("negative skew, radicand above 1", 0.085, -1.0, 8.0, 1.0),
        ("lam of 1.5", 0.1, 0.0, 3.0, 1.5),
        ("positive skew and lam of 1.5", 0.09, 0.8, 5.0, 1.5),
    ],
)
def test_module_z_equals_the_value_written_out_for_hand_picked_moments(
    case: str, sharpe: float, skewness: float, kurtosis: float, lam: float
) -> None:
    radicand = 1 - skewness * sharpe + (kurtosis - 1) / 4 * sharpe**2

    z = scan.module_z(sharpe, LENGTH, skewness, kurtosis, lam)

    assert z == pytest.approx(written_out_z(sharpe, LENGTH, skewness, kurtosis, lam), rel=1e-12), case
    if "below 1" in case:
        assert radicand < 1.0
    if "above 1" in case:
        assert radicand > 1.0


@pytest.mark.parametrize(
    ("case", "sharpe", "length", "skewness", "kurtosis", "lam"),
    [
        ("a radicand of zero", 1.0, LENGTH, 1.0, 1.0, 1.0),
        ("a negative radicand", 2.0, LENGTH, 3.0, 1.0, 1.0),
        ("a NaN sharpe", math.nan, LENGTH, 0.0, 3.0, 1.0),
        ("a NaN skewness", 0.1, LENGTH, math.nan, 3.0, 1.0),
        ("a NaN kurtosis", 0.1, LENGTH, 0.0, math.nan, 1.0),
        ("a NaN lam", 0.1, LENGTH, 0.0, 3.0, math.nan),
        ("a lam of zero", 0.1, LENGTH, 0.0, 3.0, 0.0),
        ("a length of 1", 0.1, 1, 0.0, 3.0, 1.0),
    ],
)
def test_module_z_is_nan_when_it_cannot_be_formed(
    case: str, sharpe: float, length: int, skewness: float, kurtosis: float, lam: float
) -> None:
    assert math.isnan(scan.module_z(sharpe, length, skewness, kurtosis, lam)), case


def test_item_2_module_keeps_the_signed_figures_and_adds_the_module_ones() -> None:
    for name, series in series_of_six().items():
        if len(series) < 2:
            continue
        signed, signed_order = scan.item_2(series, TRIALS, PROGRAM_COUNT)
        module = module_of(524, ("ab1_absorption_retest",), 3)

        item, order = scan.item_2_module(series, TRIALS, PROGRAM_COUNT, module)

        figure = item.figure
        assert list(figure) == SIGNED_KEYS + MODULE_KEYS, name
        for key in SIGNED_KEYS:
            assert same_number(figure[key], signed.figure[key]), (name, key)
        assert same_number(order, signed_order), name
        printed = signed.figure
        z = scan.module_z(
            printed["observedSharpe"], printed["days"], printed["skewness"], printed["kurtosis"], printed["lam"]
        )
        assert same_number(figure["z"], z), name
        line = expected_line(524)
        assert figure["line"] == pytest.approx(line, abs=1e-9), name
        if math.isnan(z):
            assert item.outcome == "fail"
        else:
            assert item.outcome == ("pass" if z >= figure["line"] else "fail"), name
        assert figure["radicand"] == pytest.approx(
            1
            - printed["skewness"] * printed["observedSharpe"]
            + (printed["kurtosis"] - 1) / 4 * printed["observedSharpe"] ** 2,
            rel=1e-12,
        )
        assert figure["selection"] == "module" and figure["moduleCount"] == 524 and figure["moduleLevel"] == 0.05
        assert figure["moduleFloor"] == 200 and figure["place"] == 3
        assert figure["neighbours"] == ["ab1_absorption_retest"] and isinstance(figure["neighbours"], list)
        assert figure["signedNote"] == "the deflated Sharpe probability at N does not decide"
        assert figure["minProbability"] == 0.95


def test_item_2_module_does_not_change_the_signed_figure_it_started_from(monkeypatch: pytest.MonkeyPatch) -> None:
    series = series_of_six()["normal"]
    kept: list[tuple[scan.Item, dict[str, Any]]] = []
    real = scan.item_2

    def spy(*args: Any, **kwargs: Any) -> tuple[scan.Item, float | None]:
        result = real(*args, **kwargs)
        kept.append((result[0], copy.deepcopy(result[0].figure)))
        return result

    monkeypatch.setattr(scan, "item_2", spy)

    item, _ = scan.item_2_module(series, TRIALS, PROGRAM_COUNT, module_of())

    assert len(kept) == 1
    signed, before = kept[0]
    assert signed.figure == before and list(signed.figure) == SIGNED_KEYS
    assert item.figure is not signed.figure


def test_item_2_module_returns_a_short_series_as_the_signed_item_does() -> None:
    short = np.array([0.01])

    signed = scan.item_2(short, TRIALS, PROGRAM_COUNT)
    module = scan.item_2_module(short, TRIALS, PROGRAM_COUNT, module_of())

    assert signed[1] is None and module[1] is None
    assert_same_item(signed[0], module[0])


def test_the_outcome_at_the_edge_of_the_line(monkeypatch: pytest.MonkeyPatch) -> None:
    series = series_of_six()["normal"]
    exact = r4_stats.normal_quantile(1.0 - 0.05 / 200)

    monkeypatch.setattr(scan, "module_z", lambda *args: exact)
    at_line, _ = scan.item_2_module(series, TRIALS, PROGRAM_COUNT, module_of())
    monkeypatch.setattr(scan, "module_z", lambda *args: exact - 1e-9)
    under, _ = scan.item_2_module(series, TRIALS, PROGRAM_COUNT, module_of())
    monkeypatch.setattr(scan, "module_z", lambda *args: math.nan)
    nan, _ = scan.item_2_module(series, TRIALS, PROGRAM_COUNT, module_of())

    assert (at_line.outcome, at_line.note) == ("pass", "")
    assert (under.outcome, under.note) == ("fail", "")
    assert (nan.outcome, nan.note) == ("fail", "z is not a number, so the cell does not qualify")
    assert math.isnan(nan.figure["z"]) and nan.as_json()["figure"]["z"] is None


# 5. The height of the line


def test_the_module_count_is_the_floor_or_the_sum_of_the_study_and_its_neighbours() -> None:
    small = dataclasses.replace(scan.STUDIES["k1_combinations"], selection="module", place=1)
    assert small.planned_cells == 53 and scan.module_count(small, scan.STUDIES) == 200
    tiny = dataclasses.replace(small, planned_cells=3)
    assert scan.module_count(tiny, scan.STUDIES) == 200
    near = dataclasses.replace(small, neighbours=("k1_combinations",))
    assert scan.module_count(near, scan.STUDIES) == 200  # 53 + 53 is under the floor
    big = dataclasses.replace(
        scan.STUDIES["xs2_flow_activity"], selection="module", place=2, neighbours=("ab1_absorption_retest",)
    )
    assert big.planned_cells == 329 and scan.STUDIES["ab1_absorption_retest"].planned_cells == 195
    assert scan.module_count(big, scan.STUDIES) == 329 + 195 == 524
    line = scan.module_line(big, scan.STUDIES)
    assert line == scan.ModuleLine(count=524, level=0.05, neighbours=("ab1_absorption_retest",), place=2)


def test_the_module_count_of_a_signed_study_is_refused() -> None:
    with pytest.raises(scan.ScanError, match="m1_atlas.*signed line"):
        scan.module_count(scan.STUDIES["m1_atlas"], scan.STUDIES)


def test_the_module_count_names_a_neighbour_that_is_not_registered() -> None:
    spec = replaced("z9_module", selection="module", place=1, neighbours=("z9_absent",))

    with pytest.raises(scan.ScanError, match="z9_module.*z9_absent"):
        scan.module_count(spec, scan.STUDIES)


def test_the_line_at_a_count_of_200_is_3_4808_and_falls_with_the_level() -> None:
    assert round(expected_line(200, 0.05), 4) == 3.4808
    assert r4_stats.normal_quantile(1.0 - scan.MODULE_LEVEL / 200) == pytest.approx(expected_line(200, 0.05), rel=1e-9)
    assert round(expected_line(200, 0.10), 2) == 3.29


def test_the_constants_of_amendment_5() -> None:
    assert scan.MODULE_LEVEL == 0.05
    assert scan.MODULE_FLOOR == 200
    assert scan.MODULE_CAP == 10
    assert (scan.SELECTION_SIGNED, scan.SELECTION_MODULE) == ("signed", "module")


# 7. check_selection


def _refused(registry: dict[str, scan.StudySpec], name: str, fault: str) -> None:
    with pytest.raises(scan.ScanError, match=re.escape(name)) as raised:
        scan.check_selection(registry)
    assert re.search(fault, str(raised.value)), str(raised.value)
    assert "\n" not in str(raised.value)


@pytest.mark.parametrize("name", sorted(SEVEN))
def test_a_module_line_on_a_registered_study_is_refused_by_name(name: str) -> None:
    spec = dataclasses.replace(scan.STUDIES[name], selection="module", place=1)

    _refused(registry_with(**{name: spec}), name, "SIGNED_ONLY")


def test_a_registered_study_missing_from_the_registry_is_refused() -> None:
    registry = {name: spec for name, spec in scan.STUDIES.items() if name != "k1_combinations"}

    _refused(registry, "k1_combinations", "missing")


def test_a_selection_that_is_neither_value_is_refused() -> None:
    _refused(registry_with(z9_module=replaced("z9_module", selection="other")), "z9_module", "neither")


@pytest.mark.parametrize("place", [0, 11, True, None, 1.0, "1"])
def test_a_place_outside_one_to_ten_or_not_a_whole_number_or_missing_is_refused(place: Any) -> None:
    spec = replaced("z9_module", selection="module", place=place)

    _refused(registry_with(z9_module=spec), "z9_module", "place")


def test_a_place_held_twice_is_refused_naming_the_second_study() -> None:
    first = replaced("z9_first", selection="module", place=4)
    second = replaced("z9_second", selection="module", place=4)

    _refused(registry_with(z9_first=first, z9_second=second), "z9_second", "holds place 4.*z9_first")


@pytest.mark.parametrize(
    ("neighbours", "fault"),
    [
        (("z9_absent",), "not registered"),
        (("z9_module",), "itself"),
        (("m1_atlas", "m1_atlas"), "twice"),
        (("m1_atlas", "ab1_absorption_retest"), "out of order"),
    ],
)
def test_a_module_study_with_a_bad_list_of_neighbours_is_refused(neighbours: tuple[str, ...], fault: str) -> None:
    spec = replaced("z9_module", selection="module", place=5, neighbours=neighbours)

    _refused(registry_with(z9_module=spec), "z9_module", fault)


def test_a_signed_study_with_a_neighbour_or_a_place_is_refused() -> None:
    _refused(registry_with(z9_new=replaced("z9_new", neighbours=("m1_atlas",))), "z9_new", "neighbours")
    _refused(registry_with(z9_new=replaced("z9_new", place=3)), "z9_new", "place")


def test_a_module_study_that_reads_another_entry_under_a_new_name_is_refused() -> None:
    """A closed module cannot be scanned again under the module line by a registry entry with a new name."""
    own = replaced("z9_rescan", selection="module", place=5)
    assert scan.check_selection(registry_with(z9_rescan=own)) is None

    same_runs = dataclasses.replace(own, logged_name=scan.STUDIES["xs2_flow_activity"].logged_name)
    _refused(registry_with(z9_rescan=same_runs), "z9_rescan", "reads the runs of xs2_flow_activity")

    same_cells = dataclasses.replace(own, cells=scan.STUDIES["m1_atlas"].cells)
    _refused(registry_with(z9_rescan=same_cells), "z9_rescan", "charged record id of m1_atlas")

    one_shared = dataclasses.replace(own, cells=(*own.cells[1:], scan.STUDIES["m1_atlas"].cells[0]))
    _refused(registry_with(z9_rescan=one_shared), "z9_rescan", "charged record id of m1_atlas")

    two_modules = replaced("z9_twin", selection="module", place=3, logged_name=own.logged_name)
    _refused(registry_with(z9_rescan=own, z9_twin=two_modules), "z9_", "reads the runs of z9_")


# The text of the functions that hold the signed item 2 after the cut and that decide the module line, at the commit
# of Amendment 5's code: `hashlib.sha256(inspect.getsource(obj).encode()).hexdigest()`. `item_2`, `_judge_cell` and
# `run_scan` are pinned in `test_sandbox_scan_t1.py` and `test_sandbox_scan_k1_registry.py`. An edit that changes a
# digest here touches selection logic and needs the owner.
A5_PINS = {
    "item_2_from_moments": "30a08932089d17fa4bb001543b277800dd6b0bdebd53c91f980f25e789eda672",
    "module_z": "c35c064197643c3bf13646f79ba153abeea68c734b5223652e1c1e25dc43b830",
    "item_2_module": "de1cd2116cf0940c59edd1d7c929f1ccbee87999253261d26f420add90322603",
    "check_selection": "f162d9f58fdcb5500edf3791822e667d2063636102e0814068762ece2936224c",
    "module_count": "e27e4ae3f882110cac08c1364906f61d5502f60fe44784aacbf0f850c4b3d50e",
    "module_line": "0073abe0d105db4f9a644ae83e7651c1cf3663d32842f712740198d764245d22",
}


@pytest.mark.parametrize("name", sorted(A5_PINS))
def test_the_code_of_amendment_5_is_the_text_it_was_at_its_commit(name: str) -> None:
    assert hashlib.sha256(inspect.getsource(getattr(scan, name)).encode()).hexdigest() == A5_PINS[name]


def test_a_later_study_may_opt_in_or_stay_signed_and_the_places_sh1_left_are_open() -> None:
    """SH1 holds place 1 (brief 57e2) and AS1 place 2 (brief 62g), so a later module takes a place from 3 to 10."""
    taken = replaced("z9_taken", selection="module", place=1)
    _refused(registry_with(z9_taken=taken), "z9_taken", "which sh1_short_holds holds already")
    taken_two = replaced("z9_taken_two", selection="module", place=2)
    _refused(registry_with(z9_taken_two=taken_two), "z9_taken_two", "which as1_activity_states holds already")

    first = replaced("z9_first", selection="module", place=3)
    last = replaced("z9_last", selection="module", place=10, neighbours=("ab1_absorption_retest", "k1_combinations"))
    later = replaced("z9_later")

    assert scan.check_selection(registry_with(z9_first=first, z9_last=last, z9_later=later)) is None
    assert scan.module_line(last, registry_with(z9_last=last)) == scan.ModuleLine(
        count=max(200, last.planned_cells + 195 + 53),
        level=0.05,
        neighbours=("ab1_absorption_retest", "k1_combinations"),
        place=10,
    )


# 9. A scan end to end


@pytest.fixture(autouse=True)
def small_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic segments hold a few dozen bars, far under the study's floor: lower the study's floor."""
    monkeypatch.setattr(m1_atlas, "MIN_SEGMENT_BARS", m1t.SMALL_FLOOR)


@pytest.fixture
def few_resamples(monkeypatch: pytest.MonkeyPatch) -> None:
    """Few bootstrap resamples, for the tests that scan a whole run but do not test item 6."""
    monkeypatch.setattr(scan, "RESAMPLES", base.FAST_RESAMPLES)


@pytest.fixture(scope="module")
def m1_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    """One M1 run on the synthetic export of `test_sandbox_m1_atlas`: its output root and its run record."""
    work = tmp_path_factory.mktemp("scan-a5-fixture")
    export = m1t._build_export(work / "export")
    pulls = m1t._build_pulls(work / "pulls")
    record = base._run_m1(work / "run", export, pulls, ["4h", "1d"])
    return work / "run" / "out", record


@pytest.fixture
def others_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Items 1 and 3 to 6 pass for every cell with a series, so that item 2 alone decides. Item 2 is the real one."""

    def force(real: Any) -> Any:
        def wrapper(*args: Any, **kwargs: Any) -> scan.Item:
            return dataclasses.replace(real(*args, **kwargs), outcome="pass")

        return wrapper

    for name in ("item_1", "item_3", "item_4", "item_5", "item_6"):
        monkeypatch.setattr(scan, name, force(getattr(scan, name)))
    monkeypatch.setattr(scan.SeriesBuild, "has_series", property(lambda self: True))


def synthetic_root(source: tuple[Path, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **changes: Any) -> Path:
    """A copy of the synthetic M1 run, with its registry entry changed by `changes` and the brief of X1 as in N."""
    spec = dataclasses.replace(base._registry_of(("4h", "1d")), **changes)
    monkeypatch.setattr(scan, "STUDIES", {base.STUDY: spec})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {"x1_cross_section": 3_370})
    target = tmp_path / "out"
    shutil.copytree(source[0], target)
    return target


def test_a_module_scan_prints_its_line_lists_a_cell_below_the_signed_bar_and_marks_the_probability(
    m1_run: tuple[Path, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    few_resamples: None,
    others_pass: None,
) -> None:
    root = synthetic_root(m1_run, tmp_path, monkeypatch, selection="module", place=1)
    # A level of 199 puts the line at the quantile of 1 - 199 / 200 = 0.005, about -2.58, so the test does not rest on
    # the sign of a synthetic z: a cell clears item 2 with real figures unless its z is far below zero. The height of
    # the real line is tested above.
    monkeypatch.setattr(scan, "MODULE_LEVEL", 199.0)
    low_line = expected_line(200, 199.0)
    assert low_line == pytest.approx(-2.5758, abs=1e-4)

    paths = scan.run_scan(root, base.STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    block = record["selection"]
    assert list(block) == ["kind", "level", "count", "floor", "quantile", "neighbours", "place", "cap"]
    assert block["quantile"] == pytest.approx(low_line, abs=1e-9)
    assert {key: value for key, value in block.items() if key != "quantile"} == {
        "kind": "module",
        "level": 199.0,
        "count": 200,
        "floor": 200,
        "neighbours": [],
        "place": 1,
        "cap": 10,
    }
    assert list(record)[-1] == "selection"
    eligible = [cell for cell in record["cells"] if cell["status"] == "eligible"]
    figures = {c["recordId"]: c["items"]["2"]["figure"] for c in eligible if "z" in c["items"]["2"]["figure"]}
    assert figures
    for figure in figures.values():
        assert list(figure) == SIGNED_KEYS + MODULE_KEYS
        assert (figure["selection"], figure["moduleCount"], figure["moduleLevel"], figure["moduleFloor"]) == (
            "module",
            200,
            199.0,
            200,
        )
        assert figure["neighbours"] == [] and figure["place"] == 1
        assert figure["line"] == pytest.approx(low_line, abs=1e-9)
        sharpe, skewness, kurtosis = figure["observedSharpe"], figure["skewness"], figure["kurtosis"]
        radicand, z = expected_z(sharpe, figure["days"], skewness, kurtosis, figure["lam"])
        assert figure["radicand"] == pytest.approx(radicand, rel=1e-9)
        if figure["z"] is not None:
            assert figure["z"] == pytest.approx(z, rel=1e-9)
    listed = {entry["recordId"] for entry in record["qualifying"]}
    assert listed and record["nominee"] is not None
    assert record["nominee"]["recordId"] == record["qualifying"][0]["recordId"]
    by_id = {cell["recordId"]: cell for cell in record["cells"]}
    for record_id in listed:
        figure = figures[record_id]
        assert figure["z"] is not None and figure["z"] >= figure["line"]
        assert figure["probability"] is None or figure["probability"] < scan.DEFLATED_MIN
        assert by_id[record_id]["items"]["2"]["outcome"] == "pass"
    assert "Selection line (Amendment 5)" in text
    assert "| Rank | Record | Sharpe minus benchmark | z | Probability (does not decide) |" in text
    assert "place 1 of 10" in text and "listed studies none" in text and "floor 200" in text
    assert "The deflated Sharpe probability at N is printed beside it and does not decide (Amendment 5)." in text
    base._assert_clean(root)


def test_the_same_run_scanned_as_a_signed_study_lists_no_cell_and_writes_no_selection_block(
    m1_run: tuple[Path, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    few_resamples: None,
    others_pass: None,
) -> None:
    root = synthetic_root(m1_run, tmp_path, monkeypatch)

    paths = scan.run_scan(root, base.STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert record["qualifying"] == [] and record["nominee"] is None
    assert "selection" not in record and scan.NO_CANDIDATE in text
    assert "Amendment 5" not in text and "Selection line" not in text
    assert "| z |" not in text and "Probability (does not decide)" not in text
    eligible = [cell for cell in record["cells"] if cell["status"] == "eligible"]
    assert eligible
    for cell in eligible:
        figure = cell["items"]["2"]["figure"]
        assert list(figure) in (SIGNED_KEYS, ["days"])
        assert cell["items"]["2"]["outcome"] == "fail"
    base._assert_clean(root)


# 10. Seeds

DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}


def seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every argument of a call that draws must be an integer literal from `low` to `high`: no name, no arithmetic."""
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in DRAWING_CALLS:
            continue
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            literal = isinstance(argument, ast.Constant) and type(argument.value) is int
            if not literal or not low <= argument.value <= high:
                problems.append(f"line {argument.lineno}: the seed of {name} is not a literal from {low} to {high}")
    return problems


def int_literals(source: str) -> set[int]:
    return {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }


def test_both_test_files_draw_on_their_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    here = Path(__file__)

    for path in (here, here.with_name("test_sandbox_a5_signed_item2.py")):
        source = path.read_text(encoding="utf-8")
        assert seed_problems(source, 38_000, 38_999) == [], path.name
        assert int_literals(source).isdisjoint(forbidden), path.name
    # The scan itself sees a planted breach.
    assert seed_problems("np.random.default_rng(20270211)", 38_000, 38_999) != []
    assert seed_problems("np.random.default_rng(seed)", 38_000, 38_999) != []
    assert seed_problems("np.random.default_rng(38_000 + 1)", 38_000, 38_999) != []
    assert seed_problems("np.random.default_rng(37_999)", 38_000, 38_999) != []
    assert seed_problems("np.random.default_rng(38_500)", 38_000, 38_999) == []
