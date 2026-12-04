"""The calibration of the two nulls of study T1, part 2: the design, its hash, the per-panel compute, the shards and the
merge. SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The specification is "Calibration before the run" of `briefs/T1-time-series-exits-draft4.md` and build brief 30f2.
This module makes and merges the per-panel records and decides NOTHING about the checks: the counts, the lines, the
report, the timing and the CI smoke command are part 3 (brief 30f3), which reads what `merge` writes.

One panel is the 1h panel of `t1_synth.make_panel` (ten coins, 1,500 days) with the 4h and 1d panels built from it
(`t1_synth.panels_for`, `bars.resample`). For each timeframe of the part, the cells of the part (delay 0, size `f`,
no funding, the study's own cost of a side per coin) are scored by the study's `score_real` on the real panel, then on
100 block-shuffle draws and 100 sign draws that every cell of the panel shares. The record of a panel, kind and
timeframe holds, per cell, the real figure, the figures of both nulls' draws, the real trade count and the mean trade
count over each null's draws, and per coin the mean share of blocks the block shuffle skipped.

The engine gives a line with no trade a figure of 0.0 (a flat bar counts as zero, as the study's draws do), so a cell
always has a figure. The specification's no-figure clauses (study brief, "Calibration before the run", Per panel) are
dropped, as it allows (gate review 2, N6), and the trade counts are kept so that part 3 can print the panels with no
trade.

Seed streams (the specification): the panel is `default_rng([seed, kind code, panel])` (`t1_synth.panel_rng`), and a
draw is `default_rng([seed, kind code, timeframe code, panel, null code, draw])`, the null code 0 for the block shuffle
and 1 for the sign flip, the timeframe codes those of the study (1h 0, 4h 1, 1d 2). Panel `k` of a kind uses the
generator setting `1` (half-life 240 bars) when `k` is even and `2` (120 bars) when it is odd.

Files of a run, in one folder, with the prefix `notregistered-` on every name when the seed is not the registered one:

- `shard-<i>-of-<n>-k<kind>-<timeframe>.npz`, one per kind with panels and timeframe of the part, written first
- `shard-<i>-of-<n>.json`, the provenance, written last, the marker of a complete shard
- after `merge`: `merged.npz`, `merged.json` and `SHA256SUMS`, which `merge` writes last

Subcommands: `design` (prints the design hash and the design, computes nothing), `compute` (one shard) and `merge`.
The registered mode, the fixed seed, runs only with the exact `--commit` and `--design-hash` that the server lead
supplies and refuses to start otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import calibrate_t1_lines, surrogates, t1_declaration, t1_synth
from sandbox.bars import INTERVAL_MS
from sandbox.calibrate_x1 import (
    ENVIRONMENT_KEYS,
    CalibrationError,
    code_digest,
    environment,
    expected_panels,
    parse_shard_spec,
)
from sandbox.runner import REVISION_FILE, RunnerError, read_commit
from sandbox.studies import t1_time_series as study
from sandbox.synth import canonical_json

CALIBRATION_SEED = 20_261_222
if CALIBRATION_SEED != t1_declaration.CALIBRATION_SEED:
    raise RuntimeError("the calibration seed must be the declared one")
REGISTERED_DRAWS = 100
PANEL_DAYS = 1_500
FORMAT = 1
BANNER = "SANDBOX, calibration on synthetic data, no market data read, nothing charged"
NOT_REGISTERED = "NOT REGISTERED"
FILE_PREFIX = "notregistered-"
KINDS = t1_synth.KIND_CODES
NULL_CODES = {"block": 0, "sign": 1}
NULLS = tuple(NULL_CODES)
# The order of the timeframes inside a part, and the codes of the seed streams (the study's, copied by name).
TIMEFRAME_ORDER = ("1d", "4h", "1h")
SIZE = "f"
DELAY = 0

# The 16 cells of the specification's table, entry then exit, in the order of the table.
CELLS_16: tuple[tuple[str, str], ...] = (
    ("ma10-50", "t10"),
    ("ma10-50", "tr2"),
    ("ma50-200", "sig"),
    ("ma50-200", "s2tp4"),
    ("don20", "s2sig"),
    ("don20", "tr4"),
    ("don100", "t40"),
    ("don100", "sig"),
    ("tsm30", "s2tp4"),
    ("tsm90", "tr2"),
    ("zs20-2", "t10"),
    ("zs20-2", "s2t40"),
    ("zs50-3", "sig"),
    ("zs50-3", "s2tp4"),
    ("rsi14-20", "s2sig"),
    ("rsi14-30", "tr4"),
)
# The 8-cell subset the specification names for the 1h part if 16 cells do not fit.
CELLS_8: tuple[tuple[str, str], ...] = (
    ("ma10-50", "t10"),
    ("ma50-200", "s2tp4"),
    ("don20", "tr4"),
    ("don100", "t40"),
    ("tsm90", "tr2"),
    ("zs20-2", "s2t40"),
    ("zs50-3", "sig"),
    ("rsi14-20", "s2sig"),
)
CELL_SETS = {"16": CELLS_16, "8": CELLS_8}

# Files and arrays.
FILE_ARRAYS = ("panels", "real", "block", "sign", "real_trades", "block_trades", "sign_trades", "skipped")
SHARD_RE = re.compile(rf"^({re.escape(FILE_PREFIX)})?shard-(0|[1-9][0-9]*)-of-([1-9][0-9]*)\.json$")
SHARD_FILE_RE = re.compile(
    rf"^({re.escape(FILE_PREFIX)})?shard-(0|[1-9][0-9]*)-of-([1-9][0-9]*)(\.json|-k[0-9]+-(?:1d|4h|1h)\.npz)$"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


# 1. The part and the design


@dataclass(frozen=True)
class Part:
    """The part of the registered work one run covers: timeframes, cell set and panels per kind.

    The specification splits the registered work into a 1d plus 4h part and a 1h part with sizes that the lead fixes
    after the timing run, so these three are arguments that enter the design and its hash, not constants.
    """

    timeframes: tuple[str, ...]
    cell_set: str
    panels: tuple[int, int, int]

    def __post_init__(self) -> None:
        if not self.timeframes or len(set(self.timeframes)) != len(self.timeframes):
            raise CalibrationError("a part needs at least one timeframe, each once")
        if any(tf not in TIMEFRAME_ORDER for tf in self.timeframes):
            raise CalibrationError(f"the timeframes of a part are among {list(TIMEFRAME_ORDER)}")
        if list(self.timeframes) != [tf for tf in TIMEFRAME_ORDER if tf in self.timeframes]:
            raise CalibrationError(f"the timeframes of a part are in the order {list(TIMEFRAME_ORDER)}")
        if self.cell_set not in CELL_SETS:
            raise CalibrationError(f"the cell set is one of {list(CELL_SETS)}")
        if len(self.panels) != len(KINDS) or any(
            isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in self.panels
        ):
            raise CalibrationError(f"a part holds {len(KINDS)} non-negative panel counts, one per kind")
        if sum(self.panels) < 1:
            raise CalibrationError("a part needs at least one panel")

    @property
    def pairs(self) -> tuple[tuple[str, str], ...]:
        return CELL_SETS[self.cell_set]

    def cells(self, timeframe: str) -> tuple[t1_declaration.Cell, ...]:
        """The cells of the part on one timeframe, delay 0, in the order of the table."""
        return tuple(t1_declaration.Cell(entry, exit_id, timeframe, SIZE, DELAY) for entry, exit_id in self.pairs)

    def cell_ids(self, timeframe: str) -> tuple[str, ...]:
        return tuple(t1_declaration.cell_id(cell) for cell in self.cells(timeframe))

    def kinds(self) -> list[int]:
        """The kinds with at least one panel."""
        return [kind for kind in KINDS if self.panels[kind] > 0]

    def as_mapping(self) -> dict[str, Any]:
        return {"timeframes": list(self.timeframes), "cellSet": self.cell_set, "panels": list(self.panels)}

    @staticmethod
    def from_mapping(data: object) -> Part:
        if not isinstance(data, dict) or set(data) != {"timeframes", "cellSet", "panels"}:
            raise CalibrationError("the part of a shard is not a part record")
        try:
            return Part(tuple(data["timeframes"]), data["cellSet"], tuple(data["panels"]))
        except TypeError as exc:
            raise CalibrationError("the part of a shard is not a part record") from exc


def parse_timeframes(text: str) -> tuple[str, ...]:
    """`1d,4h` to the timeframes in the canonical order (1d, 4h, 1h), so that the order given changes nothing."""
    given = [item.strip() for item in text.split(",")]
    if not given or len(set(given)) != len(given) or any(tf not in TIMEFRAME_ORDER for tf in given):
        raise CalibrationError(f"--timeframes must list some of {list(TIMEFRAME_ORDER)}, each once")
    return tuple(tf for tf in TIMEFRAME_ORDER if tf in given)


def parse_kind_panels(text: str) -> tuple[int, int, int]:
    """`1000,1000,300` to the panels of kinds 0, 1 and 2."""
    items = text.split(",")
    if len(items) != len(KINDS) or any(re.fullmatch(r"0|[1-9][0-9]*", item) is None for item in items):
        raise CalibrationError(f"--kind-panels must read {len(KINDS)} non-negative integers, kind 0 first")
    return (int(items[0]), int(items[1]), int(items[2]))


def setting_of(panel: int) -> int:
    """The generator setting of panel `k` of a kind: 1 (half-life 240 bars) when `k` is even, 2 (120 bars) when odd.

    # CHOICE: the specification has two settings and counts 144 checks that do not multiply by settings, so the checks
    # pool the two settings and each has half the panels. Part 3 prints the offset means per setting, with no line.
    """
    return 1 if panel % 2 == 0 else 2


def _synth_source_sha256() -> str:
    return hashlib.sha256(Path(t1_synth.__file__).read_bytes()).hexdigest()


def _synth_constants() -> dict[str, Any]:
    """Every constant of the generator that decides a panel, read from `t1_synth` at the time of the call."""
    return {
        "signalCoins": list(t1_synth.SIGNAL_COINS),
        "kindCodes": list(t1_synth.KIND_CODES),
        "settings": list(t1_synth.SETTINGS),
        "halfLifeBars": {str(k): v for k, v in t1_synth.HALF_LIFE_BARS.items()},
        "barsPerDay": t1_synth.BARS_PER_DAY,
        "panelStartMs": t1_synth.PANEL_START_MS,
        "firstOpen": t1_synth.FIRST_OPEN,
        "sigmaH": t1_synth.SIGMA_H,
        "sigmaF": t1_synth.SIGMA_F,
        "beta": t1_synth.BETA,
        "garchA": t1_synth.GARCH_A,
        "gjrA": t1_synth.GJR_A,
        "gjrG": t1_synth.GJR_G,
        "burnIn": t1_synth.BURN_IN,
        "dailyDrift": t1_synth.DAILY_DRIFT,
        "tDf": t1_synth.T_DF,
        "patternAmplitude": t1_synth.PATTERN_AMPLITUDE,
        "patternPeakHour": t1_synth.PATTERN_PEAK_HOUR,
        "jumpProb": t1_synth.JUMP_PROB,
        "jumpScale": t1_synth.JUMP_SCALE,
        "jumpLow": t1_synth.JUMP_LOW,
        "jumpHigh": t1_synth.JUMP_HIGH,
        "excursionRatio": t1_synth.EXCURSION_RATIO,
        "volumeNoiseSd": t1_synth.VOLUME_NOISE_SD,
        "baseVolume": t1_synth.BASE_VOLUME,
        "takerShare": t1_synth.TAKER_SHARE,
        "tradesPerVolume": t1_synth.TRADES_PER_VOLUME,
    }


def _line_constants() -> dict[str, Any]:
    """The constants of the lines of part 3, from `calibrate_t1_lines` at the time of the call."""
    return {
        "tailChecks": calibrate_t1_lines.TAIL_CHECKS,
        "offsetChecks": calibrate_t1_lines.OFFSET_CHECKS,
        "alpha": calibrate_t1_lines.ALPHA,
        "levels": list(calibrate_t1_lines.LEVELS),
        "toleranceFactor": calibrate_t1_lines.TOLERANCE_FACTOR,
        "shiftFor1_5x": calibrate_t1_lines.SHIFT_FOR_1_5X,
        "scoreVarianceSpec": calibrate_t1_lines.SCORE_VARIANCE_SPEC,
    }


def design(part: Part, seed: int = CALIBRATION_SEED, draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant that decides a result (JSON serialisable), the part of the run included.

    `seed` and `draws` are arguments so that tests and trials can use other values. The registered values are the
    defaults and the constants above.
    """
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise CalibrationError("the seed must be a non-negative integer")
    if isinstance(draws, bool) or not isinstance(draws, int) or draws < 1:
        raise CalibrationError("the draws must be a positive integer")
    return {
        "study": "t1-calibration",
        "format": FORMAT,
        "seed": seed,
        "draws": draws,
        "part": part.as_mapping(),
        "partCellIds": {tf: list(part.cell_ids(tf)) for tf in part.timeframes},
        "cellTable16": [list(pair) for pair in CELLS_16],
        "cellTable8": [list(pair) for pair in CELLS_8],
        "size": SIZE,
        "delay": DELAY,
        "kinds": list(KINDS),
        "nullCodes": dict(NULL_CODES),
        "streams": {
            "draw": "default_rng([seed, kind code, timeframe code, panel, null code, draw])",
            "panel": "default_rng([seed, kind code, panel])",
        },
        "timeframeCodes": dict(study.TIMEFRAME_CODES),
        "blockBars": {tf: surrogates.BLOCK_BARS[tf] for tf in TIMEFRAME_ORDER},
        "surrogateFrom": 1,
        "funding": "none",
        "baseline": False,
        "costs": {symbol: study.cost_of(symbol) for symbol in t1_synth.SIGNAL_COINS},
        "panelDays": PANEL_DAYS,
        "settingRule": "panel k of a kind uses generator setting 1 when k is even and 2 when k is odd",
        "noFigure": "a line with no trade has the figure 0.0, the no-figure clauses are dropped, trade counts are kept",
        "synth": _synth_constants(),
        "synthSourceSha256": _synth_source_sha256(),
        "lines": _line_constants(),
        "codeDigest": code_digest(),
    }


