"""Tests for the SH1 entry of the scan's registry (build brief 57e2), on declarations only.

SANDBOX, exploration, no claim. The entry `sh1_short_holds` in `scan.STUDIES` holds the 143 delay-0 cells of SH1, each
with its delay-1 partner and the baseline `sh1-baseline-5m`, and its count of 287 moved there from `PLANNED_BRIEFS`.
Nothing here reads a run, a bar or a pull, and no test draws. N is 8,432 before and after the move.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from sandbox import scan, sh1_declaration
from sandbox.studies import sh1_short_holds

STUDY = "sh1_short_holds"
READER = "sandbox.scan_sh1"
NEIGHBOURS = (
    "ab1_absorption_retest",
    "c1m_carry_positioning",
    "k1_combinations",
    "m1_atlas",
    "t1_time_series",
    "x1_cross_section",
    "xs2_flow_activity",
)
# The seven other entries as they were: planned cells, selection, place, neighbours and centered.
OTHERS = {
    "m1_atlas": 52,
    "x1_cross_section": 3_370,
    "t1_time_series": 675,
    "c1m_carry_positioning": 1_272,
    "xs2_flow_activity": 329,
    "k1_combinations": 53,
    "ab1_absorption_retest": 195,
}


# 1. The entry and its fields


def test_01_the_entry_exists_with_every_field_of_the_brief() -> None:
    spec = scan.STUDIES[STUDY]

    assert spec.name == STUDY
    assert spec.logged_name == "sandbox.studies.sh1_short_holds"
    assert spec.planned_cells == 287
    assert spec.fitted is False and spec.fitted_keys == ()
    assert spec.eras == ("perp",)
    assert spec.timeframes == ("5m",)
    assert spec.book is False and spec.extra_charged_ids == ()
    assert spec.reader == READER == scan.SH1_READER
    assert spec.config_of is scan._sh1_config and spec.load is scan._sh1_load
    assert spec.selection == scan.SELECTION_MODULE == "module"
    assert spec.place == 1
    assert spec.centered is True
    assert (
        spec.neighbours
        == NEIGHBOURS
        == tuple(sorted(name for name in scan.STUDIES if name not in (STUDY, "as1_activity_states")))
    )
    assert list(scan.STUDIES)[-2:] == [STUDY, "as1_activity_states"]


# 2. The cells


def test_02_the_143_cells_are_the_delay_0_ids_and_each_holds_its_delay_1_arm_and_the_baseline() -> None:
    spec = scan.STUDIES[STUDY]
    want = {
        sh1_declaration.cell_id(entry, exit_id, 0)
        for entry in sh1_declaration.ENTRIES
        for exit_id in sh1_declaration.EXITS
    }

    assert len(spec.cells) == 143 == sh1_declaration.cell_count(True)
    assert [cell.record_id for cell in spec.cells] == [
        sh1_declaration.cell_id(entry, exit_id, 0)
        for entry in sh1_declaration.ENTRIES
        for exit_id in sh1_declaration.EXITS
    ]
    assert {cell.record_id for cell in spec.cells} == want
    for cell in spec.cells:
        assert cell.arm_id == cell.record_id[:-1] + "1"
        assert cell.baseline_id == "sh1-baseline-5m" == sh1_declaration.BASELINE_ID
        assert cell.timeframe == "5m"
        assert cell.parameter == 0


# 3. The charged ids


def test_03_the_charged_ids_are_the_287_of_the_declaration_and_the_study_runs_the_flow_entries() -> None:
    spec = scan.STUDIES[STUDY]

    assert len(spec.charged_ids) == 287 == spec.planned_cells
    assert spec.charged_ids == set(sh1_declaration.lines(True)) | {sh1_declaration.BASELINE_ID}
    assert sh1_short_holds.FLOW_RUN is True
    scan.check_registry_counts(scan.STUDIES)


# 4. The selection


def test_04_the_registry_passes_the_selection_and_centered_checks_and_the_module_line_is_read() -> None:
    spec = scan.STUDIES[STUDY]

    assert scan.check_selection(scan.STUDIES) is None
    assert scan.check_centered(scan.STUDIES) is None
    assert scan.module_count(spec, scan.STUDIES) == 6_233 == 287 + sum(OTHERS.values())
    line = scan.module_line(spec, scan.STUDIES)
    assert line is not None
    assert line.count == 6_233 and line.level == 0.05
    assert line.place == 1
    assert line.neighbours == NEIGHBOURS
    assert scan.is_covered(spec) is True
    assert STUDY not in scan.NEVER_CENTERED and STUDY not in scan.SIGNED_ONLY


# 5. The 5m timeframe is nominable


def test_05_the_5_minute_timeframe_has_enough_complete_bars_in_the_sealed_span() -> None:
    spec = scan.STUDIES[STUDY]

    assert "5m" in spec.timeframes
    assert scan.complete_bars_in_sealed_span("5m") >= scan.SEALED_BARS_FLOOR


# 6. The counts


def test_06_the_count_of_sh1_is_in_the_registry_only_and_n_is_23417(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()

    assert STUDY not in scan.PLANNED_BRIEFS
    assert registry[STUDY] == 287
    assert sum(spec.planned_cells for spec in scan.STUDIES.values()) == 6_658
    assert sum(scan.PLANNED_BRIEFS.values()) == 16_759
    assert sum(registry.values()) + sum(briefs.values()) == 23_417
    assert scan.trials_of(tmp_path) == (23_417, 23_417, 0)


# 7. The reader resolves


def test_07_the_reader_module_holds_the_five_functions_the_scan_calls() -> None:
    reader = importlib.import_module(scan.STUDIES[STUDY].reader or "")

    for name in ("verify_artifacts", "judged_rows", "series_reader", "load", "config_of"):
        assert callable(getattr(reader, name)), name


# 8. No other entry changed


def test_08_the_other_entries_keep_their_counts_and_selection_fields() -> None:
    for name, planned in OTHERS.items():
        spec = scan.STUDIES[name]
        assert spec.planned_cells == planned, name
        assert spec.selection == scan.SELECTION_SIGNED == "signed", name
        assert spec.place is None, name
        assert spec.neighbours == (), name
        assert spec.centered is None, name
    assert list(scan.STUDIES)[:-2] == list(OTHERS)
