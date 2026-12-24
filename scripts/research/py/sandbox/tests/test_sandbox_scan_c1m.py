"""Tests for sandbox.scan_c1m and the C1m entry of sandbox.scan (build brief 31e), on synthetic data only.

A synthetic universe (the one of the study's own tests: the ten signal coins and eight later listings over 420 days
from 2022-01-01) is written to disk as fake `um-1d`, `um-funding` and `um-1h` pulls, and the cut C1m study (a handful of
book lines of both delays, three single-coin cells with their delay arms, the flat baseline, one equal-weight control
and the single baseline, 100 draws) is run once through the runner. The scan reads the run back from its files only. The
`um-metrics` and `spot-1d` pulls are written too, as folders that cannot be read (`b"not a zip"`), and a test records
that nothing of them is opened.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_c1m_study as ct

from sandbox import (
    EXPLORE_END_MS,
    c1m_cells,
    c1m_single,
    pulls,
    runlog,
    runner,
    scan,
    scan_c1m,
    scan_x1,
    x1_cells,
)
from sandbox import c1m_declaration as decl
from sandbox.studies import c1m_carry_positioning as m
from sandbox.x1_universe import UniverseData

STUDY = "c1m_carry_positioning"
LOGGED = "sandbox.studies.c1m_carry_positioning"
SCAN_NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
DAY_MS = ct.DAY_MS
HOUR_MS = 3_600_000
FAST_RESAMPLES = 100
GAP_DAYS = (200, 240)
FLAT = decl.BASELINE_FLAT_ID
SINGLE_BASE = decl.SINGLE_BASELINE_ID
EQW = "c1m-eqw-H7-U30"

GAP_BOOK_CELL = decl.C1mCell("fdelta", 7, "mom", 7, 30, "q5", 0)
GAP_LINES = (GAP_BOOK_CELL, dataclasses.replace(GAP_BOOK_CELL, delay=1))
GAP_ID = decl.line_id(GAP_BOOK_CELL)


# A disk world


def hour_csv(first_ms: int, last_ms: int) -> str:
    """One 1h kline row for each whole hour from `first_ms` to `last_ms` (the open of the last), constant prices."""
    times = range(first_ms, last_ms + HOUR_MS, HOUR_MS)
    return "\n".join(f"{t},1.0,1.0,1.0,1.0,1.0,{t + HOUR_MS - 1},1.0,1,0.5,0.5,0" for t in times)


def write_world(root: Path, *, hole: tuple[int, int] | None = None) -> None:
    """The classes file and five pulls under `root`: um-1d and um-funding for the 18 coins (funding with no settlement
    for panel days `hole` in every coin), um-1h for the ten signal coins from the first to the last daily bar, and an
    unreadable um-metrics and spot-1d."""
    bars = ct.make_bars()
    funding = ct.make_funding(bars)
    if hole is not None:
        day0 = ct.START_DAY * DAY_MS
        low, high = day0 + hole[0] * DAY_MS, day0 + hole[1] * DAY_MS
        funding = {s: f[(f["time"] < low) | (f["time"] >= high)].reset_index(drop=True) for s, f in funding.items()}
    (root / "classes.json").write_text(
        json.dumps(
            {
                "exchangeInfoSha256": ct.HEX_B,
                "constantsSource": "scripts/research/universe-source.ts",
                "constantsSourceSha256": ct.HEX_A,
                "folders": {
                    s: {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False} for s in bars
                },
            }
        ),
        encoding="utf-8",
    )
    ct.write_pull(root / "um-1d", "um-1d", [(s, "2022-01", ct.kline_csv(bars[s])) for s in bars])
    ct.write_pull(root / "um-funding", "um-funding", [(s, "2022-01", ct.funding_csv(funding[s])) for s in bars])
    hourly = []
    for symbol in ct.SIGNAL_COINS:
        first = int(bars[symbol]["openTime"].iloc[0])
        last = int(bars[symbol]["openTime"].iloc[-1]) + DAY_MS - HOUR_MS
        hourly.append((symbol, "2022-01", hour_csv(first, last)))
    ct.write_pull(root / "um-1h", "um-1h", hourly)
    ct.write_pull(root / "spot-1d", "spot-1d", [("BTCUSDT", "2022-01", b"not a zip")])
    ct.write_pull(root / "um-metrics", "um-metrics", [("BTCUSDT", "2022-01-01", b"not a zip")])


def study_market(paths: dict[str, Path]) -> m.C1mMarket:
    """The study's market on the universe read from the files (the inputs are the study tests' hand-made ones)."""
    universe = m.load_universe_data(paths)
    inputs, funding = ct.make_inputs(universe)
    return m.assemble_market(universe, scan_pairs(), inputs, ct.COUNTS, funding.gaps)


def scan_pairs() -> Any:
    from sandbox import c1m_features as feat

    return feat.read_pairs()


@dataclasses.dataclass(frozen=True)
class Fx:
    base: Path
    out: Path
    record: runner.RunRecord
    config: dict[str, Any]
    study_market: m.C1mMarket
    market: scan_c1m.C1mScanMarket
    rows: dict[str, dict[str, Any]]
    lines: tuple[Any, ...]
    controls: tuple[str, ...]

    @property
    def run_dir(self) -> Path:
        return self.record.run_dir


def run_cut(
    base: Path, lines: tuple[Any, ...], controls: tuple[str, ...], *, hole: tuple[int, int] | None = None
) -> Fx:
    write_world(base, hole=hole)
    config = ct.make_config(base)
    paths = {str(e["id"]): Path(e["path"]) for e in config["datasets"]}
    market = study_market(paths)
    revision = base / "REVISION"
    revision.write_text(ct.COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m, "lines", lambda: lines)
        patch.setattr(m, "controls", lambda: controls)
        patch.setattr(m, "NULL_RESAMPLES", ct.DRAWS)
        patch.setattr(m, "SIGN_DRAWS", ct.DRAWS)
        patch.setattr(m, "SINGLE_DRAWS", ct.DRAWS)
        patch.setattr(m, "load_market", lambda _paths: market)
        record = runner.run_study(
            m,
            LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 11, 0, tzinfo=UTC),
        )
    (record.run_dir / scan_x1.CONFIG_FILE).write_text(json.dumps(config), encoding="utf-8")
    rows = {str(row["recordId"]): row for row in record.rows}
    scan_market = scan_c1m.load(scan_c1m.config_of(record.run_dir), record.rows[0])
    return Fx(base, base / "out", record, config, market, scan_market, rows, lines, controls)


@pytest.fixture(scope="module")
def fx(tmp_path_factory: pytest.TempPathFactory) -> Fx:
    return run_cut(tmp_path_factory.mktemp("scan-c1m"), ct.cut_lines(), ct.CUT_CONTROLS)


@pytest.fixture(scope="module")
def gap_fx(tmp_path_factory: pytest.TempPathFactory) -> Fx:
    """Two book lines (a delay-0 cell with twin books and its arm) and the flat baseline, on a world with no funding
    settlement on panel days 200 to 239 for any coin."""
    return run_cut(tmp_path_factory.mktemp("scan-c1m-gap"), GAP_LINES, (FLAT,), hole=GAP_DAYS)


def series_of(fx_: Fx, run_dir: Path | None = None, market: scan_c1m.C1mScanMarket | None = None) -> Any:
    return scan_c1m.series_reader(run_dir or fx_.run_dir, market or fx_.market, fx_.rows)


def scored_book(fx_: Fx) -> dict[str, x1_cells.CellResult]:
    """The study's own results of the book lines, from a direct call of its engine (the same seeds)."""
    prep = m.book_prepared(fx_.study_market)
    book_lines = [line for line in fx_.lines if isinstance(line, decl.C1mCell)]
    scored = c1m_cells.score_all(
        prep,
        book_lines,
        [c for c in fx_.controls if c != SINGLE_BASE],
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=ct.DRAWS,
        sign_draws=ct.DRAWS,
    )
    return {r.cell_id: r for r in scored if isinstance(r, x1_cells.CellResult)}