def design_hash(part: Part, seed: int = CALIBRATION_SEED, draws: int = REGISTERED_DRAWS) -> str:
    """sha256 of the canonical JSON of `design(part, seed, draws)`."""
    return hashlib.sha256(canonical_json(design(part, seed, draws)).encode("ascii")).hexdigest()


# 2. One panel


@dataclass(frozen=True, eq=False)
class PanelRecord:
    """What one panel gives for one timeframe, cells in the order of `cell_ids`.

    `real` is the real figure of each cell, `block` and `sign` the figures of the draws (cells by draws), `*_trades` the
    trade counts (the real count, and the mean over the draws of each null), and `skipped` the mean over the draws of
    the share of blocks each coin skipped in the block shuffle (coins in the order of `t1_synth.SIGNAL_COINS`).
    """

    cell_ids: tuple[str, ...]
    real: np.ndarray
    block: np.ndarray
    sign: np.ndarray
    real_trades: np.ndarray
    block_trades: np.ndarray
    sign_trades: np.ndarray
    skipped: np.ndarray


def draw_frames(
    bars: Mapping[str, Any], timeframe: str, null: str, rng: np.random.Generator
) -> tuple[dict[str, Any], dict[str, float]]:
    """The surrogate bars of one draw and the share of blocks each coin skipped (empty for a sign draw).

    # CHOICE: a copy of `studies.t1_time_series.surrogate_frames`, which builds its own stream from `draw_stream` and so
    # cannot take the calibration's stream. The same two functions, the same block lengths and the default `from_idx`,
    # and the frames put back in the order of the bars as the study's `surrogate_draw` does. A test ties the copy to
    # the study's function on the study's own stream.
    """
    step = INTERVAL_MS[timeframe]
    if null == "block":
        frames, usage = surrogates.joint_surrogates(dict(bars), step, surrogates.BLOCK_BARS[timeframe], rng)
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
    elif null == "sign":
        frames = surrogates.joint_sign_surrogates(dict(bars), step, rng)
        skipped = {}
    else:
        raise ValueError(f"unknown null {null!r}")
    return {symbol: frames[symbol] for symbol in bars}, skipped


