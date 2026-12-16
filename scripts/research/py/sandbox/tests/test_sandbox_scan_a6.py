"""Tests for Amendment 6 in `sandbox.scan` and `sandbox.scan_check` (build brief 55a).

SANDBOX, exploration, no claim. The study registry field and its check, the one shared function that forms the centered
series, the identity check and the refusal of a scan as a whole, the check-only command, item 2 of a covered study, the
Sharpe comparison of item 6, and the records. Covered studies are fake: a `StudySpec` built here with `centered=True`,
whose opened runs are built in memory and handed to the scan through `monkeypatch`. The closed studies are read on the
synthetic M1 run of `test_sandbox_scan.py`, whose helpers are imported.

Seeds: 47,000 to 47,099 only, each written out as a literal (no seed is ever the result of an arithmetic operation, and
no test passes the scan's own seed by name). The map:

    47,001 to 47,005  the series of the fake study: two cells, their two delay arms and the baseline
    47,010 to 47,014  the planted panel of ten coins: returns, mixed positions, net short positions, dropped bars
    47,020 to 47,024  `sharpe_difference_p`
    47,030 to 47,035  `item_6_sharpe` and its regression
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import math
import re
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import test_sandbox_m1_atlas as m1t
import test_sandbox_scan as base

from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, scan, scan_check
from sandbox.bars import DAY_MS
from sandbox.studies import m1_atlas

STUDY = "a6_covered"
LOGGED = "sandbox.studies.a6_covered"
TRIALS = 5_954
PROGRAM_COUNT = 4_500
N_DAYS = 90
MARKET = scan.Market(bars={"1d": {}}, costs={"1d": {}}, funding={}, hour_span={})
ITEM_FUNCTIONS = (
    "item_1",
    "item_2",
    "item_2_module",
    "item_3",
    "item_4",
    "item_5",
    "item_6",
    "item_6_sharpe",
    "item_7",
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
ITEM_6_KEYS = [
    "form",
    "p",
    "max",
    "sharpeDifference",
    "cellSharpe",
    "baselineSharpe",
    "commonDays",
    "resamples",
    "meanBlockDays",
    "seed",
    "partA",
    "partB",
    "meanOfSeries",
    "printed",
]
NEW_KEYS = ("series", "onDriftFree", "standardErrorRatio", "form", "printed")
NINE = (
    "m1_atlas",
    "x1_cross_section",
    "t1_time_series",
    "c1m_carry_positioning",
    "xs2_flow_activity",
    "k1_combinations",
    "ab1_absorption_retest",
    "dr1_depth_rank",
    "dr2_depth_fade_banded",
)


@pytest.fixture(autouse=True)
def small_segments(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic M1 segments hold a few dozen bars, far under the study's floor: lower the study's floor."""
    monkeypatch.setattr(m1_atlas, "MIN_SEGMENT_BARS", m1t.SMALL_FLOOR)


@pytest.fixture
def few_resamples(monkeypatch: pytest.MonkeyPatch) -> None:
    """Few bootstrap resamples, for the tests that run a whole scan or an item 6."""
    monkeypatch.setattr(scan, "RESAMPLES", base.FAST_RESAMPLES)


# The fake covered study.


def days_of(count: int = N_DAYS) -> np.ndarray:
    return base.DAY0 + np.arange(count, dtype=np.int64) * DAY_MS


DRAWS: dict[str, Callable[[], np.ndarray]] = {
    "cell-alpha": lambda: np.random.default_rng(47_001).normal(0.0004, 0.01, N_DAYS),
    "cell-beta": lambda: np.random.default_rng(47_002).normal(0.0002, 0.012, N_DAYS),
    "arm-alpha": lambda: np.random.default_rng(47_003).normal(0.0003, 0.01, N_DAYS),
    "arm-beta": lambda: np.random.default_rng(47_004).normal(0.0001, 0.012, N_DAYS),
    "base-flat": lambda: np.random.default_rng(47_005).normal(0.0002, 0.008, N_DAYS),
}


def centered_of(drift_free: np.ndarray, scale: float) -> np.ndarray:
    """A series with the mean of `drift_free` and `scale` times its spread: the identity holds to rounding."""
    mean = float(np.mean(drift_free))
    return mean + (drift_free - mean) * scale


def make_series(
    values: np.ndarray,
    *,
    drift_free: np.ndarray | None = None,
    centered: np.ndarray | None = None,
    held: int = 100,
    uncovered: int = 0,
    days: np.ndarray | None = None,
) -> scan.SeriesBuild:
    series_days = days_of(len(values)) if days is None else days
    return scan.SeriesBuild(
        ("A", "B"),
        series_days,
        values,
        values if drift_free is None else drift_free,
        held,
        uncovered,
        uncovered_by_kind={kind: (uncovered if kind == scan.GAP_KINDS[0] else 0) for kind in scan.GAP_KINDS},
        centered=centered,
        centered_days=None if centered is None else series_days.copy(),
    )


def default_series() -> dict[str, scan.SeriesBuild]:
    """A series for every record of the fake study, each holding the identity."""
    out: dict[str, scan.SeriesBuild] = {}
    for record_id, draw in DRAWS.items():
        values = draw()
        free = values - 0.0002
        out[record_id] = make_series(values, drift_free=free, centered=centered_of(free, 0.6))
    return out


def make_spec(**changes: Any) -> scan.StudySpec:
    """A covered study of two cells that share one baseline: five charged records."""
    cells = (
        scan.CellSpec("cell-alpha", "fam", 1, "1d", "arm-alpha", "base-flat"),
        scan.CellSpec("cell-beta", "fam", 2, "1d", "arm-beta", "base-flat"),
    )
    spec = scan.StudySpec(
        name=STUDY,
        logged_name=LOGGED,
        planned_cells=5,
        fitted=False,
        fitted_keys=(),
        eras=("perp",),
        timeframes=("1d",),
        cells=cells,
        config_of=lambda run_dir: {},
        load=lambda config, row: MARKET,
        centered=True,
    )
    assert len(spec.charged_ids) == spec.planned_cells
    return dataclasses.replace(spec, **changes) if changes else spec


def make_rows(spec: scan.StudySpec, run_id: str, kinds: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
    kinds = kinds or {}
    return {
        record_id: {
            "recordId": record_id,
            "runId": run_id,
            "kind": kinds.get(record_id, "trial" if record_id.startswith("cell-") else "control"),
            "commit": "c0ffee",
            "configHash": "h0",
            "figures": [{"label": "perp", "p": 0.5, "extra": {"pSign": 0.01}}],
        }
        for record_id in sorted(spec.charged_ids)
    }


def make_opened(
    spec: scan.StudySpec,
    run_id: str = "run-one",
    changes: Mapping[str, scan.SeriesBuild] | None = None,
    kinds: Mapping[str, str] | None = None,
) -> scan._OpenRun:
    series = default_series()
    series.update(changes or {})
    rows = make_rows(spec, run_id, kinds)
    pick = scan.RunPick(run_id, tuple(rows[record_id] for record_id in sorted(rows)), 5, spec.charged_ids)
    return scan._OpenRun(
        run=pick,
        artifacts=[],
        config={},
        datasets=[],
        market=MARKET,
        rows=rows,
        judged=rows,
        series_of=lambda record_id, timeframe: series[record_id],
    )


@dataclasses.dataclass
class World:
    spec: scan.StudySpec
    opened: dict[str, scan._OpenRun]
    picks: list[scan.RunPick]


def build_world(
    monkeypatch: pytest.MonkeyPatch,
    *,
    spec: scan.StudySpec | None = None,
    changes: Mapping[str, scan.SeriesBuild] | None = None,
    later_changes: Mapping[str, scan.SeriesBuild] | None = None,
) -> World:
    """A registry that holds the fake study, with its run (and a later run when `later_changes` is given) opened in
    memory: `complete_runs`, `trials_of` and `_open_run` are replaced, so that no file of a run is read."""
    spec = spec or make_spec()
    opened = {"run-one": make_opened(spec, "run-one", changes)}
    if later_changes is not None:
        opened["run-two"] = make_opened(spec, "run-two", later_changes)
    picks = [item.run for item in opened.values()]
    monkeypatch.setattr(scan, "STUDIES", {spec.name: spec})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "complete_runs", lambda root, logged_name: list(picks))
    monkeypatch.setattr(scan, "trials_of", lambda root: (100, 100, 100))
    monkeypatch.setattr(scan, "_open_run", lambda root, spec_, run: opened[run.run_id])
    return World(spec, opened, picks)


