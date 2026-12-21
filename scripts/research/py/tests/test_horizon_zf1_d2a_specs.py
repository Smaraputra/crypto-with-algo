"""The spec list of `report.build_specs` and `report.view_offsets` (Part D2a, brief section 1). Every expected name,
class, offset and mask below is written out here from the brief's table, not computed by `report`.
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, estimate, fields, lock, report
from tests.test_horizon_zf1_a1_skeleton_support import make_config
from tests.test_horizon_zf1_d2a_support import D_P_BY_FEE, D_P_KEY, SPAN_FIRST, make_counts

LABELS = ("Z", "P", "PLUS", "ADV", "OTHER")
MONTHS = [f"2025-{m:02d}" for m in range(1, 13)] + [f"2026-{m:02d}" for m in range(1, 7)]
DIFF = estimate.KIND_DIFFERENCE
LEVEL = estimate.KIND_LEVEL
OWN = accumulate.VALUE_OWN
TWO_REF = accumulate.VALUE_TWO_REF
HOLD_PAIRS = ((300_000, 140_000), (250_000, 120_000))
# the class P offsets of leg T are the hold of each unit's own taker fee value (rule 6 of lock draft 25)
OWN_P, TWICE_P = accumulate.OWN_P_HOLD, accumulate.OWN_P_HOLD_TWICE


def build(legs: tuple[str, ...] = ("M", "T"), d_z: int = 300_000, d_p: int = 140_000) -> tuple[Any, ...]:
    counts = make_counts()
    return report.build_specs(
        registered_legs=legs,
        d_z_us=d_z,
        d_p_by_fee=((D_P_KEY, d_p),),
        span_first=SPAN_FIRST,
        excluded_codes={leg: report.largest_codes(counts, leg) for leg in legs},
    )


def expected_names(leg: str) -> list[str]:
    common = (
        [f"{leg}.plus_against_z"]
        + [f"{leg}.month.{m}" for m in MONTHS]
        + [f"{leg}.band.{i}" for i in range(4)]
        + [f"{leg}.usd", f"{leg}.without_day", f"{leg}.without_largest"]
    )
    levels = [f"{leg}.level.{label}" for label in LABELS]
    if leg == "M":
        own = ["M.horizon.100000", "M.horizon.5000000", "M.horizon.30000000", "M.taker.Z", "M.taker.P"]
    else:
        own = ["T.both.300", "T.both.140", "T.z_600", "T.drift", "T.before_hold"]
    return levels + own + common


def expected_fields(d_z: int, d_p: int) -> dict[str, tuple[str, tuple[int, ...], str, str, bool, tuple[Any, ...]]]:
    """name -> (kind, classes, value form, weight, hist, offsets) of the table of brief section 1."""
    h = 1_000_000
    out: dict[str, tuple[str, tuple[int, ...], str, str, bool, tuple[Any, ...]]] = {}
    for code, label in enumerate(LABELS):
        out[f"M.level.{label}"] = (LEVEL, (code,), OWN, "fill", True, (h,))
    out["T.level.Z"] = (LEVEL, (0,), OWN, "fill", True, (-d_z,))
    out["T.level.P"] = (LEVEL, (1,), OWN, "fill", True, (OWN_P,))
    for code, label in ((2, "PLUS"), (3, "ADV"), (4, "OTHER")):
        out[f"T.level.{label}"] = (LEVEL, (code,), OWN, "fill", True, (-300_000,))
    out["M.plus_against_z"] = (DIFF, (2, 0), OWN, "fill", False, (h, h))
    out["T.plus_against_z"] = (DIFF, (2, 0), OWN, "fill", False, (-300_000, -d_z))
    out["T.both.300"] = (DIFF, (0, 1), OWN, "fill", False, (-300_000, -300_000))
    out["T.both.140"] = (DIFF, (0, 1), OWN, "fill", False, (-140_000, -140_000))
    out["T.z_600"] = (LEVEL, (0,), OWN, "fill", False, (-600_000,))
    out["T.drift"] = (DIFF, (0, 1), TWO_REF, "fill", False, ((-1, -d_z), (-1, OWN_P)))
    out["T.before_hold"] = (DIFF, (0, 1), TWO_REF, "fill", False, ((-d_z, -2 * d_z), (OWN_P, TWICE_P)))
    for horizon in (100_000, 5_000_000, 30_000_000):
        out[f"M.horizon.{horizon}"] = (DIFF, (0, 1), OWN, "fill", False, (horizon, horizon))
    out["M.taker.Z"] = (DIFF, (0, 1), OWN, "fill", False, (h, h))
    out["M.taker.P"] = (DIFF, (0, 1), OWN, "fill", False, (h, h))
    judged = {"M": (h, h), "T": (-d_z, OWN_P)}
    for leg in ("M", "T"):
        for month in MONTHS:
            out[f"{leg}.month.{month}"] = (DIFF, (0, 1), OWN, "fill", False, judged[leg])
        for i in range(4):
            out[f"{leg}.band.{i}"] = (DIFF, (0, 1), OWN, "fill", False, judged[leg])
        out[f"{leg}.usd"] = (DIFF, (0, 1), OWN, "usd", False, judged[leg])
        out[f"{leg}.without_day"] = (DIFF, (0, 1), OWN, "fill", False, judged[leg])
        out[f"{leg}.without_largest"] = (DIFF, (0, 1), OWN, "fill", False, judged[leg])
    return out


def utc_us(year: int, month: int, day: int) -> int:
    return int(dt.datetime(year, month, day, tzinfo=dt.UTC).timestamp()) * 1_000_000


# ---------------------------------------------------------------- names, counts, fields


def test_two_registered_legs_give_the_names_of_the_table_and_72_specs() -> None:
    specs = build()
    names = [spec.name for spec in specs]
    assert len(names) == len(set(names))
    assert sorted(names) == sorted(expected_names("M") + expected_names("T"))
    assert len(specs) == 72
    assert [spec.leg for spec in specs] == ["M"] * 36 + ["T"] * 36


def test_one_registered_leg_gives_the_specs_of_that_leg_only() -> None:
    only_m = build(("M",))
    only_t = build(("T",))
    assert sorted(spec.name for spec in only_m) == sorted(expected_names("M"))
    assert sorted(spec.name for spec in only_t) == sorted(expected_names("T"))
    assert {spec.leg for spec in only_m} == {"M"}
    assert {spec.leg for spec in only_t} == {"T"}
    assert len(only_m) == len(only_t) == 36


def test_the_legs_are_taken_in_the_order_of_the_lock_whatever_order_is_named() -> None:
    assert [spec.name for spec in build(("T", "M"))] == [spec.name for spec in build(("M", "T"))]


def test_no_registered_leg_a_leg_named_twice_and_an_unknown_leg_are_refused() -> None:
    counts = make_counts()
    held = {"M": report.largest_codes(counts, "M"), "T": report.largest_codes(counts, "T")}
    for legs in ((), ("M", "M"), ("X",), ("M", "X")):
        with pytest.raises(ValueError):
            report.build_specs(
                registered_legs=legs,
                d_z_us=300_000,
                d_p_by_fee=D_P_BY_FEE,
                span_first=SPAN_FIRST,
                excluded_codes=held,
            )


def test_an_empty_hold_map_is_refused() -> None:
    counts = make_counts()
    held = {"M": report.largest_codes(counts, "M")}
    with pytest.raises(ValueError, match="holds no premium hold"):
        report.build_specs(
            registered_legs=("M",), d_z_us=300_000, d_p_by_fee=(), span_first=SPAN_FIRST, excluded_codes=held
        )


def test_the_codes_of_a_registered_leg_are_required_for_both_judged_classes() -> None:
    counts = make_counts()
    held = {"M": report.largest_codes(counts, "M")}
    with pytest.raises(ValueError):
        report.build_specs(
            registered_legs=("M", "T"),
            d_z_us=300_000,
            d_p_by_fee=D_P_BY_FEE,
            span_first=SPAN_FIRST,
            excluded_codes=held,
        )
    with pytest.raises(ValueError):
        report.build_specs(
            registered_legs=("M",),
            d_z_us=300_000,
            d_p_by_fee=D_P_BY_FEE,
            span_first=SPAN_FIRST,
            excluded_codes={"M": {0: frozenset()}},
        )
    # a plain mapping of the two classes is accepted
    plain = {"M": {0: frozenset({5}), 1: frozenset()}}
    specs = report.build_specs(
        registered_legs=("M",), d_z_us=300_000, d_p_by_fee=D_P_BY_FEE, span_first=SPAN_FIRST, excluded_codes=plain
    )
    largest = next(spec for spec in specs if spec.name == "M.without_largest")
    assert largest.mask.excluded_codes is plain["M"]


@pytest.mark.parametrize(("d_z", "d_p"), HOLD_PAIRS)
def test_every_spec_has_the_kind_classes_value_weight_hist_and_offsets_of_the_table(d_z: int, d_p: int) -> None:
    expected = expected_fields(d_z, d_p)
    specs = build(("M", "T"), d_z, d_p)
    assert {spec.name for spec in specs} == set(expected)
    for spec in specs:
        kind, classes, value, weight, hist, offsets = expected[spec.name]
        assert spec.kind == kind, spec.name
        assert spec.classes == classes, spec.name
        assert spec.value == value, spec.name
        assert spec.weight == weight, spec.name
        assert spec.hist is hist, spec.name
        assert spec.offsets == offsets, spec.name


def test_the_masks_of_the_specs_are_empty_except_where_the_table_names_one() -> None:
    plain = ("level", "plus_against_z", "both", "z_600", "drift", "before_hold", "horizon")
    for spec in build():
        mask = spec.mask
        stem = spec.name.split(".")[1]
        if stem in plain:
            assert mask.markets is None and mask.x_ranges is None and mask.x_excluded == (), spec.name
            assert mask.counter_classes is None and mask.usd_band is None and mask.excluded_codes is None, spec.name
        if stem == "usd":
            assert mask.x_ranges is None and mask.usd_band is None and mask.excluded_codes is None


def test_the_taker_specs_of_leg_m_name_the_taker_class() -> None:
    by_name = {spec.name: spec for spec in build()}
    assert by_name["M.taker.Z"].mask.counter_classes == frozenset({fields.Z})
    assert by_name["M.taker.P"].mask.counter_classes == frozenset({fields.P})


def test_the_month_specs_cut_by_x_from_the_month_of_span_first_to_the_month_of_the_last_day() -> None:
    by_name = {spec.name: spec for spec in build()}
    months = sorted(name.split(".")[2] for name in by_name if name.startswith("M.month."))
    assert months == MONTHS
    for leg in ("M", "T"):
        for month in MONTHS:
            year, number = int(month[:4]), int(month[5:])
            following = (year + 1, 1) if number == 12 else (year, number + 1)
            expected = ((utc_us(year, number, 1), utc_us(following[0], following[1], 1)),)
            assert by_name[f"{leg}.month.{month}"].mask.x_ranges == expected, month
    # the first month starts on its first day, not on span_first, and the last month is that of the hard last day
    assert by_name["M.month.2025-01"].mask.x_ranges == ((utc_us(2025, 1, 1), utc_us(2025, 2, 1)),)
    assert by_name["M.month.2026-06"].mask.x_ranges == ((utc_us(2026, 6, 1), utc_us(2026, 7, 1)),)


def test_the_month_list_follows_span_first_and_the_hard_last_day() -> None:
    counts = make_counts()
    specs = report.build_specs(
        registered_legs=("M",),
        d_z_us=300_000,
        d_p_by_fee=D_P_BY_FEE,
        span_first=dt.date(2026, 5, 4),
        excluded_codes={"M": report.largest_codes(counts, "M")},
    )
    assert [spec.name for spec in specs if ".month." in spec.name] == ["M.month.2026-05", "M.month.2026-06"]
    assert lock.HARD_LAST == dt.date(2026, 6, 30)


def test_the_band_specs_are_half_open_and_the_top_band_has_no_upper_edge() -> None:
    by_name = {spec.name: spec for spec in build()}
    for leg in ("M", "T"):
        bands = [by_name[f"{leg}.band.{i}"].mask.usd_band for i in range(4)]
        assert bands == [(0.0, 1000.0), (1000.0, 10000.0), (10000.0, 100000.0), (100000.0, math.inf)]
        assert by_name[f"{leg}.usd"].mask.usd_band is None


def test_the_day_cut_leaves_out_the_whole_utc_day_of_the_dropped_date() -> None:
    by_name = {spec.name: spec for spec in build()}
    assert lock.VIEW_DROPPED_DAY == dt.date(2025, 10, 10)
    for leg in ("M", "T"):
        assert by_name[f"{leg}.without_day"].mask.x_excluded == ((utc_us(2025, 10, 10), utc_us(2025, 10, 11)),)


def test_the_without_largest_specs_carry_the_mapping_of_their_own_leg() -> None:
    counts = make_counts()
    held = {leg: report.largest_codes(counts, leg) for leg in ("M", "T")}
    specs = report.build_specs(
        registered_legs=("M", "T"),
        d_z_us=300_000,
        d_p_by_fee=D_P_BY_FEE,
        span_first=SPAN_FIRST,
        excluded_codes=held,
    )
    by_name = {spec.name: spec for spec in specs}
    for leg in ("M", "T"):
        mapping = by_name[f"{leg}.without_largest"].mask.excluded_codes
        assert mapping is held[leg]
        # position 3 holds the largest count of class Z (tied with 5), position 2 that of class P (see make_counts)
        assert mapping[fields.Z] == frozenset({3})
        assert mapping[fields.P] == frozenset({2})


def test_a_class_without_a_unit_gets_an_empty_set() -> None:
    counts = make_counts()
    counts.counts["M"]["P"][:] = 0
    mapping = report.largest_codes(counts, "M")
    assert mapping[fields.P] == frozenset()
    assert mapping[fields.Z] == frozenset({3})


# ---------------------------------------------------------------- view_offsets


def test_view_offsets_of_the_documented_holds() -> None:
    extra_m, extra_t = report.view_offsets(build(), d_z_us=300_000, d_p_by_fee=D_P_BY_FEE)
    assert extra_m == (100_000, 5_000_000, 30_000_000)
    # -600,000 serves the Z-long level and the end of 2 x D_Z, -280,000 is 2 x D_P, -1 is the drift edge
    assert extra_t == (-600_000, -280_000, -1)


def test_view_offsets_of_other_holds_adds_the_documented_other_class_hold_and_the_140_ms_view() -> None:
    extra_m, extra_t = report.view_offsets(
        build(("M", "T"), 250_000, 120_000), d_z_us=250_000, d_p_by_fee=((D_P_KEY, 120_000),)
    )
    assert extra_m == (100_000, 5_000_000, 30_000_000)
    assert extra_t == (-600_000, -500_000, -300_000, -240_000, -140_000, -1)


def test_view_offsets_of_the_eight_holds_of_rule_6_give_nine_extras_and_18_offsets_in_a_run_pass() -> None:
    """Rule 6 of lock draft 25 has eight distinct holds ("200" and "210" share 150 ms). The skeleton builds -D_Z and the
    minus of each hold (nine offsets), and the specs add nine more, so a run pass holds 18 offsets for leg T in all."""
    pairs = tuple(sorted((key, hold) for key, hold in lock.D_P_RULE6_US.items()))
    assert len(pairs) == 9 and len({hold for _key, hold in pairs}) == 8
    specs = build(("M", "T"), 300_000, 140_000)
    # the specs hold the class P offsets as HoldOffsets, so the pairs given to `view_offsets` decide what they reach
    _extra_m, extra_t = report.view_offsets(specs, d_z_us=300_000, d_p_by_fee=pairs)
    assert report.default_offsets("T", d_z_us=300_000, d_p_by_fee=pairs) == (
        -300_000,
        *sorted({-hold for _key, hold in pairs}),
    )
    assert len(report.default_offsets("T", d_z_us=300_000, d_p_by_fee=pairs)) == 9
    assert set(extra_t) == {
        -600_000,
        -400_000,
        -390_000,
        -380_000,
        -360_000,
        -340_000,
        -320_000,
        -280_000,
        -1,
    }
    assert len(extra_t) + len(report.default_offsets("T", d_z_us=300_000, d_p_by_fee=pairs)) == 18


@pytest.mark.parametrize(("d_z", "d_p"), HOLD_PAIRS)
def test_view_offsets_are_not_built_not_repeated_ascending_and_hold_both_ends_of_a_pair(d_z: int, d_p: int) -> None:
    specs = build(("M", "T"), d_z, d_p)
    pairs = ((D_P_KEY, d_p),)
    extra_m, extra_t = report.view_offsets(specs, d_z_us=d_z, d_p_by_fee=pairs)
    for leg, extra in (("M", extra_m), ("T", extra_t)):
        built = set(report.default_offsets(leg, d_z_us=d_z, d_p_by_fee=pairs))
        assert not set(extra) & built
        assert list(extra) == sorted(set(extra))
        named: set[int] = set()
        for spec in specs:
            if spec.leg != leg:
                continue
            for entry in spec.offsets:
                for offset in entry if isinstance(entry, tuple) else (entry,):
                    named.update(accumulate.reachable_offsets(offset, pairs))
        assert set(extra) | built == named | built
        assert named - built == set(extra)
    # both ends of a pair: -1 and -2 x D_P belong to the two-reference specs of leg T
    assert -1 in extra_t
    assert -2 * d_p in extra_t


def test_view_offsets_of_no_spec_is_empty_and_an_unknown_leg_is_refused() -> None:
    assert report.view_offsets((), d_z_us=300_000, d_p_by_fee=D_P_BY_FEE) == ((), ())
    odd = accumulate.ViewSpec(
        name="X.level.Z",
        leg="X",
        kind=LEVEL,
        classes=(0,),
        value=OWN,
        offsets=(1,),
        weight="fill",
    )
    with pytest.raises(ValueError):
        report.view_offsets((odd,), d_z_us=300_000, d_p_by_fee=D_P_BY_FEE)


@pytest.mark.parametrize(("d_z", "d_p"), HOLD_PAIRS)
def test_the_built_offsets_equal_those_of_a_real_config_with_empty_extras(tmp_path: Path, d_z: int, d_p: int) -> None:
    # the config's own taker P key is "20" (the sets file of the tests), the report reads the pairs it is given
    config = make_config(tmp_path, d_z_us=d_z, d_p_by_fee=(("20", d_p),), account_index=np.arange(8, dtype=np.int64))
    for leg in ("M", "T"):
        assert report.default_offsets(leg, d_z_us=d_z, d_p_by_fee=config.d_p_by_fee) == accumulate.built_offsets(
            config, leg
        )


@pytest.mark.parametrize(("d_z", "d_p"), HOLD_PAIRS)
def test_the_checks_of_the_accumulator_accept_the_specs_with_the_extras_of_view_offsets(
    tmp_path: Path, d_z: int, d_p: int
) -> None:
    specs = build(("M", "T"), d_z, d_p)
    pairs = (("20", d_p),)
    extra_m, extra_t = report.view_offsets(specs, d_z_us=d_z, d_p_by_fee=pairs)
    index = np.arange(8, dtype=np.int64)
    config = make_config(
        tmp_path,
        d_z_us=d_z,
        d_p_by_fee=pairs,
        extra_m_offsets_us=extra_m,
        extra_t_offsets_us=extra_t,
        account_index=index,
    )
    assert accumulate._check_specs(specs, config) == specs
    # the check is not vacuous: without the extras the accumulator refuses the list
    bare = make_config(tmp_path, d_z_us=d_z, d_p_by_fee=pairs, account_index=index)
    with pytest.raises(ValueError):
        accumulate._check_specs(specs, bare)


def test_the_repr_of_a_spec_holds_no_account_code() -> None:
    mapping = {"M": {0: frozenset({987_651}), 1: frozenset({987_652})}}
    specs = report.build_specs(
        registered_legs=("M",), d_z_us=300_000, d_p_by_fee=D_P_BY_FEE, span_first=SPAN_FIRST, excluded_codes=mapping
    )
    largest = next(spec for spec in specs if spec.name == "M.without_largest")
    assert largest.mask.excluded_codes == mapping["M"]
    for spec in specs:
        assert "987651" not in repr(spec) and "987652" not in repr(spec)
        assert "987651" not in str(spec.mask) and "987652" not in str(spec.mask)
