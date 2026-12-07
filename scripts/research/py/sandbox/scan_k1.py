"""How the scan reads study K1 (build brief 33g). SANDBOX, exploration, no claim.

K1 is a combination study: a K1 line is the fixed-divisor average of the stored daily series of the delay-0 cells of one
family of a book module (X1, C1m or XS2), its arm is the same average over the delay-1 cells, and its control is the
flat baseline `k1-baseline-flat`. The K1 run stores ONE artifact, `daily.parquet`, with one row group per line, arm and
baseline. It stores no weights and no funding file. So this reader rebuilds every line and arm from the component runs'
stored files, with the same loader and the same rules as the study (`sandbox.k1_components`, `sandbox.k1_rules`), and
stops unless the result reproduces K1's own daily columns (to `k1_rules.TOL`, with the day and the held count exact).

`sandbox.scan` imports this module on use (the `reader` of a later registry entry). It computes the series of the
scan and nothing else: it changes no condition, no exclusion and no order of the scan, builds no generator, takes no
seed, prints nothing, opens no `scan.json` of a component and reads nothing dated 2025-01-01 or later.

What the reader does, in this order:

1. `load` returns a skeleton market (no file is read: the scan gives `load` no out root).
2. `series_reader` binds every component run to the K1 declaration (`bind_run`, `check_hashes`, the store, through the
   study's own `_open_store`), checks each component's config hash and dataset fingerprints, and only then loads each
   component market, one module at a time, keeping a copy of its day grid, symbols, funding frames and reference spans.
   It fills the skeleton's `funding` with the frames of the three markets.
3. The series of a line is built when the scan asks for it, together with its arm: the loader's dailies and weights, the
   rules of `k1_rules`, a comparison with K1's stored file, the coverage of the held coin-days from the gaps of the
   funding data of the module the line belongs to.

The import rule (rulings 215 and 216): `sandbox.scan` and the modules it imports at its top never import this module or
`sandbox.k1_components` at the top of a file. The later registry entry reaches this module through `importlib` on use.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, k1_components, k1_declaration, k1_rules, k1_seeds, runner, scan, scan_x1
from sandbox.bars import DAY_MS
from sandbox.studies import k1_combinations as k1

SCAN_LABEL = "perp"  # the label of a line's figure that the scan reads
TIMEFRAME = "1d"
# Which attribute of each module's market holds the first open and the last close of the coin's reference bars. X1 and
# XS2 call it `hour_span` (their reference is the um-1d bars), C1m's `hour_span` is the um-1h span of the ten signal
# coins and its um-1d reference is `day_span`. A tie test reads the three `__init__` methods.
SPAN_ATTRIBUTE = {"x1": "hour_span", "c1m": "day_span", "xs2": "hour_span"}
_DAILY_NAMES = ("gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet")

__all__ = [
    "K1BookSeries",
    "K1ScanMarket",
    "ModuleView",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


@dataclass(frozen=True)
class K1ScanMarket(scan.Market):
    """The skeleton market of a K1 run. `bars` and `costs` hold {"1d": {}}, `funding` is a plain dict that
    `series_reader` fills, `hour_span` is {}. `config` is the config that `scan.evaluate_run` validated."""

    config: dict[str, Any]


@dataclass(frozen=True, eq=False)
class ModuleView:
    """What one component module's market gives K1, copied so that the market is freed (ruling 233)."""

    module: str
    days: np.ndarray  # int64 ms, the module's panel day grid
    symbols: tuple[str, ...]  # the panel's symbols, in the panel's order
    funding: Mapping[str, pd.DataFrame]  # the module's funding frame per symbol
    span: Mapping[str, tuple[int, int]]  # first open and last close of each coin's reference bars


def _first_line(exc: BaseException) -> str:
    """The first line of a message, or the class name when it is empty, so that a text never runs over one line."""
    lines = str(exc).splitlines()
    return lines[0] if lines else type(exc).__name__