def record_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace every item function of the scan by a wrapper that records its name and calls the real one."""
    calls: list[str] = []
    for name in ITEM_FUNCTIONS:
        real = getattr(scan, name)

        def wrapper(*args: Any, _name: str = name, _real: Callable[..., Any] = real, **kwargs: Any) -> Any:
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(scan, name, wrapper)
    return calls


def listing(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def assert_no_figure(text: str) -> None:
    """An error text of the new checks holds names and the "6" of "Amendment 6", and no digit of a run."""
    residue = text.replace("Amendment 6", "").replace(STUDY, "")
    assert re.search(r"\d", residue) is None, text
    assert re.search(r"\d\.\d|nan|inf\b", text) is None, text


def same_value(left: Any, right: Any) -> bool:
    if isinstance(left, float) and isinstance(right, float) and math.isnan(left) and math.isnan(right):
        return True
    return bool(left == right)


# 1. The registry field and its check


def test_the_registry_at_the_merge_commit_passes_the_check() -> None:
    assert scan.check_centered(scan.STUDIES) is None
    assert scan.NOT_COVERED_AT_APPROVAL == scan.SIGNED_ONLY
    assert len(scan.NEVER_CENTERED) == 9 and set(NINE) == set(scan.NEVER_CENTERED)
    assert scan.NOT_COVERED_AT_APPROVAL <= scan.NEVER_CENTERED


def test_the_field_is_the_last_one_of_the_spec_and_of_the_series_and_defaults_to_none() -> None:
    assert [f.name for f in dataclasses.fields(scan.StudySpec)][-1] == "centered"
    assert dataclasses.fields(scan.StudySpec)[-1].default is None
    assert [f.name for f in dataclasses.fields(scan.SeriesBuild)][-2:] == ["centered", "centered_days"]
    assert dataclasses.fields(scan.SeriesBuild)[-2].default is None
    assert dataclasses.fields(scan.SeriesBuild)[-1].default is None


def test_the_seven_closed_studies_hold_no_value_and_read_as_not_covered() -> None:
    for name in scan.NOT_COVERED_AT_APPROVAL:
        assert scan.STUDIES[name].centered is None, name
        assert scan.is_covered(scan.STUDIES[name]) is False, name


def test_is_covered_is_true_only_for_exactly_true() -> None:
    assert scan.is_covered(make_spec(centered=True)) is True
    assert scan.is_covered(make_spec(centered=False)) is False
    assert scan.is_covered(make_spec(centered=None)) is False
    assert scan.is_covered(make_spec(centered=1)) is False  # type: ignore[arg-type]


def registry_with(name: str, **changes: Any) -> dict[str, scan.StudySpec]:
    """The shipped registry with one entry changed (when it exists) or added as a copy of M1's entry."""
    registry = dict(scan.STUDIES)
    registry[name] = dataclasses.replace(registry.get(name, scan.STUDIES["m1_atlas"]), name=name, **changes)
    return registry


@pytest.mark.parametrize("name", sorted(scan.NOT_COVERED_AT_APPROVAL))
@pytest.mark.parametrize("value", [True, False])
def test_a_study_that_existed_at_the_approval_may_carry_no_value(name: str, value: bool) -> None:
    with pytest.raises(scan.ScanError) as caught:
        scan.check_centered(registry_with(name, centered=value))

    assert name in str(caught.value)


@pytest.mark.parametrize("value", [None, 0, 1, "yes", "True"])
def test_a_later_study_needs_exactly_true_or_false(value: Any) -> None:
    with pytest.raises(scan.ScanError) as caught:
        scan.check_centered(registry_with("a6_later", centered=value))

    assert "a6_later" in str(caught.value)


def test_a_later_study_with_false_passes_and_reads_as_not_covered() -> None:
    registry = registry_with("a6_later", centered=False)

    assert scan.check_centered(registry) is None
    assert scan.is_covered(registry["a6_later"]) is False


def test_a_later_study_with_true_passes_when_it_is_not_a_book_study_and_reads_as_covered() -> None:
    registry = registry_with("a6_later", centered=True, book=False)

    assert scan.check_centered(registry) is None
    assert scan.is_covered(registry["a6_later"]) is True


def test_a_book_study_may_not_carry_true() -> None:
    with pytest.raises(scan.ScanError) as caught:
        scan.check_centered(registry_with("a6_later", centered=True, book=True))

    assert "a6_later" in str(caught.value) and "book" in str(caught.value)
    assert scan.check_centered(registry_with("a6_later", centered=False, book=True)) is None


@pytest.mark.parametrize("name", NINE)
def test_all_nine_never_centered_names_are_refused_with_true(name: str) -> None:
    with pytest.raises(scan.ScanError) as caught:
        scan.check_centered(registry_with(name, centered=True))

    assert name in str(caught.value)


@pytest.mark.parametrize("name", ["dr1_depth_rank", "dr2_depth_fade_banded"])
def test_dr1_and_dr2_may_carry_false_but_never_true(name: str) -> None:
    assert scan.check_centered(registry_with(name, centered=False)) is None


# 2. The centered series by hand


def hand_terms() -> dict[str, scan.CoinTerms]:
    d0, d1, d2 = (base.DAY0 + k * DAY_MS for k in range(3))
    return {
        "A": scan.CoinTerms(
            days=np.array([d0, d1, d2]),
            net=np.array([0.010, -0.004, 0.002]),
            simple=np.array([0.020, -0.010, 0.004]),
            pbar=0.5,
        ),
        "B": scan.CoinTerms(
            days=np.array([d0, d2]), net=np.array([0.006, 0.001]), simple=np.array([0.012, -0.002]), pbar=-0.25
        ),
        # A day with a funding charge and no bar: its simple return is 0.0.
        "C": scan.CoinTerms(days=np.array([d1]), net=np.array([-0.002]), simple=np.array([0.0]), pbar=0.7),
    }


def test_centered_series_two_coins_three_days_by_hand() -> None:
    days = days_of(3)
    # N is 4: three coins have bars, a fourth coin of the N has none and adds nothing.
    # Day 0: A 0.010 - 0.5 * 0.020 = 0.000, B 0.006 + 0.25 * 0.012 = 0.009, total 0.009, over 4 is 0.00225.
    # Day 1: A -0.004 + 0.5 * 0.010 = 0.001, C -0.002 - 0.7 * 0.0 = -0.002, total -0.001, over 4 is -0.00025.
    # Day 2: A 0.002 - 0.5 * 0.004 = 0.000, B 0.001 - 0.25 * 0.002 = 0.0005, total 0.0005, over 4 is 0.000125.
    expected = [0.00225, -0.00025, 0.000125]

    found = scan.centered_series(days, hand_terms(), 4)

    assert found.tolist() == pytest.approx(expected, abs=1e-15, rel=0)
    assert found.shape == (3,)


def test_centered_series_a_coin_with_no_bar_adds_nothing_and_no_coin_gives_zeros() -> None:
    days = days_of(3)

    assert scan.centered_series(days, {}, 5).tolist() == [0.0, 0.0, 0.0]
    one = {"A": hand_terms()["A"]}
    assert scan.centered_series(days, one, 1).tolist() == pytest.approx([0.0, 0.001, 0.0], abs=1e-15)


@pytest.mark.parametrize("n_coins", [0, -1, 2, 2.5, True, "4"])
def test_centered_series_refuses_a_bad_n_coins(n_coins: Any) -> None:
    # Three coins are given, so 2 is under their number.
    with pytest.raises(scan.ScanError, match="n_coins"):
        scan.centered_series(days_of(3), hand_terms(), n_coins)


def test_centered_series_refuses_days_that_do_not_increase() -> None:
    days = days_of(3)
    for bad in (np.array([days[0], days[0], days[2]]), days[::-1].copy()):
        with pytest.raises(scan.ScanError, match="days are not strictly increasing"):
            scan.centered_series(bad, hand_terms(), 4)


def test_centered_series_refuses_arrays_of_different_length() -> None:
    terms = hand_terms()
    terms["B"] = dataclasses.replace(terms["B"], simple=np.array([0.012]))

    with pytest.raises(scan.ScanError, match="B differ in length"):
        scan.centered_series(days_of(3), terms, 4)