@pytest.fixture(scope="module")
def book_results(fx: Fx) -> dict[str, x1_cells.CellResult]:
    return scored_book(fx)


@pytest.fixture(scope="module")
def single_results(fx: Fx) -> dict[str, c1m_single.SingleResult]:
    segment = m.single_segment(fx.study_market)
    single_lines = [line for line in fx.lines if isinstance(line, decl.C1mSingleCell)]
    direct = c1m_single.score_single_cells(
        segment,
        fx.study_market.signal_scores,
        single_lines,
        scores_panel=fx.study_market.signal_inputs.panel,
        draws=ct.DRAWS,
        module_seed=decl.MODULE_SEED,
    )
    return {r.line.line_id: r for r in direct}


# The registry entry


def test_the_registry_entry_validates_and_names_the_study() -> None:
    spec = scan.STUDIES[STUDY]

    scan.check_registry_counts(scan.STUDIES)
    assert spec.name == STUDY and spec.logged_name == m.__name__ == LOGGED
    assert spec.planned_cells == 1_272 == decl.N_CHARGED
    assert (spec.fitted, spec.fitted_keys, spec.eras, spec.timeframes) == (False, (), ("perp",), ("1d",))
    assert spec.book is True and spec.reader == scan_c1m.__name__ == scan.C1M_READER
    assert len(spec.cells) == 632 == len(decl.expand_book_cells()) + len(decl.expand_single_cells())
    trial_ids = {decl.line_id(line) for line in decl.trial_lines()}
    assert len(trial_ids) == 1_264
    assert {cell.record_id for cell in spec.cells} | {cell.arm_id for cell in spec.cells} == trial_ids
    assert spec.charged_ids == trial_ids | set(decl.control_ids()) and len(spec.charged_ids) == 1_272
    six = {c for c in decl.control_ids() if c not in (FLAT, SINGLE_BASE)}
    assert len(six) == 6 and set(spec.extra_charged_ids) == six and all(c.startswith("c1m-eqw-") for c in six)


def test_each_cell_is_paired_with_its_arm_and_the_baseline_of_its_kind() -> None:
    spec = scan.STUDIES[STUDY]
    book_cells = [c for c in spec.cells if c.record_id.startswith("c1m-")]
    single_cells = [c for c in spec.cells if c.record_id.startswith("c1m1-")]
    assert len(book_cells) == 576 and len(single_cells) == 56
    assert all(c.record_id.endswith("-d0") and c.arm_id == c.record_id[:-1] + "1" for c in spec.cells)
    assert {c.baseline_id for c in book_cells} == {FLAT} and {c.baseline_id for c in single_cells} == {SINGLE_BASE}
    assert all(c.timeframe == "1d" for c in spec.cells)
    cell = next(c for c in book_cells if c.record_id == GAP_ID or c.record_id.startswith("c1m-fdelta-L7-mom-H7-U30"))
    assert cell.family == "fdelta-mom" and cell.parameter == 7
    single = next(c for c in single_cells if c.record_id == "c1m1-fund-L7-q80-follow-d0")
    assert single.family == "fund-follow-q80" and single.parameter == 7


def test_no_item_reads_the_family_or_the_parameter_of_a_cell() -> None:
    tree = ast.parse(Path(scan.__file__).read_text(encoding="utf-8"))
    readers = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute) and node.attr in ("family", "parameter")
    }
    assert readers == {"_m1_cells", "_cell_json"}  # M1's cell builder and the record writer: labels only


def test_the_planned_count_is_23421_and_c1m_is_counted_once(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()

    assert registry == {
        "m1_atlas": 52,
        "x1_cross_section": 3_370,
        "t1_time_series": 675,
        STUDY: 1_272,
        "xs2_flow_activity": 329,
        "k1_combinations": 53,
        "ab1_absorption_retest": 195,
        "sh1_short_holds": 287,
        "as1_activity_states": 425,
    }
    assert briefs == {
        "k1_combinations_unrun": 8,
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
    assert scan.PLANNED_BRIEFS == briefs
    assert sum(registry.values()) + sum(briefs.values()) == 23_421
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 0)
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 1_272}, scan.STUDIES)
    scan.check_briefs_not_registered({}, scan.STUDIES)


def test_the_other_entries_are_what_they_were() -> None:
    m1 = scan.STUDIES["m1_atlas"]
    cells = [[c.record_id, c.family, c.parameter, c.timeframe, c.arm_id, c.baseline_id] for c in m1.cells]
    assert hashlib.sha256(json.dumps(cells).encode()).hexdigest() == (
        "ad86d0a00f427b4b0c0f7c6e83bfc4a2f67b180192f0ab0e403b807ad41e175c"
    )
    assert (m1.book, m1.extra_charged_ids, m1.reader, m1.planned_cells) == (False, (), None, 52)
    x1 = scan.STUDIES["x1_cross_section"]
    assert (x1.planned_cells, x1.book, x1.reader, len(x1.cells)) == (3_370, True, "sandbox.scan_x1", 1_680)
    t1 = scan.STUDIES["t1_time_series"]
    assert (t1.planned_cells, t1.book, t1.reader, len(t1.cells)) == (675, False, "sandbox.scan_t1", 336)
    assert list(scan.STUDIES) == [
        "m1_atlas",
        "x1_cross_section",
        "t1_time_series",
        STUDY,
        "xs2_flow_activity",
        "k1_combinations",
        "ab1_absorption_retest",
        "sh1_short_holds",
        "as1_activity_states",
    ]


