"""Tests for the K1 registry entry of `sandbox.scan` (build brief 33h, section 5.3).

SANDBOX, exploration, no claim. The entry is a registry edit only: constants, two wrappers, two helpers and one
`StudySpec`. Every test here runs on constants and on the declaration's pure functions. None makes a run, reads data,
makes a generator or holds a seed: no seed of the reserved list of `k1_seeds` and no registered or trial seed of any
module appears here as a literal or a computed value.

The case of the registry (`K1_XS2_SIGNALS`, `K1_EXTRA_PAIRS`, the charged count) is the one of K1's first declaration,
copied by the dispatch of the build. A declaration of record that differs means the registry edit is made again
(K1 ruling 316), and the three constants of the next block change with it.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import inspect
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import test_sandbox_k1_study as ks

from sandbox import c1m_declaration, k1_declaration, k1_seeds, scan, x1_declaration, xs2_declaration
from sandbox.studies import k1_combinations

STUDY = "k1_combinations"
UNRUN = "k1_combinations_unrun"
READER = "sandbox.scan_k1"

# The case of the dispatch: case 3 of the brief's section 4 (both XS2 signals kept, no extra pair).
CASE_XS2_SIGNALS = ("tbi", "clv")
CASE_EXTRA_PAIRS: tuple[tuple[str, str], ...] = ()
CASE_CHARGED = 53
CASE_UNRUN = 8

# `hashlib.sha256(inspect.getsource(obj).encode()).hexdigest()` of each object in `scan.py` at `9da2eed8`, computed by
# the research lead without importing the package, `33h-source-pins-9da2eed8.md`. The items, `_judge_cell`, `combine`,
# `ordered_qualifying`, `complete_runs`, `verify_artifacts`, `build_series` and `_coin_days` are pinned in
# `test_sandbox_scan_t1.py` and are not repeated.
# `run_scan` was re-pinned for the code of Amendment 5 (A5.6, approved by the owner 2026-12-13).
# `evaluate_run` and `run_scan` were re-pinned for the code of Amendment 6 (A6.6 items 3 and 6, approved by the owner
# 2026-12-15).
SOURCE_PINS = {
    "evaluate_run": "522739999be8ea5b07486cb779c5f05cd4feda7c519d8707d99447d5ae0a4f0f",
    "funding_gaps": "fabe2744d0ab9dd70159908740947f49503619be6b62af8d934ba0a44f94c474",
    "_gap_days": "28e60e908e7e5447a7ea94e31d0459f47e52c88f06170b9eb357b0e46526c620",
    "SeriesBuild.has_series.fget": "142948551060f821528d15a707d08a25fc310f141ac279dc4acc6a2f7f083f21",
    "check_briefs_not_registered": "99dfcb73325465dd5ddc84a19c2f287a17c2618e6b1e091a48ec6af9e0800695",
    "check_registry_counts": "e38fdf99839b0a6428d48a4afb718a62f9d9fd517573437f18f99647c560ac5e",
    "planned_parts": "fc30a5f985d780e58d52b3d8523a8b2a54b554b7378e820497289eb54ccc2c80",
    "trials_of": "37ef23ed887817876a281c895b9cb118ca6ca198e2f1e581540d03c82a5a5dee",
    "run_scan": "b0c19c3f8ff3d22b11cf41c7e2959be0035b667d86c9cadd3c0a81254af032de",
    "_listed_before": "81e138ae861f6d453133fbaccf338c15c01b2bcfec74372cf485c8c8c10a8249",
    "_closed_patterns": "843ac791a7f9e76cbe45d1e5acdcdc0eb94bc6f4737dd4889c707b322caa1624",
    "probability_qualifies": "1d1ac77d74900113e0e570d0d2a41e1fe267286b858a1cab09234472e8f6f71c",
    "bootstrap_p": "d105601b7f3b7c1117f561437d4d5068d789961e036de5910df071d666359cb6",
    "_nominable": "d1c4690d1534279845408dc338a9fbabcedffbc77f612176f1452df337750bf1",
    "complete_bars_in_sealed_span": "fdd51c022f4a5b173c9d7f95efb9629473c213f14198fc448e6ab553e1c60bd5",
}

OTHER_STUDIES = ("m1_atlas", "x1_cross_section", "t1_time_series", "c1m_carry_positioning", "xs2_flow_activity")

# Three cases whatever the real case is (row 4 (b)). The second one lists its extra pairs out of family order on
# purpose: the expected tuples are built in family order, so a helper that iterates `K1_EXTRA_PAIRS` fails it.
CASES = {
    "no-xs2-one-x1-pair": ((), (("x1", x1_declaration.SIGNALS[0]),)),
    "one-xs2-two-pairs-out-of-order": (
        (xs2_declaration.SIGNALS[0],),
        (("xs2", xs2_declaration.SIGNALS[0]), ("c1m", c1m_declaration.BOOK_SIGNALS[0])),
    ),
    "both-xs2-no-extra": (tuple(xs2_declaration.SIGNALS), ()),
}


@dataclasses.dataclass(frozen=True)
class Expected:
    """What the registry must hold for kept signals `S` and extra pairs `P`, built from the declaration alone."""

    keys: tuple[tuple[str, str, str], ...]
    record_ids: tuple[str, ...]
    arm_ids: tuple[str, ...]
    families: tuple[str, ...]
    extra_ids: tuple[str, ...]


def expected_of(signals: Sequence[str], pairs: Sequence[tuple[str, str]]) -> Expected:
    keys = k1_declaration.family_keys(signals)
    zero, arms = k1_declaration.line_ids(signals)
    extra = set(pairs)
    cell_keys: list[tuple[str, str, str]] = []
    record_ids: list[str] = []
    arm_ids: list[str] = []
    extra_ids: list[str] = []
    for key, line, arm in zip(keys, zero, arms, strict=True):
        if key[:2] in extra:
            extra_ids.extend((line, arm))
        else:
            cell_keys.append(key)
            record_ids.append(line)
            arm_ids.append(arm)
    extra_ids.append(k1_seeds.BASELINE_ID)
    families = tuple(f"{module}-{signal}-{direction}" for module, signal, direction in cell_keys)
    return Expected(tuple(cell_keys), tuple(record_ids), tuple(arm_ids), families, tuple(extra_ids))


def all_ids(cells: Sequence[scan.CellSpec], extra_ids: Sequence[str]) -> list[str]:
    """Every record, arm and extra id, the baseline id once (it ends `extra_ids`)."""
    return [*(cell.record_id for cell in cells), *(cell.arm_id for cell in cells), *extra_ids]


def check_helpers(signals: Sequence[str], pairs: Sequence[tuple[str, str]]) -> None:
    """The comparisons of row 4 on the helpers as they stand (the constants of `scan` are patched by the caller)."""
    want = expected_of(signals, pairs)
    cells = scan._k1_cells()
    extra_ids = scan._k1_extra_ids()
    assert tuple(cell.record_id for cell in cells) == want.record_ids
    assert tuple(cell.arm_id for cell in cells) == want.arm_ids
    assert tuple(cell.family for cell in cells) == want.families
    assert {cell.baseline_id for cell in cells} <= {k1_seeds.BASELINE_ID}
    assert all(cell.timeframe == "1d" and cell.parameter == 0 for cell in cells)
    assert extra_ids == want.extra_ids and extra_ids[-1] == k1_seeds.BASELINE_ID
    assert not set(extra_ids[:-1]) & {*want.record_ids, *want.arm_ids}
    listed = all_ids(cells, extra_ids)
    assert len(listed) == len(set(listed)) == k1_declaration.counts_for(signals)["charged"]


# 1. The entry and its fields


def test_01_the_entry_is_the_last_one_and_has_the_fields_of_the_brief() -> None:
    spec = scan.STUDIES[STUDY]

    # K1 was the last entry until AB1 registered after K1's scan, SH1 after AB1 and AS1 after SH1.
    assert list(scan.STUDIES)[-4:] == [STUDY, "ab1_absorption_retest", "sh1_short_holds", "as1_activity_states"]
    assert list(scan.STUDIES)[:-4] == list(OTHER_STUDIES)
    assert spec.name == STUDY
    assert spec.logged_name == "sandbox.studies.k1_combinations"
    assert spec.fitted is False and spec.fitted_keys == ()
    assert spec.eras == ("perp",) and spec.timeframes == ("1d",)
    assert spec.book is True
    assert spec.reader == READER == scan.K1_READER
    assert spec.config_of is scan._k1_config and spec.load is scan._k1_load


def test_02_the_logged_name_is_the_one_the_study_logs() -> None:
    assert scan.STUDIES[STUDY].logged_name == k1_combinations.LOGGED_NAME
    assert scan.STUDIES[STUDY].logged_name == k1_combinations.__name__


# 3. The planned count


def test_03_the_planned_count_is_the_charged_count_of_the_case() -> None:
    spec = scan.STUDIES[STUDY]
    counts = k1_declaration.counts_for(scan.K1_XS2_SIGNALS)

    assert scan.K1_XS2_SIGNALS == CASE_XS2_SIGNALS and scan.K1_EXTRA_PAIRS == CASE_EXTRA_PAIRS
    assert spec.planned_cells == counts["charged"] == len(spec.charged_ids) == CASE_CHARGED
    assert counts["f"] == 13 and counts["planned"] == k1_declaration.PLANNED_HELD == 61
    assert counts["unrun"] == CASE_UNRUN == k1_declaration.PLANNED_HELD - spec.planned_cells
    scan.check_registry_counts(scan.STUDIES)


# 4. The cells and the extra ids


def test_04a_the_real_constants_give_the_cells_and_the_extra_ids_of_the_declaration() -> None:
    spec = scan.STUDIES[STUDY]
    keys = k1_declaration.family_keys(scan.K1_XS2_SIGNALS)
    pairs = {key[:2] for key in keys}
    assert all(tuple(pair) in pairs for pair in scan.K1_EXTRA_PAIRS)
    assert len(set(scan.K1_EXTRA_PAIRS)) == len(scan.K1_EXTRA_PAIRS)

    want = expected_of(scan.K1_XS2_SIGNALS, scan.K1_EXTRA_PAIRS)
    assert tuple(cell.record_id for cell in spec.cells) == want.record_ids
    assert tuple(cell.arm_id for cell in spec.cells) == want.arm_ids
    assert tuple(cell.family for cell in spec.cells) == want.families
    assert all(cell.baseline_id == k1_seeds.BASELINE_ID for cell in spec.cells)
    assert all(cell.timeframe == "1d" and cell.parameter == 0 for cell in spec.cells)
    assert spec.extra_charged_ids == want.extra_ids
    assert spec.extra_charged_ids[-1] == k1_seeds.BASELINE_ID
    assert not set(spec.extra_charged_ids) & {cell.record_id for cell in spec.cells}
    assert not set(spec.extra_charged_ids) & {cell.arm_id for cell in spec.cells}
    assert len(spec.cells) == 26 and len(spec.extra_charged_ids) == 1


@pytest.mark.parametrize("case", sorted(CASES))
def test_04b_the_helpers_follow_the_constants_in_three_cases(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    signals, pairs = CASES[case]
    monkeypatch.setattr(scan, "K1_XS2_SIGNALS", signals)
    monkeypatch.setattr(scan, "K1_EXTRA_PAIRS", pairs)

    check_helpers(signals, pairs)


def test_04c_an_unknown_or_a_repeated_extra_pair_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    first = (("x1", x1_declaration.SIGNALS[0]),)
    monkeypatch.setattr(scan, "K1_XS2_SIGNALS", ())
    for pairs in (
        (("x1", "nope"),),
        (("nope", x1_declaration.SIGNALS[0]),),
        (("xs2", xs2_declaration.SIGNALS[0]),),  # XS2 is out in this case: the pair is not a family of K1
        first + first,
    ):
        monkeypatch.setattr(scan, "K1_EXTRA_PAIRS", pairs)
        with pytest.raises(scan.ScanError):
            scan._k1_extra_ids()
    monkeypatch.setattr(scan, "K1_EXTRA_PAIRS", first)
    assert scan._k1_extra_ids()[-1] == k1_seeds.BASELINE_ID


# 5. No id of a component


def test_05_no_charged_id_of_k1_is_an_id_of_another_study() -> None:
    mine = scan.STUDIES[STUDY]
    cell_ids = {cell.record_id for cell in mine.cells} | {cell.arm_id for cell in mine.cells}
    others: set[str] = set()
    for name in OTHER_STUDIES:
        other = scan.STUDIES[name]
        others |= set(other.charged_ids)
        others |= {cell.record_id for cell in other.cells} | {cell.arm_id for cell in other.cells}

    assert cell_ids and not cell_ids & others
    assert not set(mine.extra_charged_ids) & others
    assert not set(mine.charged_ids) & others


# 6. The planned partition


def test_06_the_planned_partition_keeps_k1_at_61_in_an_n_of_23421(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()
    counts = k1_declaration.counts_for(scan.K1_XS2_SIGNALS)

    assert registry == {
        "m1_atlas": 52,
        "x1_cross_section": 3_370,
        "t1_time_series": 675,
        "c1m_carry_positioning": 1_272,
        "xs2_flow_activity": 329,
        STUDY: counts["charged"],
        "ab1_absorption_retest": 195,
        "sh1_short_holds": 287,
        "as1_activity_states": 425,
    }
    # K1 keeps its held 61 (ruling 319). AB1's 195, written after K1's scan, is in the registry since its registering.
    # DR1's 4 is a held count that no scan reads (brief DR1 draft 5).
    # The counts of older drafts that never ran are held under their own keys (owner 2026-12-13, "Count all of them").
    # K1's own held key keeps its value: the 32 that K1's first drafts named beyond 61 are in `k1_combinations_drafts`.
    assert briefs == {
        UNRUN: 61 - counts["charged"],
        "dr1_depth_rank": 4,
        "t1_time_series_drafts": 867,
        "c1m_carry_positioning_drafts": 144,
        "xs2_flow_activity_drafts": 416,
        "k1_combinations_drafts": 32,
        "m2_formation": 78,
        "m3_reaction": 380,
        "m4_models": 260,
        "dr2_depth_fade_banded": 4,
        "pz1_positioning_fade_banded": 6,
        "pm1_positioning_module": 13,
        "pm1_positioning_module_unrun": 12,
        "tf1_taker_flow_checks": 7,
        "tf1_charged_sharpe_extra": 1,
        "tf2_taker_flow_spot": 3,
        "edge_audit_scores": 14_528,
    }
    assert {UNRUN: briefs[UNRUN]} == {k1_declaration.UNRUN_KEY: counts["unrun"]}
    assert scan.PLANNED_BRIEFS == briefs and STUDY not in scan.PLANNED_BRIEFS
    assert registry[STUDY] + briefs[UNRUN] == k1_declaration.PLANNED_HELD == 61
    assert (
        sum(registry.values())
        - registry["ab1_absorption_retest"]
        - registry["sh1_short_holds"]
        - registry["as1_activity_states"]
        + briefs[UNRUN]
        == 5_759
    )
    assert sum(registry.values()) + sum(briefs.values()) == 23_421
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 0)
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 61}, scan.STUDIES)
    scan.check_briefs_not_registered({UNRUN: 8}, scan.STUDIES)


def test_06a_with_every_pair_extra_the_entry_has_no_cells_and_still_adds_up(monkeypatch: pytest.MonkeyPatch) -> None:
    every = tuple(dict.fromkeys(key[:2] for key in k1_declaration.family_keys(())))
    monkeypatch.setattr(scan, "K1_XS2_SIGNALS", ())
    monkeypatch.setattr(scan, "K1_EXTRA_PAIRS", every)

    cells = scan._k1_cells()
    extra_ids = scan._k1_extra_ids()
    assert cells == ()
    assert len(every) == 11 and len(extra_ids) == 45 == k1_declaration.counts_for(())["charged"]
    entry = dataclasses.replace(scan.STUDIES[STUDY], planned_cells=45, cells=cells, extra_charged_ids=extra_ids)
    scan.check_registry_counts({STUDY: entry})
    assert entry.cells == () and len(entry.charged_ids) == 45


# 7. The import rule (T122b and T123 are in `test_sandbox_scan_k1.py`)


@pytest.mark.parametrize(
    "first",
    [
        "sandbox.scan",
        "sandbox.k1_declaration",
        "sandbox.k1_components",
        "sandbox.scan_k1",
        "sandbox.studies.k1_combinations",
    ],
)
def test_07c_each_module_of_the_cycle_imports_first_in_a_fresh_interpreter(first: str) -> None:
    code = (
        f"import importlib; importlib.import_module({first!r}); import sandbox.scan as scan; "
        "spec = scan.STUDIES['k1_combinations']; assert len(spec.charged_ids) == spec.planned_cells"
    )
    done = ks.run_python(code)
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]


# 8. The wrappers call the reader on use


def test_08_the_wrappers_import_the_reader_on_use_and_forward_their_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, tuple[Any, ...]]] = []
    asked: list[str] = []

    def load(*args: Any) -> str:
        seen.append(("load", args))
        return "market"

    def config_of(*args: Any) -> dict[str, str]:
        seen.append(("config_of", args))
        return {"config": "of the run"}

    def import_module(name: str) -> types.SimpleNamespace:
        asked.append(name)
        return types.SimpleNamespace(load=load, config_of=config_of)

    monkeypatch.setattr(scan, "importlib", types.SimpleNamespace(import_module=import_module))
    config: dict[str, Any] = {"key": 1}
    row = {"row": 2}
    run_dir = Path("a-run-folder")

    assert scan._k1_load(config, row) == "market"
    assert asked == [READER] and seen == [("load", (config, row))]
    assert scan._k1_config(run_dir) == {"config": "of the run"}
    assert asked == [READER, READER] and seen[-1] == ("config_of", (run_dir,)) and len(seen) == 2


# 9. Selection pins


def source_of(name: str) -> str:
    target = functools.reduce(getattr, name.split("."), scan)
    return inspect.getsource(target)


@pytest.mark.parametrize("name", sorted(SOURCE_PINS))
def test_09_the_selection_code_of_the_scan_is_the_text_it_was_at_the_head(name: str) -> None:
    """An edit that touches selection logic, the planned count or the log reading changes a digest here and needs the
    owner. The registry edit of K1 changes none of them."""
    assert hashlib.sha256(source_of(name).encode()).hexdigest() == SOURCE_PINS[name]


def test_09a_there_are_fifteen_pins() -> None:
    assert len(SOURCE_PINS) == 15 and all(len(value) == 64 for value in SOURCE_PINS.values())


# 10. The tie to the declaration's shape


def declared(signals: Sequence[str], pairs: Sequence[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """`extra_ids` and `cell_lines` as step 7 of `k1_declaration.build_declaration` makes them (lines 969 and 970 of
    `k1_declaration.py` at `9da2eed8`, copied), from entries that `_mark_extra` has marked."""
    entries: list[dict[str, Any]] = []
    for (module, signal, direction), line, arm in zip(
        k1_declaration.family_keys(signals), *k1_declaration.line_ids(signals), strict=True
    ):
        entries.append(
            {
                "module": module,
                "signal": signal,
                "direction": direction,
                "lineId": line,
                "armId": arm,
                "extra": (module, signal) in pairs and direction == k1_declaration.DIRECTIONS[0],
            }
        )
    k1_declaration._mark_extra(entries)
    extra_ids = [identifier for entry in entries if entry["extra"] for identifier in (entry["lineId"], entry["armId"])]
    cell_lines = [entry["lineId"] for entry in entries if not entry["extra"]]
    return extra_ids, cell_lines


def test_10a_the_real_constants_tie_to_the_declarations_shape() -> None:
    extra_ids, cell_lines = declared(scan.K1_XS2_SIGNALS, scan.K1_EXTRA_PAIRS)

    assert scan._k1_extra_ids() == (*extra_ids, k1_seeds.BASELINE_ID)
    assert [cell.record_id for cell in scan._k1_cells()] == cell_lines
    assert 2 * len(cell_lines) + len(extra_ids) + 1 == k1_declaration.counts_for(scan.K1_XS2_SIGNALS)["charged"]


@pytest.mark.parametrize("case", sorted(CASES))
def test_10b_each_case_ties_to_the_declarations_shape(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    signals, pairs = CASES[case]
    monkeypatch.setattr(scan, "K1_XS2_SIGNALS", signals)
    monkeypatch.setattr(scan, "K1_EXTRA_PAIRS", pairs)
    extra_ids, cell_lines = declared(signals, pairs)

    assert scan._k1_extra_ids() == (*extra_ids, k1_seeds.BASELINE_ID)
    assert [cell.record_id for cell in scan._k1_cells()] == cell_lines
    assert 2 * len(cell_lines) + len(extra_ids) + 1 == k1_declaration.counts_for(signals)["charged"]