def test_centered_series_refuses_coin_days_that_do_not_increase() -> None:
    terms = hand_terms()
    d0 = int(days_of(3)[0])
    terms["B"] = dataclasses.replace(terms["B"], days=np.array([d0, d0]))

    with pytest.raises(scan.ScanError, match="days of B are not strictly increasing"):
        scan.centered_series(days_of(3), terms, 4)


def test_centered_series_refuses_a_coin_day_that_is_not_a_day_of_the_series() -> None:
    terms = hand_terms()
    last = int(days_of(3)[2])
    inside = dataclasses.replace(terms["B"], days=np.array([last - DAY_MS // 2, last]))
    beyond = dataclasses.replace(terms["B"], days=np.array([last, last + DAY_MS]))

    for broken in (inside, beyond):
        with pytest.raises(scan.ScanError, match="B holds a day that is not one of the days"):
            scan.centered_series(days_of(3), {**terms, "B": broken}, 4)


@pytest.mark.parametrize("field", ["pbar", "net", "simple"])
@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_centered_series_refuses_a_value_that_is_not_finite(field: str, bad: float) -> None:
    terms = hand_terms()
    broken = dataclasses.replace(terms["A"], **{field: bad if field == "pbar" else np.array([bad, 0.0, 0.0])})

    with pytest.raises(scan.ScanError, match="not finite") as caught:
        scan.centered_series(days_of(3), {**terms, "A": broken}, 4)

    assert_no_figure(str(caught.value))


# 3. The centered series against a reference written from the words of A6.2

PANEL_COINS = 10
PANEL_DAYS = 60
BARS_PER_DAY = 6
SIDE_COST = 0.0005


@dataclasses.dataclass(frozen=True)
class PlantedCoin:
    day: np.ndarray  # the UTC day start of each bar, ms, in bar order
    r: np.ndarray  # the log return of each bar


def plant_panel() -> list[PlantedCoin]:
    """Ten coins: drifts that differ by coin, coin 7 with a negative drift, coin 3 listed on day 20, coin 5 with about
    8 percent of its bars missing."""
    returns = np.random.default_rng(47_010)
    dropping = np.random.default_rng(47_014)
    coins = []
    for k in range(PANEL_COINS):
        drift = -0.0004 if k == 7 else 0.0001 * (k + 1)
        first_day = 20 if k == 3 else 0
        day_index = np.repeat(np.arange(first_day, PANEL_DAYS), BARS_PER_DAY)
        if k == 5:
            day_index = day_index[dropping.random(len(day_index)) > 0.08]
        r = returns.normal(drift, 0.01, len(day_index))
        coins.append(PlantedCoin(base.DAY0 + day_index.astype(np.int64) * DAY_MS, r))
    return coins


def plant_positions(coins: list[PlantedCoin], net_short: bool) -> list[np.ndarray]:
    """The position of each coin on each bar, planted from a draw that never reads a return: runs of 1 to 11 bars at a
    level drawn from long, short, flat and half sizes (an entry or an exit inside a bar)."""
    levels = np.array([-1.0, 0.0, 1.0, 0.5, -0.5])
    if net_short:
        rng = np.random.default_rng(47_012)
        weights = [0.45, 0.25, 0.05, 0.0, 0.25]
    else:
        rng = np.random.default_rng(47_011)
        weights = [0.25, 0.25, 0.30, 0.10, 0.10]
    positions = []
    for coin in coins:
        w = np.empty(len(coin.r))
        i = 0
        while i < len(w):
            run = int(rng.integers(1, 12))
            w[i : i + run] = rng.choice(levels, p=weights)
            i += run
        positions.append(w)
    return positions


def side_costs(w: np.ndarray) -> np.ndarray:
    """A cost on every bar where the position changes: the entry bars and the exit bars."""
    return SIDE_COST * np.abs(np.diff(w, prepend=0.0))


def reference_by_day(coins: list[PlantedCoin], positions: list[np.ndarray], centered: bool) -> dict[int, float]:
    """A2's definition, bar by bar in plain Python: each bar's term of the series (w * (exp(r) - 1) less its cost), less
    pbar times (exp(r) - 1) for the centered series, or with m taken out of the position for the drift-free series,
    summed by day and over the coins and divided by N."""
    out: dict[int, float] = {}
    for coin, w in zip(coins, positions, strict=True):
        cost = side_costs(w)
        simple = [math.expm1(r) for r in coin.r.tolist()]
        pbar = sum(w.tolist()) / len(simple)
        m = sum(simple) / len(simple)
        for day, wi, si, ci in zip(coin.day.tolist(), w.tolist(), simple, cost.tolist(), strict=True):
            term = (wi * si - ci) - pbar * si if centered else wi * (si - m) - ci
            out[day] = out.get(day, 0.0) + term / PANEL_COINS
    return out


def terms_of(coin: PlantedCoin, w: np.ndarray) -> scan.CoinTerms:
    """The inputs the builder of a covered study supplies, summed by day with numpy."""
    days, inverse = np.unique(coin.day, return_inverse=True)
    simple = np.expm1(coin.r)
    return scan.CoinTerms(
        days=days,
        net=np.bincount(inverse, weights=w * simple - side_costs(w), minlength=len(days)),
        simple=np.bincount(inverse, weights=simple, minlength=len(days)),
        pbar=float(np.mean(w)),
    )


@pytest.mark.parametrize("net_short", [False, True])
def test_centered_series_equals_the_reference_day_by_day_and_has_the_mean_of_the_drift_free_series(
    net_short: bool,
) -> None:
    coins = plant_panel()
    positions = plant_positions(coins, net_short)
    assert len({int(len(c.r)) for c in coins}) > 1  # the late listing and the missing bars give coins other lengths
    if net_short:
        assert float(np.mean(np.concatenate(positions))) < -0.2  # the cell is net short
    days = np.unique(np.concatenate([c.day for c in coins]))
    terms = {f"COIN{k}": terms_of(coin, w) for k, (coin, w) in enumerate(zip(coins, positions, strict=True))}

    found = scan.centered_series(days, terms, PANEL_COINS)

    expected = reference_by_day(coins, positions, centered=True)
    assert set(expected) == set(days.tolist())
    np.testing.assert_allclose(found, [expected[d] for d in days.tolist()], rtol=0, atol=1e-12)
    drift_free = reference_by_day(coins, positions, centered=False)
    assert abs(float(np.mean(found)) - float(np.mean([drift_free[d] for d in days.tolist()]))) <= 1e-12
    # The series are not the same series: the identity is about the means only.
    assert not np.allclose(found, [drift_free[d] for d in days.tolist()], rtol=0, atol=1e-9)


# 4. The identity check


def test_check_identity_passes_when_every_eligible_cell_holds_the_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world(monkeypatch)

    assert scan.check_identity(world.spec, world.opened["run-one"], set(), []) is None


def test_check_identity_refuses_a_cell_without_a_centered_series_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = dataclasses.replace(default_series()["cell-beta"], centered=None)
    world = build_world(monkeypatch, changes={"cell-beta": broken})

    with pytest.raises(scan.ScanError) as caught:
        scan.check_identity(world.spec, world.opened["run-one"], set(), [])

    assert str(caught.value) == (
        f"the reader of {STUDY} returns no centered series for cell-beta: the module is refused as a whole"
    )
    assert_no_figure(str(caught.value))


def test_check_identity_refuses_a_mean_that_is_off_by_one_in_a_billion_with_an_exact_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    series = default_series()["cell-beta"]
    off = dataclasses.replace(series, centered=series.centered + 1e-9)
    world = build_world(monkeypatch, changes={"cell-beta": off})

    with pytest.raises(scan.ScanError) as caught:
        scan.check_identity(world.spec, world.opened["run-one"], set(), [])

    assert str(caught.value) == f"the identity of Amendment 6 fails for cell-beta of {STUDY}"
    assert_no_figure(str(caught.value))


def test_check_identity_accepts_a_mean_that_is_off_by_less_than_the_tolerance(monkeypatch: pytest.MonkeyPatch) -> None:
    series = default_series()["cell-beta"]
    near = dataclasses.replace(series, centered=series.centered + 1e-13)
    world = build_world(monkeypatch, changes={"cell-beta": near})

    assert scan.IDENTITY_TOLERANCE == 1e-12
    assert scan.check_identity(world.spec, world.opened["run-one"], set(), []) is None


def test_check_identity_skips_a_cell_that_is_not_judged_even_when_its_series_is_wrong() -> None:
    series = default_series()["cell-alpha"]
    wrong = dataclasses.replace(series, centered=series.centered + 1e-3)
    for kinds, listed, closed in (
        ({"cell-alpha": "control"}, set(), []),
        ({}, {"cell-alpha"}, []),
        ({}, set(), ["cell-a*"]),
    ):
        spec = make_spec()
        opened = make_opened(spec, "run-one", {"cell-alpha": wrong}, kinds)

        assert scan.check_identity(spec, opened, listed, closed) is None
    # The same wrong series is refused when the cell is judged.
    spec = make_spec()
    with pytest.raises(scan.ScanError, match="cell-alpha"):
        scan.check_identity(spec, make_opened(spec, "run-one", {"cell-alpha": wrong}), set(), [])


def test_check_identity_skips_a_cell_whose_series_has_no_series() -> None:
    series = default_series()["cell-alpha"]
    gappy = dataclasses.replace(series, centered=None, uncovered_coin_days=50)
    assert not gappy.has_series
    spec = make_spec()

    assert scan.check_identity(spec, make_opened(spec, "run-one", {"cell-alpha": gappy}), set(), []) is None


def test_check_identity_refuses_a_centered_series_of_another_length_or_with_a_value_that_is_not_finite() -> None:
    spec = make_spec()
    series = default_series()["cell-alpha"]
    cases = {
        "short": dataclasses.replace(series, centered=series.centered[:-1]),
        "nan": dataclasses.replace(series, centered=np.where(np.arange(N_DAYS) == 3, np.nan, series.centered)),
        "inf": dataclasses.replace(series, centered=np.where(np.arange(N_DAYS) == 3, np.inf, series.centered)),
    }
    for name, broken in cases.items():
        with pytest.raises(scan.ScanError) as caught:
            scan.check_identity(spec, make_opened(spec, "run-one", {"cell-alpha": broken}), set(), [])

        message = str(caught.value)
        assert "cell-alpha" in message and STUDY in message and "refused as a whole" in message, name
        assert_no_figure(message)


def test_check_identity_refuses_a_centered_series_without_a_day_list_as_a_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = dataclasses.replace(default_series()["cell-beta"], centered_days=None)
    world = build_world(monkeypatch, changes={"cell-beta": broken})

    with pytest.raises(scan.ScanError) as caught:
        scan.check_identity(world.spec, world.opened["run-one"], set(), [])

    assert str(caught.value) == (
        f"the reader of {STUDY} gives no day list for the centered series of cell-beta: "
        "the module is refused as a whole"
    )
    assert_no_figure(str(caught.value))


def test_check_identity_refuses_a_centered_series_formed_on_other_days_of_the_same_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    series = default_series()["cell-beta"]
    cases = {
        "shifted by a day": series.days + DAY_MS,
        "reversed": series.days[::-1].copy(),
    }
    for name, other_days in cases.items():
        assert len(other_days) == len(series.days) and not np.array_equal(other_days, series.days), name
        broken = dataclasses.replace(series, centered_days=other_days)
        world = build_world(monkeypatch, changes={"cell-beta": broken})

        with pytest.raises(scan.ScanError) as caught:
            scan.check_identity(world.spec, world.opened["run-one"], set(), [])

        assert str(caught.value) == (
            f"the centered series of cell-beta of {STUDY} was not formed on the days of its series: "
            "the module is refused as a whole"
        ), name
        assert_no_figure(str(caught.value))


class _EqualToAll:
    """An object that calls itself equal to anything, so an array of them passes `np.array_equal` against any days."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = object.__hash__


def test_check_identity_refuses_a_day_list_that_is_not_a_plain_int64_array(monkeypatch: pytest.MonkeyPatch) -> None:
    series = default_series()["cell-beta"]
    fooling = np.empty(len(series.days), dtype=object)
    fooling[:] = [_EqualToAll() for _ in range(len(series.days))]
    cases = {
        "objects equal to every day": fooling,
        "the same days as floats": series.days.astype(np.float64),
        "the same days as unsigned integers": series.days.astype(np.uint64),
        "the same days in a masked array with one day masked": np.ma.MaskedArray(
            series.days, mask=np.arange(len(series.days)) == 3
        ),
    }
    for name, other_days in cases.items():
        assert np.array_equal(other_days, series.days), name
        broken = dataclasses.replace(series, centered_days=other_days)
        world = build_world(monkeypatch, changes={"cell-beta": broken})

        with pytest.raises(scan.ScanError) as caught:
            scan.check_identity(world.spec, world.opened["run-one"], set(), [])

        assert str(caught.value) == (
            f"the centered series of cell-beta of {STUDY} was not formed on the days of its series: "
            "the module is refused as a whole"
        ), name
        assert_no_figure(str(caught.value))


def test_check_identity_accepts_a_day_list_equal_to_the_days_in_another_array(monkeypatch: pytest.MonkeyPatch) -> None:
    series = default_series()["cell-beta"]
    same = dataclasses.replace(series, centered_days=series.days.copy())
    assert same.centered_days is not same.days
    world = build_world(monkeypatch, changes={"cell-beta": same})

    assert scan.check_identity(world.spec, world.opened["run-one"], set(), []) is None


def test_check_centered_docstring_names_the_rank_case() -> None:
    doc = scan.check_centered.__doc__ or ""

    assert "chosen by rank" in doc
    assert "states by name" in doc


def test_check_identity_counts_a_series_of_no_day_and_a_mean_that_is_not_a_number_as_a_miss() -> None:
    spec = make_spec()
    empty = scan.SeriesBuild(
        ("A",),
        np.empty(0, np.int64),
        np.empty(0),
        np.empty(0),
        0,
        0,
        centered=np.empty(0),
        centered_days=np.empty(0, np.int64),
    )
    series = default_series()["cell-alpha"]
    free_nan = dataclasses.replace(series, drift_free=np.where(np.arange(N_DAYS) == 3, np.nan, series.drift_free))

    for broken in (empty, free_nan):
        with pytest.raises(scan.ScanError, match="the identity of Amendment 6 fails for cell-alpha"):
            scan.check_identity(spec, make_opened(spec, "run-one", {"cell-alpha": broken}), set(), [])


def test_check_identity_is_for_a_covered_study_only() -> None:
    spec = make_spec(centered=False)

    with pytest.raises(scan.ScanError, match=f"{STUDY} is not one"):
        scan.check_identity(spec, make_opened(spec), set(), [])


# The refactor of `_judge_cell`: the first five returns moved to `_not_judged` without a change.


@pytest.mark.parametrize(
    "case", ["not a trial", "timeframe", "listed before", "closed", "no perp segment"], ids=lambda c: c
)
def test_not_judged_returns_what_judge_cell_returned_before(case: str) -> None:
    spec = make_spec()
    cell = spec.cells[0]
    kinds: dict[str, str] = {}
    listed: set[str] = set()
    closed: list[str] = []
    if case == "not a trial":
        kinds = {cell.record_id: "control"}
    elif case == "timeframe":
        spec = dataclasses.replace(spec, timeframes=("4h",))
    elif case == "listed before":
        listed = {cell.record_id}
    elif case == "closed":
        closed = ["cell-*"]
    rows = make_rows(spec, "run-one", kinds)
    if case == "no perp segment":
        rows[cell.record_id]["figures"] = []

    def never(record_id: str, timeframe: str) -> scan.SeriesBuild:
        raise AssertionError("an excluded cell builds no series")

    skipped = scan._not_judged(cell, spec, rows, MARKET, listed, closed)

    assert skipped is not None and skipped.status in ("excluded", "ineligible")
    assert scan._judge_cell(cell, spec, rows, {}, never, MARKET, 100, 100, listed, closed) == skipped
    if case == "no perp segment":
        assert skipped.status == "ineligible" and skipped.reason == "the run holds no perp segment for this cell"
    elif case == "closed":
        assert skipped.reason == "in a neighbour set that a sealed read closed (closed.json)"
    elif case == "listed before":
        assert skipped.reason == "listed by an earlier scan record"
    elif case == "not a trial":
        assert skipped.reason == "not a record of kind trial"
    else:
        assert "under the floor of 250" in skipped.reason


def test_not_judged_is_none_for_a_cell_that_is_judged() -> None:
    spec = make_spec()

    assert scan._not_judged(spec.cells[0], spec, make_rows(spec, "run-one"), MARKET, set(), []) is None


# 5. run_scan refuses a covered module as a whole


def test_run_scan_on_a_covered_study_that_misses_the_identity_raises_and_computes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    series = default_series()["cell-beta"]
    off = dataclasses.replace(series, centered=series.centered + 1e-9)
    build_world(monkeypatch, changes={"cell-beta": off})
    calls = record_calls(monkeypatch)

    with pytest.raises(scan.ScanError) as caught:
        scan.run_scan(tmp_path, STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    assert str(caught.value) == f"the identity of Amendment 6 fails for cell-beta of {STUDY}"
    assert calls == []
    assert not (tmp_path / scan.SCANS_DIR).exists() and listing(tmp_path) == []


def test_run_scan_checks_the_later_run_too_before_it_judges_any_cell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    series = default_series()["cell-alpha"]
    off = dataclasses.replace(series, centered=None)
    build_world(monkeypatch, later_changes={"cell-alpha": off})
    calls = record_calls(monkeypatch)

    with pytest.raises(scan.ScanError, match="no centered series for cell-alpha"):
        scan.run_scan(
            tmp_path, STUDY, PROGRAM_COUNT, replacement="run-two", defect_note="a note", now=lambda: base.SCAN_NOW
        )

    assert calls == [] and listing(tmp_path) == []


def test_run_scan_on_a_covered_study_that_holds_the_identity_writes_both_records_with_the_new_figures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    build_world(monkeypatch)

    paths = scan.run_scan(tmp_path, STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    eligible = [cell for cell in record["cells"] if cell["status"] == "eligible"]
    assert [cell["recordId"] for cell in eligible] == ["cell-alpha", "cell-beta"]
    for cell in eligible:
        two, six = cell["items"]["2"]["figure"], cell["items"]["6"]["figure"]
        assert two["series"] == "centered" and "onDriftFree" in two and "standardErrorRatio" in two
        assert two["onDriftFree"]["note"] == "item 2 on the drift-free series does not decide"
        assert list(six) == ITEM_6_KEYS and six["form"] == "sharpe" and six["resamples"] == base.FAST_RESAMPLES
        assert list(six["printed"]) == ["note", "signed", "regression"]
    for path in paths:
        text = path.read_text(encoding="utf-8").lower()
        assert [word for word in scan.FORBIDDEN_WORDS if word in text] == []
        assert "confirm" not in text and "valid" not in text


def test_evaluate_run_is_open_run_and_judge_run_in_that_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    world = build_world(monkeypatch)
    options = {"trials": TRIALS, "program_count": PROGRAM_COUNT, "listed_before": set(), "closed": []}

    through_evaluate = scan.evaluate_run(tmp_path, world.spec, world.picks[0], **options)
    through_parts = scan._judge_run(world.spec, world.opened["run-one"], **options)

    assert list(through_evaluate.outcomes) == list(through_parts.outcomes) == ["cell-alpha", "cell-beta"]
    for record_id, outcome in through_evaluate.outcomes.items():
        assert outcome.status == through_parts.outcomes[record_id].status == "eligible"
        for number in range(1, 8):
            assert outcome.items[number].as_json() == through_parts.outcomes[record_id].items[number].as_json()
    assert through_evaluate.run is world.picks[0]


# 6. The check-only command


def out_root_with_a_file(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    (out / "runs.jsonl").write_text("{}\n", encoding="utf-8")
    return out


def test_scan_check_passes_prints_one_line_calls_no_item_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build_world(monkeypatch)
    calls = record_calls(monkeypatch)
    out = out_root_with_a_file(tmp_path)
    before = listing(out)

    code = scan_check.main(["--out-root", str(out), "--study", STUDY])

    captured = capsys.readouterr()
    assert code == 0 and captured.out == "identity check passed\n" and captured.err == ""
    assert calls == [] and listing(out) == before == ["runs.jsonl"]


def test_scan_check_on_a_miss_returns_2_and_prints_one_line_to_stderr_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    series = default_series()["cell-beta"]
    build_world(monkeypatch, changes={"cell-beta": dataclasses.replace(series, centered=series.centered + 1e-9)})
    calls = record_calls(monkeypatch)
    out = out_root_with_a_file(tmp_path)
    before = listing(out)

    code = scan_check.main(["--out-root", str(out), "--study", STUDY])

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err == f"identity check refused: the identity of Amendment 6 fails for cell-beta of {STUDY}\n"
    assert len(captured.err.splitlines()) == 1 and calls == [] and listing(out) == before


def test_scan_check_checks_both_runs_when_a_replacement_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    series = default_series()["cell-alpha"]
    broken = dataclasses.replace(series, centered=None)
    build_world(monkeypatch, later_changes={"cell-alpha": broken})
    out = out_root_with_a_file(tmp_path)

    code = scan_check.main(
        ["--out-root", str(out), "--study", STUDY, "--replacement", "run-two", "--defect-note", "a note"]
    )

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err.startswith("identity check refused: the reader of a6_covered returns no centered series")


def test_scan_check_on_a_study_that_is_not_covered_returns_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build_world(monkeypatch, spec=make_spec(centered=False))
    out = out_root_with_a_file(tmp_path)

    code = scan_check.main(["--out-root", str(out), "--study", STUDY])

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err.startswith("identity check refused:") and "not covered" in captured.err
    assert listing(out) == ["runs.jsonl"]


def test_scan_check_on_a_study_that_is_not_registered_returns_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    build_world(monkeypatch)

    code = scan_check.main(["--out-root", str(out_root_with_a_file(tmp_path)), "--study", "a6_other"])

    captured = capsys.readouterr()
    assert code == 2 and captured.out == "" and captured.err.startswith("identity check refused:")


def test_scan_check_shows_only_the_kind_of_any_other_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*args: Any, **kwargs: Any) -> None:
        raise ValueError("a figure of the run, 0.123456")

    monkeypatch.setattr(scan, "check_only", failing)

    code = scan_check.main(["--out-root", str(out_root_with_a_file(tmp_path)), "--study", STUDY])

    captured = capsys.readouterr()
    assert code == 2 and captured.out == "" and captured.err == "identity check failed: ValueError\n"


def test_check_only_returns_nothing_and_refuses_an_unregistered_study(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    build_world(monkeypatch)

    assert scan.check_only(tmp_path, STUDY) is None
    with pytest.raises(scan.ScanError, match="not in the registry"):
        scan.check_only(tmp_path, "a6_other")
    assert listing(tmp_path) == []


# 7. The p of the difference of two Sharpe ratios


def two_series() -> tuple[np.ndarray, np.ndarray]:
    return (
        np.random.default_rng(47_020).normal(0.0006, 0.01, 80),
        np.random.default_rng(47_021).normal(0.0002, 0.012, 80),
    )


def test_sharpe_difference_p_of_equal_series_is_zero_and_one() -> None:
    x, _ = two_series()

    p, d, s_cell, s_base = scan.sharpe_difference_p(x, x.copy(), 40)

    assert d == 0.0 and p == 1.0 and s_cell == s_base == r4_stats.per_period_sharpe(x)


def test_sharpe_difference_p_gives_the_same_four_numbers_on_every_call() -> None:
    x, y = two_series()

    first = scan.sharpe_difference_p(x, y, 50)

    assert scan.sharpe_difference_p(x, y, 50) == first
    assert scan.sharpe_difference_p(x, y, 50, seed=47_022) == scan.sharpe_difference_p(x, y, 50, seed=47_022)


def reference_p(cell: np.ndarray, baseline: np.ndarray, draws: int, gen: np.random.Generator) -> tuple[float, float]:
    """A6.3 part (a) written from its words: one generator, made by the caller from a literal seed, passed to every
    call in order, the same days from both series, the two Sharpes taken again, D* less D at or above D counted."""
    n = len(cell)
    d = r4_stats.per_period_sharpe(cell) - r4_stats.per_period_sharpe(baseline)
    count = 0
    for _ in range(draws):
        picked = r4_stats.stationary_bootstrap_indices(n, 20, gen)
        d_star = r4_stats.per_period_sharpe(cell[picked]) - r4_stats.per_period_sharpe(baseline[picked])
        if d_star - d >= d:
            count += 1
    return (1 + count) / (draws + 1), d


def test_sharpe_difference_p_equals_a_reference_loop_on_300_resamples_and_a_test_seed() -> None:
    x, y = two_series()

    p, d, s_cell, s_base = scan.sharpe_difference_p(x, y, 300, seed=47_023)

    expected_p, expected_d = reference_p(x, y, 300, np.random.default_rng(47_023))
    assert p == expected_p and d == expected_d
    assert s_cell == r4_stats.per_period_sharpe(x) and s_base == r4_stats.per_period_sharpe(y)
    assert d == s_cell - s_base
    assert 0.0 < p <= 1.0 and (p * 301) == pytest.approx(round(p * 301), abs=1e-9)


def test_sharpe_difference_p_uses_the_seed_it_is_given() -> None:
    x, y = two_series()

    other = scan.sharpe_difference_p(x, y, 300, seed=47_024)

    assert other[0] == reference_p(x, y, 300, np.random.default_rng(47_024))[0]


def test_a_series_with_no_spread_has_a_sharpe_of_zero_in_every_resample() -> None:
    # Values that are exact in binary, so that the mean of the constant series is exact and its spread exactly zero.
    constant = np.full(40, 0.25)
    varied = np.random.default_rng(47_025).normal(0.001, 0.01, 40)

    p, d, s_cell, s_base = scan.sharpe_difference_p(constant, varied, 80, seed=47_026)

    assert s_cell == 0.0 and d == -s_base and s_base == r4_stats.per_period_sharpe(varied)
    # The same count by hand: the cell's Sharpe is 0.0 on every resample, so D* is minus the baseline's.
    gen = np.random.default_rng(47_026)
    count = 0
    for _ in range(80):
        picked = r4_stats.stationary_bootstrap_indices(40, 20, gen)
        d_star = 0.0 - r4_stats.per_period_sharpe(varied[picked])
        if d_star - d >= d:
            count += 1
    assert p == (1 + count) / 81
    both = scan.sharpe_difference_p(constant, np.full(40, 0.5), 30)
    assert both[0] == 1.0 and both[1] == 0.0


def test_sharpe_difference_p_reads_the_scan_resamples_when_none_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    x, y = two_series()
    monkeypatch.setattr(scan, "RESAMPLES", 25)

    p = scan.sharpe_difference_p(x, y)[0]

    assert p * 26 == pytest.approx(round(p * 26), abs=1e-9) and p >= 1 / 26


def test_the_default_seed_of_sharpe_difference_p_is_the_seed_of_the_scan() -> None:
    parameters = inspect.signature(scan.sharpe_difference_p).parameters

    assert list(parameters) == ["cell", "baseline", "resamples", "seed"]
    assert parameters["seed"].default == scan.SEED and parameters["resamples"].default is None


def test_sharpe_difference_p_refuses_series_of_unequal_length_or_under_two_days() -> None:
    x, y = two_series()

    for bad in ((x, y[:-1]), (x[:1], y[:1]), (x[:0], y[:0])):
        with pytest.raises(scan.ScanError, match="two series of one length of at least 2 days"):
            scan.sharpe_difference_p(*bad, 10)


# 8. Item 6 of a covered study


def noise_below_zero() -> np.ndarray:
    """A series with a mean of exactly minus 0.0003."""
    x = np.random.default_rng(47_030).normal(0.0, 0.01, 250)
    return x - x.mean() - 0.0003


def noise_above_zero() -> np.ndarray:
    """A series with a mean of exactly plus 0.0003."""
    x = np.random.default_rng(47_031).normal(0.0, 0.01, 250)
    return x - x.mean() + 0.0003


def plain(values: np.ndarray, **changes: Any) -> scan.SeriesBuild:
    return make_series(values, **changes)


def test_item_6_sharpe_early_fails_equal_those_of_item_6() -> None:
    cell = plain(noise_above_zero())
    shifted = days_of(250) + 1_000 * DAY_MS
    one_day = np.concatenate([days_of(250)[-1:], days_of(250)[-1] + DAY_MS * np.arange(1, 5)])
    cases = {
        "no baseline": None,
        "a baseline without a series": plain(noise_below_zero(), held=100, uncovered=10),
        "no common day": plain(noise_below_zero(), days=shifted),
        "one common day": plain(noise_below_zero()[:5], days=one_day),
    }
    for name, baseline in cases.items():
        covered = scan.item_6_sharpe(cell, baseline)
        signed = scan.item_6(cell, baseline)

        assert covered.outcome == signed.outcome == "fail", name
        assert covered.note == signed.note and covered.figure == signed.figure, name


@pytest.mark.parametrize(
    ("name", "cell_values", "shift", "part_a", "part_b", "outcome"),
    [
        ("a true, b false", noise_below_zero, -0.002, True, False, "fail"),
        ("a false, b true", noise_above_zero, 0.002, False, True, "fail"),
        ("both true", noise_above_zero, -0.002, True, True, "pass"),
        ("both false", noise_below_zero, 0.002, False, False, "fail"),
    ],
)
def test_item_6_sharpe_needs_both_parts(
    few_resamples: None,
    name: str,
    cell_values: Callable[[], np.ndarray],
    shift: float,
    part_a: bool,
    part_b: bool,
    outcome: str,
) -> None:
    # The baseline is the cell plus a constant, so the difference of the Sharpe ratios is minus the constant over the
    # cell's spread on every resample, up to the resample's own spread: a p of 1 / 61 or a p of 1.
    values = cell_values()
    cell, baseline = plain(values), plain(values + shift)

    item = scan.item_6_sharpe(cell, baseline)

    figure = item.figure
    assert (figure["partA"], figure["partB"], item.outcome) == (part_a, part_b, outcome), name
    assert figure["p"] <= scan.BASELINE_P_MAX if part_a else figure["p"] > scan.BASELINE_P_MAX
    assert figure["meanOfSeries"] == float(np.mean(values)) and (figure["meanOfSeries"] > 0.0) == part_b
    assert figure["sharpeDifference"] == pytest.approx(figure["cellSharpe"] - figure["baselineSharpe"], abs=1e-15)


def test_item_6_sharpe_holds_every_key_and_the_signed_figure_beside(few_resamples: None) -> None:
    values = noise_above_zero()
    cell, baseline = plain(values), plain(values - 0.002)

    item = scan.item_6_sharpe(cell, baseline)

    figure = item.figure
    assert list(figure) == ITEM_6_KEYS
    assert figure["form"] == "sharpe" and figure["max"] == scan.BASELINE_P_MAX
    assert figure["commonDays"] == 250 and figure["resamples"] == base.FAST_RESAMPLES
    assert figure["meanBlockDays"] == scan.MEAN_BLOCK_DAYS and figure["seed"] == scan.SEED
    assert list(figure["printed"]) == ["note", "signed", "regression"]
    assert figure["printed"]["note"] == scan.DOES_NOT_DECIDE
    assert figure["printed"]["signed"] == scan.item_6(cell, baseline).figure
    assert list(figure["printed"]["regression"]) == ["slope", "intercept", "interceptT"]
    p, d, s_cell, s_base = scan.sharpe_difference_p(values, values - 0.002)
    assert (figure["p"], figure["sharpeDifference"], figure["cellSharpe"], figure["baselineSharpe"]) == (
        p,
        d,
        s_cell,
        s_base,
    )


def test_item_6_sharpe_uses_only_the_common_days(few_resamples: None) -> None:
    values = noise_above_zero()
    cell = plain(values)
    # The baseline holds the last 200 days of the cell and 30 days after them.
    later = np.concatenate([values[50:] - 0.002, np.full(30, 0.001)])
    later_days = np.concatenate([days_of(250)[50:], int(days_of(250)[-1]) + DAY_MS * np.arange(1, 31, dtype=np.int64)])
    baseline = plain(later, days=later_days)

    item = scan.item_6_sharpe(cell, baseline)

    assert item.figure["commonDays"] == 200
    assert item.figure["meanOfSeries"] == float(np.mean(values))  # part (b) reads all days of the cell's series


def test_the_regression_of_a_cell_that_is_twice_the_baseline_plus_a_constant_is_exact(few_resamples: None) -> None:
    baseline_values = np.random.default_rng(47_032).normal(0.0004, 0.01, 100)
    cell, baseline = plain(2.0 * baseline_values + 0.001), plain(baseline_values)

    regression = scan.item_6_sharpe(cell, baseline).figure["printed"]["regression"]

    assert regression["slope"] == pytest.approx(2.0, abs=1e-12)
    assert regression["intercept"] == pytest.approx(0.001, abs=1e-12)
    assert regression["interceptT"] is None  # the residual variance is zero


def test_the_regression_t_is_the_plain_one_from_the_intercept_and_its_standard_error(few_resamples: None) -> None:
    x = np.random.default_rng(47_033).normal(0.0004, 0.01, 120)
    y = 1.5 * x + 0.0002 + np.random.default_rng(47_034).normal(0.0, 0.003, 120)

    regression = scan.item_6_sharpe(plain(y), plain(x)).figure["printed"]["regression"]

    design = np.column_stack([np.ones(len(x)), x])
    coefficients, *_ = np.linalg.lstsq(design, y, rcond=None)
    residual = y - design @ coefficients
    variance = float(residual @ residual) / (len(x) - 2)
    covariance = variance * np.linalg.inv(design.T @ design)
    assert regression["intercept"] == pytest.approx(coefficients[0], rel=1e-9)
    assert regression["slope"] == pytest.approx(coefficients[1], rel=1e-9)
    assert regression["interceptT"] == pytest.approx(coefficients[0] / math.sqrt(covariance[0, 0]), rel=1e-9)


def test_the_regression_is_none_for_two_common_days_and_for_a_baseline_with_no_spread(few_resamples: None) -> None:
    two_days = days_of(2)
    short = scan.item_6_sharpe(
        plain(np.array([0.01, -0.02]), days=two_days), plain(np.array([0.003, 0.001]), days=two_days)
    )
    flat = scan.item_6_sharpe(plain(noise_above_zero()), plain(np.full(250, 0.125)))

    for item in (short, flat):
        assert item.figure["printed"]["regression"] == {"slope": None, "intercept": None, "interceptT": None}


# 9. Item 2 of a covered cell


def hand_standard_error(figure: Mapping[str, Any], values: np.ndarray) -> float:
    """The standard error of the mean: the sample standard deviation of the series (ddof 1) times
    sqrt(radicand * lam / (days - 1)) from the figure's own printed moments, the radicand written out."""
    sharpe, skewness, kurtosis = figure["observedSharpe"], figure["skewness"], figure["kurtosis"]
    radicand = 1.0 - skewness * sharpe + (kurtosis - 1.0) / 4.0 * sharpe**2
    spread = math.sqrt(sum((x - sum(values) / len(values)) ** 2 for x in values) / (len(values) - 1))
    return spread * math.sqrt(radicand * figure["lam"] / (figure["days"] - 1))


def assert_item_2_of_a_covered_cell(line: scan.ModuleLine | None) -> None:
    spec = make_spec()
    series = default_series()["cell-alpha"]
    call = scan.item_2 if line is None else (lambda s, t, p: scan.item_2_module(s, t, p, line))

    item, order = scan.item_2_of(spec, series, TRIALS, PROGRAM_COUNT, line)

    deciding, deciding_order = call(series.centered, TRIALS, PROGRAM_COUNT)
    printed, _ = call(series.drift_free, TRIALS, PROGRAM_COUNT)
    assert same_value(order, deciding_order) and item.outcome == deciding.outcome and item.note == deciding.note
    for key, value in deciding.figure.items():
        assert same_value(item.figure[key], value), key
    assert item.figure["series"] == "centered"
    expected_free = {**printed.figure, "note": "item 2 on the drift-free series does not decide"}
    assert list(item.figure["onDriftFree"]) == list(expected_free)
    for key, value in expected_free.items():
        assert same_value(item.figure["onDriftFree"][key], value), key
    ratio = hand_standard_error(deciding.figure, series.centered) / hand_standard_error(
        printed.figure, series.drift_free
    )
    assert item.figure["standardErrorRatio"] == pytest.approx(ratio, rel=1e-9)
    # The centered series of the fixture has 0.6 times the spread of the drift-free one and the same mean, so the
    # ratio of the two standard errors of the mean is near 0.6. A ratio that left the spread out would be near 1.
    assert 0.5 < item.figure["standardErrorRatio"] < 0.7
    assert list(item.figure)[-4:] == ["series", "standardErrorRatio", "standardErrorRatioNote", "onDriftFree"]
    assert item.figure["standardErrorRatioNote"].endswith(scan.DOES_NOT_DECIDE)
    # The probability of the drift-free series is not the deciding one: the two series have two spreads.
    assert item.figure["onDriftFree"]["observedSharpe"] != item.figure["observedSharpe"]


def test_item_2_of_a_covered_cell_decides_on_the_centered_series_and_prints_the_drift_free_one() -> None:
    assert_item_2_of_a_covered_cell(None)


def test_item_2_of_a_covered_cell_under_a_module_line_uses_item_2_module() -> None:
    line = scan.ModuleLine(count=200, level=0.05, neighbours=(), place=1)

    assert_item_2_of_a_covered_cell(line)

    item, _ = scan.item_2_of(make_spec(), default_series()["cell-alpha"], TRIALS, PROGRAM_COUNT, line)
    assert item.figure["selection"] == "module" and "z" in item.figure["onDriftFree"]


def test_item_2_of_a_study_that_is_not_covered_is_todays_call_with_no_new_key() -> None:
    series = default_series()["cell-alpha"]
    line = scan.ModuleLine(count=200, level=0.05, neighbours=(), place=1)
    for spec in (make_spec(centered=False), make_spec(centered=None)):
        plain_item, plain_order = scan.item_2(series.drift_free, TRIALS, PROGRAM_COUNT)
        item, order = scan.item_2_of(spec, series, TRIALS, PROGRAM_COUNT, None)

        assert item.as_json() == plain_item.as_json() and order == plain_order
        assert list(item.figure) == SIGNED_KEYS
        module_item, module_order = scan.item_2_module(series.drift_free, TRIALS, PROGRAM_COUNT, line)
        item, order = scan.item_2_of(spec, series, TRIALS, PROGRAM_COUNT, line)
        assert item.as_json() == module_item.as_json() and order == module_order


def test_item_2_of_a_covered_cell_without_a_centered_series_raises_naming_the_study() -> None:
    series = dataclasses.replace(default_series()["cell-alpha"], centered=None)

    with pytest.raises(scan.ScanError, match=STUDY):
        scan.item_2_of(make_spec(), series, TRIALS, PROGRAM_COUNT, None)


def test_item_2_of_gives_no_ratio_for_a_series_under_two_days() -> None:
    one = make_series(np.array([0.01]), centered=np.array([0.01]))

    item, order = scan.item_2_of(make_spec(), one, TRIALS, PROGRAM_COUNT, None)

    assert order is None and item.outcome == "fail" and item.figure["standardErrorRatio"] is None
    assert item.figure["series"] == "centered" and item.figure["onDriftFree"]["days"] == 1


@pytest.mark.parametrize("module", [False, True])
def test_the_judged_run_and_item_2_of_agree(monkeypatch: pytest.MonkeyPatch, few_resamples: None, module: bool) -> None:
    spec = make_spec(selection="module", place=1) if module else make_spec()
    world = build_world(monkeypatch, spec=spec)
    line = scan.module_line(spec, scan.STUDIES)

    evaluated = scan._judge_run(
        spec,
        world.opened["run-one"],
        trials=TRIALS,
        program_count=PROGRAM_COUNT,
        listed_before=set(),
        closed=[],
    )

    assert (line is not None) is module
    for record_id in ("cell-alpha", "cell-beta"):
        outcome = evaluated.outcomes[record_id]
        item, order = scan.item_2_of(
            spec, world.opened["run-one"].series_of(record_id, "1d"), TRIALS, PROGRAM_COUNT, line
        )
        assert outcome.items[2].as_json() == item.as_json()
        assert outcome.excess == order
        assert outcome.items[2].figure["series"] == "centered"
        assert outcome.items[6].figure["form"] == "sharpe"


def test_the_judged_run_of_a_study_that_is_not_covered_takes_the_old_calls(
    monkeypatch: pytest.MonkeyPatch, few_resamples: None
) -> None:
    world = build_world(monkeypatch, spec=make_spec(centered=False))
    calls = record_calls(monkeypatch)

    evaluated = scan._judge_run(
        world.spec,
        world.opened["run-one"],
        trials=TRIALS,
        program_count=PROGRAM_COUNT,
        listed_before=set(),
        closed=[],
    )

    assert "item_6_sharpe" not in calls and calls.count("item_6") == 2 and calls.count("item_2") == 2
    for outcome in evaluated.outcomes.values():
        assert list(outcome.items[2].figure) == SIGNED_KEYS
        assert list(outcome.items[6].figure) == [
            "p",
            "max",
            "meanDifference",
            "commonDays",
            "resamples",
            "meanBlockDays",
            "seed",
        ]


# 10. Studies that are not covered


def test_a_series_built_by_build_series_has_no_centered_series() -> None:
    start = EXPLORE_END_MS - 20 * DAY_MS
    interval = 8 * base.HOUR
    times = base._settlements(start - interval, EXPLORE_END_MS - interval + 1, interval)
    funding = base._funding_frame(times, [0.0001] * len(times), 8.0)

    built, _ = base._hand_series(start, DAY_MS, 20, funding, [(2, 19, True)])

    assert built.centered is None and built.held_coin_days > 0


@pytest.fixture(scope="module")
def m1_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    """One M1 run on the synthetic export of `test_sandbox_m1_atlas`: its output root and its run record."""
    work = tmp_path_factory.mktemp("scan-a6-fixture")
    export = m1t._build_export(work / "export")
    pulls = m1t._build_pulls(work / "pulls")
    record = base._run_m1(work / "run", export, pulls, ["4h", "1d"])
    return work / "run" / "out", record


def test_the_scan_of_the_closed_m1_study_writes_the_figures_it_always_wrote(
    m1_run: tuple[Path, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, few_resamples: None
) -> None:
    spec = base._registry_of(("4h", "1d"))
    assert spec.centered is None and not scan.is_covered(spec)
    monkeypatch.setattr(scan, "STUDIES", {base.STUDY: spec})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {"x1_cross_section": 3_370})
    # As in the tests of Amendment 5: every cell is eligible, so that items 2 and 6 are computed for each.
    monkeypatch.setattr(scan.SeriesBuild, "has_series", property(lambda self: True))
    root = tmp_path / "out"
    shutil.copytree(m1_run[0], root)

    paths = scan.run_scan(root, base.STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    eligible = [cell for cell in record["cells"] if cell["status"] == "eligible"]
    assert eligible
    for cell in eligible:
        for number in ("2", "6"):
            figure = cell["items"][number]["figure"]
            assert not set(NEW_KEYS) & set(figure), (cell["recordId"], number)
        assert list(cell["items"]["2"]["figure"]) in (SIGNED_KEYS, ["days"])
        assert list(cell["items"]["6"]["figure"]) in (
            [],
            ["uncoveredShare"],
            ["commonDays"],
            ["p", "max", "meanDifference", "commonDays", "resamples", "meanBlockDays", "seed"],
        )
    text = paths[1].read_text(encoding="utf-8")
    assert scan.COVERED_SECTION not in text
    base._assert_clean(root)


# 11. The markdown record of a covered study


def section_of(text: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(f"## {scan.COVERED_SECTION}")
    return lines[start:]


def test_the_markdown_of_a_covered_study_holds_the_new_section_once_with_a_row_per_eligible_cell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    build_world(monkeypatch)

    paths = scan.run_scan(tmp_path, STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    text = paths[1].read_text(encoding="utf-8")
    assert text.count(f"## {scan.COVERED_SECTION}") == 1
    assert scan.COVERED_SECTION == "Item 2 on the drift-free series and item 6 as signed (they do not decide)"
    section = section_of(text)
    assert section[0].startswith("## Item 2 on the drift-free series") and section[1] == ""
    assert section[2] == (
        "| Record | Probability on the drift-free series | Standard error ratio | Item 6 as signed, p | Slope | "
        "Intercept | Intercept t |"
    )
    rows = [line for line in section if line.startswith("| cell-")]
    assert [row.split(" | ")[0] for row in rows] == ["| cell-alpha", "| cell-beta"]
    for row in rows:
        assert "n/a" not in row.split(" | ")[1:4]  # the probability, the ratio and the signed p are numbers
    assert text.index("## Counts") < text.index(section[0])  # after the existing tables


def test_the_markdown_of_a_covered_module_study_adds_z_and_the_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    build_world(monkeypatch, spec=make_spec(selection="module", place=1))

    paths = scan.run_scan(tmp_path, STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    section = section_of(paths[1].read_text(encoding="utf-8"))
    assert section[2].startswith(
        "| Record | Probability on the drift-free series | z on the drift-free series | Line |"
    )
    assert len([line for line in section if line.startswith("| cell-")]) == 2


def test_render_markdown_of_a_study_that_is_not_covered_is_the_text_it_always_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, few_resamples: None
) -> None:
    build_world(monkeypatch, spec=make_spec(centered=False))

    paths = scan.run_scan(tmp_path, STUDY, PROGRAM_COUNT, now=lambda: base.SCAN_NOW)

    text = paths[1].read_text(encoding="utf-8")
    assert scan.COVERED_SECTION not in text and text.endswith("Item 7 is not applicable: this study fits no model.\n")
    record = json.loads(paths[0].read_text(encoding="utf-8"))
    assert all(
        not set(NEW_KEYS) & set(cell["items"][number]["figure"])
        for cell in record["cells"]
        if cell["status"] == "eligible"
        for number in ("2", "6")
    )


# 12. Seeds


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


def test_this_file_draws_on_its_own_seeds_only() -> None:
    source = Path(__file__).read_text(encoding="utf-8")

    assert seed_problems(source, 47_000, 47_099) == []
    # The check sees a planted breach.
    assert seed_problems("np.random.default_rng(scan.SEED)", 47_000, 47_099) != []
    assert seed_problems("np.random.default_rng(seed)", 47_000, 47_099) != []
    assert seed_problems("np.random.default_rng(47_000 + 1)", 47_000, 47_099) != []
    assert seed_problems("np.random.default_rng(20261202)", 47_000, 47_099) != []
    assert seed_problems("np.random.default_rng(47_050)", 47_000, 47_099) == []


# 13. Selection pins of the code of Amendment 6

# `hashlib.sha256(inspect.getsource(obj).encode()).hexdigest()` of the functions that Amendment 6 added to the scan
# and of the ones it moved out of `_judge_cell`, `evaluate_run` and `run_scan`, at the commit of its code. Those three
# are pinned in `test_sandbox_scan_t1.py` and `test_sandbox_scan_k1_registry.py`. The digests were computed by the
# research lead from the text of `scan.py` without importing the package. An edit that changes a digest here touches
# selection logic and needs the owner.
A6_PINS = {
    "_not_judged": "3dc20ce937a0f8b499fc866c5554f8f51d2eea80247b7efe253ac3112af84c60",
    "_open_run": "87b6874b99612edfdd50db1e547a4bed7bf40afa4dce3e2420ee8ea240b2e10a",
    "_judge_run": "917ce52255c48ec1c7e348dbc107fb9b07f47694a22088f6fb007695160ec9b1",
    "_picked_runs": "9e7903d0d6c503bd2943301ef455e769d46a9a9bc71dd2e28d2f1f8b5dea3591",
    "_item_2_call": "9d01dc1052d2c43fefa88d5904a5e635c80f6919da72bd06f4d46533cb76d9bc",
    "item_2_of": "8ba8c600ff3a439d4fadcc6bc00ba9ce8b6210e35b7dc12216e5009deda00020",
    "sharpe_difference_p": "e76c8280aea390f99475c7f7eee1946420fb0e1887abd4a8f422092a8dee0aa0",
    "item_6_sharpe": "7645c61209c777296562d478a2648496565bf1be059e446f50c67336fa1b00b3",
    "centered_series": "bd0d902b7627afbd54c1fa1ceb5a27385a1239e6643ce23473ae086a86c77b97",
    "check_identity": "183fa237c8af89d52f46b7c97289e5fc846f9b33b646927684aa812cb368f7d3",
    "is_covered": "e0dd54611ffc4c6851f8ffb572a1be683264d0a6ef62c5f3e01212390e92ff2c",
    "check_centered": "69d69fd770039c3175563febea6b41da7b1dd976e879f1c3223148febf8d61c7",
    "check_only": "7d4df9e72636f0315c4378f1f39b65df84ceb407d163cdf44c8b9eb99754c42d",
}


@pytest.mark.parametrize("name", sorted(A6_PINS))
def test_the_code_of_amendment_6_is_the_text_it_was_at_its_commit(name: str) -> None:
    assert hashlib.sha256(inspect.getsource(getattr(scan, name)).encode()).hexdigest() == A6_PINS[name]


def test_there_are_thirteen_pins_of_amendment_6() -> None:
    assert len(A6_PINS) == 13 and all(len(value) == 64 for value in A6_PINS.values())