def test_item_5_with_the_book_flag_fails_a_missing_p_sign_for_every_cell_of_the_entry() -> None:
    assert scan.item_5(None, book=scan.STUDIES[STUDY].book).outcome == "fail"
    assert scan.item_5(0.04, book=True).outcome == "pass"


# The reader: what the class inherits


def test_the_book_series_inherits_x1s_methods_and_overrides_only_init_and_build() -> None:
    book_series, base = scan_c1m.C1mBookSeries, scan_x1.BookSeries
    assert issubclass(book_series, base)
    for name in (
        "__call__",
        "_daily_of",
        "_start_of",
        "_held",
        "_funding_of",
        "_gaps_of",
        "_flags_of",
        "_series",
        "_flat",
    ):
        assert book_series.__dict__.get(name) is None, name
        assert getattr(book_series, name) is getattr(base, name)
    own = {name for name in book_series.__dict__ if not (name.startswith("__") and name.endswith("__"))}
    assert own == {"_build"} and "__init__" in book_series.__dict__


# The market: tied to the study's own


def _same(left: Any, right: Any, where: str) -> None:
    """Field by field equality of two prepared objects (arrays bit for bit, NaN equal to NaN)."""
    if isinstance(left, np.ndarray):
        np.testing.assert_array_equal(left, right, err_msg=where)
    elif dataclasses.is_dataclass(left) or hasattr(left, "_fields"):
        names = [f.name for f in dataclasses.fields(left)] if dataclasses.is_dataclass(left) else list(left._fields)
        for name in names:
            _same(getattr(left, name), getattr(right, name), f"{where}.{name}")
    elif isinstance(left, dict):
        assert left.keys() == right.keys(), where
        for key in left:
            _same(left[key], right[key], f"{where}[{key}]")
    elif isinstance(left, tuple):
        assert len(left) == len(right), where
        for index, (a, b) in enumerate(zip(left, right, strict=True)):
            _same(a, b, f"{where}[{index}]")
    else:
        assert left == right, where


def test_the_prepared_panel_equals_the_book_part_of_the_study_field_by_field(fx: Fx) -> None:
    study = m.book_prepared(fx.study_market).base

    _same(fx.market.prepared, study, "prepared")
    assert isinstance(fx.market.prepared, x1_cells.Prepared)


def test_the_single_coin_frames_and_costs_equal_the_studys_segment(fx: Fx) -> None:
    segment = m.single_segment(fx.study_market)

    assert tuple(fx.market.bars) == ("1d",) == tuple(fx.market.costs)
    assert sorted(fx.market.bars["1d"]) == list(ct.SIGNAL_COINS) == list(segment.symbols)
    for symbol in ct.SIGNAL_COINS:
        pd.testing.assert_frame_equal(fx.market.bars["1d"][symbol], segment.frames[symbol])
    assert fx.market.costs["1d"] == segment.costs
    assert set(fx.market.funding) == set(fx.study_market.universe.funding)
    for symbol, frame in fx.market.funding.items():
        pd.testing.assert_frame_equal(frame, fx.study_market.universe.funding[symbol])


def test_the_day_span_is_the_first_and_last_daily_bar_and_the_hour_span_the_ten_coins_1h_bars(fx: Fx) -> None:
    bars = ct.make_bars()
    for symbol, (first, last) in fx.market.day_span.items():
        assert (first, last) == (int(bars[symbol]["openTime"].iloc[0]), int(bars[symbol]["openTime"].iloc[-1]) + DAY_MS)
    assert sorted(fx.market.hour_span) == list(ct.SIGNAL_COINS)
    for symbol, (first, close) in fx.market.hour_span.items():
        assert first == int(bars[symbol]["openTime"].iloc[0])
        assert close == int(bars[symbol]["openTime"].iloc[-1]) + DAY_MS  # the 1h bars end with the last daily bar here