def draw_rng(seed: int, kind: int, timeframe: str, panel: int, null: str, draw: int) -> np.random.Generator:
    """The stream of one draw: `default_rng([seed, kind code, timeframe code, panel, null code, draw])`."""
    return np.random.default_rng([seed, kind, study.TIMEFRAME_CODES[timeframe], panel, NULL_CODES[null], draw])


def _score(
    bars: Mapping[str, Any], timeframe: str, cells: Sequence[t1_declaration.Cell]
) -> tuple[np.ndarray, np.ndarray]:
    """The figures and the trade counts of `cells` on `bars`, by the study's `score_real`, no funding, no baseline."""
    costs = {symbol: study.cost_of(symbol) for symbol in bars}
    scored = study.score_real(bars, timeframe, costs, None, lines=cells, baseline=False)
    figures = np.empty(len(cells), dtype=np.float64)
    trades = np.empty(len(cells), dtype=np.int64)
    for j, cell in enumerate(cells):
        result = scored[t1_declaration.cell_id(cell)]
        if not math.isfinite(result.figure):
            raise CalibrationError(f"{t1_declaration.cell_id(cell)} gave a figure that is not finite")
        figures[j] = float(result.figure)
        count = result.extras["trades"]
        if count is None or count != int(count) or count < 0:
            raise CalibrationError(f"{t1_declaration.cell_id(cell)} gave no trade count")
        trades[j] = int(count)
    return figures, trades


