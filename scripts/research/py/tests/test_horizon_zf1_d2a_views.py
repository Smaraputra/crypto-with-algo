"""`report.build_views` on synthetic `Sums`, `SpecSums` and `AccountCounts` (Part D2a, brief sections 2 and 4). No file
and no pass: every spec of a set holds its own shifted sums, so a view read from the wrong spec gives another number.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import estimate, lock, report
from tests.test_horizon_zf1_d2a_support import (
    D_P,
    D_P_KEY,
    D_Z,
    S_KV_OF_MARKET,
    S_REF,
    SHARE,
    SYMBOLS,
    WEEKS,
    Setup,
    assert_matches,
    cells_of,
    independent_median,
    make_setup,
    monday,
    sums_for,
)

DIFF = estimate.KIND_DIFFERENCE
LEVEL = estimate.KIND_LEVEL
LABELS = ("Z", "P", "PLUS", "ADV", "OTHER")

MARKET_KEYS = (
    "eligible markets by week",
    "share of the pooled weight by market",
    "mean share of the week weight by market",
    "share of BTC and ETH together by week",
    "in plain basis points",
    "BTC, ETH and SOL alone",
    "all other eligible markets alone",
    "crypto perps",
    "all other perps",
    "ten markets with the most weight",
    "line in bps of the twenty markets with the most weight",
    "equal weight per market",
    "one market left out",
    "markets at or above their own line",
    "market-weeks at the floor and at the cap",
)
BOTH_WINDOW_KEYS = ("level by class", "PLUS against Z")
T_WINDOW_KEYS = (
    "both classes at 300 ms",
    "both classes at 140 ms",
    "class Z alone against zero",
    "class Z at 600 ms",
    "spread-free drift",
    "window before the hold",
)
M_WINDOW_KEYS = ("leg M at 100 ms", "leg M at 5 s", "leg M at 30 s", "by maker class crossed with taker class")
CUT_KEYS = (
    "by month",
    "by size band",
    "weighted by USD",
    "usd_note",
    "without 2025-10-10",
    "without the largest account of each class",
    "share of units held by the ten largest accounts",
)
MONTHS = [f"2025-{m:02d}" for m in range(1, 13)] + [f"2026-{m:02d}" for m in range(1, 7)]
BAND_WORDS = ("under 1,000 USD", "1,000 to 10,000 USD", "10,000 to 100,000 USD", "100,000 USD and above")


@pytest.fixture(scope="module")
def setup() -> Setup:
    return make_setup()


@pytest.fixture(scope="module")
def result(setup: Setup) -> dict[str, Any]:
    return setup.views()


def spec_view(setup: Setup, name: str, leg: str, kind: str) -> estimate.ViewResult:
    return estimate.view(setup.view_sums[name].sums, S_REF, setup.kept, leg, kind)


# ---------------------------------------------------------------- shape and keys


def test_the_record_holds_a_block_per_registered_leg_the_caveats_and_the_struck_legs(
    result: dict[str, Any],
) -> None:
    assert set(result) == {"legs", "caveats", "not_registered"}
    assert list(result["legs"]) == ["M", "T"]
    assert result["not_registered"] == []
    assert result["caveats"] == list(report.CAVEATS)


def test_every_key_of_the_three_tables_is_present_for_leg_m_and_the_keys_of_leg_t_are_absent(
    result: dict[str, Any],
) -> None:
    block = result["legs"]["M"]
    assert set(block) == set(MARKET_KEYS + BOTH_WINDOW_KEYS + M_WINDOW_KEYS + CUT_KEYS)


def test_every_key_of_the_three_tables_is_present_for_leg_t_and_the_keys_of_leg_m_are_absent(
    result: dict[str, Any],
) -> None:
    block = result["legs"]["T"]
    assert set(block) == set(MARKET_KEYS + BOTH_WINDOW_KEYS + T_WINDOW_KEYS + CUT_KEYS)


@pytest.mark.parametrize("legs", [("M",), ("T",)])
def test_a_struck_leg_has_no_block_and_is_named_in_not_registered(legs: tuple[str, ...]) -> None:
    one = make_setup(legs)
    record = one.views()
    other = "T" if legs == ("M",) else "M"
    assert list(record["legs"]) == list(legs)
    assert record["not_registered"] == [other]
    assert other not in record["legs"]


def test_the_key_words_built_from_the_lock_equal_the_words_of_the_text() -> None:
    assert [report.duration_word(h) for h in lock.VIEW_T_HOLDS_US] == ["300 ms", "140 ms"]
    assert report.duration_word(lock.Z_LONG_HOLD_US) == "600 ms"
    assert [report.duration_word(h) for h in lock.M_VIEW_HORIZONS_US] == ["100 ms", "5 s", "30 s"]
    assert f"without {lock.VIEW_DROPPED_DAY.isoformat()}" == "without 2025-10-10"
    with pytest.raises(ValueError):
        report.duration_word(1_500)


def test_the_record_is_json_ready_and_survives_a_round_trip(result: dict[str, Any]) -> None:
    text = json.dumps(result, allow_nan=False, sort_keys=True)
    assert json.loads(text) == result


# ---------------------------------------------------------------- the paragraph "Markets"


def test_eligible_markets_by_week_count_the_pairs_of_each_kept_week(setup: Setup, result: dict[str, Any]) -> None:
    rows = result["legs"]["T"]["eligible markets by week"]
    assert [r["week_start"] for r in rows] == [
        (dt.date(1970, 1, 1) + dt.timedelta(days=monday(k))).isoformat() for k in range(WEEKS)
    ]
    # market 6 is eligible in the first week only and holds no row of the sums
    assert [r["markets"] for r in rows] == [6, 5, 5, 5, 5, 5]


def test_share_of_the_pooled_weight_by_market_is_ordered_and_matches_a_loop(
    setup: Setup, result: dict[str, Any]
) -> None:
    rows = result["legs"]["M"]["share of the pooled weight by market"]
    total = sum(WEEKS * cells_of(m) for m in range(1, 6))
    expected = sorted(((WEEKS * cells_of(m)) / total, m) for m in range(1, 6))[::-1]
    assert [r["market_id"] for r in rows] == [m for _, m in expected]
    assert [r["symbol"] for r in rows] == [SYMBOLS[m] for _, m in expected]
    assert [r["share"] for r in rows] == pytest.approx([s for s, _ in expected])
    assert sum(r["share"] for r in rows) == pytest.approx(1.0)


def test_share_of_btc_and_eth_together_by_week_matches_a_loop(setup: Setup, result: dict[str, Any]) -> None:
    rows = result["legs"]["T"]["share of BTC and ETH together by week"]
    week_total = sum(cells_of(m) for m in range(1, 6))
    assert [r["week_start"] for r in rows] == [
        (dt.date(1970, 1, 1) + dt.timedelta(days=monday(k))).isoformat() for k in range(WEEKS)
    ]
    assert [r["share"] for r in rows] == pytest.approx([(cells_of(1) + cells_of(2)) / week_total] * WEEKS)


def test_the_plain_bps_btc_eth_sol_crypto_and_other_views_are_estimate_view_on_the_same_markets(
    setup: Setup, result: dict[str, Any]
) -> None:
    for leg in ("M", "T"):
        sums = setup.judged_sums[leg]
        block = result["legs"][leg]
        assert_matches(
            block["in plain basis points"], estimate.view(sums, S_REF, setup.kept, leg, DIFF, plain_bps=True)
        )
        assert_matches(
            block["BTC, ETH and SOL alone"]["scaled bps"],
            estimate.view(sums, S_REF, setup.kept, leg, DIFF, markets=[1, 2, 3]),
        )
        assert_matches(
            block["BTC, ETH and SOL alone"]["bps"],
            estimate.view(sums, S_REF, setup.kept, leg, DIFF, markets=[1, 2, 3], plain_bps=True),
        )
        assert_matches(
            block["all other eligible markets alone"], estimate.view(sums, S_REF, setup.kept, leg, DIFF, markets=[4, 5])
        )
        assert_matches(block["crypto perps"], estimate.view(sums, S_REF, setup.kept, leg, DIFF, markets=[1, 2, 3, 4]))
        assert_matches(block["all other perps"], estimate.view(sums, S_REF, setup.kept, leg, DIFF, markets=[5]))
        assert_matches(
            block["equal weight per market"],
            estimate.view(sums, S_REF, setup.kept, leg, estimate.KIND_EQUAL_WEIGHT),
        )


def test_the_views_of_a_leg_come_from_its_own_judged_sums(setup: Setup) -> None:
    shifted = {"M": sums_for(0.0), "T": sums_for(0.5)}
    record = setup.views(judged_sums=shifted)
    for leg in ("M", "T"):
        expected = estimate.view(shifted[leg], S_REF, setup.kept, leg, DIFF, plain_bps=True)
        assert_matches(record["legs"][leg]["in plain basis points"], expected)
    assert (
        record["legs"]["M"]["in plain basis points"]["theta"] != record["legs"]["T"]["in plain basis points"]["theta"]
    )


def test_the_ten_markets_with_the_most_weight_carry_the_figures_of_each_market_and_its_line(
    setup: Setup, result: dict[str, Any]
) -> None:
    leg = "T"
    sums = setup.judged_sums[leg]
    rows = result["legs"][leg]["ten markets with the most weight"]
    own = {m.market: m for m in estimate.market_estimates(sums, S_REF, setup.kept, leg)}
    assert [r["market_id"] for r in rows] == [5, 4, 3, 2, 1]
    for row in rows:
        market = row["market_id"]
        found = own[market]
        assert row["symbol"] == SYMBOLS[market]
        assert row["h_bps"] == found.h_plain
        assert row["h_part"] == found.h_part
        assert row["h_lo_part"] == found.h_lo_part and row["h_hi_part"] == found.h_hi_part
        assert row["h"] == found.h and row["h_lo"] == found.h_lo and row["h_hi"] == found.h_hi
        # the S*_kv of market m is 1 + m in every eligible pair, so its line is SHARE x (1 + m)
        assert row["line_bps"] == pytest.approx(SHARE * (1.0 + market))
        assert row["at_or_above_line"] is bool(found.h >= lock.LINE)
        assert row["reasons"] == {}
    assert [r["share"] for r in rows] == pytest.approx(
        [cells_of(m) / sum(cells_of(k) for k in range(1, 6)) for m in (5, 4, 3, 2, 1)]
    )


def test_the_line_of_the_twenty_markets_with_the_most_weight_lists_each_market(
    setup: Setup, result: dict[str, Any]
) -> None:
    rows = result["legs"]["M"]["line in bps of the twenty markets with the most weight"]
    assert [r["market_id"] for r in rows] == [5, 4, 3, 2, 1]
    assert [r["line_bps"] for r in rows] == pytest.approx([SHARE * (1.0 + m) for m in (5, 4, 3, 2, 1)])
    assert all(set(r) == {"market_id", "symbol", "share", "line_bps", "reasons"} for r in rows)


def test_one_market_left_out_and_the_count_at_or_above_the_line_are_the_estimate_functions(
    setup: Setup, result: dict[str, Any]
) -> None:
    for leg in ("M", "T"):
        sums = setup.judged_sums[leg]
        block = result["legs"][leg]
        left = estimate.leave_one_market_out(sums, S_REF, setup.kept, leg)
        assert block["one market left out"] == {
            "lowest": left.lowest,
            "highest": left.highest,
            "markets": left.markets,
            "na_count": left.na_count,
            "reasons": {},
        }
        count = estimate.at_or_above_line(estimate.market_estimates(sums, S_REF, setup.kept, leg))
        assert block["markets at or above their own line"] == {
            "at_or_above": count.at_or_above,
            "na_count": count.na_count,
        }


def test_floor_and_cap_count_every_eligible_pair_of_the_kept_weeks_with_a_weight_of_zero_for_a_missing_row(
    setup: Setup, result: dict[str, Any]
) -> None:
    floor = lock.FLOOR_FACTOR * S_REF
    cap = lock.CAP_FACTOR * S_REF
    pairs = [(m, monday(k)) for m in range(1, 6) for k in range(WEEKS)] + [(6, monday(0))]
    weight = {key: (cells_of(key[0]) if key[0] != 6 else 0.0) for key in pairs}
    at_floor = [key for key in pairs if S_KV_OF_MARKET[key[0]] <= floor]
    at_cap = [key for key in pairs if S_KV_OF_MARKET[key[0]] >= cap]
    total = sum(weight.values())
    block = result["legs"]["T"]["market-weeks at the floor and at the cap"]
    assert block["at_floor"] == len(at_floor) == WEEKS + 1
    assert block["at_cap"] == len(at_cap) == 2 * WEEKS
    assert block["weight_floor"] == pytest.approx(sum(weight[k] for k in at_floor))
    assert block["weight_cap"] == pytest.approx(sum(weight[k] for k in at_cap))
    assert block["share_floor"] == pytest.approx(sum(weight[k] for k in at_floor) / total)
    assert block["share_cap"] == pytest.approx(sum(weight[k] for k in at_cap) / total)
    assert block["reasons"] == {}


def test_floor_and_cap_of_no_weight_give_na_shares_with_the_empty_reason(setup: Setup) -> None:
    only_extra = {key: value for key, value in setup.eligible.items() if key[0] == 6}
    only_extra_kv = {key: setup.s_kv[key] for key in only_extra}
    record = setup.views(eligible=only_extra, s_kv=only_extra_kv)
    block = record["legs"]["M"]["market-weeks at the floor and at the cap"]
    assert block["at_floor"] == 1 and block["at_cap"] == 0
    assert block["weight_floor"] == 0.0
    assert block["share_floor"] == "n/a" and block["share_cap"] == "n/a"
    assert block["reasons"] == {"share_floor": "empty", "share_cap": "empty"}


def test_an_eligible_pair_with_no_spread_is_refused_with_a_fixed_text(setup: Setup) -> None:
    missing = dict(setup.s_kv)
    del missing[(3, monday(2))]
    with pytest.raises(ValueError, match="no spread in the spread record"):
        setup.views(s_kv=missing)


def test_a_market_without_a_symbol_is_refused_without_naming_it(setup: Setup) -> None:
    short = {m: s for m, s in SYMBOLS.items() if m != 4}
    with pytest.raises(ValueError) as caught:
        setup.views(symbols=short)
    assert "no symbol" in str(caught.value)


# ---------------------------------------------------------------- the paragraph "Classes and windows"


def test_level_by_class_holds_the_mean_the_median_and_the_units_of_each_class(
    setup: Setup, result: dict[str, Any]
) -> None:
    position = {spec.name: i for i, spec in enumerate(setup.specs)}
    for leg in ("M", "T"):
        block = result["legs"][leg]["level by class"]
        assert list(block) == list(LABELS)
        for label in LABELS:
            name = f"{leg}.level.{label}"
            entry = block[label]
            assert_matches(entry["mean"], spec_view(setup, name, leg, LEVEL))
            assert entry["median"] == pytest.approx(independent_median(position[name]))
            # the units are the defined and undefined units of slot a over the six kept weeks of five markets
            assert entry["units"] == WEEKS * sum(cells_of(m) + m for m in range(1, 6))
            assert entry["reasons"] == {}


def test_level_by_class_names_the_hold_of_each_class_in_leg_t_only(result: dict[str, Any]) -> None:
    levels = result["legs"]["T"]["level by class"]
    holds = {label: entry["hold_us"] for label, entry in levels.items() if label != "P"}
    assert holds == {"Z": D_Z, "PLUS": 300_000, "ADV": 300_000, "OTHER": 300_000}
    # rule 6 of lock draft 25: class P is read at the hold of each unit's first-match taker fee value
    assert "hold_us" not in levels["P"]
    assert levels["P"]["hold_us_by_fee"] == {D_P_KEY: D_P}
    assert levels["P"]["hold_note"] == "class P is taken at the hold of its first-match taker fee value"
    assert all("hold_us" not in entry for entry in result["legs"]["M"]["level by class"].values())
    assert all("hold_us_by_fee" not in entry for entry in result["legs"]["M"]["level by class"].values())


def test_the_record_holds_eight_caveats_and_the_usd_note_beside_the_usd_views(result: dict[str, Any]) -> None:
    assert len(result["caveats"]) == 8
    assert result["caveats"][6].startswith("(vii) one leg's cost moves the other leg's estimate.")
    assert result["caveats"][-1] == "No figure here is the return of a trading rule."
    for leg in ("M", "T"):
        block = result["legs"][leg]
        assert block["usd_note"] == report.USD_NOTE
        assert "view (a) and the size bands use `usdc_amount` as recorded" in block["usd_note"]


def test_the_mean_share_of_the_week_weight_is_written_for_every_market_with_weight(
    setup: Setup, result: dict[str, Any]
) -> None:
    sums = setup.judged_sums["M"]
    expected = dict(estimate.mean_week_shares(sums, setup.kept))
    rows = result["legs"]["M"]["mean share of the week weight by market"]
    assert {row["market_id"]: row["share"] for row in rows} == expected
    assert [row["symbol"] for row in rows] == [SYMBOLS[row["market_id"]] for row in rows]
    shares = [row["share"] for row in rows]
    assert shares == sorted(shares, reverse=True)
    assert sum(shares) == pytest.approx(1.0, rel=1e-12)


def test_a_hold_map_that_is_not_a_mapping_of_positive_whole_numbers_is_refused(setup: Setup) -> None:
    for bad in (140_000, None, "200", {}, {"200": 0}, {"200": True}, {"200": 1.5}, {200: 140_000}):
        with pytest.raises(ValueError, match="must be a mapping of fee key"):
            setup.views(holds={"D_Z": D_Z, "D_P": bad, "OTHER": 300_000})


def test_a_level_with_no_defined_unit_has_an_na_median_with_the_empty_reason(setup: Setup) -> None:
    empty = dataclasses.replace(
        setup.view_sums["M.level.ADV"],
        hist=(estimate.Hist(week=np.zeros(0, dtype=np.int64), counts=np.zeros((0, estimate.bin_count()), np.int64)),),
    )
    record = setup.views(view_sums={**setup.view_sums, "M.level.ADV": empty})
    entry = record["legs"]["M"]["level by class"]["ADV"]
    assert entry["median"] == "n/a"
    assert entry["reasons"] == {"median": "empty"}


def test_a_level_spec_without_a_histogram_is_refused(setup: Setup) -> None:
    bare = dataclasses.replace(setup.view_sums["M.level.Z"], hist=(None,))
    with pytest.raises(ValueError, match="no histogram"):
        setup.views(view_sums={**setup.view_sums, "M.level.Z": bare})


def test_plus_against_z_states_both_holds_and_whether_they_are_equal_in_leg_t(setup: Setup) -> None:
    record = setup.views()
    for leg in ("M", "T"):
        assert_matches(record["legs"][leg]["PLUS against Z"], spec_view(setup, f"{leg}.plus_against_z", leg, DIFF))
    assert record["legs"]["T"]["PLUS against Z"]["holds_us"] == {"PLUS": 300_000, "Z": D_Z}
    assert record["legs"]["T"]["PLUS against Z"]["same_hold"] is True
    assert "holds_us" not in record["legs"]["M"]["PLUS against Z"]
    unequal = make_setup(d_z=250_000, d_p=120_000).views()
    assert unequal["legs"]["T"]["PLUS against Z"]["holds_us"] == {"PLUS": 300_000, "Z": 250_000}
    assert unequal["legs"]["T"]["PLUS against Z"]["same_hold"] is False
    assert unequal["legs"]["T"]["level by class"]["P"]["hold_us_by_fee"] == {D_P_KEY: 120_000}
    assert unequal["legs"]["T"]["level by class"]["Z"]["hold_us"] == 250_000


@pytest.mark.parametrize(
    "holds",
    [
        {"D_Z": 250_000, "D_P": {D_P_KEY: D_P}, "OTHER": 300_000},
        {"D_Z": D_Z, "D_P": {D_P_KEY: D_P}, "OTHER": 250_000},
        # a hold map that differs from the pairs the sums were accumulated with (gate 275 note 4)
        {"D_Z": D_Z, "D_P": {D_P_KEY: 120_000}, "OTHER": 300_000},
    ],
)
def test_holds_that_differ_from_the_holds_of_the_specs_are_refused(setup: Setup, holds: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"holds(\[D_P\])? differs"):
        setup.views(holds=holds)


def test_each_window_view_is_read_from_its_own_spec_in_leg_t(setup: Setup, result: dict[str, Any]) -> None:
    block = result["legs"]["T"]
    for key, name, kind in (
        ("both classes at 300 ms", "T.both.300", DIFF),
        ("both classes at 140 ms", "T.both.140", DIFF),
        ("class Z alone against zero", "T.level.Z", LEVEL),
        ("class Z at 600 ms", "T.z_600", LEVEL),
        ("spread-free drift", "T.drift", DIFF),
        ("window before the hold", "T.before_hold", DIFF),
    ):
        assert_matches(block[key], spec_view(setup, name, "T", kind))


def test_each_window_view_is_read_from_its_own_spec_in_leg_m(setup: Setup, result: dict[str, Any]) -> None:
    block = result["legs"]["M"]
    for key, name in (
        ("leg M at 100 ms", "M.horizon.100000"),
        ("leg M at 5 s", "M.horizon.5000000"),
        ("leg M at 30 s", "M.horizon.30000000"),
    ):
        assert_matches(block[key], spec_view(setup, name, "M", DIFF))
    crossed = block["by maker class crossed with taker class"]
    assert list(crossed) == ["taker class Z", "taker class P"]
    assert_matches(crossed["taker class Z"], spec_view(setup, "M.taker.Z", "M", DIFF))
    assert_matches(crossed["taker class P"], spec_view(setup, "M.taker.P", "M", DIFF))


# ---------------------------------------------------------------- the paragraph "Cuts"


def test_by_month_holds_one_view_per_month_of_the_spec_list(setup: Setup, result: dict[str, Any]) -> None:
    for leg in ("M", "T"):
        months = result["legs"][leg]["by month"]
        assert list(months) == MONTHS
        for month in MONTHS:
            assert_matches(months[month], spec_view(setup, f"{leg}.month.{month}", leg, DIFF))


def test_by_size_band_holds_the_four_bands_and_the_no_usd_count(setup: Setup, result: dict[str, Any]) -> None:
    for leg in ("M", "T"):
        bands = result["legs"][leg]["by size band"]
        assert list(bands) == [*BAND_WORDS, "no_usd"]
        for i, word in enumerate(BAND_WORDS):
            assert_matches(bands[word], spec_view(setup, f"{leg}.band.{i}", leg, DIFF))
        assert bands["no_usd"] == 7


def test_weighted_by_usd_and_the_other_cuts_are_read_from_their_own_specs(setup: Setup, result: dict[str, Any]) -> None:
    for leg in ("M", "T"):
        block = result["legs"][leg]
        usd = block["weighted by USD"]
        assert_matches(usd, spec_view(setup, f"{leg}.usd", leg, DIFF))
        assert usd["no_usd"] == 3 and usd["usd_not_finite"] == 2
        assert_matches(block["without 2025-10-10"], spec_view(setup, f"{leg}.without_day", leg, DIFF))
        assert_matches(
            block["without the largest account of each class"],
            spec_view(setup, f"{leg}.without_largest", leg, DIFF),
        )


def test_the_share_of_units_held_by_the_largest_accounts_lists_the_five_counted_classes(
    result: dict[str, Any],
) -> None:
    shares = result["legs"]["T"]["share of units held by the ten largest accounts"]
    # make_counts: a class with at most ten accounts that hold units has all its units in its ten largest
    assert shares == {
        "Z": 1.0,
        "P": 1.0,
        "PLUS": 1.0,
        "ADV": "n/a",
        "OTHER": "n/a",
        "reasons": {"ADV": "empty", "OTHER": "empty"},
    }


def test_a_month_of_lock_excluded_months_is_written_na_with_its_own_reason(setup: Setup) -> None:
    record = setup.views(excluded_months=("2025-03",))
    for leg in ("M", "T"):
        months = record["legs"][leg]["by month"]
        cut = months["2025-03"]
        assert all(cut[name] == "n/a" for name in estimate.FIGURE_NAMES)
        assert cut["reasons"] == dict.fromkeys(estimate.FIGURE_NAMES, "excluded month")
        assert cut["weeks_used"] == 0 and cut["left_out"] == WEEKS and cut["x_held"] is False
        assert_matches(months["2025-04"], spec_view(setup, f"{leg}.month.2025-04", leg, DIFF))


def test_no_excluded_month_leaves_every_month_view_as_computed(setup: Setup) -> None:
    record = setup.views(excluded_months=())
    assert_matches(record["legs"]["M"]["by month"]["2025-03"], spec_view(setup, "M.month.2025-03", "M", DIFF))


@pytest.mark.parametrize("excluded", [None, "2025-03", ("2025-03", 3)])
def test_an_unfilled_or_malformed_excluded_months_argument_is_refused(setup: Setup, excluded: Any) -> None:
    with pytest.raises(ValueError, match="excluded_months"):
        setup.views(excluded_months=excluded)


def test_the_record_does_not_read_the_excluded_months_of_the_lock(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lock, "EXCLUDED_MONTHS", ("2025-03",))
    record = setup.views(excluded_months=())
    assert_matches(record["legs"]["T"]["by month"]["2025-03"], spec_view(setup, "T.month.2025-03", "T", DIFF))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1, None])
def test_a_figure_that_is_neither_finite_nor_the_marker_is_refused(value: Any) -> None:
    with pytest.raises(ValueError, match="neither a finite number nor n/a"):
        report._fig(value)


def test_the_marker_is_written_as_the_word_and_a_finite_float_as_itself() -> None:
    assert report._fig(estimate.NA) == "n/a"
    assert report._fig(0.25) == 0.25


def test_a_thin_view_is_na_with_the_too_few_weeks_reason(setup: Setup) -> None:
    thin = sums_for(0.3)
    one_week = estimate.Sums(
        **{f.name: getattr(thin, f.name)[thin.week == monday(0)] for f in dataclasses.fields(thin)}
    )
    changed = dataclasses.replace(setup.view_sums["T.drift"], sums=one_week)
    record = setup.views(view_sums={**setup.view_sums, "T.drift": changed})
    cut = record["legs"]["T"]["spread-free drift"]
    assert cut["weeks_used"] == 1 and cut["left_out"] == WEEKS - 1
    assert all(cut[name] == "n/a" for name in estimate.FIGURE_NAMES)
    assert cut["reasons"] == dict.fromkeys(estimate.FIGURE_NAMES, "too few weeks")
    assert cut["x_held"] is False


# ---------------------------------------------------------------- the refusals


def test_a_spec_name_missing_from_view_sums_is_refused(setup: Setup) -> None:
    short = {name: found for name, found in setup.view_sums.items() if name != "T.drift"}
    with pytest.raises(ValueError, match="lacks 1 view"):
        setup.views(view_sums=short)


def test_a_name_of_view_sums_that_is_not_in_the_specs_is_refused(setup: Setup) -> None:
    extra = {**setup.view_sums, "T.extra": setup.view_sums["T.drift"]}
    with pytest.raises(ValueError, match="are not in the spec list"):
        setup.views(view_sums=extra)


def test_a_registered_leg_without_a_series_or_without_judged_sums_is_refused(setup: Setup) -> None:
    no_series = dataclasses.replace(setup.judged["T"], series=None)
    with pytest.raises(ValueError, match="no judged result"):
        setup.views(judged={**setup.judged, "T": no_series})
    with pytest.raises(ValueError, match="no judged result"):
        setup.views(judged={"M": setup.judged["M"]})
    with pytest.raises(ValueError, match="no judged sums"):
        setup.views(judged_sums={"M": setup.judged_sums["M"]})


def test_a_spec_of_a_leg_that_is_not_registered_is_refused(setup: Setup) -> None:
    with pytest.raises(ValueError, match="not registered"):
        setup.views(registered_legs=("M",))


def test_no_registered_leg_an_unknown_leg_and_a_missing_hold_are_refused(setup: Setup) -> None:
    for legs in ((), ("X",), ("M", "M")):
        with pytest.raises(ValueError):
            setup.views(registered_legs=legs)
    with pytest.raises(ValueError, match="holds lacks"):
        setup.views(holds={"D_Z": D_Z, "D_P": {D_P_KEY: D_P}})


def test_a_view_that_the_spec_list_does_not_hold_is_refused(setup: Setup) -> None:
    specs = tuple(spec for spec in setup.specs if spec.name != "T.drift")
    sums = {name: found for name, found in setup.view_sums.items() if name != "T.drift"}
    with pytest.raises(ValueError, match="does not hold: T.drift"):
        setup.views(specs=specs, view_sums=sums)


def test_the_refusal_texts_hold_no_digit_of_the_data(setup: Setup) -> None:
    texts: list[str] = []
    for override in (
        {"s_kv": {key: value for key, value in setup.s_kv.items() if key != (3, monday(2))}},
        {"symbols": {m: s for m, s in SYMBOLS.items() if m != 4}},
        {"judged_sums": {"M": setup.judged_sums["M"]}},
    ):
        with pytest.raises(ValueError) as caught:
            setup.views(**override)
        texts.append(str(caught.value))
    for text in texts:
        assert not any(character.isdigit() for character in text), text


def test_the_records_hold_python_numbers_only(result: dict[str, Any]) -> None:
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                assert isinstance(key, str)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        else:
            assert node is None or type(node) in (bool, int, float, str), type(node)

    walk(result)