def test_load_opens_no_file_of_um_metrics_or_spot_and_only_the_ten_coins_1h_files(
    fx: Fx, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    real = pulls._zip_path

    def recording(directory: Path, key: str) -> Path:
        opened.append(f"{Path(directory).name}/{key}")
        return real(directory, key)

    monkeypatch.setattr(pulls, "_zip_path", recording)
    market = scan_c1m.load(scan_c1m.config_of(fx.run_dir), fx.record.rows[0])

    assert market.prepared is not None
    assert opened and not [p for p in opened if p.startswith(("um-metrics", "spot-1d"))]
    hourly = sorted({p.split("/")[-1].split("-")[0] for p in opened if p.startswith("um-1h")})
    assert hourly == list(ct.SIGNAL_COINS)  # no other coin's 1h file


def test_evaluate_run_opens_no_file_of_um_metrics_or_spot(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    real = pulls._zip_path

    def recording(directory: Path, key: str) -> Path:
        opened.append(Path(directory).name)
        return real(directory, key)

    monkeypatch.setattr(pulls, "_zip_path", recording)
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    assert opened and set(opened) == {"um-1d", "um-funding", "um-1h"}


def test_load_refuses_the_config_of_another_pull_and_a_dataset_that_is_not_the_1h_pull(fx: Fx) -> None:
    config = scan_c1m.config_of(fx.run_dir)
    datasets = [
        {**d, "path": next(e["path"] for e in config["datasets"] if e["id"] == m.FUNDING_ID)}
        if d["id"] == m.HOURLY_ID
        else d
        for d in config["datasets"]
    ]
    with pytest.raises(scan.ScanError, match="the pull named um-1h is the pull 'um-funding'"):
        scan_c1m.load({**config, "datasets": datasets}, fx.record.rows[0])
    with pytest.raises(scan.ScanError, match="refused by the study"):
        scan_c1m.load({**config, "seed": 1}, fx.record.rows[0])


def test_load_refuses_bars_that_close_after_the_end_of_exploration_and_funding_from_that_day_on(
    fx: Fx, monkeypatch: pytest.MonkeyPatch
) -> None:
    universe = fx.study_market.universe
    panel = dataclasses.replace(universe.panel, days=universe.panel.days + 700 * DAY_MS)
    late: UniverseData = dataclasses.replace(universe, panel=panel)
    monkeypatch.setattr(m, "load_universe_data", lambda paths: late)
    with pytest.raises(scan.ScanError, match="um-1d bars close after the end of exploration"):
        scan_c1m.load(scan_c1m.config_of(fx.run_dir), fx.record.rows[0])

    funding = dict(universe.funding)
    last = funding["BTCUSDT"].iloc[[-1]].copy()
    last["time"] = EXPLORE_END_MS
    funding["BTCUSDT"] = pd.concat([funding["BTCUSDT"], last], ignore_index=True)
    monkeypatch.setattr(m, "load_universe_data", lambda paths: dataclasses.replace(universe, funding=funding))
    with pytest.raises(scan.ScanError, match="BTCUSDT holds a row at or after the end of exploration"):
        scan_c1m.load(scan_c1m.config_of(fx.run_dir), fx.record.rows[0])


def test_a_signal_coin_with_no_1h_file_is_refused_and_one_bar_gives_a_span(tmp_path: Path) -> None:
    first = ct.START_DAY * DAY_MS
    ct.write_pull(tmp_path / "um-1h", "um-1h", [("BTCUSDT", "2022-01", hour_csv(first, first))])

    assert scan_c1m._hour_span(tmp_path / "um-1h", ("BTCUSDT",)) == {"BTCUSDT": (first, first + HOUR_MS)}
    with pytest.raises(scan.ScanError, match="the 1h bars of ETHUSDT cannot be read: KeyError"):
        scan_c1m._hour_span(tmp_path / "um-1h", ("BTCUSDT", "ETHUSDT"))


# Book lines


def test_the_builder_reproduces_the_daily_figures_of_a_book_cell_and_its_arm(
    fx: Fx, book_results: dict[str, x1_cells.CellResult]
) -> None:
    reader = series_of(fx)
    figures = 0
    for line in fx.lines:
        if not isinstance(line, decl.C1mCell):
            continue
        record_id = decl.line_id(line)
        result = book_results[record_id]
        if result.status != x1_cells.STATUS_OK:
            continue
        figures += 1
        built = reader(record_id, "1d")
        assert np.array_equal(built.days, result.days) and np.array_equal(built.values, result.net)
        assert result.tested_net is not None and np.array_equal(built.drift_free, result.tested_net)
        assert built.n_coins == len(built.coins) > 0 and built.has_series and built.funding_flags == {}
        own = int(result.held_per_day.sum())  # type: ignore[union-attr]
        if line.delay == 0:
            assert built.held_coin_days >= own > 0  # the union of the cell's and its twins' coin-days
        else:
            assert built.held_coin_days == own > 0  # a delay-1 arm: its own book only
    assert figures >= 8


def test_a_delay_0_cell_is_judged_over_the_union_of_its_book_and_its_twins(
    fx: Fx, book_results: dict[str, x1_cells.CellResult]
) -> None:
    record_id = next(decl.line_id(c) for c in fx.lines if isinstance(c, decl.C1mCell) and c.delay == 0)
    result = book_results[record_id]
    first_day = int(result.days[0])  # type: ignore[index]
    table = pq.read_table(fx.run_dir / m.WEIGHTS_FILE, filters=[("cell", "=", record_id)]).to_pandas()
    held = table[(table["weight"] != 0.0) & (table["day"] >= first_day)]
    own = held[held["book"] == m.BOOK_CELL]
    pairs = set(zip(held["day"], held["symbol"], strict=True))
    assert any(b.startswith(m.TWIN_PREFIX) for b in table["book"].unique())

    built = series_of(fx)(record_id, "1d")

    assert built.held_coin_days == len(pairs) > len(set(zip(own["day"], own["symbol"], strict=True)))


def test_the_flat_baseline_is_a_series_of_zeros_with_no_coin(fx: Fx) -> None:
    built = series_of(fx)(FLAT, "1d")

    assert built.coins == () and built.held_coin_days == 0 and built.has_series
    assert np.all(built.values == 0.0) and len(built.days) == len(fx.market.prepared.panel.days)


def _inside_gap(fx_: Fx, days: np.ndarray) -> np.ndarray:
    first, stop = GAP_DAYS
    index = (days - int(fx_.market.prepared.panel.days[0])) // DAY_MS
    return (index >= first - 1) & (index <= stop - 1)


def _stored_pairs(fx_: Fx, record_id: str, first_day: int, *, twins: bool) -> set[tuple[int, str]]:
    table = pq.read_table(fx_.run_dir / m.WEIGHTS_FILE, filters=[("cell", "=", record_id)]).to_pandas()
    if not twins:
        table = table[table["book"] == m.BOOK_CELL]
    held = table[(table["weight"] != 0.0) & (table["day"] >= first_day)]
    return {(int(d), str(s)) for d, s in zip(held["day"], held["symbol"], strict=True)}


def _on_last_day(fx_: Fx, pairs: set[tuple[int, str]]) -> int:
    last = int(fx_.market.prepared.panel.days[-1])
    return sum(1 for day, _ in pairs if day == last)


def test_held_coin_days_inside_a_gap_of_the_funding_data_are_counted_by_kind(gap_fx: Fx) -> None:
    result = scored_book(gap_fx)[GAP_ID]
    first_day = int(result.days[0])  # type: ignore[index]
    union = _stored_pairs(gap_fx, GAP_ID, first_day, twins=True)
    own = _stored_pairs(gap_fx, GAP_ID, first_day, twins=False)
    assert own < union  # the twins hold coin-days that the cell does not

    def inside(pairs: set[tuple[int, str]]) -> int:
        return sum(1 for day, _ in pairs if _inside_gap(gap_fx, np.array([day]))[0])

    expected = inside(union)

    built = series_of(gap_fx)(GAP_ID, "1d")

    assert expected > inside(own) > 0 and built.held_coin_days == len(union)
    # Kind c is the closing instant of the last bar: the pull holds no settlement of 00:00 after its last day, so a coin
    # held on the last bar (by the cell or by a twin) meets it, as it does in the real pulls.
    last_day = _on_last_day(gap_fx, union)
    assert last_day > 0
    assert built.uncovered_by_kind == {"a": expected, "b": 0, "c": last_day}
    assert built.uncovered_coin_days == expected + last_day
    assert built.uncovered_share == (expected + last_day) / len(union) > 0.01 and not built.has_series


def test_a_delay_1_arm_is_judged_over_its_own_book_only(gap_fx: Fx) -> None:
    arm_id = decl.line_id(GAP_LINES[1])
    result = scored_book(gap_fx)[arm_id]
    first_day = int(result.days[0])  # type: ignore[index]
    pairs = _stored_pairs(gap_fx, arm_id, first_day, twins=True)
    expected = sum(1 for day, _ in pairs if _inside_gap(gap_fx, np.array([day]))[0])

    built = series_of(gap_fx)(arm_id, "1d")

    assert expected > 0 and built.held_coin_days == len(pairs) == int(result.held_per_day.sum())  # type: ignore[union-attr]
    last_day = _on_last_day(gap_fx, pairs)
    assert built.uncovered_by_kind == {"a": expected, "b": 0, "c": last_day}
    assert built.uncovered_coin_days == expected + last_day


def test_a_book_cell_is_judged_against_the_daily_span_which_decides_kind_c(fx: Fx, book_results: Any) -> None:
    record_id = decl.line_id(next(c for c in fx.lines if isinstance(c, decl.C1mCell) and c.delay == 0))
    first_day = int(book_results[record_id].days[0])
    union = _stored_pairs(fx, record_id, first_day, twins=True)
    shorter = {s: (a, b - DAY_MS) for s, (a, b) in fx.market.day_span.items()}
    market = dataclasses.replace(fx.market, day_span=shorter)

    plain = series_of(fx)(record_id, "1d")
    ended_earlier = series_of(fx, market=market)(record_id, "1d")

    assert (
        plain.uncovered_by_kind == {"a": 0, "b": 0, "c": _on_last_day(fx, union)} and plain.uncovered_by_kind["c"] > 0
    )
    assert ended_earlier.uncovered_by_kind == {
        "a": 0,
        "b": 0,
        "c": 0,
    }  # a reference that ends before the last settlement


def test_funding_that_is_not_the_pulls_makes_the_book_reconstruction_refuse(fx: Fx) -> None:
    record_id = decl.line_id(next(c for c in fx.lines if isinstance(c, decl.C1mCell) and c.delay == 0))
    cut = {s: f.iloc[: len(f) // 2].reset_index(drop=True) for s, f in fx.market.funding.items()}
    market = dataclasses.replace(fx.market, funding=cut)

    with pytest.raises(scan.ScanError, match="settlements of the pull"):
        series_of(fx, market=market)(record_id, "1d")


# Tampering with the artifacts


def _group_index(path: Path, names: tuple[str, ...], wanted: tuple[str, ...]) -> int:
    source = pq.ParquetFile(path)
    for group in range(source.metadata.num_row_groups):
        table = source.read_row_group(group, columns=list(names))
        if tuple(str(table.column(n)[0].as_py()) for n in names) == wanted:
            return group
    raise AssertionError(f"no group {wanted} in {path.name}")


def _rewrite(path: Path, edit: Any) -> None:
    source = pq.ParquetFile(path)
    tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    schema = source.schema_arrow
    path.unlink()
    with pq.ParquetWriter(path, schema, compression=m.PARQUET_COMPRESSION) as writer:
        for g, table in enumerate(tables):
            writer.write_table(edit(g, table))


def _set_column(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, table.schema.field(name).type))


def _copy_run(fx_: Fx, tmp_path: Path) -> Path:
    target = tmp_path / "run"
    shutil.copytree(fx_.run_dir, target)
    return target


def _book_id(fx_: Fx) -> str:
    return decl.line_id(next(c for c in fx_.lines if isinstance(c, decl.C1mCell) and c.delay == 0))


@pytest.mark.parametrize(
    ("file", "column", "book_name", "match"),
    [
        (m.WEIGHTS_FILE, "weight", m.BOOK_CELL, r"funding differs|differs from"),
        (m.WEIGHTS_FILE, "cost", m.BOOK_CELL, "the cost column"),
        (m.FUNDING_FILE, "funding", m.BOOK_CELL, "settlements"),
        (m.WEIGHTS_FILE, "weight", "twin-3", r"funding differs|differs from"),
        (m.FUNDING_FILE, "funding", "twin-4", "settlements"),
    ],
)
def test_a_changed_weight_cost_or_funding_row_makes_the_book_builder_raise_in_one_line(
    fx: Fx, tmp_path: Path, file: str, column: str, book_name: str, match: str
) -> None:
    record_id = _book_id(fx)
    run_dir = _copy_run(fx, tmp_path)
    path = run_dir / file
    names = [b for b in pq.read_table(path, filters=[("cell", "=", record_id)]).column("book").unique().to_pylist()]
    book_name = book_name if book_name in names else next(n for n in names if n.startswith(m.TWIN_PREFIX))
    group = _group_index(path, ("cell", "book"), (record_id, book_name))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column(column).to_numpy().copy()
        values[len(values) // 2] += 0.37 if column != "cost" else 0.01
        return _set_column(table, column, values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match=match) as caught:
        series_of(fx, run_dir)(record_id, "1d")
    message = str(caught.value)
    assert message.startswith("reconstruction: ") and record_id in message and "\n" not in message


def test_a_changed_daily_net_and_a_changed_tested_net_make_the_book_builder_raise(fx: Fx, tmp_path: Path) -> None:
    record_id = _book_id(fx)
    for column, match in (("net", rf"{record_id}: .*net"), ("testedNet", "testedNet")):
        run_dir = _copy_run(fx, tmp_path / column)
        path = run_dir / m.DAILY_FILE
        group = _group_index(path, ("cell",), (record_id,))

        def edit(g: int, table: pa.Table, group: int = group, column: str = column) -> pa.Table:
            if g != group:
                return table
            values = table.column(column).to_numpy().copy()
            values[10] += 1e-6
            return _set_column(table, column, values)

        _rewrite(path, edit)
        with pytest.raises(scan.ScanError, match=match) as caught:
            series_of(fx, run_dir)(record_id, "1d")
        assert "\n" not in str(caught.value)


def test_a_flat_baseline_that_is_not_flat_is_refused(fx: Fx, tmp_path: Path) -> None:
    run_dir = _copy_run(fx, tmp_path)
    path = run_dir / m.DAILY_FILE
    group = _group_index(path, ("cell",), (FLAT,))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy().copy()
        values[0] = 0.001
        return _set_column(table, "net", values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match="not a flat series"):
        series_of(fx, run_dir)(FLAT, "1d")


def test_rows_for_a_line_that_the_log_gives_no_figure_are_refused_in_both_parts(fx: Fx) -> None:
    book_id = _book_id(fx)
    rows = {k: v for k, v in fx.rows.items() if k != book_id}
    with pytest.raises(scan.ScanError, match="gives no figure as a book line, and none for 0"):
        scan_c1m.series_reader(fx.run_dir, fx.market, rows)

    single_id = "c1m1-fund-L7-q80-follow-d0"
    rows = {k: v for k, v in fx.rows.items() if k != single_id}
    with pytest.raises(scan.ScanError, match="gives no figure as a single-coin line, and none for 0"):
        scan_c1m.series_reader(fx.run_dir, fx.market, rows)


def test_a_record_that_is_not_a_line_of_the_run_and_a_timeframe_that_is_not_1d_are_refused(fx: Fx) -> None:
    with pytest.raises(scan.ScanError, match=f"the scan reads no series of {EQW}"):
        series_of(fx)(EQW, "1d")
    with pytest.raises(scan.ScanError, match="C1m has no series on the timeframe 4h"):
        series_of(fx)(_book_id(fx), "4h")
    with pytest.raises(scan.ScanError, match="not a C1mScanMarket"):
        scan_c1m.series_reader(fx.run_dir, scan.Market(bars={}, costs={}, funding={}, hour_span={}), fx.rows)


# Single-coin lines


def _single_ids(fx_: Fx) -> list[str]:
    return [decl.line_id(c) for c in fx_.lines if isinstance(c, decl.C1mSingleCell)]


def test_the_single_coin_series_equals_the_studys_own_series_of_the_line(
    fx: Fx, single_results: dict[str, c1m_single.SingleResult]
) -> None:
    reader = series_of(fx)
    checked = 0
    for record_id, result in single_results.items():
        built = reader(record_id, "1d")
        series = result.line.series
        assert built.coins == ct.SIGNAL_COINS and built.n_coins == 10
        np.testing.assert_allclose(built.days, series.days, rtol=0, atol=0)
        np.testing.assert_allclose(built.values, series.net, rtol=0, atol=1e-12)
        np.testing.assert_allclose(built.drift_free, series.net_free, rtol=0, atol=1e-12)
        checked += 1
    assert checked == len(_single_ids(fx)) == 6
    base = c1m_single.baseline_line(m.single_segment(fx.study_market))
    built = reader(SINGLE_BASE, "1d")
    np.testing.assert_allclose(built.values, base.series.net, rtol=0, atol=1e-12)
    assert built.has_series and built.held_coin_days > 0


def test_the_drift_free_series_differs_from_the_net_by_the_held_coin_drift_computed_by_hand(fx: Fx) -> None:
    """values - drift_free = the mean over the ten coins of (position x the coin's mean simple return per bar), summed
    by day. Funding, cost and the gross cancel, so this is independent of the builder and of the study's series."""
    record_id = "c1m1-fund-L7-q80-follow-d0"
    trades = pq.read_table(fx.run_dir / m.SINGLE_TRADES_FILE, filters=[("recordId", "=", record_id)]).to_pandas()
    assert len(trades) > 0
    expected: dict[int, float] = {}
    for symbol, frame in fx.market.bars["1d"].items():
        opens = frame["open"].to_numpy(dtype=float)
        closes = frame["close"].to_numpy(dtype=float)
        n = len(frame)
        r = np.empty(n)
        r[:-1] = np.log(opens[1:] / opens[:-1])
        r[-1] = np.log(closes[-1] / opens[-1])
        simple = np.expm1(r)
        position = np.zeros(n)
        for _, trade in trades[trades["symbol"] == symbol].iterrows():
            stop = n if bool(trade["markedOpen"]) else int(trade["exitIdx"])
            position[int(trade["entryIdx"]) : stop] += int(trade["sign"])
        for day, held in zip(
            frame["openTime"].to_numpy(dtype=np.int64), position * float(np.mean(simple)), strict=True
        ):
            expected[int(day)] = expected.get(int(day), 0.0) + float(held) / 10.0

    built = series_of(fx)(record_id, "1d")

    by_day = dict(zip(built.days.tolist(), (built.values - built.drift_free).tolist(), strict=True))
    for day, value in by_day.items():
        assert value == pytest.approx(expected.get(day, 0.0), abs=1e-12)
    assert any(abs(v) > 1e-9 for v in by_day.values())  # the check is not vacuous


def test_the_single_coin_rows_are_read_by_row_group_one_record_at_a_time(
    fx: Fx, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []
    real = pq.ParquetFile.read_row_group

    def recording(self: pq.ParquetFile, i: int, *args: Any, **kwargs: Any) -> Any:
        reads.append(i)
        return real(self, i, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", recording)
    reader = series_of(fx)
    before = len(reads)
    reader("c1m1-fund-L7-q80-follow-d0", "1d")
    taken = len(reads) - before
    file = pq.ParquetFile(fx.run_dir / m.SINGLE_DAILY_FILE)
    assert 0 < taken <= 2 and file.metadata.num_row_groups >= len(_single_ids(fx))
    keys = [
        file.read_row_group(g, columns=["recordId"]).column(0)[0].as_py() for g in range(file.metadata.num_row_groups)
    ]
    assert len(set(keys)) == len(keys)  # one row group per record


def _marked_open_coins(fx_: Fx, record_id: str) -> int:
    """The coins that a trade of the record holds on the last bar (a trade marked open at the end), by hand."""
    trades = pq.read_table(fx_.run_dir / m.SINGLE_TRADES_FILE, filters=[("recordId", "=", record_id)]).to_pandas()
    return int(trades[trades["markedOpen"]]["symbol"].nunique())


def test_single_coin_coverage_follows_the_1h_span_and_book_coverage_the_1d_span(fx: Fx) -> None:
    ends_early = {s: (a, b - DAY_MS) for s, (a, b) in fx.market.hour_span.items()}
    market = dataclasses.replace(fx.market, hour_span=ends_early)
    plain, early = series_of(fx), series_of(fx, market=market)

    seen = 0
    for record_id in [*_single_ids(fx), SINGLE_BASE]:
        expected = _marked_open_coins(fx, record_id)
        seen += expected
        assert plain(record_id, "1d").uncovered_by_kind == {"a": 0, "b": 0, "c": expected}
        # A 1h reference that ends before the last settlement meets no gap, whatever the daily bars say.
        assert early(record_id, "1d").uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
    assert seen > 0  # a coin is held on the last bar by at least one line: the check is not vacuous
    # The book lines read the daily span: the 1h span does not move them.
    book_id = _book_id(fx)
    assert early(book_id, "1d").uncovered_by_kind == plain(book_id, "1d").uncovered_by_kind


@pytest.mark.parametrize(
    ("file", "column", "match"),
    [
        (m.SINGLE_TRADES_FILE, "entryIdx", "do not fit the bars|rebuilt differs|reconstruction"),
        (m.SINGLE_DAILY_FILE, "net", "net"),
        (m.SINGLE_DAILY_FILE, "gross", "gross"),
    ],
)
def test_a_corrupted_trade_or_daily_value_is_refused(
    fx: Fx, tmp_path: Path, file: str, column: str, match: str
) -> None:
    record_id = "c1m1-fund-L7-q80-follow-d0"
    run_dir = _copy_run(fx, tmp_path)
    path = run_dir / file
    group = _group_index(path, ("recordId",), (record_id,))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column(column).to_numpy().copy()
        values[len(values) // 2] += 3 if column == "entryIdx" else 0.01
        return _set_column(table, column, values)

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match=match) as caught:
        series_of(fx, run_dir)(record_id, "1d")
    assert str(caught.value).startswith("reconstruction: ") and "\n" not in str(caught.value)


def test_a_trade_row_of_another_era_is_refused(fx: Fx, tmp_path: Path) -> None:
    record_id = "c1m1-fund-L7-q80-follow-d0"
    run_dir = _copy_run(fx, tmp_path)
    path = run_dir / m.SINGLE_DAILY_FILE
    group = _group_index(path, ("recordId",), (record_id,))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        index = table.schema.get_field_index("era")
        return table.set_column(index, "era", pa.array(["spot"] * table.num_rows, table.schema.field("era").type))

    _rewrite(path, edit)

    with pytest.raises(scan.ScanError, match="whose era is not its own"):
        series_of(fx, run_dir)(record_id, "1d")


def test_the_single_baseline_is_in_the_single_daily_file_only(fx: Fx) -> None:
    daily_keys = {
        pq.ParquetFile(fx.run_dir / m.DAILY_FILE).read_row_group(g, columns=["cell"]).column(0)[0].as_py()
        for g in range(pq.ParquetFile(fx.run_dir / m.DAILY_FILE).metadata.num_row_groups)
    }
    single_keys = {
        pq.ParquetFile(fx.run_dir / m.SINGLE_DAILY_FILE).read_row_group(g, columns=["recordId"]).column(0)[0].as_py()
        for g in range(pq.ParquetFile(fx.run_dir / m.SINGLE_DAILY_FILE).metadata.num_row_groups)
    }
    assert SINGLE_BASE not in daily_keys and SINGLE_BASE in single_keys
    assert FLAT in daily_keys and FLAT not in single_keys and EQW in daily_keys


# Rows as the scan judges them


def test_judged_rows_keep_a_single_coin_figure_relabel_a_book_figure_and_drop_an_arm_with_no_figure() -> None:
    book_cell = next(c for c in decl.expand_book_cells())
    single_cell = next(c for c in decl.expand_single_cells())
    book_id, single_id = decl.line_id(book_cell), decl.line_id(single_cell)
    book_arm = decl.line_id(dataclasses.replace(book_cell, delay=1))
    single_arm = decl.line_id(dataclasses.replace(single_cell, delay=1))
    figure = {"label": "book", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    perp = {"label": "perp", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    empty_book = {"label": "book", "net": None, "p": None, "extra": {}}
    empty_perp = {"label": "perp", "net": None, "p": None, "extra": {}}
    rows = {
        book_id: {"kind": "trial", "figures": [figure]},
        single_id: {"kind": "trial", "figures": [perp]},
        book_arm: {"kind": "trial", "figures": [empty_book]},
        single_arm: {"kind": "trial", "figures": [empty_perp]},
        FLAT: {"kind": "control", "figures": [{"label": "book", "net": 0.0}]},
        SINGLE_BASE: {"kind": "control", "figures": [{"label": "perp", "net": 0.0}]},
        EQW: {"kind": "control", "figures": [empty_book]},
    }
    other = next(c for c in decl.expand_single_cells() if decl.line_id(c) != single_id)
    rows[decl.line_id(other)] = {"kind": "trial", "figures": [empty_perp]}

    judged = scan_c1m.judged_rows(rows)

    assert judged[book_id]["figures"] == [{**figure, "label": "perp"}]
    assert judged[single_id]["figures"] == [perp]  # the trap: a copy of X1's function would leave this empty
    assert judged[decl.line_id(other)]["figures"] == []  # a cell with no figure stays, with no segment
    assert book_arm not in judged and single_arm not in judged  # an arm with no figure is left out
    assert FLAT in judged and SINGLE_BASE in judged and EQW not in judged
    assert judged[single_id]["figures"][0]["extra"]["pSign"] == 0.2
    assert rows[book_id]["figures"][0]["label"] == "book"  # the rows of the run are not changed
    xs = scan_x1.judged_rows(rows)
    assert xs.get(single_id, {"figures": []})["figures"] == []  # X1's function does drop it: the trap is real


# verify_artifacts


def _pick(fx_: Fx, root_: Path) -> scan.RunPick:
    (pick,) = scan.complete_runs(root_, LOGGED)
    return pick


def test_verify_artifacts_requires_the_six_names_and_agrees_with_the_scan_where_both_apply(root: Path) -> None:
    run_dir = next((root / "runs" / LOGGED).iterdir())
    pick = scan.complete_runs(root, LOGGED)[0]

    checked = scan_c1m.verify_artifacts(run_dir, pick)

    assert [entry["path"] for entry in checked] == list(m.ARTIFACT_FILES) and len(checked) == 6
    assert m.FEATURES_FILE in {entry["path"] for entry in checked}
    with pytest.raises(scan.ScanError, match="lists no artifact trades.parquet"):
        scan.verify_artifacts(run_dir, pick)

    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    for name in m.ARTIFACT_FILES:
        changed = {**payload, "artifacts": [a for a in payload["artifacts"] if a["path"] != name]}
        (run_dir / scan.RESULT_FILE).write_text(json.dumps(changed), encoding="utf-8")
        with pytest.raises(scan.ScanError, match=f"run .* lists no artifact {name}"):
            scan_c1m.verify_artifacts(run_dir, pick)
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

    # A wrong hash of features.parquet is refused although the scan never reads that file.
    with open(run_dir / m.FEATURES_FILE, "ab") as handle:
        handle.write(b"x")
    for check in (scan.verify_artifacts, scan_c1m.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact features\.parquet of run .* does not match its hash"):
            check(run_dir, pick)
    (run_dir / m.FEATURES_FILE).unlink()
    for check in (scan.verify_artifacts, scan_c1m.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact features\.parquet of run .* is missing"):
            check(run_dir, pick)
    (run_dir / scan.RESULT_FILE).write_text(json.dumps({**payload, "rows": payload["rows"][:-1]}), encoding="utf-8")
    for check in (scan.verify_artifacts, scan_c1m.verify_artifacts):
        with pytest.raises(scan.ScanError, match="disagrees with the rows of run"):
            check(run_dir, pick)


def test_the_config_comes_from_config_json_and_the_reader_reuses_x1s_function(fx: Fx) -> None:
    assert scan_c1m.config_of(fx.run_dir) == fx.config == scan.STUDIES[STUDY].config_of(fx.run_dir)
    assert runner.config_hash(scan_c1m.config_of(fx.run_dir)) == fx.record.rows[0]["configHash"]
    assert scan_c1m.config_of(fx.run_dir) == scan_x1.config_of(fx.run_dir)


# Reading a run through the scan


def cut_spec(fx_: Fx) -> scan.StudySpec:
    """The C1m entry cut to the cells of the fixture run: 7 + 3 cells, their arms, the two baselines and the control."""
    full = scan.STUDIES[STUDY]
    cell_ids = {decl.line_id(line) for line in fx_.lines if line.delay == 0}
    cells = tuple(cell for cell in full.cells if cell.record_id in cell_ids)
    controls = tuple(c for c in fx_.controls if c not in (FLAT, SINGLE_BASE))
    spec = dataclasses.replace(
        full, planned_cells=len(fx_.lines) + len(fx_.controls), cells=cells, extra_charged_ids=controls
    )
    assert len(cells) == 10 and len(spec.charged_ids) == spec.planned_cells == 23
    return spec


@pytest.fixture
def root(fx: Fx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(scan, "STUDIES", {STUDY: cut_spec(fx)})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)
    target = tmp_path / "out"
    shutil.copytree(fx.out, target)
    return target


def _scan_record(root_: Path) -> dict[str, Any]:
    paths = scan.run_scan(root_, STUDY, 4_500, now=lambda: SCAN_NOW)
    return json.loads(paths[0].read_text(encoding="utf-8"))


def test_every_cell_with_a_figure_of_either_kind_is_judged_and_none_is_called_ineligible_for_its_label(
    fx: Fx, root: Path
) -> None:
    record = _scan_record(root)

    cells = {cell["recordId"]: cell for cell in record["cells"]}
    assert len(cells) == 10 and record["counts"]["cells"] == 10
    singles = [c for c in cells.values() if c["recordId"].startswith("c1m1-")]
    books = [c for c in cells.values() if c["recordId"].startswith("c1m-")]
    assert len(singles) == 3 and len(books) == 7
    for cell in cells.values():
        has_figure = any(f["net"] is not None for f in fx.rows[cell["recordId"]]["figures"])
        assert "no perp segment" not in (cell["reason"] or "")
        if has_figure:
            assert cell["status"] == "eligible", (cell["recordId"], cell["reason"])
            assert set(cell["items"]) == {"1", "2", "3", "4", "5", "6", "7"}
            assert cell["items"]["5"]["outcome"] in ("pass", "fail")  # a book study never reads n/a here
    assert any(c["status"] == "eligible" for c in singles) and any(c["status"] == "eligible" for c in books)
    assert record["loggedStudy"] == LOGGED and record["fitted"] is False
    assert record["trials"]["plannedInRegistry"] == {STUDY: 23}
    assert [a["path"] for a in record["artifactHashes"]["firstRun"]] == list(m.ARTIFACT_FILES)


def test_item_5_of_a_single_coin_cell_reads_its_p_sign_and_fails_without_it(fx: Fx, root: Path) -> None:
    single_id = "c1m1-fund-L7-q80-follow-d0"
    record = _scan_record(root)
    cell = next(c for c in record["cells"] if c["recordId"] == single_id)
    p_sign = fx.rows[single_id]["figures"][0]["extra"]["pSign"]
    assert cell["status"] == "eligible" and cell["items"]["5"]["figure"]["pSign"] == pytest.approx(p_sign)
    assert cell["items"]["5"]["outcome"] == ("pass" if p_sign <= scan.SIGN_P_MAX else "fail")

    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["recordId"] == single_id:
            del row["figures"][0]["extra"]["pSign"]
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_dir = next((root / "runs" / LOGGED).iterdir())
    result = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    result["rows"] = rows
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")

    shutil.rmtree(root / "scans")  # the scan runs once per module: this is a second look at an edited copy
    changed = _scan_record(root)

    cell = next(c for c in changed["cells"] if c["recordId"] == single_id)
    assert cell["items"]["5"]["outcome"] == "fail" and "pSign" in cell["items"]["5"]["note"]
    assert changed["nominee"] is None or changed["nominee"]["recordId"] != single_id


def test_the_scan_record_of_c1m_has_the_fields_of_the_record_of_x1(fx: Fx, root: Path) -> None:
    record = _scan_record(root)

    assert list(record) == [
        "mark",
        "study",
        "loggedStudy",
        "runId",
        "commit",
        "configHash",
        "firstRun",
        "replacement",
        "artifactHashes",
        "datasetFingerprints",
        "fundingFrame",
        "fundingRowChecks",
        "trials",
        "programCount",
        "programCountNote",
        "seed",
        "resamples",
        "time",
        "cells",
        "qualifying",
        "nominee",
        "counts",
        "fitted",
        "statement",
    ]
    assert len(record["fundingRowChecks"]) == len(fx.market.funding)


def test_a_run_that_plans_other_records_than_the_registry_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = dataclasses.replace(scan.STUDIES[STUDY], extra_charged_ids=())
    monkeypatch.setattr(scan, "STUDIES", {STUDY: dataclasses.replace(spec, planned_cells=22)})

    with pytest.raises(scan.ScanError, match="planned 23 charged configurations"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_the_scan_refuses_a_hash_that_does_not_match_and_names_the_artifact(root: Path) -> None:
    run_dir = next((root / "runs" / LOGGED).iterdir())
    with open(run_dir / m.SINGLE_TRADES_FILE, "ab") as handle:
        handle.write(b"x")

    with pytest.raises(scan.ScanError, match=r"artifact single-trades\.parquet of run .* does not match its hash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_the_c1m_reader_never_reads_the_run_log_features_or_the_exit_signal_column() -> None:
    tree = ast.parse(Path(scan_c1m.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not names & {"RUNS_FILE", "INTENTS_FILE", "read_jsonl", "_read_log", "complete_runs", "_load_logs"}
    assert not names & {"load_market", "read_metrics_frames", "_read_spot", "FEATURES_FILE"}
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert "exitSignalIdx" not in strings and "um-metrics" not in strings and "spot-1d" not in strings
    assert not {"runs.jsonl", "intents.jsonl"} & strings


def test_the_c1m_edit_of_scan_py_adds_no_selection_logic() -> None:
    """The module-level names of scan.py that the C1m edit added are the reader constant and the three builders."""
    tree = ast.parse(Path(scan.__file__).read_text(encoding="utf-8"))
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {"_c1m_load", "_c1m_config", "_c1m_cells"} <= functions
    assert scan.C1M_READER == "sandbox.scan_c1m"