def compute_panel(
    design_: Mapping[str, Any], kind: int, panel: int, *, registered: bool = False
) -> dict[str, PanelRecord]:
    """The records of one panel of a kind, by timeframe of the part.

    The 1h panel comes from `t1_synth.make_panel` on `panel_rng(seed, kind, panel)` with the setting of the panel
    (`setting_of`), and the 4h and 1d panels from `t1_synth.panels_for` of it. For each timeframe the cells are scored
    on the real panel, then on `draws` block-shuffle draws and `draws` sign draws, each draw re-scored through the
    study's `score_real` (the draws rebuild the bars, and the entries, `u` and exits are re-run on them, as the study's
    `surrogate_draw` does). The registered seed is accepted only with `registered=True`, which the registered mode of
    the command sets.
    """
    seed, draws = int(design_["seed"]), int(design_["draws"])
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if isinstance(panel, bool) or not isinstance(panel, int) or panel < 0:
        raise ValueError("panel must be a non-negative integer")
    part = Part.from_mapping(design_["part"])
    panel_1h = t1_synth.make_panel(
        t1_synth.panel_rng(seed, kind, panel),
        kind,
        setting_of(panel),
        days=int(design_["panelDays"]),
        coins=len(t1_synth.SIGNAL_COINS),
    )
    by_timeframe = t1_synth.panels_for(panel_1h)
    out: dict[str, PanelRecord] = {}
    for timeframe in part.timeframes:
        bars = by_timeframe[timeframe]
        cells = part.cells(timeframe)
        real, real_trades = _score(bars, timeframe, cells)
        figures = {null: np.empty((len(cells), draws), dtype=np.float64) for null in NULLS}
        counts = {null: np.empty((len(cells), draws), dtype=np.int64) for null in NULLS}
        skipped = np.zeros((draws, len(t1_synth.SIGNAL_COINS)), dtype=np.float64)
        for null in NULLS:
            for draw in range(draws):
                rng = draw_rng(seed, kind, timeframe, panel, null, draw)
                frames, share = draw_frames(bars, timeframe, null, rng)
                figures[null][:, draw], counts[null][:, draw] = _score(frames, timeframe, cells)
                if null == "block":
                    skipped[draw] = [share[symbol] for symbol in t1_synth.SIGNAL_COINS]
        out[timeframe] = PanelRecord(
            cell_ids=part.cell_ids(timeframe),
            real=real,
            block=figures["block"],
            sign=figures["sign"],
            real_trades=real_trades,
            block_trades=counts["block"].mean(axis=1),
            sign_trades=counts["sign"].mean(axis=1),
            skipped=skipped.mean(axis=0),
        )
    return out


# 3. Files