def _refusal(exc: BaseException) -> scan.ScanError:
    """A refusal of another module as a one-line `ScanError`. A `ScanError` is passed on unchanged."""
    if isinstance(exc, scan.ScanError):
        return exc
    return scan.ScanError(f"reconstruction: {_first_line(exc)}")


def _has_figure(row: Mapping[str, Any]) -> bool:
    """A line has a figure when its segment holds a net sum: `to_result` gives a line with none an empty segment."""
    return any(fig.get("label") == k1.SEGMENT_LABEL and fig.get("net") is not None for fig in row.get("figures", []))


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    K1's report prints no Config section, so a person copies the config file that was given to the runner into the run
    folder as `config.json` before the scan, exactly as for X1, C1m and XS2. Nothing here trusts it: `scan.evaluate_run`
    checks that it hashes to the run's `configHash` and that its datasets have the fingerprints the run logged.
    """
    return scan_x1.config_of(run_dir)


def load(config: dict[str, Any], row: Mapping[str, Any]) -> K1ScanMarket:
    """The skeleton market. It reads no file and loads no market: `scan.evaluate_run` gives `load` the config and the
    first run-log row only, so the markets of the component modules are loaded by `series_reader`."""
    try:
        k1.parse_config(config)
    except k1.ConfigError as exc:
        raise scan.ScanError(f"the config of the K1 run is refused by the study: {exc}") from exc
    return K1ScanMarket(bars={TIMEFRAME: {}}, costs={TIMEFRAME: {}}, funding={}, hour_span={}, config=config)


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    and require the one artifact of K1 where that function requires M1's two.

    # CHOICE: `scan.verify_artifacts` names `trades.parquet`, which a K1 run does not write, and its body may not be
    # edited under build brief 33g. This is the same check (the same messages and order) with the required names of this
    # study, as `scan_x1`, `scan_c1m` and `scan_xs2` did. A test compares the two on the same fixtures.
    """
    path = run_dir / scan.RESULT_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise scan.ScanError(f"{path} is unreadable: {exc}") from exc
    if payload.get("runId") != run.run_id or payload.get("rows") != list(run.rows):
        raise scan.ScanError(f"{path} disagrees with the rows of run {run.run_id} in runs.jsonl")
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, list):
        raise scan.ScanError(f"{path} lists no artifacts")
    root = run_dir.resolve()
    checked = []
    for entry in artifacts:
        target = (run_dir / str(entry["path"])).resolve()
        if root not in target.parents or not target.is_file():
            raise scan.ScanError(f"artifact {entry['path']} of run {run.run_id} is missing from {run_dir}")
        if r4_data.sha256_file(target) != entry["sha256"]:
            raise scan.ScanError(
                f"artifact {entry['path']} of run {run.run_id} does not match its hash in {scan.RESULT_FILE}"
            )
        checked.append({"path": entry["path"], "sha256": entry["sha256"]})
    listed = {entry["path"] for entry in checked}
    for name in k1.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    return checked


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: the study's `book` figure carries the label the scan reads.

    A row with a figure (a delay-0 line, an arm or the baseline) keeps its `book` figures relabelled `perp`, with
    `pSign` left in `extra` where the study writes it. A delay-0 line with no figure keeps an empty list of figures (the
    scan then calls it ineligible: it holds no segment). Any other row with no figure (an arm, an id that does not
    parse) is left out, so item 3 fails for its cell.

    # CHOICE: `judged_rows` gets no declaration, so a delay-0 line is told by the grammar of its id
    # (`k1_seeds.parse_line_id`, delay 0), not by a set of ids.
    """
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row):
            figures = [{**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == k1.SEGMENT_LABEL]
            out[record_id] = {**row, "figures": figures}
            continue
        try:
            delay = k1_seeds.parse_line_id(record_id)[3]
        except ValueError:
            continue
        if delay == 0:
            out[record_id] = {**row, "figures": []}
    return out


def _module_view(module: str, config: dict[str, Any], row0: Mapping[str, Any]) -> ModuleView:
    """The ONLY place a component market is loaded. A module-level name so that tests patch it.

    The module's own scan reader loads the market with the study's own loader. What K1 keeps of it is copied, and the
    market (a few hundred MB on the real panel) is freed before the next module is loaded.
    """
    reader = k1_components._spec_of(module).reader
    attribute = SPAN_ATTRIBUTE[module]
    # CHOICE: the extraction of the copies is inside the same `try` as the load, so that a market that lacks one of the
    # attributes is refused with the same one-line text as a market that cannot be loaded.
    try:
        market = reader.load(config, row0)
        days = np.array(market.prepared.panel.days, dtype=np.int64)
        symbols = tuple(str(symbol) for symbol in market.prepared.panel.symbols)
        funding = dict(market.funding)
        span = dict(getattr(market, attribute))
    except Exception as exc:
        raise scan.ScanError(
            f"reconstruction: {module}: the market of the run cannot be loaded ({type(exc).__name__})"
        ) from exc
    del market
    if len(days) and int(days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise scan.ScanError(f"reconstruction: {module}: the reloaded bars close after the end of exploration")
    for symbol, frame in funding.items():
        if len(frame) and int(frame["time"].max()) >= EXPLORE_END_MS:
            raise scan.ScanError(
                f"reconstruction: {module}: the reloaded funding of {symbol} holds a row at or after the end of "
                "exploration"
            )
    return ModuleView(module, days, symbols, funding, span)


class K1BookSeries(scan_x1.BookSeries):
    """`series_of(record_id, timeframe)` for a K1 run: the series of a family line, its delay arm or the baseline.

    Subclass of `scan_x1.BookSeries` in the way `scan_c1m.C1mBookSeries` is: `__init__` does not call the parent's (that
    one opens X1's three files), and the inherited `_series`, `_flags_of` and `_funding_of` read `_frames`, `_span`,
    `_gaps` and `_flags`, which `_use` rebinds to the module of the family being built. `__call__`, `_gaps_of`,
    `_daily_of` and `_build` are overridden.
    """

    def __init__(self, run_dir: Path, market: K1ScanMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        if not isinstance(market, K1ScanMarket):
            raise scan.ScanError("reconstruction: the market of a K1 run is not a K1ScanMarket")
        try:
            out_root = run_dir.parents[2]
        except IndexError:
            raise scan.ScanError("reconstruction: the run folder is not below an out root") from None
        try:
            settings = k1.parse_config(market.config)
        except k1.ConfigError as exc:
            raise scan.ScanError(
                f"reconstruction: the config of the K1 run is refused by the study: {_first_line(exc)}"
            ) from exc
        paths = {str(entry["id"]): str(entry["path"]) for entry in market.config["datasets"]}
        try:
            document = k1_declaration.read_declaration(paths[k1.K1_DECLARATION_ID], settings.declaration_hash)
        except k1_declaration.DeclarationError as exc:
            raise _refusal(exc) from exc
        except OSError as exc:
            raise scan.ScanError("reconstruction: the declaration file cannot be read") from exc
        try:
            module_entries = list(document["modules"])
            family_entries = list(document["families"])
            kept = tuple(document["xs2"]["keptSignals"])
            grid_sha = document["dayGrid"]["sha256"]
            planned = [name for entry in family_entries for name in (entry["lineId"], entry["armId"])]
            planned.append(k1_seeds.BASELINE_ID)
            modules = [str(entry["module"]) for entry in module_entries]
            if not modules:
                raise KeyError("modules")
        except (KeyError, TypeError, IndexError):
            raise scan.ScanError("reconstruction: the declaration document is malformed") from None

        # Loop A: every hash check of every component run comes before any market is loaded and before any component
        # file is read (the order is part of the contract, ruling 220). A store is opened only by the study's own
        # `_open_store`, which binds the run, checks the recorded hashes and opens the store on the bound run.
        stores: dict[str, k1_components.ComponentStore] = {}
        configs: dict[str, dict[str, Any]] = {}
        first_rows: dict[str, Mapping[str, Any]] = {}
        for module, entry in zip(modules, module_entries, strict=True):
            try:
                bound, store = k1._open_store(out_root, entry)
            except (k1.StudyError, k1_components.ComponentError) as exc:
                raise _refusal(exc) from exc
            spec = k1_components._spec_of(module)
            picks = [pick for pick in scan.complete_runs(out_root, spec.logged_name) if pick.run_id == bound.run_id]
            if len(picks) != 1:
                raise scan.ScanError(
                    f"reconstruction: {module}: the run is not exactly one complete run in the run log"
                )
            first = picks[0].rows[0]
            component_config = spec.reader.config_of(bound.run_dir)
            try:
                hashed = runner.config_hash(component_config)
            except runner.RunnerError as exc:
                raise scan.ScanError(
                    f"reconstruction: {module}: dataset fingerprint of the run: {_first_line(exc)}"
                ) from exc
            if hashed != bound.config_hash:
                raise scan.ScanError(f"reconstruction: {module}: the config of the run does not give its configHash")
            # CHOICE: a failure of `runner.config_hash` and one of `runner.fingerprint` share the text R9 of the brief.
            try:
                fingerprints = runner.fingerprint(component_config["datasets"])
                recorded = [dict(item) for item in entry["datasets"]]
            except runner.RunnerError as exc:
                raise scan.ScanError(
                    f"reconstruction: {module}: dataset fingerprint of the run: {_first_line(exc)}"
                ) from exc
            except (KeyError, TypeError):
                raise scan.ScanError("reconstruction: the declaration document is malformed") from None
            if fingerprints != recorded:
                raise scan.ScanError(
                    f"reconstruction: {module}: the datasets do not have the fingerprints that the declaration recorded"
                )
            stores[module] = store
            configs[module] = component_config
            first_rows[module] = first

        # Loop B: the markets, one module at a time. Each is copied and freed (ruling 233).
        views: dict[str, ModuleView] = {}
        for module in modules:
            views[module] = _module_view(module, configs[module], first_rows[module])
        try:
            grid = k1_declaration.common_grid({module: view.days for module, view in views.items()})
        except k1_declaration.DeclarationError as exc:
            raise _refusal(exc) from exc
        if hashlib.sha256(grid.astype("<i8").tobytes()).hexdigest() != grid_sha:
            raise scan.ScanError("reconstruction: the day grid differs from the declaration")

        # The families of the loader against the document's.
        entry_of: dict[tuple[str, str, str], Mapping[str, Any]] = {}
        try:
            for entry in family_entries:
                entry_of[(str(entry["module"]), str(entry["signal"]), str(entry["direction"]))] = entry
        except (KeyError, TypeError):
            raise scan.ScanError("reconstruction: the declaration document is malformed") from None
        families: dict[tuple[str, str, str], tuple[k1_components.Family, Mapping[str, Any]]] = {}
        owner: dict[str, tuple[tuple[str, str, str], int]] = {}
        for module in modules:
            for family in k1_components.families(module, xs2_signals=kept if module == "xs2" else None):
                key = (family.module, family.signal, family.direction)
                found = entry_of.get(key)
                if found is None:
                    raise scan.ScanError(f"reconstruction: family differs from the declaration: {family.line_id(0)}")
                try:
                    k1._check_entry(family, found)
                except k1.StudyError as exc:
                    raise _refusal(exc) from exc
                families[key] = (family, found)
                owner[family.line_id(0)] = (key, 0)
                owner[family.line_id(1)] = (key, 1)
        for key, found in entry_of.items():
            if key not in families:
                raise scan.ScanError(f"reconstruction: family differs from the declaration: {found.get('lineId')}")

        # K1's own file.
        try:
            daily = pq.ParquetFile(run_dir / k1.DAILY_FILE)
        except (OSError, pa.ArrowException) as exc:
            raise scan.ScanError("reconstruction: daily.parquet of the K1 run is unreadable") from exc
        if not daily.schema_arrow.remove_metadata().equals(k1.DAILY_SCHEMA):
            raise scan.ScanError("reconstruction: daily.parquet: the schema differs from the declared one")
        try:
            groups = k1._unique_groups(daily, ("cell",), k1.DAILY_FILE)
        except k1.ArtifactError as exc:
            raise _refusal(exc) from exc
        if list(groups) != [(name,) for name in planned]:
            raise scan.ScanError(
                "reconstruction: daily.parquet: the row groups differ from the declared lines in number or order"
            )
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row)}
        in_daily = {key[0] for key in groups}
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: daily.parquet holds rows for {len(in_daily - with_figure)} line(s) that the run log "
                f"gives no figure, and none for {len(with_figure - in_daily)} line(s) that it does"
            )

        # State for the inherited code.
        self._stores = stores
        self._views = views
        self._grid = grid
        self._families = families
        self._owner = owner
        self._daily = daily
        self._d_groups = groups
        self._built: dict[str, scan.SeriesBuild] = {}
        self._shares: dict[str, float] = {}
        self._gap_cache: dict[str, dict[str, list[scan.Gap]]] = {module: {} for module in views}
        self._flag_cache: dict[str, dict[str, dict[str, int]]] = {module: {} for module in views}
        self._module = modules[0]
        self._frames = views[self._module].funding
        self._span = views[self._module].span
        self._gaps = self._gap_cache[self._module]
        self._flags = self._flag_cache[self._module]
        merged = cast(dict, market.funding)
        for module in modules:
            for symbol, frame in views[module].funding.items():
                merged.setdefault(symbol, frame)

    def _use(self, module: str) -> None:
        """Point the inherited helpers at the market, the spans and the caches of one module."""
        view = self._views[module]
        self._module = module
        self._frames = view.funding
        self._span = view.span
        self._gaps = self._gap_cache[module]
        self._flags = self._flag_cache[module]

    def _gaps_of(self, symbol: str) -> list[scan.Gap]:
        if symbol not in self._span:
            raise scan.ScanError(f"reconstruction: {self._module}: no reference bars for {symbol}")
        return super()._gaps_of(symbol)

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        if timeframe != TIMEFRAME:
            raise scan.ScanError(f"reconstruction: K1 has no series on the timeframe {timeframe}")
        if record_id not in self._built:
            self._built[record_id] = self._build(record_id)
        return self._built[record_id]

    def _table_of(self, record_id: str) -> pa.Table:
        return self._daily.read_row_group(self._d_groups[(record_id,)])

    def _daily_of(self, record_id: str) -> dict[str, np.ndarray]:
        """The nine columns of the stored row group of a line, arm or baseline as numpy arrays."""
        table = self._table_of(record_id)
        out: dict[str, np.ndarray] = {}
        for name in ("day", "held"):
            # CHOICE: a null in an integer column is refused as a difference of that column (the cast of the float
            # array that arrow gives for a column with nulls would otherwise hide it).
            if table.column(name).null_count:
                raise scan.ScanError(
                    f"reconstruction: {record_id}: column {name} differs from the files of the component runs"
                )
            out[name] = np.array(table.column(name).to_numpy(), dtype=np.int64)
        for name in _DAILY_NAMES:
            out[name] = np.array(table.column(name).to_numpy(), dtype=np.float64)
        return out

    def _build(self, record_id: str) -> scan.SeriesBuild:
        if record_id == k1_seeds.BASELINE_ID:
            return self._flat_baseline(record_id)
        found = self._owner.get(record_id)
        if found is None:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        key, _ = found
        if record_id not in self._built:
            self._family_build(key)
        return self._built[record_id]

    def _family_build(self, key: tuple[str, str, str]) -> None:
        """Build the delay-0 line and the arm of one family together and fill `_built` and `_shares` for both.

        # CHOICE: this is a private copy of the sequence of `k1.score_family` up to the draws (that function draws and
        # cannot be reused, and the study module is not edited by this part). It calls the study's own
        # `components_of` and `arm_components_of`, the loader and `k1_rules`. A test ties it to the study's own lines.
        # CHOICE: the two records are built into local dicts and committed together, so that a refusal on the arm
        # leaves nothing of the line behind.
        """
        module = key[0]
        family, entry = self._families[key]
        store = self._stores[module]
        self._use(module)
        grid = self._grid
        t_len = int(len(grid))
        symbols = self._views[module].symbols
        line_id, arm_id = family.line_id(0), family.line_id(1)
        try:
            expected_with_figure = entry["withFigure"]
        except (KeyError, TypeError):
            raise scan.ScanError("reconstruction: the declaration document is malformed") from None
        built: dict[str, scan.SeriesBuild] = {}
        shares: dict[str, float] = {}
        try:
            d0 = k1_components.family_dailies(store, family, grid, delay=0)
            line = k1_rules.family_line(k1.components_of(d0), t_len=t_len)
            if line is None or line.with_figure != expected_with_figure:
                raise scan.ScanError(
                    f"reconstruction: family with-figure count differs from the declaration: {line_id}"
                )
            d1 = k1_components.family_dailies(store, family, grid, delay=1)
            arm = k1_rules.arm_line(k1.arm_components_of(d1), t_len=t_len, line=line)
            if arm is None:
                raise scan.ScanError(f"reconstruction: arm has no figure: {arm_id}")
            if not k1_rules.figure_rule(line.tested_net):
                raise scan.ScanError(f"reconstruction: line has no figure: {line_id}")
            if not k1_rules.figure_rule(arm.tested_net):
                raise scan.ScanError(f"reconstruction: line has no figure: {arm_id}")
            if arm.n != line.n:
                raise scan.ScanError(f"reconstruction: arm divisor differs from its line: {line_id}")
            w0 = k1_components.family_weights(store, family, d0, grid, symbols, delay=0, line_start=line.start)
            w1 = k1_components.family_weights(store, family, d1, grid, symbols, delay=1, line_start=arm.start)
            if not (w1.line_start == arm.start == line.start):
                raise scan.ScanError(f"reconstruction: arm start differs from its line start: {line_id}")
            for record_id, series, weights in ((line_id, line, w0), (arm_id, arm, w1)):
                days = np.array(grid[series.start :], dtype=np.int64)
                stored = self._daily_of(record_id)
                self._compare(record_id, stored, days, series, weights.held)
                pair_days, pair_names = k1_components.pairs_of(weights, grid)
                built[record_id] = self._series(
                    days, {"net": stored["net"], "testedNet": stored["testedNet"]}, pair_days, pair_names
                )
                shares[record_id] = self._weighted_share(weights, grid)
        except (k1_components.ComponentError, k1_rules.RuleError) as exc:
            raise _refusal(exc) from exc
        self._built.update(built)
        self._shares.update(shares)

    @staticmethod
    def _compare(
        record_id: str, stored: Mapping[str, np.ndarray], days: np.ndarray, series: k1_rules.Line, held: np.ndarray
    ) -> None:
        """The stored columns of a line or arm against the recomputed ones, in the order day, gross, cost, funding,
        netExFunding, net, testedGross, testedNet, held. The first difference is named (line and column, no value).

        The float columns are compared to the absolute `k1_rules.TOL` with `<=` (ruling 165), NaN fails. The day and the
        held count are exact. The two tested columns are compared for the arm as for the line (ruling 284).
        """

        def differs(name: str) -> scan.ScanError:
            return scan.ScanError(
                f"reconstruction: {record_id}: column {name} differs from the files of the component runs"
            )

        if not np.array_equal(stored["day"], days):
            raise differs("day")
        recomputed: tuple[tuple[str, np.ndarray | None], ...] = (
            ("gross", series.gross),
            ("cost", series.cost),
            ("funding", series.funding),
            ("netExFunding", series.net_ex_funding),
            ("net", series.net),
            ("testedGross", series.tested_gross),
            ("testedNet", series.tested_net),
        )
        for name, values in recomputed:
            if values is None or stored[name].shape != values.shape:
                raise differs(name)
            if not bool(np.all(np.abs(stored[name] - values) <= k1_rules.TOL)):
                raise differs(name)
        if not np.array_equal(stored["held"], np.asarray(held, dtype=np.int64)):
            raise differs("held")

    def _flat_baseline(self, record_id: str) -> scan.SeriesBuild:
        """The flat baseline, checked on its own: the whole common grid, every figure column zero, no coin held, and the
        two tested columns null (the study writes nulls there)."""
        table = self._table_of(record_id)
        stored = self._daily_of(record_id)
        if not np.array_equal(stored["day"], self._grid):
            raise scan.ScanError(f"reconstruction: {record_id}: column day differs from the day grid")
        zero = all(bool(np.all(stored[name] == 0.0)) for name in _DAILY_NAMES[:5]) and bool(np.all(stored["held"] == 0))
        if not zero:
            raise scan.ScanError(f"reconstruction: {record_id} is not a flat series in daily.parquet")
        for name in ("testedGross", "testedNet"):
            if table.column(name).null_count != table.num_rows:
                raise scan.ScanError(f"reconstruction: {record_id}: the tested columns must hold only nulls")
        t_len = int(len(self._grid))
        return scan.SeriesBuild(
            coins=(),
            days=np.array(self._grid, dtype=np.int64),
            values=np.zeros(t_len, dtype=np.float64),
            drift_free=np.zeros(t_len, dtype=np.float64),
            held_coin_days=0,
            uncovered_coin_days=0,
            uncovered_by_kind=dict.fromkeys(scan.GAP_KINDS, 0),
            funding_flags={},
        )

    def _weighted_share(self, weights: k1_components.FamilyWeights, grid: np.ndarray) -> float:
        """The share of the summed own-book absolute weights that lies on uncovered coin-days, over all held pairs
        (ruling 118). A twin-book-only pair has weight 0 and adds to neither sum. It lies in [0, 1]."""
        numerator = 0.0
        denominator = 0.0
        for c in range(len(weights.symbols)):
            rows = np.nonzero(weights.pairs[:, c])[0]
            if len(rows) == 0:
                continue
            symbol = weights.symbols[c]
            days_c = grid[weights.line_start + rows]
            gap = scan._gap_days(self._gaps_of(symbol), days_c, days_c + DAY_MS, np.ones(len(days_c), dtype=bool))
            bad = np.unique(np.concatenate(list(gap.values())))
            hit = np.isin(days_c, bad)
            numerator += float(weights.abs_weight[rows[hit], c].sum())
            denominator += float(weights.abs_weight[rows, c].sum())
        return numerator / denominator if denominator > 0.0 else 0.0

    def weighted_uncovered_share(self, record_id: str) -> float:
        """The weighted uncovered share of a line or an arm (0.0 for the baseline). It is shown in no output by this
        part: where it is shown is fixed in the brief of the registry edit."""
        if record_id == k1_seeds.BASELINE_ID:
            return 0.0
        found = self._owner.get(record_id)
        if found is None:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        if record_id not in self._shares:
            self._family_build(found[0])
        return self._shares[record_id]


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> K1BookSeries:
    """The `series_of` of a K1 run. `market` is the `K1ScanMarket` that `load` returned, and `series_reader` fills its
    `funding` in place with the frames of the three component markets before `scan.evaluate_run` reads it."""
    if not isinstance(market, K1ScanMarket):
        raise scan.ScanError("reconstruction: the market of a K1 run is not a K1ScanMarket")
    return K1BookSeries(run_dir, market, rows)
