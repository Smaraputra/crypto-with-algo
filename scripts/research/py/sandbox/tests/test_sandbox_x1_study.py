"""Tests for sandbox.studies.x1_cross_section: config, plan, results, artifacts, report, timing and preflight.

Synthetic data only: panels drawn by `timing_panel`, a tiny classes file and fake pull folders in `tmp_path`. The
study is never run at its registered size: `lines` and `controls` are cut to 12 and 2, and the null and sign draws
to 100.
"""

from __future__ import annotations

import hashlib
import json
import signal
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r4.stats import p_value
from sandbox import book, calibrate_x1, causality, runner, scan, synth, x1_cells
from sandbox import x1_declaration as decl
from sandbox.runlog import MARK
from sandbox.studies import x1_cross_section as m
from sandbox.x1_universe import UniverseData, load_classes, universe_from_frames

HEX_A = "a" * 64
HEX_B = "b" * 64
COMMIT = "0" * 40
DRAWS = 100
DAY_MS = 86_400_000
N_DAYS = 400
N_COINS = 40


# Fixtures: a synthetic universe, a cut grid, a scored world


def bars_of(panel: book.Panel) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    for j, symbol in enumerate(panel.symbols):
        keep = np.isfinite(panel.open[:, j])
        out[symbol] = pd.DataFrame(
            {
                "openTime": panel.days[keep],
                "open": panel.open[keep, j],
                "high": panel.high[keep, j],
                "low": panel.low[keep, j],
                "close": panel.close[keep, j],
                "volume": panel.volume[keep, j],
                "quoteVolume": panel.quote_volume[keep, j],
            }
        )
    return out


def synthetic_universe(n_days: int = N_DAYS, n_coins: int = N_COINS, classes_sha256: str = HEX_A) -> UniverseData:
    panel, funding = m.timing_panel(n_coins, n_days, seed=11)
    frames = {s: f.assign(intervalHours=8.0) for s, f in funding.items()}
    return universe_from_frames(bars_of(panel), frames, classes_sha256=classes_sha256, exchange_info_sha256=HEX_B)


def cut_lines() -> tuple[book.Cell, ...]:
    q5 = book.Cell
    return (
        q5("res", 3, 1, "mom", 7, 30, "q5", 0),
        q5("res", 3, 1, "mom", 7, 30, "q5", 1),
        q5("ret", 3, 0, "mom", 1, 30, "q5", 0),
        q5("ret", 3, 0, "mom", 1, 30, "q5", 1),
        q5("high", 7, 0, "rev", 7, 30, "q5", 0),
        q5("high", 7, 0, "rev", 7, 30, "q5", 1),
        q5("ret", 3, 0, "rev", 7, 30, "q5", 0),
        q5("ret", 7, 1, "mom", 7, 50, "q5", 0),
        q5("ret", 3, 0, "mom", 7, 30, "rk", 0),
        q5("ret", 14, 0, "mom", 1, 50, "q5", 0),
        q5("high", 3, 0, "mom", 1, 30, "q5", 0),
        # No candidate ever: a stale lag of 276 days plus 247 days of history is beyond the 400 days of the panel.
        q5("res", 180, 7, "mom", 28, 30, "q5", 0),
    )


CUT_CONTROLS = ("x1-ew-H7-U30", decl.BASELINE_FLAT_ID)


@dataclass(frozen=True)
class World:
    universe: UniverseData
    prep: x1_cells.Prepared
    cells: tuple[book.Cell, ...]
    controls: tuple[str, ...]
    scored: list[x1_cells.CellResult | x1_cells.ControlResult]


@pytest.fixture(scope="module")
def world() -> World:
    universe = synthetic_universe()
    prep = x1_cells.prepare(universe)
    cells = cut_lines()
    scored = x1_cells.score_all(
        prep,
        cells,
        CUT_CONTROLS,
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    return World(universe, prep, cells, CUT_CONTROLS, scored)


@pytest.fixture
def cut(monkeypatch: pytest.MonkeyPatch) -> None:
    """The study with 12 lines, 2 controls and 100 draws, and the synthetic universe instead of the pulls."""
    monkeypatch.setattr(m, "lines", cut_lines)
    monkeypatch.setattr(m, "controls", lambda: CUT_CONTROLS)
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", DRAWS)
    monkeypatch.setattr(m, "PERMUTATION_DRAWS", 4)
    monkeypatch.setattr(
        m,
        "load_market",
        lambda paths: synthetic_universe(classes_sha256=load_classes(paths[m.CLASSES_ID]).file_sha256),
    )


# A config, its files and a context


def classes_file(path: Path) -> None:
    folders = {
        symbol: {"include": True, "reason": "exchange:perpetual-coin-usdt", "excluded": False}
        for symbol in ("BTCUSDT", "ETHUSDT")
    }
    path.write_text(
        json.dumps(
            {
                "exchangeInfoSha256": HEX_B,
                "constantsSource": "scripts/research/universe-source.ts",
                "constantsSourceSha256": HEX_A,
                "folders": folders,
            }
        ),
        encoding="utf-8",
    )


def make_config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    classes = tmp_path / "classes.json"
    if not classes.exists():
        classes_file(classes)
    for name in (m.BARS_ID, m.FUNDING_ID):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        (folder / "SHA256SUMS").write_text(f"{name}\n", encoding="utf-8")
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "datasets": [
            {"id": m.CLASSES_ID, "path": str(classes), "kind": "file"},
            {"id": m.BARS_ID, "path": str(tmp_path / m.BARS_ID), "kind": "sums"},
            {"id": m.FUNDING_ID, "path": str(tmp_path / m.FUNDING_ID), "kind": "sums"},
        ],
        "declarationHash": HEX_A,
    }
    config.update(changes)
    if "declarationHash" not in changes:
        paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
        _, config["declarationHash"] = m.rebuild_declaration(paths, runner.fingerprint(config["datasets"]))
    return config


def make_context(config: dict[str, Any], run_dir: Path) -> Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.x1_cross_section",
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={e["id"]: Path(e["path"]) for e in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


Context = runner.Context


# 1. Config


def test_a_valid_config_parses() -> None:
    config = make_config_in_memory()
    settings = m.parse_config(config)
    assert settings.module_seed == decl.MODULE_SEED and settings.sign_seed == decl.SIGN_SEED
    assert settings.declaration_hash == HEX_A and not hasattr(settings, "workers")
    # The number of workers is not a key of the config: it comes from X1_WORKERS only.
    with pytest.raises(m.ConfigError, match="unknown"):
        m.parse_config({**config, "workers": 3})


def make_config_in_memory(**changes: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": decl.MODULE_SEED,
        "sign_seed": decl.SIGN_SEED,
        "datasets": [
            {"id": m.CLASSES_ID, "path": "/classes.json", "kind": "file"},
            {"id": m.BARS_ID, "path": "/um-1d", "kind": "sums"},
            {"id": m.FUNDING_ID, "path": "/um-funding", "kind": "sums"},
        ],
        "declarationHash": HEX_A,
    }
    config.update(changes)
    return config


def datasets_with(**changes: Any) -> list[dict[str, str]]:
    base = make_config_in_memory()["datasets"]
    return [{**d, **changes} if d["id"] == "um-1d" else d for d in base]


@pytest.mark.parametrize(
    "changes",
    [
        {"include_holdout_a": False},
        {"include_holdout_a": 1},
        {"include_lockbox": False},
        {"include_lockbox": None},
        {"seed": decl.MODULE_SEED + 1},
        {"seed": True},
        {"seed": float(decl.MODULE_SEED)},
        {"sign_seed": decl.SIGN_SEED + 1},
        {"sign_seed": str(decl.SIGN_SEED)},
        {"declarationHash": "A" * 64},
        {"declarationHash": "a" * 63},
        {"declarationHash": 5},
        {"workers": 1},
        {"datasets": []},
        {"datasets": "x"},
        {"datasets": datasets_with(kind="file")},
        {"datasets": datasets_with(id="um-1h")},
        {"datasets": make_config_in_memory()["datasets"][:2]},
        {"datasets": [*make_config_in_memory()["datasets"], {"id": "um-1h", "path": "/x", "kind": "sums"}]},
        {"datasets": [*make_config_in_memory()["datasets"][:2], {"id": "um-1d", "path": "/y", "kind": "sums"}]},
    ],
)
def test_a_changed_key_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(m.ConfigError):
        m.parse_config(make_config_in_memory(**changes))


def test_missing_and_unknown_keys_are_refused() -> None:
    base = make_config_in_memory()
    for key in m.CONFIG_KEYS:
        trimmed = {k: v for k, v in base.items() if k != key}
        with pytest.raises(m.ConfigError, match="missing"):
            m.parse_config(trimmed)
    for extra in ("draws", "universes", "lookbacks", "module_seed", "timeframes", "workers"):
        with pytest.raises(m.ConfigError, match="unknown"):
            m.parse_config({**base, extra: 1})
    with pytest.raises(m.ConfigError):
        m.parse_config([base])


# 2. Plan


def test_the_plan_has_3360_trial_lines_then_10_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: synthetic_universe(300, 12))
    config = make_config(tmp_path)
    planned = m.plan(make_context(config, tmp_path / "run"))
    runner.validate_plan(planned)
    assert len(planned) == decl.N_TRIAL_LINES + decl.N_CONTROLS == 3370
    assert len({p.record_id for p in planned}) == 3370
    assert [p.kind for p in planned] == ["trial"] * 3360 + ["control"] * 10
    assert [p.record_id for p in planned[:3360]] == [book.cell_id(c) for c in decl.trial_lines()]
    assert [p.record_id for p in planned[3360:]] == list(decl.control_ids())
    assert all(p.configurations == 1 and p.input == "price-ohlcv" and p.horizon == "1d" for p in planned)
    assert {p.target for p in planned[:3360]} == {"relative-rank"}
    assert {p.target for p in planned[3360:]} == {"control"}
    assert planned[0].universe == "top-30-by-quote-volume"
    assert {p.universe for p in planned[:3360]} == {f"top-{u}-by-quote-volume" for u in decl.UNIVERSES}
    assert planned[-1].record_id == decl.BASELINE_FLAT_ID and planned[-1].universe == "none"
    assert planned[-2].universe == "top-100-by-quote-volume"
    # One span for all: the panel's first day to the end of its last day, inside exploration.
    assert len({p.span for p in planned}) == 1
    first, last = planned[0].span
    universe = synthetic_universe(300, 12)
    assert first == int(universe.panel.days[0]) and last == int(universe.panel.days[-1]) + DAY_MS