def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite.

    # CHOICE: a copy of `calibrate_x1._publish` (a private name). A test ties the two.
    """
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


def _write_bytes_atomic(final: Path, data: bytes) -> None:
    """# CHOICE: a copy of `calibrate_x1._write_bytes_atomic` (a private name). A test ties the two."""
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


def _prefix(registered: bool) -> str:
    return "" if registered else FILE_PREFIX


def shard_json_path(out: Path, index: int, count: int, registered: bool) -> Path:
    return out / f"{_prefix(registered)}shard-{index}-of-{count}.json"


def shard_data_path(out: Path, index: int, count: int, registered: bool, kind: int, timeframe: str) -> Path:
    return out / f"{_prefix(registered)}shard-{index}-of-{count}-k{kind}-{timeframe}.npz"


def _banner(registered: bool) -> str:
    return BANNER if registered else f"{BANNER}. {NOT_REGISTERED}"


def provenance(
    registered: bool, seed: int, part: Part, draws: int, index: int, count: int, commit: str
) -> dict[str, Any]:
    """The provenance of a shard, written into its JSON and compared by `merge`."""
    return {
        "format": FORMAT,
        "registered": registered,
        "banner": _banner(registered),
        "seed": seed,
        "draws": draws,
        "part": part.as_mapping(),
        "shard": index,
        "of": count,
        "designHash": design_hash(part, seed, draws),
        "commit": commit,
        "codeDigest": code_digest(),
        "environment": environment(),
    }


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a record")
    return data


def _shard_jsons(out: Path) -> list[Path]:
    """The shard marker files of a folder, in name order. A file that looks like a shard file but has a name that is
    not canonical (a leading zero, a letter) is refused instead of ignored."""
    for path in sorted([*out.glob("*shard-*-of-*.json"), *out.glob("*shard-*-of-*.npz")]):
        if SHARD_FILE_RE.fullmatch(path.name) is None:
            raise CalibrationError(f"{path.name} is not a canonical shard file name")
    return sorted(path for path in out.iterdir() if SHARD_RE.fullmatch(path.name))


def check_directory(out: Path, meta: dict[str, Any]) -> None:
    """Refuse to start a shard when a result or a file of this shard exists, or when the shards present belong to
    another run. A crashed shard leaves data files without its JSON: it is rerun from its start after its files are
    removed by hand (no mid-shard resume)."""
    registered, index, count = meta["registered"], meta["shard"], meta["of"]
    if any((out / f"{_prefix(r)}{name}").exists() for r in (True, False) for name in ("merged.npz", "merged.json")):
        raise CalibrationError("a merged result exists, the calibration is done and is not rerun")
    json_path = shard_json_path(out, index, count, registered)
    own = [json_path] + [
        shard_data_path(out, index, count, registered, kind, tf) for kind in KINDS for tf in TIMEFRAME_ORDER
    ]
    if any(path.exists() for path in own):
        raise CalibrationError(f"{json_path.name} or a data file of this shard already exists, nothing is overwritten")
    for other in _shard_jsons(out):
        other_registered = SHARD_RE.fullmatch(other.name).group(1) is None  # type: ignore[union-attr]
        if other_registered != registered:
            raise CalibrationError(f"{other.name} belongs to a run of the other mode, use another folder")
        record = _read_json(other)
        for key in ("format", "registered", "of", "seed", "draws", "part", "designHash", "commit", "codeDigest"):
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")
        if record.get("environment") != meta["environment"]:
            raise CalibrationError(f"{other.name} has another environment, this directory belongs to another run")


def _stack(records: Sequence[PanelRecord], panels: Sequence[int], cell_count: int, draws: int) -> dict[str, np.ndarray]:
    coins = len(t1_synth.SIGNAL_COINS)

    def take(name: str, shape: tuple[int, ...], dtype: type) -> np.ndarray:
        if not records:
            return np.empty((0, *shape), dtype=dtype)
        return np.stack([getattr(record, name) for record in records]).astype(dtype)

    return {
        "panels": np.asarray(panels, dtype=np.int64),
        "real": take("real", (cell_count,), np.float64),
        "block": take("block", (cell_count, draws), np.float64),
        "sign": take("sign", (cell_count, draws), np.float64),
        "real_trades": take("real_trades", (cell_count,), np.int64),
        "block_trades": take("block_trades", (cell_count,), np.float64),
        "sign_trades": take("sign_trades", (cell_count,), np.float64),
        "skipped": take("skipped", (coins,), np.float64),
    }


def write_shard_data(path: Path, arrays: Mapping[str, np.ndarray]) -> str:
    """Write one (kind, timeframe) data file atomically and return its sha256."""
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as handle:
        np.savez(handle, **{name: arrays[name] for name in FILE_ARRAYS})
        handle.flush()
        os.fsync(handle.fileno())
    sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, path)
    return sha


def _run_shard(
    out: Path,
    registered: bool,
    seed: int,
    part: Part,
    draws: int,
    index: int,
    count: int,
    commit: str,
) -> Path:
    meta = provenance(registered, seed, part, draws, index, count, commit)
    out.mkdir(parents=True, exist_ok=True)
    check_directory(out, meta)
    design_ = design(part, seed, draws)
    collected: dict[tuple[int, str], list[PanelRecord]] = {}
    panels_of: dict[int, list[int]] = {}
    for kind in part.kinds():
        panels_of[kind] = expected_panels(index, count, part.panels[kind])
        for panel in panels_of[kind]:
            for timeframe, record in compute_panel(design_, kind, panel, registered=registered).items():
                collected.setdefault((kind, timeframe), []).append(record)
    files: dict[str, str] = {}
    for kind in part.kinds():
        for timeframe in part.timeframes:
            arrays = _stack(collected.get((kind, timeframe), []), panels_of[kind], len(part.pairs), draws)
            path = shard_data_path(out, index, count, registered, kind, timeframe)
            files[path.name] = write_shard_data(path, arrays)
    record = {**meta, "panelsByKind": {str(k): v for k, v in panels_of.items()}, "files": files}
    json_path = shard_json_path(out, index, count, registered)
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


def check_registered_arguments(
    part: Part, commit: str | None, hash_: str | None, revision_file: str | os.PathLike[str] | None = None
) -> str:
    """The registered mode's two arguments: `--commit` must equal the commit that the environment-provided REVISION
    file names, and `--design-hash` must equal the hash of this code's design of the part. Returns the commit."""
    if commit is None or hash_ is None:
        raise CalibrationError("the registered mode needs --commit and --design-hash")
    if COMMIT_RE.fullmatch(commit) is None:
        raise CalibrationError("--commit must be 40 lowercase hex characters")
    if SHA256_RE.fullmatch(hash_) is None:
        raise CalibrationError("--design-hash must be 64 lowercase hex characters")
    named = read_commit(REVISION_FILE if revision_file is None else revision_file)
    if commit != named:
        raise CalibrationError("--commit is not the commit that the REVISION file names")
    if hash_ != design_hash(part, CALIBRATION_SEED, REGISTERED_DRAWS):
        raise CalibrationError("--design-hash is not the design hash of this code and part")
    return named


def run_registered(
    part: Part,
    out: str | os.PathLike[str],
    shard_index: int,
    shard_count: int,
    *,
    commit: str | None,
    design_hash_: str | None,
    revision_file: str | os.PathLike[str] | None = None,
) -> Path:
    """The registered mode: the fixed seed and 100 draws, only with the exact commit and design hash."""
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    named = check_registered_arguments(part, commit, design_hash_, revision_file)
    return _run_shard(Path(out), True, CALIBRATION_SEED, part, REGISTERED_DRAWS, shard_index, shard_count, named)