def test_the_plan_refuses_another_declaration_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: synthetic_universe(300, 12))
    config = make_config(tmp_path, declarationHash=HEX_A)
    with pytest.raises(m.ConfigError, match="differs from the rebuilt one"):
        m.plan(make_context(config, tmp_path / "run"))


def test_the_declaration_hash_follows_the_classes_file_the_fingerprints_and_the_code(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    paths = {e["id"]: Path(e["path"]) for e in config["datasets"]}
    datasets = runner.fingerprint(config["datasets"])
    declaration, digest = m.rebuild_declaration(paths, datasets)
    assert digest == config["declarationHash"] == decl.declaration_hash(declaration)
    assert declaration.counts["trialLines"] == 3360 and declaration.counts["controls"] == 10
    # A pull's SHA256SUMS changes: the fingerprint and the hash change.
    (tmp_path / m.BARS_ID / "SHA256SUMS").write_text("another pull\n", encoding="utf-8")
    again = runner.fingerprint(config["datasets"])
    assert m.rebuild_declaration(paths, again)[1] != digest
    # The runner's fingerprint of the classes file must equal the file's hash.
    stale = [{**d, "sha256": HEX_A} if d["id"] == m.CLASSES_ID else d for d in again]
    with pytest.raises(m.ConfigError, match="changed after"):
        m.rebuild_declaration(paths, stale)
    # The code digest is part of the declaration.
    assert declaration.code_digest != HEX_A


def test_the_causal_cases_are_the_cell_engines() -> None:
    cases = m.causal_cases(None)
    assert [c.name for c in cases] == [c.name for c in x1_cells.causal_cases()]
    assert len(cases) == 8 and all(isinstance(c, causality.CausalCase) for c in cases)


# 3. Result mapping


def test_a_line_with_no_figure_maps_to_a_segment_with_no_years(world: World) -> None:
    last = world.scored[len(world.cells) - 1]
    assert isinstance(last, x1_cells.CellResult) and last.status == x1_cells.STATUS_NO_FIGURE
    result = m.to_result(book.cell_id(world.cells[-1]), last)
    (segment,) = result.segments
    assert segment.label == "book" and segment.years == ()
    for name in ("gross", "net", "observed", "null_draws", "null_name"):
        assert getattr(segment, name) is None
    assert segment.extra == {} and "no figure" in result.notes and result.cost == m.cost_text()


def test_a_trial_maps_to_one_segment_book_with_its_null_and_extras(world: World) -> None:
    for cell, scored in zip(world.cells[:-1], world.scored[: len(world.cells) - 1], strict=True):
        assert isinstance(scored, x1_cells.CellResult) and scored.status == x1_cells.STATUS_OK
        result = m.to_result(book.cell_id(cell), scored)
        (segment,) = result.segments
        assert segment.label == "book" and segment.null_name == "studentized-block-bootstrap"
        assert segment.gross == scored.gross_sum and segment.net == scored.net_sum
        assert segment.observed == scored.observed
        assert [(y.year, y.n, y.gross, y.net) for y in segment.years] == [
            (y.year, y.n, y.gross, y.net) for y in scored.years or ()
        ]
        assert set(segment.extra) == {"pSign", "tail25Net", "tail10Net", "exits"}
        assert segment.extra == {
            "pSign": scored.p_sign,
            "tail25Net": scored.net_tail25,
            "tail10Net": scored.net_tail10,
            "exits": float(scored.exits),
        }
        assert scored.exits is not None and scored.exits >= 0
        assert all(v is None or np.isfinite(v) for v in segment.extra.values())
        assert np.isfinite(np.asarray(segment.null_draws)).all() and len(segment.null_draws) == DRAWS  # type: ignore[arg-type]
        # The p of the runner, computed from `observed` and the draws, is the engine's p.
        figure = runner._segment_to_figure(segment)
        assert figure["p"] == scored.p == p_value(scored.observed, scored.null_draws)
        assert figure["nullDraws"] == DRAWS and figure["extra"]["pSign"] == scored.p_sign


def test_a_control_maps_to_its_raw_figures_and_no_null(world: World) -> None:
    for control_id, scored in zip(world.controls, world.scored[len(world.cells) :], strict=True):
        assert isinstance(scored, x1_cells.ControlResult)
        result = m.to_result(control_id, scored)
        (segment,) = result.segments
        assert segment.label == "book" and segment.observed is None and segment.null_draws is None
        assert segment.null_name is None and segment.extra == {}
        assert segment.gross == scored.gross_sum and segment.net == scored.net_sum
        assert sum(y.n for y in segment.years) == scored.n_days
        assert runner._segment_to_figure(segment)["p"] is None


def test_every_result_passes_the_runners_validation(world: World, cut: None) -> None:
    ids = [book.cell_id(c) for c in world.cells] + list(world.controls)
    planned = [
        runner.Planned(
            i,
            "trial" if k < len(world.cells) else "control",
            "u",
            (0, DAY_MS),
            "price-ohlcv",
            "1d",
            "relative-rank" if k < len(world.cells) else "control",
            1,
        )
        for k, i in enumerate(ids)
    ]
    runner.validate_results(planned, [m.to_result(i, r) for i, r in zip(ids, world.scored, strict=True)])


def test_the_cost_text_names_the_model() -> None:
    text = m.cost_text()
    for part in ("5 bps a side", "2 bps up to rank 10", "50 bps beyond rank 50", "funding", "25 and 10 bps"):
        assert part in text


# 4. Artifacts


def read(path: Path) -> pd.DataFrame:
    return pq.read_table(path).to_pandas()


def written_cells(world: World) -> dict[str, book.Cell]:
    """The cells with a figure, of either delay, by id: the ones whose books are written."""
    return {book.cell_id(c): c for c, r in zip(world.cells, world.scored, strict=False) if r.status == "ok"}


def write(world: World, path: Path, **kwargs: Any) -> m.ArtifactReport:
    return m.write_artifacts(
        world.prep, world.universe.funding, world.cells, world.controls, world.scored, path, **kwargs
    )


def check_files(world: World, daily: Path, weights: Path, funding: Path) -> m.CheckSummary:
    return m.check_artifacts(
        world.prep, world.universe.funding, world.cells, world.controls, world.scored, daily, weights, funding
    )


def test_the_artifacts_are_written_once_and_add_up(world: World, tmp_path: Path) -> None:
    report = write(world, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(m.ARTIFACT_FILES)
    daily = read(tmp_path / "daily.parquet")
    weights = read(tmp_path / "weights.parquet")
    funding = read(tmp_path / "funding.parquet")
    assert list(daily.columns) == [
        "cell",
        "day",
        "gross",
        "cost",
        "funding",
        "netExFunding",
        "net",
        "testedGross",
        "testedNet",
        "held",
    ]
    assert list(weights.columns) == ["book", "cell", "day", "symbol", "weight", "traded", "cost"]
    assert list(funding.columns) == ["book", "cell", "day", "symbol", "funding"]
    assert report.rows == {
        "daily.parquet": len(daily),
        "weights.parquet": len(weights),
        "funding.parquet": len(funding),
    }
    ids = [book.cell_id(c) for c in world.cells] + list(world.controls)
    with_figure = [i for i, r in zip(ids, world.scored, strict=True) if r.status == x1_cells.STATUS_OK]
    assert sorted(daily["cell"].unique()) == sorted(with_figure)
    # A line's rows are its series, day by day.
    for line_id, r in zip(ids, world.scored, strict=True):
        if r.status != x1_cells.STATUS_OK:
            continue
        rows = daily[daily["cell"] == line_id]
        assert np.array_equal(rows["day"].to_numpy(), r.days)
        assert np.array_equal(rows["net"].to_numpy(), r.net)
        assert np.array_equal(rows["held"].to_numpy(), r.held_per_day)
    controls = daily[daily["cell"].isin(world.controls)]
    assert controls["testedGross"].isna().all() and controls["testedNet"].isna().all()
    cells = daily[~daily["cell"].isin(world.controls)]
    assert cells["testedNet"].notna().all() and cells["testedGross"].notna().all()
    flat = daily[daily["cell"] == decl.BASELINE_FLAT_ID]
    assert len(flat) == len(world.prep.panel.days) and (flat["net"] == 0.0).all()
    # Weights and funding: every cell with a figure of either delay. A delay-0 cell holds its own book and its twins, a
    # delay-1 cell its own book.
    written = written_cells(world)
    assert len(written) == 11
    assert set(weights["cell"]) == set(written) and set(funding["cell"]) <= set(written)
    for cell_id, cell in written.items():
        books = set(weights[weights["cell"] == cell_id]["book"])
        assert books == set(m.expected_books(cell))
        assert set(funding[funding["cell"] == cell_id]["book"]) <= books
        if cell.delay == 1:
            assert books == {"cell"}
        else:
            assert books == {"cell", *(f"twin-{lag}" for lag in book.stale_lags(cell))}
    assert not set(weights["cell"]) & set(world.controls)
    # The check read the files back and rebuilt every cell and book.
    assert report.check == m.CheckSummary(
        lines=13,
        cells_rebuilt=11,
        books_rebuilt=sum(len(m.expected_books(c)) for c in written.values()),
        funding_stride=1,
        funding_seed=m.FUNDING_CHECK_SEED,
        funding_cells_checked=11,
    )
    again = check_files(world, tmp_path / "daily.parquet", tmp_path / "weights.parquet", tmp_path / "funding.parquet")
    assert again == report.check
    with pytest.raises(m.ArtifactError, match="written once"):
        write(world, tmp_path)


def test_the_net_rebuilt_from_the_weights_equals_the_daily_series(world: World, tmp_path: Path) -> None:
    write(world, tmp_path)
    weights = read(tmp_path / "weights.parquet")
    funding = read(tmp_path / "funding.parquet")
    panel = world.prep.panel
    day0 = int(panel.days[0])
    coin = {s: j for j, s in enumerate(panel.symbols)}
    r_fill = np.where(np.isfinite(world.prep.R), world.prep.R, 0.0)
    checked = 0
    for cell, r in zip(world.cells, world.scored, strict=False):
        if r.status != x1_cells.STATUS_OK:
            continue
        own = (weights["cell"] == book.cell_id(cell)) & (weights["book"] == "cell")
        rows = weights[own]
        d = ((rows["day"].to_numpy() - day0) // DAY_MS).astype(int)
        j = np.array([coin[s] for s in rows["symbol"]])
        gross = np.bincount(d, weights=rows["weight"].to_numpy() * r_fill[d, j], minlength=len(panel.days))
        cost = np.bincount(d, weights=rows["cost"].to_numpy(), minlength=len(panel.days))
        frows = funding[(funding["cell"] == book.cell_id(cell)) & (funding["book"] == "cell")]
        fd = ((frows["day"].to_numpy() - day0) // DAY_MS).astype(int)
        fund = np.bincount(fd, weights=frows["funding"].to_numpy(), minlength=len(panel.days))
        s = slice(r.start, None)
        assert np.max(np.abs((gross - cost - fund)[s] - r.net)) <= 1e-12
        checked += 1
    assert checked == 11
    # A delay-1 line starts on the day of its delay-0 line (build brief 28b1b, F1).
    for k in (0, 2, 4):
        assert world.scored[k + 1].start == world.scored[k].start


def corrupted(src: Path, dst: Path, column: str, row: int, delta: float, group: int = 0) -> None:
    """Copy a parquet file with the same row groups, adding `delta` to one value of one row group."""
    source = pq.ParquetFile(src)
    with pq.ParquetWriter(dst, source.schema_arrow) as writer:
        for g in range(source.metadata.num_row_groups):
            table = source.read_row_group(g)
            if g == group:
                values = table.column(column).to_numpy().copy()
                values[row] += delta
                table = table.set_column(table.schema.get_field_index(column), column, pa.array(values))
            writer.write_table(table)


def with_extra_group(src: Path, dst: Path, edit: Any) -> None:
    """Copy a parquet file with the same row groups and one more: the first row group, edited by `edit`."""
    source = pq.ParquetFile(src)
    with pq.ParquetWriter(dst, source.schema_arrow) as writer:
        for g in range(source.metadata.num_row_groups):
            writer.write_table(source.read_row_group(g))
        writer.write_table(edit(source.read_row_group(0)))


def with_text(column: str, value: str) -> Any:
    def edit(table: pa.Table) -> pa.Table:
        return table.set_column(
            table.schema.get_field_index(column), column, pa.array([value] * table.num_rows, pa.string())
        )

    return edit


@pytest.mark.parametrize(
    ("column", "file", "group", "message"),
    [
        ("weight", "weights", 0, "rebuilt from the stored books differs|settlements"),
        ("weight", "weights", 1, "rebuilt from the stored books differs|settlements"),
        ("cost", "weights", 0, "cost column"),
        ("funding", "funding", 0, "rebuilt from the stored books differs|settlements"),
        ("funding", "funding", 2, "rebuilt from the stored books differs|settlements"),
    ],
)
def test_a_broken_artifact_fails_the_consistency_check(
    world: World, tmp_path: Path, column: str, file: str, group: int, message: str
) -> None:
    write(world, tmp_path)
    paths = {name: tmp_path / f"{name}.parquet" for name in ("daily", "weights", "funding")}
    broken = tmp_path / f"broken-{file}.parquet"
    corrupted(paths[file], broken, column, 3, 1e-6, group)
    paths[file] = broken
    with pytest.raises(m.ArtifactError, match=message):
        check_files(world, paths["daily"], paths["weights"], paths["funding"])


def test_a_changed_daily_column_fails_the_consistency_check(world: World, tmp_path: Path) -> None:
    write(world, tmp_path)
    broken = tmp_path / "broken-daily.parquet"
    corrupted(tmp_path / "daily.parquet", broken, "net", 5, 1e-9)
    with pytest.raises(m.ArtifactError, match="column net of"):
        check_files(world, broken, tmp_path / "weights.parquet", tmp_path / "funding.parquet")


@pytest.mark.parametrize(
    ("file", "edit", "message"),
    [
        ("daily", lambda table: table, "more than one row group"),
        ("daily", with_text("cell", "x1-not-a-line"), "not a planned line"),
        ("weights", lambda table: table, "more than one row group"),
        ("weights", with_text("cell", "x1-not-a-line"), "not a planned line"),
        ("weights", with_text("cell", CUT_CONTROLS[0]), "not a cell with a figure"),
        ("weights", with_text("book", "twin-999"), "does not write"),
        ("funding", lambda table: table, "more than one row group"),
        ("funding", with_text("cell", "x1-not-a-line"), "not a planned line"),
        ("funding", with_text("book", "twin-999"), "does not write"),
    ],
)
def test_an_extra_duplicate_or_unplanned_row_group_is_refused(
    world: World, tmp_path: Path, file: str, edit: Any, message: str
) -> None:
    write(world, tmp_path)
    paths = {name: tmp_path / f"{name}.parquet" for name in ("daily", "weights", "funding")}
    broken = tmp_path / f"extra-{file}.parquet"
    with_extra_group(paths[file], broken, edit)
    paths[file] = broken
    with pytest.raises(m.ArtifactError, match=message):
        check_files(world, paths["daily"], paths["weights"], paths["funding"])


def test_a_delay_1_book_with_a_twin_group_is_refused(world: World, tmp_path: Path) -> None:
    write(world, tmp_path)
    delay1 = book.cell_id(world.cells[1])
    broken = tmp_path / "extra-weights.parquet"
    source = pq.ParquetFile(tmp_path / "weights.parquet")
    keys = [(g, source.read_row_group(g).column("cell")[0].as_py()) for g in range(source.metadata.num_row_groups)]
    group = next(g for g, cell_id in keys if cell_id == delay1)

    with pq.ParquetWriter(broken, source.schema_arrow) as writer:
        for g in range(source.metadata.num_row_groups):
            writer.write_table(source.read_row_group(g))
        writer.write_table(with_text("book", "twin-5")(source.read_row_group(group)))
    with pytest.raises(m.ArtifactError, match="does not write"):
        check_files(world, tmp_path / "daily.parquet", broken, tmp_path / "funding.parquet")


def test_net_ex_funding_is_rebuilt_from_gross_and_cost(world: World, tmp_path: Path) -> None:
    scored = list(world.scored)
    result = scored[0]
    assert isinstance(result, x1_cells.CellResult) and result.net_ex_funding is not None
    scored[0] = replace(result, net_ex_funding=result.net_ex_funding + 1e-6)
    with pytest.raises(m.ArtifactError, match="netExFunding"):
        m.write_artifacts(world.prep, world.universe.funding, world.cells, world.controls, scored, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_funding_is_rederived_from_the_raw_settlements(world: World, tmp_path: Path) -> None:
    """The writer's funding comes from `prep.rate_open` and `prep.rate_intraday`. With those scaled and every result
    scored from them, the weights, the funding and `daily.parquet` agree with one another, and only the settlements of
    the pull, read apart from them, show it."""
    bad = replace(world.prep, rate_open=world.prep.rate_open * 1.01)
    scored = x1_cells.score_all(
        bad,
        world.cells[:3],
        (),
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )
    with pytest.raises(m.ArtifactError, match="settlements"):
        m.write_artifacts(bad, world.universe.funding, world.cells[:3], (), scored, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_settlement_funding_equals_the_writers_funding(world: World) -> None:
    for cell in (world.cells[0], world.cells[4], world.cells[8], world.cells[3]):
        built = m._cell_book(world.prep, cell)
        dense = m._funding_dense(world.prep, built.W)
        raw = m._settlement_funding(world.prep, world.universe.funding, built.W, 0)
        assert np.max(np.abs(dense - raw)) <= 1e-12 and np.abs(raw).sum() > 0.0


def test_the_funding_check_samples_one_in_the_stride_with_a_recorded_seed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "FUNDING_CHECK_STRIDE", 10)
    report = write(world, tmp_path)
    assert report.check.funding_stride == 10 and report.check.funding_seed == m.FUNDING_CHECK_SEED
    assert report.check.funding_cells_checked == 2 and report.check.cells_rebuilt == 11
    text = m._artifact_section(report)
    assert "a seeded sample of one in 10 (seed 5150707)" in text and "2 of the 11 lines" in text
    ids = [f"c{i}" for i in range(25)]
    assert m._funding_sample(ids, 10, 1) == m._funding_sample(ids, 10, 1)
    assert len(m._funding_sample(ids, 10, 1)) == 3 and m._funding_sample(ids, 1, 1) == set(ids)


def rebuild_inputs(world: World, k: int) -> tuple[Any, ...]:
    """The arguments of `m._rebuild_line` for line `k` of the world, with copies of the stored columns."""
    cell, result = world.cells[k], world.scored[k]
    assert isinstance(result, x1_cells.CellResult)
    rows = m.book_rows(world.prep, cell, result)
    parts = {
        r.book: ({n: v.copy() for n, v in r.weights.items()}, {n: v.copy() for n, v in r.funding.items()}) for r in rows
    }
    daily = {
        "day": result.days,
        "gross": result.gross,
        "cost": result.cost,
        "funding": result.funding,
        "netExFunding": result.net_ex_funding,
        "net": result.net,
        "held": result.held_per_day,
    }
    if cell.delay == 0:
        daily["testedGross"] = result.tested_gross
        daily["testedNet"] = result.tested_net
    panel = world.prep.panel
    grid = m._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    return world.prep, world.universe.funding, grid, cell, result, daily, parts


def test_the_tested_columns_are_rebuilt_from_the_stored_twin_books(world: World) -> None:
    for k in (0, 2, 4, 8):
        args = rebuild_inputs(world, k)
        assert m._rebuild_line(*args, settlements=True, daily_name="daily.parquet") == 4
    args = rebuild_inputs(world, 2)
    twin = f"twin-{book.stale_lags(world.cells[2])[0]}"
    twin_weights = args[6][twin][0]["weight"]
    twin_weights[len(twin_weights) // 2] += 1e-6
    with pytest.raises(m.ArtifactError, match="testedGross"):
        m._rebuild_line(*args, settlements=False, daily_name="daily.parquet")
    # The same corruption is also seen by the settlements, which every twin's funding goes through.
    with pytest.raises(m.ArtifactError, match="settlements"):
        m._rebuild_line(*args, settlements=True, daily_name="daily.parquet")


def test_a_delay_1_line_is_rebuilt_from_its_own_book_and_must_start_on_its_delay_0_day(
    world: World, tmp_path: Path
) -> None:
    for k in (1, 3, 5):
        args = rebuild_inputs(world, k)
        assert world.cells[k].delay == 1
        assert m._rebuild_line(*args, settlements=True, daily_name="daily.parquet") == 1
    scored = list(world.scored)
    late = scored[1]
    assert isinstance(late, x1_cells.CellResult) and late.start is not None
    scored[1] = replace(late, start=int(late.start) + 1)
    with pytest.raises(m.ArtifactError, match="must start on the day"):
        m.write_artifacts(world.prep, world.universe.funding, world.cells, world.controls, scored, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_cost_of_a_delay_1_book_splits_rebuild_trades_and_exits(world: World) -> None:
    for k in (1, 3):
        cell = world.cells[k]
        built = m._cell_book(world.prep, cell)
        rebuilt, leaving = m._trade_split(world.prep, cell)
        assert np.max(np.abs(rebuilt + leaving - built.traded)) <= 1e-12
        assert (rebuilt >= 0.0).all() and (leaving >= 0.0).all()
        cost = m._cost_matrix(world.prep, cell, built)
        assert np.max(np.abs(cost.sum(axis=1) - built.cost)) <= 1e-12
        # Each coin-day pays its notional times the cost of one day or of two days before the fill.
        c = world.prep.cost50
        expected = np.zeros_like(cost)
        expected[2:] += rebuilt[2:] * c[:-2]
        expected[1:] += leaving[1:] * c[:-1]
        assert np.array_equal(cost, expected)
        assert world.scored[k].exits is not None


def test_a_failed_check_leaves_no_file(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise m.ArtifactError("broken on purpose")

    monkeypatch.setattr(m, "check_artifacts", fail)
    with pytest.raises(m.ArtifactError, match="on purpose"):
        write(world, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_failing_second_rename_removes_the_final_files_it_created(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.rename
    calls: list[str] = []

    def flaky(self: Path, target: Any) -> Any:
        calls.append(self.name)
        if len(calls) == 2:
            raise OSError("rename failed on purpose")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", flaky)
    with pytest.raises(OSError, match="on purpose"):
        write(world, tmp_path)
    assert calls == ["daily.parquet.partial", "weights.parquet.partial"]
    assert list(tmp_path.iterdir()) == []


def test_keep_false_measures_the_files_and_leaves_nothing(world: World, tmp_path: Path) -> None:
    report = write(world, tmp_path, keep=False)
    assert list(tmp_path.iterdir()) == []
    assert report.daily_bytes > 0 and all(b > 0 for b in report.file_bytes.values())
    written = set(written_cells(world))
    assert set(report.weights_bytes) == written and set(report.funding_bytes) <= written
    assert sum(report.weights_bytes.values()) > 0
    assert report.write_seconds > 0.0 and report.check_seconds > 0.0


def test_an_interrupt_right_after_the_second_rename_leaves_no_final_file(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.rename
    calls: list[str] = []

    def interrupted(self: Path, target: Any) -> Any:
        calls.append(self.name)
        moved = real(self, target)
        if len(calls) == 2:
            raise KeyboardInterrupt  # after the rename, before the bookkeeping of it
        return moved

    monkeypatch.setattr(Path, "rename", interrupted)
    with pytest.raises(KeyboardInterrupt):
        write(world, tmp_path)
    assert calls == ["daily.parquet.partial", "weights.parquet.partial"]
    assert list(tmp_path.iterdir()) == []


def test_sigterm_becomes_an_exception_while_the_block_runs_and_the_old_handler_comes_back() -> None:
    before = signal.getsignal(signal.SIGTERM)
    with m._sigterm_raises():
        assert signal.getsignal(signal.SIGTERM) is not before
        with pytest.raises(m.Terminated) as caught:
            signal.raise_signal(signal.SIGTERM)
        assert caught.value.code == 143 == m.TERMINATE_CODE
        assert isinstance(caught.value, SystemExit)
    assert signal.getsignal(signal.SIGTERM) == before


def test_signals_are_left_alone_outside_the_main_thread() -> None:
    before = signal.getsignal(signal.SIGTERM)
    seen: list[Any] = []

    def work() -> None:
        with m._sigterm_raises():
            seen.append(signal.getsignal(signal.SIGTERM))

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert seen == [before] and signal.getsignal(signal.SIGTERM) == before


def test_a_sigterm_during_the_run_unwinds_through_the_artifact_write_and_leaves_nothing(
    tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)
    run_dir.mkdir()

    def terminated(*args: Any, **kwargs: Any) -> None:
        # The files exist by now: the three partial ones, under their partial names.
        assert sorted(p.name for p in run_dir.iterdir()) == sorted(f"{n}.partial" for n in m.ARTIFACT_FILES)
        signal.raise_signal(signal.SIGTERM)

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(m, "check_artifacts", terminated)
    with pytest.raises(m.Terminated):
        m.run(context, planned)
    assert list(run_dir.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) == before


def test_a_weights_row_before_the_day_before_the_start_and_a_funding_row_before_the_start_are_refused(
    world: World,
) -> None:
    k = 2
    result = world.scored[k]
    assert isinstance(result, x1_cells.CellResult) and result.start is not None and result.start >= 4
    day0 = int(world.prep.panel.days[0])
    start = int(result.start)
    # The honest rows pass, with the weights from the day before the start and the funding from the start.
    args = rebuild_inputs(world, k)
    weights, funding = args[6]["cell"]
    assert int(weights["day"].min()) >= day0 + (start - 1) * DAY_MS
    assert int(funding["day"].min()) >= day0 + start * DAY_MS
    assert m._rebuild_line(*args, settlements=True, daily_name="daily.parquet") == 4
    # The day before the start is the earliest weights day allowed (the rule is not off by one).
    args = rebuild_inputs(world, k)
    args[6]["cell"][0]["day"][0] = day0 + (start - 1) * DAY_MS
    with pytest.raises(m.ArtifactError) as other:
        m._rebuild_line(*args, settlements=True, daily_name="daily.parquet")
    assert "lies before" not in str(other.value)
    # A funding row on the day before the start of the series.
    args = rebuild_inputs(world, k)
    args[6]["cell"][1]["day"][0] = day0 + (start - 1) * DAY_MS
    with pytest.raises(m.ArtifactError, match="funding row lies before"):
        m._rebuild_line(*args, settlements=True, daily_name="daily.parquet")
    # A weights row three days before the start (two days before the day the weights begin).
    args = rebuild_inputs(world, k)
    args[6]["cell"][0]["day"][0] = day0 + (start - 3) * DAY_MS
    with pytest.raises(m.ArtifactError, match="weights row lies before"):
        m._rebuild_line(*args, settlements=True, daily_name="daily.parquet")
    # A twin book is held to the same rule.
    args = rebuild_inputs(world, k)
    twin = f"twin-{book.stale_lags(world.cells[k])[0]}"
    args[6][twin][0]["day"][0] = day0 + (start - 3) * DAY_MS
    with pytest.raises(m.ArtifactError, match="weights row lies before"):
        m._rebuild_line(*args, settlements=True, daily_name="daily.parquet")


def test_the_cell_book_is_the_cell_book_of_the_twin_builder(world: World) -> None:
    for cell in (world.cells[0], world.cells[4], world.cells[8]):
        score = world.prep.score(cell.signal, cell.L, cell.S)
        expected, _ = book.twin_books(
            world.prep.panel,
            world.prep.R,
            world.prep.last_bar,
            score,
            world.prep.rank,
            world.prep.cost50,
            world.prep.rate_open,
            world.prep.rate_intraday,
            cell=cell,
        )
        mine = m._cell_book(world.prep, cell)
        for name in ("gross", "cost", "funding", "W", "traded", "exits"):
            assert np.array_equal(getattr(mine, name), getattr(expected, name))
        assert mine.first_invested == expected.first_invested


def test_the_funding_accessors_equal_the_engines_funding_per_coin(world: World, tmp_path: Path) -> None:
    write(world, tmp_path)
    table = read(tmp_path / "funding.parquet")
    index = m.funding_index(table)
    panel = world.prep.panel
    seen = 0
    for k in (0, 2):
        cell = world.cells[k]
        result = world.scored[k]
        assert isinstance(result, x1_cells.CellResult)
        cell_id = book.cell_id(cell)
        # The engine's funding of one coin: the book run with the settlements of that coin alone.
        for symbol in table[(table["cell"] == cell_id) & (table["book"] == "cell")]["symbol"].unique()[:3]:
            alone = x1_cells.prepare_panel(panel, {symbol: world.universe.funding[symbol]})
            engine = m._cell_book(alone, cell).funding[result.start :]
            from_index = np.array([m.funding_from_index(index, cell_id, symbol, int(d)) for d in result.days])
            from_table = np.array([m.funding_of(table, cell_id, symbol, int(d)) for d in result.days])
            assert np.max(np.abs(from_index - engine)) <= 1e-12
            assert np.array_equal(from_index, from_table)
            assert np.abs(engine).sum() > 0.0
            seen += 1
    assert seen == 6
    cell_id = book.cell_id(world.cells[0])
    result = world.scored[0]
    # A coin-day with no charge is zero, an unknown cell or coin too.
    for accessor in (
        lambda c, s, d: m.funding_of(table, c, s, d),
        lambda c, s, d: m.funding_from_index(index, c, s, d),
    ):
        assert accessor(cell_id, "NOSUCHUSDT", int(result.days[0])) == 0.0
        assert accessor("no-cell", "BTCUSDT", int(result.days[0])) == 0.0
        assert accessor(cell_id, "BTCUSDT", 12345) == 0.0
    # Summed over the coins it is the cell's funding of the day.
    day = int(result.days[40])
    own = table[(table["cell"] == cell_id) & (table["book"] == "cell") & (table["day"] == day)]
    assert abs(own["funding"].sum() - result.funding[40]) <= 1e-12
    # A twin book is read through the same accessor.
    twin = f"twin-{book.stale_lags(world.cells[0])[0]}"
    twin_rows = table[(table["cell"] == cell_id) & (table["book"] == twin)]
    first = twin_rows.iloc[0]
    assert m.funding_from_index(index, cell_id, first["symbol"], int(first["day"]), book_name=twin) == first["funding"]
    assert m.funding_of(table, cell_id, first["symbol"], int(first["day"]), book_name=twin) == first["funding"]


# 5. The size projection


def test_the_size_projection_is_a_bound_over_the_groups_of_the_grid() -> None:
    counts = {("q5", 1, 30): 10, ("rk", 7, 50): 4}
    samples = [
        m.SizeSample(("q5", 1, 30), 0, "a", 1_000, 100),
        m.SizeSample(("q5", 1, 30), 0, "b", 3_000, 200),
        m.SizeSample(("q5", 1, 30), 1, "c", 500, 100),
        m.SizeSample(("rk", 7, 50), 0, "d", 5_000, 250),
        m.SizeSample(("rk", 7, 50), 1, "e", 1_000, 100),
    ]
    total, lines = m.project_artifact_bytes(samples, counts, daily_bytes_per_line_day=2.0, n_lines=3, days=1_000)
    # The cell with the most bytes per cell-day of a group and delay sets the figure: q5 delay 0 is "b" (15 a day, not
    # the 10 of "a"), delay 1 is "c" (5 a day); rk is 20 and 10. Daily: 2 x 3 x 1,000.
    expected = (15 + 5) * 10 * 1_000 + (20 + 10) * 4 * 1_000 + 2.0 * 3 * 1_000
    assert total == round(expected)
    assert len(lines) == 4 and "total on 1000 days" in lines[-1] and "limit 40 GB" in lines[-1]
    assert "set by b" in lines[0] and "set by c" in lines[0] and "set by d" in lines[1] and "set by e" in lines[1]
    with pytest.raises(ValueError, match="no sample"):
        m.project_artifact_bytes(samples[:3], counts, daily_bytes_per_line_day=2.0, n_lines=3, days=1_000)
    with pytest.raises(ValueError, match="no sample"):
        m.project_artifact_bytes(
            [s for s in samples if s.cell_id != "e"], counts, daily_bytes_per_line_day=2.0, n_lines=3, days=1_000
        )
    assert m.PROJECTED_DAYS == (1_827, 3_000) and m.REAL_DAYS == 1_827


def test_the_grid_groups_add_up_to_the_cells() -> None:
    counts = m.grid_group_counts()
    assert sum(counts.values()) == decl.N_CELLS == 1680
    assert len(counts) == 18 and set(w for w, _, _ in counts) == {"q5", "rk"}


def test_the_sizing_cells_are_ret_with_no_skip_in_every_group_and_both_delays() -> None:
    sizing = m.size_sample_cells()
    # 16 groups x lookbacks 1 and 30 x two directions x two delays, and the two groups of U = 100 with H = 1 (no L = 1
    # in the grid) x lookbacks 7 and 30 x two directions x two delays (build brief 28c, F4).
    assert len(sizing) == len(set(sizing)) == 16 * 8 + 2 * 8 == 144
    assert all((c.signal, c.S) == ("ret", 0) and c.L in (1, 7, 30) for c in sizing)
    assert {(c.weights, c.H, c.U) for c in sizing} == set(m.grid_group_counts())
    assert {(c.direction, c.delay) for c in sizing} == {("mom", 0), ("mom", 1), ("rev", 0), ("rev", 1)}
    assert set(sizing) <= set(decl.trial_lines())
    assert not [c for c in sizing if (c.H, c.U, c.L) == (1, 100, 1)]
    # L = 7 is sampled in exactly the groups that have no L = 1, and in no other.
    assert {(c.weights, c.H, c.U) for c in sizing if c.L == 7} == {("q5", 1, 100), ("rk", 1, 100)}
    assert {(c.weights, c.H, c.U) for c in sizing if c.L == 1} == set(m.grid_group_counts()) - {
        ("q5", 1, 100),
        ("rk", 1, 100),
    }
    # Every group is sampled at L = 30 and, where the grid has them, at a short lookback as well.
    for group in m.grid_group_counts():
        assert {c.L for c in sizing if (c.weights, c.H, c.U) == group} in ({1, 30}, {7, 30})


def test_the_timing_sample_starts_with_the_sizing_cells_and_has_the_asked_size() -> None:
    sizing = m.size_sample_cells()
    sample = m.timing_sample(200)
    assert len(sample) == 200 and len(set(sample)) == 200 and sample[: len(sizing)] == sizing
    assert m.timing_sample(len(sizing)) == sizing
    with pytest.raises(ValueError, match="at least 144"):
        m.timing_sample(143)


# 6. A whole run, through the runner


@pytest.fixture
def study_run(tmp_path: Path, cut: None) -> Iterator[tuple[runner.RunRecord, Path, dict[str, Any]]]:
    config = make_config(tmp_path)
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    out = tmp_path / "out"
    from sandbox.studies import x1_cross_section as study

    record = runner.run_study(
        study,
        "sandbox.studies.x1_cross_section",
        config,
        out,
        revision_file=revision,
        now=lambda: datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
    )
    yield record, out, config


def test_the_runner_runs_the_cut_study_and_logs_every_line(study_run: Any) -> None:
    record, out, _ = study_run
    assert [row["recordId"] for row in record.rows] == [book.cell_id(c) for c in cut_lines()] + list(CUT_CONTROLS)
    assert {row["status"] for row in record.rows} == {"ok"}
    assert [row["kind"] for row in record.rows] == ["trial"] * 12 + ["control"] * 2
    charged = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    assert len(charged) == 14 and all(row["configurations"] == 1 for row in charged)
    trial = record.rows[2]
    (figure,) = trial["figures"]
    assert figure["label"] == "book" and figure["nullName"] == "studentized-block-bootstrap"
    assert figure["nullDraws"] == DRAWS and figure["p"] is not None
    assert set(figure["extra"]) == {"pSign", "tail25Net", "tail10Net", "exits"}
    assert [a["path"] for a in json.loads((record.run_dir / "result.json").read_text())["artifacts"]] == list(
        m.ARTIFACT_FILES
    )
    # The no-figure line is logged with a segment that holds nothing.
    nofig = record.rows[11]
    assert nofig["figures"][0]["observed"] is None and nofig["figures"][0]["years"] == []


def test_the_report_has_the_header_and_the_sections_and_no_ranking(study_run: Any, world: World) -> None:
    record, _, config = study_run
    text = (record.run_dir / "report.md").read_text(encoding="utf-8")
    head, _, rest = text.partition("## x1-")
    for line in (
        f"{MARK}.",
        "History ends 2025-01-01",
        "No figure here is a sealed read.",
        "Cost model: taker fee 5 bps a side",
        "Data fingerprints: um-1d ",
        "um-funding ",
        f"Declaration {config['declarationHash']}",
    ):
        assert line in head, line
    # No cell of the grid is named before the records, and the header has no ranking.
    assert "x1-ret" not in head and "x1-res" not in head and "x1-high" not in head
    for word in ("best", "worst", "top cell", "rank by"):
        assert word not in head
    for section in (
        "## Declaration",
        "## Universe preflight (return free)",
        "## Cells",
        "## Controls",
        "## Calendar years",
        "## Rolling 365-day windows",
        "## Family-wise share of sign draws",
        "## Monthly label permutation",
        "## Artifacts",
    ):
        assert section in text, section
    assert "## Not built here" not in text
    family = text.split("## Family-wise share of sign draws")[1].split("## Monthly label permutation")[0]
    assert "A view, it decides nothing, and it ranks no cell" in family
    with_figure = sum(1 for r in world.scored[:12] if r.status == "ok" and r.cell.delay == 0)
    assert (
        0 < with_figure < 12 and f"| delay-0 cells with a figure | {with_figure} |" in family and "of 100 |" in family
    )
    assert "x1-" not in family
    permutation = text.split("## Monthly label permutation")[1].split("## Artifacts")[0]
    assert f"Seed {m.PERMUTATION_SEED}" in permutation and "it decides nothing" in permutation
    listed_reps = [row.split("|")[1].strip() for row in permutation.splitlines() if row.startswith("| x1-")]
    assert listed_reps == [book.cell_id(c) for c in m.permutation_cells()]
    assert (
        text.index("## Rolling")
        < text.index("## Family-wise")
        < text.index("## Monthly label")
        < text.index("## Artifacts")
    )
    # The cells table lists the lines in declaration order, never sorted by a figure.
    table = text.split("## Cells")[1].split("## Controls")[0]
    listed = [row.split("|")[1].strip() for row in table.splitlines() if row.startswith("| x1-")]
    assert listed == [book.cell_id(c) for c in cut_lines()]
    # Declaration: the hash, counts, seeds, classes sha256 and fingerprints.
    declaration = text.split("## Declaration")[1].split("## Universe")[0]
    for part in (config["declarationHash"], "3360", "20261206", "20261207", "classes file sha256", "fingerprint um-1d"):
        assert part in declaration, part
    assert "| cell | days | observed t | p | pSign | gross sum | net sum |" in table
    assert "| net tail 25 | net tail 10 | exits |" in table
    assert "`exits` is the number of missing-bar exits" in table
    assert "no figure" in table
    artifacts = text.split("## Artifacts")[1]
    assert "every delay-0 cell's and delay-1 cell's with a figure, and its twins" in artifacts
    assert "re-derived from the raw settlements of the pull for every line with a figure" in artifacts
    assert len(world.cells) == 12


def test_the_rolling_view_is_made_of_window_sums() -> None:
    x = np.arange(1.0, 11.0)
    assert np.array_equal(m.rolling_sums(x, 3), np.array([6.0, 9.0, 12.0, 15.0, 18.0, 21.0, 24.0, 27.0]))
    assert m.rolling_sums(x, 11).size == 0
    rng = np.random.default_rng(1)
    net = rng.normal(0.0, 0.01, 500)
    sums = m.rolling_sums(net)
    assert len(sums) == 500 - 365 + 1
    assert np.isclose(sums[7], net[7 : 7 + 365].sum(), atol=1e-12)


def test_a_scoring_failure_leaves_no_file(tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("scoring failed")

    monkeypatch.setattr(x1_cells, "score_all", boom)
    run_dir.mkdir()
    with pytest.raises(RuntimeError, match="scoring failed"):
        m.run(context, planned)
    assert list(run_dir.iterdir()) == []


def test_a_result_failing_validation_leaves_no_file(tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)
    monkeypatch.setattr(m, "to_result", lambda record_id, scored: runner.Result(record_id=record_id))
    run_dir.mkdir()
    with pytest.raises(runner.RunnerError):
        m.run(context, planned)
    assert list(run_dir.iterdir()) == []


def test_run_refuses_a_plan_that_is_not_the_declared_lines(tmp_path: Path, cut: None) -> None:
    config = make_config(tmp_path)
    context = make_context(config, tmp_path / "run")
    planned = m.plan(context)
    (tmp_path / "run").mkdir()
    with pytest.raises(ValueError, match="not the lines"):
        m.run(context, planned[1:])


def test_run_takes_its_workers_from_the_environment_only(
    tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    real = x1_cells.score_all

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["workers"])
        return real(*args, **kwargs)

    monkeypatch.setattr(x1_cells, "score_all", spy)
    monkeypatch.setenv("X1_WORKERS", "2")
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    context = make_context(config, run_dir)
    m.run(context, m.plan(context))
    assert seen == [2]
    # A config that carries `workers` is refused as an unknown key.
    with pytest.raises(m.ConfigError, match="unknown"):
        m.plan(make_context(make_config(tmp_path, workers=1), tmp_path / "other"))


def test_nothing_is_written_when_a_report_section_fails(
    tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)

    def boom(universe: Any) -> None:
        raise RuntimeError("preflight failed")

    monkeypatch.setattr(m.x1_preflight, "preflight", boom)
    run_dir.mkdir()
    with pytest.raises(RuntimeError, match="preflight failed"):
        m.run(context, planned)
    # No final file and no partial file: every section but the artifacts' is built before the first write.
    assert list(run_dir.iterdir()) == []


def test_run_refuses_a_universe_built_with_another_classes_file(
    tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)
    m._MARKET.clear()
    monkeypatch.setattr(m, "load_market", lambda paths: synthetic_universe(classes_sha256=HEX_A))
    run_dir.mkdir()
    with pytest.raises(m.ConfigError, match="classes file"):
        m.run(context, planned)
    assert list(run_dir.iterdir()) == []


def test_a_bad_environment_workers_value_is_refused_by_the_plan(
    tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    monkeypatch.setenv("X1_WORKERS", "9")
    with pytest.raises(ValueError, match="at most 6"):
        m.plan(make_context(config, tmp_path / "run"))


# 6b. The two family-wide views (brief 28c)


def planted_cell(
    cell_id: str, observed: float | None, sign_t: np.ndarray | None, delay: int = 0, status: str = "ok"
) -> Any:
    return x1_cells.CellResult(
        cell_id=cell_id,
        cell=book.Cell("ret", 3, 0, "mom", 7, 30, "q5", delay),
        status=status,
        n_days=100,
        observed=observed,
        sign_t=sign_t,
    )


def test_the_family_wise_share_counts_the_draws_whose_largest_t_reaches_the_observed_largest() -> None:
    rng = np.random.default_rng(3)
    # A planted case: one cell has an observed t of 8, every draw of every cell is standard normal noise.
    planted = [planted_cell(f"c{i}", 8.0 if i == 7 else float(rng.normal()), rng.normal(size=2000)) for i in range(30)]
    share = m.family_wise_share(planted)
    assert share == m.FamilyShare(cells=30, observed_max=8.0, at_or_above=0, draws=2000)
    # A null case: the observed largest t is the median of the draws' largest t, so about half of the draws reach it.
    stack = rng.normal(size=(30, 2000))
    median = float(np.quantile(stack.max(axis=0), 0.5))
    null = [planted_cell(f"n{i}", median if i == 3 else -1.0, stack[i]) for i in range(30)]
    share = m.family_wise_share(null)
    assert share.cells == 30 and share.observed_max == median and share.draws == 2000
    assert 990 <= share.at_or_above <= 1010


def test_the_family_wise_share_skips_nan_and_ignores_what_is_not_a_delay_0_cell_with_a_figure() -> None:
    nan = np.nan
    a = planted_cell("a", 4.0, np.array([nan, 5.0, nan, 1.0]))
    b = planted_cell("b", 3.0, np.array([nan, 2.0, 7.0, nan]))
    # Draw 0 has no figure for any cell, so it is not at or above. Draws 1 and 2 reach 4. Draw 3 (1) does not.
    assert m.family_wise_share([a, b]) == m.FamilyShare(2, 4.0, 2, 4)
    ignored = [
        planted_cell("late", 99.0, np.array([99.0] * 4), delay=1),
        planted_cell("none", None, np.array([99.0] * 4)),
        planted_cell("nofigure", None, None, status="no-figure"),
        planted_cell("nodraws", 99.0, None),
        planted_cell("inf", float("inf"), np.array([99.0] * 4)),
    ]
    assert m.family_wise_share([a, b, *ignored]) == m.FamilyShare(2, 4.0, 2, 4)
    assert m.family_wise_share(ignored) == m.FamilyShare(0, None, 0, 0)
    assert m.family_wise_share([]) == m.FamilyShare(0, None, 0, 0)
    with pytest.raises(ValueError, match="same number"):
        m.family_wise_share([a, planted_cell("short", 1.0, np.array([1.0, 2.0]))])


def test_the_family_wise_share_over_the_scored_world_is_the_hand_count(world: World) -> None:
    share = m.family_wise_share(world.scored)
    cells = [r for r in world.scored[:12] if r.status == "ok" and r.cell.delay == 0]
    assert share.cells == len(cells) and share.draws == DRAWS
    largest = max(r.observed for r in cells)
    assert share.observed_max == largest
    hand = sum(1 for d in range(DRAWS) if max(r.sign_t[d] for r in cells if not np.isnan(r.sign_t[d])) >= largest)
    assert share.at_or_above == hand


def ar_prep(phi: float, seed: int, n_days: int = 420, n_coins: int = 40) -> x1_cells.Prepared:
    """A panel of `n_coins` coins whose daily log return is an AR(1) with coefficient `phi` and sd 0.02."""
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((n_days, n_coins)) * 0.02
    lr = np.empty_like(z)
    lr[0] = z[0]
    for d in range(1, n_days):
        lr[d] = phi * lr[d - 1] + z[d]
    close = np.exp(np.cumsum(lr, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    panel = book.Panel(
        days=(m.TIMING_START_DAY + np.arange(n_days, dtype=np.int64)) * DAY_MS,
        symbols=synth.symbol_names(n_coins),
        open=opens,
        high=top,
        low=bottom,
        close=close,
        volume=quote / close,
        quote_volume=quote,
    )
    funding = {s: pd.DataFrame({"time": panel.days, "rate": np.full(n_days, 0.00005)}) for s in panel.symbols}
    return x1_cells.prepare_panel(panel, funding)


ENGINE_CELLS = (
    book.Cell("ret", 1, 0, "mom", 1, 30, "q5", 0),
    book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 0),
    book.Cell("high", 3, 0, "mom", 7, 30, "q5", 0),
    book.Cell("ret", 1, 0, "rev", 7, 30, "q5", 0),
)


def engine_scores(prep: x1_cells.Prepared) -> list[Any]:
    return x1_cells.score_all(
        prep,
        ENGINE_CELLS,
        (),
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=200,
    )


def test_the_family_wise_share_of_the_engine_is_small_on_a_planted_panel_and_large_on_a_null_panel() -> None:
    planted = engine_scores(ar_prep(0.3, seed=11))
    assert all(r.status == "ok" for r in planted) and max(r.observed for r in planted) > 5.0
    share = m.family_wise_share(planted)
    assert share.cells == 4 and share.draws == 200 and share.at_or_above <= 4
    noise = engine_scores(ar_prep(0.0, seed=12))
    assert all(r.status == "ok" for r in noise)
    share = m.family_wise_share(noise)
    assert share.cells == 4 and share.draws == 200 and share.at_or_above >= 20


# The monthly label permutation


def month_days(first: str, n: int) -> np.ndarray:
    start = int(datetime.fromisoformat(first).replace(tzinfo=UTC).timestamp() * 1000)
    return start + np.arange(n, dtype=np.int64) * DAY_MS


def test_the_labels_are_permuted_once_a_month_among_the_coins_of_the_universe_on_the_first_day() -> None:
    n_days, n_coins = 100, 8
    days = month_days("2020-01-20", n_days)  # Jan 20 to Apr 28: Jan, Feb, Mar and Apr, the 1st of Apr is row 72
    score = 1000.0 * np.arange(n_coins)[None, :] + np.arange(n_days)[:, None]
    rank = np.tile(np.arange(1, n_coins + 1, dtype=float), (n_days, 1))
    rank[:50, 7] = np.nan  # coin 7 has no rank until row 50, in the middle of March
    rank[50:, 7] = 3.0
    rank[10:, 6] = 1.0  # coin 6 is outside the universe (rank 7) on the first day of January only
    rank[:, 4] = np.where(np.arange(n_days) < 5, 5.0, 40.0)  # coin 4 leaves after the first days of January
    original = score.copy()
    rng = np.random.default_rng(5)
    out = m.permute_scores(score, rank, days, 5, rng)
    assert np.array_equal(score, original), "the input is not changed"
    month = days.astype("datetime64[ms]").astype("datetime64[M]")
    firsts = [0, *(np.flatnonzero(month[1:] != month[:-1]) + 1), n_days]
    assert [int(b - a) for a, b in zip(firsts[:-1], firsts[1:], strict=True)] == [12, 29, 31, 28]
    permutations = []
    for a, b in zip(firsts[:-1], firsts[1:], strict=True):
        members = np.flatnonzero(rank[a] <= 5)
        rows = np.arange(a, b)
        sources = []
        for j in members:
            source = int(out[a, j] // 1000)
            sources.append(source)
            # The same permutation on every day of the month: column j holds column `source`.
            assert np.array_equal(out[a:b, j], 1000.0 * source + rows)
        assert sorted(sources) == sorted(members.tolist()), "a permutation of the set"
        permutations.append(tuple(sources))
        for j in set(range(n_coins)) - set(members.tolist()):
            assert np.array_equal(out[a:b, j], original[a:b, j]), "coins outside the set keep their own scores"
    # The set is read on the first row: coin 4 (leaves after row 5) and coin 6 (inside from row 10) in January.
    assert 4 in np.flatnonzero(rank[0] <= 5) and 6 not in np.flatnonzero(rank[0] <= 5)
    # Coin 7 enters in the middle of March: its scores stay its own in March, and it is in April's set.
    assert np.array_equal(out[firsts[2] : firsts[3], 7], original[firsts[2] : firsts[3], 7])
    assert 7 in np.flatnonzero(rank[firsts[3]] <= 5)
    # Each month has its own permutation, and a generator of the same seed gives the same result.
    assert len(set(permutations)) > 1
    again = m.permute_scores(score, rank, days, 5, np.random.default_rng(5))
    assert np.array_equal(again, out, equal_nan=True)
    other = m.permute_scores(score, rank, days, 5, np.random.default_rng(6))
    assert not np.array_equal(other, out)


def test_a_month_with_fewer_than_two_coins_in_the_universe_is_left_as_it_is_and_nan_moves_with_the_label() -> None:
    days = month_days("2020-03-01", 40)
    score = np.arange(40 * 4, dtype=float).reshape(40, 4)
    rank = np.full((40, 4), 99.0)
    rank[0, 1] = 1.0  # one coin only on March 1st, and then nobody on April 1st (row 31)
    out = m.permute_scores(score, rank, days, 5, np.random.default_rng(1))
    assert np.array_equal(out, score)
    rank[0, :] = [1.0, 2.0, np.nan, 3.0]
    score[:, 0] = np.nan  # coin 0 has no score: the label that gets it has none either
    out = m.permute_scores(score, rank, days, 5, np.random.default_rng(2))
    moved = [j for j in (0, 1, 3) if np.isnan(out[0, j])]
    assert len(moved) == 1 and np.array_equal(out[:31, 2], score[:31, 2])
    assert np.isnan(out[:31, moved[0]]).all()


def test_the_six_representatives_are_declared_cells_at_delay_0() -> None:
    cells = m.permutation_cells()
    assert [book.cell_id(c) for c in cells] == [
        f"x1-{signal}-L30-S7-{direction}-H7-U100-q5-d0"
        for signal in ("ret", "res", "high")
        for direction in ("mom", "rev")
    ]
    assert m.PERMUTATION_SKIP == decl.skip_values(30)[1] == 7
    assert set(cells) <= set(decl.expand_cells())
    assert m.PERMUTATION_DRAWS == 200 and len(cells) * m.PERMUTATION_DRAWS == 1_200


def test_the_permutation_seed_is_nobody_elses_and_a_draw_follows_it(world: World) -> None:
    others = {
        decl.MODULE_SEED,
        decl.SIGN_SEED,
        m.FUNDING_CHECK_SEED,
        m.TIMING_SEED,
        x1_cells.CAUSAL_SEED,
        calibrate_x1.CALIBRATION_SEED,
        calibrate_x1.TIMING_SEED,
        scan.SEED,
        20261204,
        20261205,
    }
    assert m.PERMUTATION_SEED == 20261208 and m.PERMUTATION_SEED not in others
    # A draw is a function of the seed, the cell id and the draw number only.
    cell = book.Cell("ret", 3, 1, "mom", 7, 30, "q5", 0)
    prep = world.prep
    key = int.from_bytes(hashlib.sha256(book.cell_id(cell).encode()).digest()[:8], "big")
    rng = np.random.default_rng([m.PERMUTATION_SEED, key, 2])
    score = m.permute_scores(prep.score("ret", 3, 1), prep.rank, prep.panel.days, 30, rng)
    cell_book, twins = book.twin_books(
        prep.panel, prep.R, prep.last_bar, score, prep.rank, prep.cost50, prep.rate_open, prep.rate_intraday, cell=cell
    )
    expected = book.t_stat(book.build_series(cell_book, twins).tested_net)
    assert m._permuted_t(prep, (cell, 2)) == expected
    assert m._permuted_t(prep, (cell, 3)) != expected
    assert m._permuted_t(prep, (cell, 2)) == expected


def view_cells() -> tuple[book.Cell, ...]:
    return (book.Cell("ret", 1, 0, "mom", 1, 30, "q5", 0), book.Cell("high", 3, 0, "rev", 7, 30, "q5", 0))


def test_a_planted_signal_scores_far_above_its_permuted_draws_and_noise_sits_inside_them() -> None:
    cells = view_cells()[:1]
    planted_prep, noise_prep = ar_prep(0.3, seed=11), ar_prep(0.0, seed=12)
    for prep, is_planted in ((planted_prep, True), (noise_prep, False)):
        observed = {book.cell_id(c): r.observed for c, r in zip(cells, engine_scores_for(prep, cells), strict=True)}
        (figure,) = m.label_permutation_view(prep, observed, cells=cells, draws=20)
        assert figure.draws == 20 and figure.with_figure == 20 and figure.sd > 0.0
        if is_planted:
            assert figure.observed > 5.0 and figure.at_or_above == 0
            assert figure.mean + 3.0 * figure.sd < figure.observed
        else:
            assert abs(figure.observed - figure.mean) < 3.0 * figure.sd
            assert 0 < figure.at_or_above < 20


def engine_scores_for(prep: x1_cells.Prepared, cells: Sequence[book.Cell]) -> list[Any]:
    return x1_cells.score_all(
        prep,
        cells,
        (),
        module_seed=decl.MODULE_SEED,
        sign_seed=decl.SIGN_SEED,
        workers=1,
        draws=DRAWS,
        sign_draws=DRAWS,
    )


def test_the_view_has_no_comparison_without_an_observed_figure_and_refuses_bad_draws() -> None:
    prep = ar_prep(0.0, seed=13, n_days=300)
    (figure,) = m.label_permutation_view(prep, {}, cells=view_cells()[:1], draws=3)
    assert figure.observed is None and figure.at_or_above is None and figure.draws == 3
    for bad in (0, -1, True, 2.5):
        with pytest.raises(ValueError, match="positive integer"):
            m.label_permutation_view(prep, {}, cells=view_cells()[:1], draws=bad)  # type: ignore[arg-type]


def test_the_view_is_equal_for_one_and_three_workers() -> None:
    prep = ar_prep(0.1, seed=14, n_days=300)
    cells = view_cells()
    observed = {book.cell_id(c): 0.5 for c in cells}
    one = m.label_permutation_view(prep, observed, cells=cells, draws=5, workers=1)
    three = m.label_permutation_view(prep, observed, cells=cells, draws=5, workers=3)
    assert one == three and len(one) == 2 and all(f.with_figure == 5 for f in one)


def test_a_failing_view_leaves_no_artifact(tmp_path: Path, cut: None, monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_config(tmp_path)
    run_dir = tmp_path / "run"
    context = make_context(config, run_dir)
    planned = m.plan(context)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the view failed")

    monkeypatch.setattr(m, "label_permutation_view", boom)
    run_dir.mkdir()
    with pytest.raises(RuntimeError, match="the view failed"):
        m.run(context, planned)
    assert list(run_dir.iterdir()) == []


def test_the_views_add_no_ledger_line_and_no_artifact(study_run: Any) -> None:
    record, out, _ = study_run
    assert len(record.rows) == 14
    assert len((out / "runs.jsonl").read_text().splitlines()) == 14
    assert sorted(p.name for p in record.run_dir.iterdir() if p.suffix == ".parquet") == sorted(m.ARTIFACT_FILES)


# 7. Timing and preflight


TINY_SIZING = (
    book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 0),
    book.Cell("ret", 3, 0, "mom", 1, 30, "q5", 1),
    book.Cell("ret", 3, 0, "rev", 7, 30, "rk", 0),
    book.Cell("ret", 3, 0, "rev", 7, 30, "rk", 1),
)
TINY_GROUPS = {("q5", 1, 30): 5, ("rk", 7, 30): 3}


@pytest.fixture
def tiny_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two groups and four sizing cells instead of the grid's 18 groups and 136 cells, and 100 draws."""
    monkeypatch.setattr(m, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(m, "SIGN_DRAWS", DRAWS)
    monkeypatch.setattr(m, "TIMING_VIEW_DRAWS", 2)
    monkeypatch.setattr(m, "size_sample_cells", lambda: TINY_SIZING)
    monkeypatch.setattr(m, "grid_group_counts", lambda: TINY_GROUPS)
    monkeypatch.delenv("X1_WORKERS", raising=False)


def test_timing_on_a_tiny_panel_prints_times_and_the_projection_and_no_figure(
    tmp_path: Path, tiny_timing: None, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "temp"
    code = m.main(["--timing", "--out", str(out), "--lines", "12", "--days", "400", "--coins", "30"])
    printed = capsys.readouterr().out
    assert code == 0
    for part in (
        "timing panel: 30 coins, 400 days, 12 lines",
        "prepare:",
        "scoring:",
        "peak memory:",
        "MB in this process,",
        "MB in the largest worker process",
        "permutation view:",
        "4 cells x 2 draws on 1 worker(s)",
        "The registered view of 1200 runs at this rate:",
        "hours",
        "artifact writing, serial:",
        "artifact read-back check, serial:",
        "artifact size projection (1680 delay-0 cells and their delay-1 partners, 1827 days):",
        "artifact size projection (1680 delay-0 cells and their delay-1 partners, 3000 days):",
        "daily:",
        "total on 1827 days:",
        "total on 3000 days:",
        "(set by x1-ret-L3-S0-",
        "one shard of 560 lines",
    ):
        assert part in printed, part
    assert printed.count("  weights ") == 2 * len(TINY_GROUPS)
    # No file is left behind, and nothing is printed that is a figure of a cell (no p, no t, no net).
    assert list(out.iterdir()) == []
    for word in ("net", "observed", "p value", "pSign"):
        assert word not in printed.replace("artifact", "")


def test_timing_stops_when_the_projection_on_the_real_span_exceeds_the_limit(
    tmp_path: Path, tiny_timing: None, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "SIZE_LIMIT_BYTES", 1)
    code = m.main(["--timing", "--out", str(tmp_path / "t"), "--lines", "12", "--days", "400", "--coins", "30"])
    assert code == 1 and "STOP: the projection on 1827 days exceeds" in capsys.readouterr().out


def test_timing_refuses_a_folder_that_is_not_empty_and_bad_arguments(
    tmp_path: Path, tiny_timing: None, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "x").write_text("x")
    assert m.main(["--timing", "--out", str(tmp_path)]) == 2
    assert "empty folder" in capsys.readouterr().err
    assert m.main(["--timing", "--out", str(tmp_path / "t"), "--days", "100"]) == 2
    # The panel starts on 2017-01-01 and must end before 2025: 2,922 days at most.
    assert m.main(["--timing", "--out", str(tmp_path / "t"), "--days", "2923", "--lines", "4"]) == 2
    assert "at most 2922" in capsys.readouterr().err
    assert m.main(["--timing"]) == 2
    assert m.main(["--preflight"]) == 2
    with pytest.raises(SystemExit):
        m.main([])
    with pytest.raises(SystemExit):
        m.main(["--timing", "--preflight", "--out", "x", "--config", "y"])


def test_the_timing_panel_of_2900_days_starts_on_2017_01_01_and_ends_before_2025() -> None:
    panel, funding = m.timing_panel(25, m.TIMING_DAYS)
    assert int(panel.days[0]) == int(datetime(2017, 1, 1, tzinfo=UTC).timestamp() * 1000)
    assert int(panel.days[-1]) + DAY_MS < 1_735_689_600_000 and len(panel.days) == 2_900
    assert max(int(f["time"].max()) for f in funding.values()) < 1_735_689_600_000


def test_timing_panel_is_ragged_and_deterministic() -> None:
    a, _ = m.timing_panel(60, 500)
    b, _ = m.timing_panel(60, 500)
    assert np.array_equal(a.open, b.open, equal_nan=True)
    present = np.isfinite(a.open)
    assert present[:, 0].all()
    assert present.sum(axis=0).min() < 500 and (present.sum(axis=1) < 60).any()
    assert not present[:, 1:].all()


def test_preflight_prints_counts_the_hash_and_no_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: synthetic_universe(300, 12))
    config = make_config(tmp_path)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(path)]) == 0
    printed = capsys.readouterr().out
    assert f"declaration hash {config['declarationHash']}" in printed
    assert "config declarationHash matches" in printed
    for part in ("cells 1680", "trial_lines 3360", "controls 10", "symbolsInPanel 12", "months", "missingBars"):
        assert part in printed, part
    # A config with another hash says so.
    wrong = {**config, "declarationHash": HEX_A}
    path.write_text(json.dumps(wrong), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(path)]) == 1
    differs = capsys.readouterr().out
    assert "config declarationHash DIFFERS" in differs and "cells 1680" in differs
    # A bad config is refused with exit 2.
    path.write_text(json.dumps({**config, "seed": 1}), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(path)]) == 2


def test_the_preflight_is_independent_of_the_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sandbox import x1_preflight

    a = synthetic_universe(300, 12)
    panel, funding = m.timing_panel(12, 300, seed=11)
    scaled = book.Panel(
        days=panel.days,
        symbols=panel.symbols,
        open=panel.open * 3.0,
        high=panel.high * 3.0,
        low=panel.low * 3.0,
        close=panel.close * 3.0,
        volume=panel.volume,
        quote_volume=panel.quote_volume,
    )
    b = universe_from_frames(
        bars_of(scaled),
        {s: f.assign(intervalHours=8.0) for s, f in funding.items()},
        classes_sha256=HEX_A,
        exchange_info_sha256=HEX_B,
    )
    assert json.dumps(x1_preflight.preflight(a), sort_keys=True) == json.dumps(
        x1_preflight.preflight(b), sort_keys=True
    )


def test_the_code_digest_covers_this_module(tmp_path: Path) -> None:
    """`code_digest` hashes every non-test file of `sandbox/`: a copy with this module changed has another digest."""
    import shutil

    from sandbox.calibrate_x1 import code_digest

    package = Path(m.__file__).resolve().parents[1]
    copy = tmp_path / "sandbox"
    shutil.copytree(package, copy, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    before = code_digest(copy)
    assert before == code_digest(package)
    (copy / "studies" / "x1_cross_section.py").write_text(
        (copy / "studies" / "x1_cross_section.py").read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8"
    )
    assert code_digest(copy) != before


def test_a_control_with_a_short_series_has_no_figure_and_maps_to_an_empty_segment() -> None:
    prep = x1_cells.prepare(synthetic_universe(45, 12))
    scored = x1_cells.score_control(prep, "x1-ew-H7-U30")
    assert scored.status == x1_cells.STATUS_NO_FIGURE and scored.n_days < book.MIN_STAT_DAYS
    (segment,) = m.to_result("x1-ew-H7-U30", scored).segments
    assert segment.years == () and segment.gross is None and segment.net is None