def run_trial(
    part: Part,
    out: str | os.PathLike[str],
    seed: int,
    shard_index: int = 0,
    shard_count: int = 1,
    *,
    draws: int = REGISTERED_DRAWS,
    revision_file: str | os.PathLike[str] | None = None,
) -> Path:
    """A run with another seed: marked NOT REGISTERED in its provenance and its file names."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("the registered seed is not a trial seed")
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    commit = read_commit(REVISION_FILE if revision_file is None else revision_file)
    return _run_shard(Path(out), False, seed, part, draws, shard_index, shard_count, commit)


# 4. Merge


def _check_provenance_fields(name: str, record: dict[str, Any]) -> None:
    digest, env = record.get("codeDigest"), record.get("environment")
    if not isinstance(digest, str) or SHA256_RE.fullmatch(digest) is None:
        raise CalibrationError(f"{name} has no valid codeDigest")
    if (
        not isinstance(env, dict)
        or sorted(env) != sorted(ENVIRONMENT_KEYS)
        or not all(isinstance(v, str) and v for v in env.values())
    ):
        raise CalibrationError(f"{name} has no valid environment")
    if not isinstance(record.get("commit"), str) or COMMIT_RE.fullmatch(record["commit"]) is None:
        raise CalibrationError(f"{name} has no valid commit")


def _check_arrays(name: str, arrays: dict[str, np.ndarray], panels: list[int], cell_count: int, draws: int) -> None:
    coins = len(t1_synth.SIGNAL_COINS)
    count = len(panels)
    shapes = {
        "panels": (count,),
        "real": (count, cell_count),
        "block": (count, cell_count, draws),
        "sign": (count, cell_count, draws),
        "real_trades": (count, cell_count),
        "block_trades": (count, cell_count),
        "sign_trades": (count, cell_count),
        "skipped": (count, coins),
    }
    dtypes = {"panels": np.int64, "real_trades": np.int64}
    for field, shape in shapes.items():
        arr = arrays[field]
        if arr.shape != shape:
            raise CalibrationError(f"{name} has the wrong shape for {field}")
        if arr.dtype != dtypes.get(field, np.float64):
            raise CalibrationError(f"{name} has the wrong dtype for {field}")
        if arr.dtype.kind == "f" and not np.isfinite(arr).all():
            raise CalibrationError(f"{name} holds a value that is not finite in {field}")
    if arrays["panels"].tolist() != panels:
        raise CalibrationError(f"{name} does not hold exactly its panels")
    if (arrays["real_trades"] < 0).any() or (arrays["block_trades"] < 0).any() or (arrays["sign_trades"] < 0).any():
        raise CalibrationError(f"{name} holds a negative trade count")
    if ((arrays["skipped"] < 0) | (arrays["skipped"] > 1)).any():
        raise CalibrationError(f"{name} holds a share of skipped blocks outside 0 to 1")


def load_shards(out: str | os.PathLike[str]) -> tuple[dict[str, Any], dict[tuple[int, str], dict[str, np.ndarray]]]:
    """Read every shard of one run, check them against each other, and return (record, arrays by (kind, timeframe)).

    The arrays of a (kind, timeframe) are those of `FILE_ARRAYS` with the panels in ascending order of panel index.
    The record is the provenance common to the shards (shard 0's, without its shard-specific keys).
    """
    out_dir = Path(out)
    records: dict[int, dict[str, Any]] = {}
    count = None
    registered_names: set[bool] = set()
    for path in _shard_jsons(out_dir):
        match = SHARD_RE.fullmatch(path.name)
        assert match is not None
        registered_names.add(match.group(1) is None)
        index, of = int(match.group(2)), int(match.group(3))
        record = _read_json(path)
        if record.get("format") != FORMAT:
            raise CalibrationError(f"{path.name} has format {record.get('format')}, this code reads format {FORMAT}")
        _check_provenance_fields(path.name, record)
        if record.get("shard") != index or record.get("of") != of:
            raise CalibrationError(f"{path.name} names another shard than its file")
        if (match.group(1) is None) != record.get("registered"):
            raise CalibrationError(f"{path.name} has a name of the other mode than its record")
        if count is None:
            count = of
        if of != count:
            raise CalibrationError("the shards in the directory have different n")
        records[index] = record
    if count is None:
        raise CalibrationError("no shard in the directory")
    if len(registered_names) != 1:
        raise CalibrationError("the directory mixes registered and NOT REGISTERED shards")
    missing = [i for i in range(count) if i not in records]
    if missing:
        raise CalibrationError(f"missing shards {missing} of {count}")
    first = records[0]
    for index, record in records.items():
        for key in ("format", "registered", "banner", "seed", "draws", "part", "designHash", "commit", "codeDigest"):
            if record.get(key) != first.get(key):
                raise CalibrationError(f"shard {index} differs from shard 0 in {key}")
        if record.get("environment") != first.get("environment"):
            raise CalibrationError(f"shard {index} differs from shard 0 in environment")
    registered, seed, draws = first["registered"], first["seed"], first["draws"]
    if not isinstance(registered, bool):
        raise CalibrationError("the registered flag of the shards is not a boolean")
    if registered and (seed != CALIBRATION_SEED or draws != REGISTERED_DRAWS):
        raise CalibrationError("registered shards must carry the registered seed and draws")
    if not registered and seed == CALIBRATION_SEED:
        raise CalibrationError("NOT REGISTERED shards must not carry the registered seed")
    part = Part.from_mapping(first["part"])
    if first["designHash"] != design_hash(part, seed, draws):
        raise CalibrationError("the design hash of the shards is not the design of this code and part")
    if first["codeDigest"] != code_digest():
        raise CalibrationError("the code that made the shards is not the code that merges them")
    cell_count = len(part.pairs)
    parts: dict[tuple[int, str], list[dict[str, np.ndarray]]] = {}
    for index in range(count):
        record = records[index]
        names = {
            shard_data_path(out_dir, index, count, registered, k, tf).name
            for k in part.kinds()
            for tf in part.timeframes
        }
        if set(record.get("files", {})) != names:
            raise CalibrationError(f"shard {index} does not name exactly the data files of its part")
        for kind in part.kinds():
            want = expected_panels(index, count, part.panels[kind])
            if record.get("panelsByKind", {}).get(str(kind)) != want:
                raise CalibrationError(f"shard {index} does not hold exactly its panels of kind {kind}")
            for timeframe in part.timeframes:
                path = shard_data_path(out_dir, index, count, registered, kind, timeframe)
                try:
                    raw = path.read_bytes()
                except OSError as exc:
                    raise CalibrationError(f"cannot read {path.name}") from exc
                if hashlib.sha256(raw).hexdigest() != record["files"][path.name]:
                    raise CalibrationError(f"{path.name} does not match its record")
                with np.load(path) as data:
                    if sorted(data.files) != sorted(FILE_ARRAYS):
                        raise CalibrationError(f"{path.name} does not hold the arrays of a shard file")
                    arrays = {name: np.asarray(data[name]) for name in FILE_ARRAYS}
                _check_arrays(path.name, arrays, want, cell_count, draws)
                parts.setdefault((kind, timeframe), []).append(arrays)
    merged: dict[tuple[int, str], dict[str, np.ndarray]] = {}
    for key, shards in parts.items():
        kind = key[0]
        every = np.concatenate([a["panels"] for a in shards])
        if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(part.panels[kind])):
            raise CalibrationError(f"every panel index of kind {kind} must be present exactly once")
        order = np.argsort(every, kind="stable")
        merged[key] = {name: np.concatenate([a[name] for a in shards], axis=0)[order] for name in FILE_ARRAYS}
    common = {key: value for key, value in first.items() if key not in ("shard", "files", "panelsByKind")}
    return common, merged


def merged_key(kind: int, timeframe: str, name: str) -> str:
    return f"k{kind}_{timeframe}_{name}"


def merge(out: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge the shards of a folder into `merged.npz`, `merged.json` and a `SHA256SUMS` line per file. Refuses to
    overwrite. It computes nothing about the checks."""
    out_dir = Path(out)
    common, arrays = load_shards(out_dir)
    registered = common["registered"]
    prefix = _prefix(registered)
    npz_path, json_path, sums_path = (
        out_dir / f"{prefix}{name}" for name in ("merged.npz", "merged.json", "SHA256SUMS")
    )
    if any(path.exists() for path in (npz_path, json_path, sums_path)):
        raise CalibrationError("a merged file exists, nothing is overwritten")
    part = Part.from_mapping(common["part"])
    flat = {
        merged_key(kind, timeframe, name): arr
        for (kind, timeframe), by_name in sorted(arrays.items())
        for name, arr in by_name.items()
    }
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    with open(tmp, "wb") as handle:
        np.savez(handle, **flat)
        handle.flush()
        os.fsync(handle.fileno())
    npz_sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, npz_path)
    record = {
        **common,
        "design": design(part, common["seed"], common["draws"]),
        "cellIds": {tf: list(part.cell_ids(tf)) for tf in part.timeframes},
        "coins": list(t1_synth.SIGNAL_COINS),
        "kinds": part.kinds(),
        "arrays": {merged_key(k, tf, "*"): list(FILE_ARRAYS) for (k, tf) in sorted(arrays)},
        "mergedNpz": npz_path.name,
        "mergedNpzSha256": npz_sha,
    }
    json_bytes = (json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes_atomic(json_path, json_bytes)
    sums = f"{npz_sha}  {npz_path.name}\n{hashlib.sha256(json_bytes).hexdigest()}  {json_path.name}\n"
    _write_bytes_atomic(sums_path, sums.encode("utf-8"))
    return record


# 5. Command line


def _part_from_args(args: argparse.Namespace) -> Part:
    if args.panels is not None and args.kind_panels is not None:
        raise CalibrationError("--panels and --kind-panels are alternatives")
    if args.kind_panels is not None:
        panels = parse_kind_panels(args.kind_panels)
    elif args.panels is not None:
        if args.panels < 1:
            raise CalibrationError("--panels must be positive")
        panels = (args.panels,) * len(KINDS)
    else:
        raise CalibrationError("a part needs --kind-panels (or --panels)")
    return Part(parse_timeframes(args.timeframes), args.cells, panels)


def _add_part_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--timeframes", required=True, help="some of 1d,4h,1h, comma separated")
    parser.add_argument("--cells", choices=tuple(CELL_SETS), required=True, help="16 cells or the 8-cell subset")
    parser.add_argument("--kind-panels", default=None, help="panels of kinds 0, 1 and 2, comma separated")
    parser.add_argument("--panels", type=int, default=None, help="the same panel count for the three kinds")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_t1")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("design", help="print the design hash and the design of a part, compute nothing")
    _add_part_arguments(show)
    show.add_argument("--seed", type=int, default=None)
    show.add_argument("--draws", type=int, default=None)
    compute = sub.add_parser("compute", help="compute the panels of one shard")
    _add_part_arguments(compute)
    compute.add_argument("--shard", required=True, help="<i>/<n>")
    compute.add_argument("--out", required=True)
    compute.add_argument("--seed", type=int, default=None, help="another seed than the registered one: NOT REGISTERED")
    compute.add_argument("--draws", type=int, default=None, help="another seed only")
    compute.add_argument("--commit", default=None, help="registered mode: the commit the REVISION file names")
    compute.add_argument("--design-hash", default=None, help="registered mode: the design hash of this part")
    compute.add_argument("--revision-file", default=None, help="another seed only")
    merge_parser = sub.add_parser("merge", help="merge the shards of a folder")
    merge_parser.add_argument("--out", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "merge":
            record = merge(args.out)
            print(f"merged: {Path(args.out) / record['mergedNpz']}")
            return 0
        part = _part_from_args(args)
        seed = CALIBRATION_SEED if args.seed is None else args.seed
        registered = seed == CALIBRATION_SEED
        if args.command == "design":
            draws = REGISTERED_DRAWS if args.draws is None else args.draws
            if registered and draws != REGISTERED_DRAWS:
                raise CalibrationError("--draws other than 100 needs another seed")
            print(f"design hash: {design_hash(part, seed, draws)}")
            print(canonical_json(design(part, seed, draws)))
            return 0
        index, count = parse_shard_spec(args.shard)
        if registered:
            extras = [n for n in ("draws", "revision_file") if getattr(args, n) is not None]
            if extras:
                raise CalibrationError(
                    "the registered mode has no " + ", no ".join(f"--{n.replace('_', '-')}" for n in extras) + " option"
                )
            path = run_registered(part, args.out, index, count, commit=args.commit, design_hash_=args.design_hash)
        else:
            if args.commit is not None or args.design_hash is not None:
                raise CalibrationError("--commit and --design-hash belong to the registered mode")
            path = run_trial(
                part,
                args.out,
                seed,
                index,
                count,
                draws=REGISTERED_DRAWS if args.draws is None else args.draws,
                revision_file=args.revision_file,
            )
        print(f"shard written: {path}")
    except (CalibrationError, RunnerError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`. The module imported elsewhere is the same code, so call the entry point here.
    raise SystemExit(main())
