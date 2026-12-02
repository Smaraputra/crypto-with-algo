"""The calibration of the two nulls of study X1, on synthetic panels. A registered check that runs once.

SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The study brief (`briefs/X1-cross-section.md`, bullet "Calibration, before X1 runs") asks that the registered
null (`studentized-block-bootstrap`) and the second null (`book-sign-flip`) keep their level when the study's own
signal, universe and book code runs on panels with no serial dependence in mean. This module runs that check. Its
seed and its design are fixed in code, the registered run is one run, and a failed calibration is never rerun with
other seeds: the registered mode refuses to start in a directory that holds a shard or a result, and it has no seed
and no panel option. (Nothing here stops a run in a second, fresh directory: a second attempt is visible only in the
handover and in the commit, and the owner and the research lead must not allow one.)

Order of draws inside one panel, one generator `default_rng([seed, kind_index, shape_index, panel_index])`:

1. the panel (`synth.make_panel`, order in that module)
2. placebo scores for L = 1, then for L = 180 (`synth.placebo_scores`)
3. the block signs: `random((draws, n_blocks)) < 0.5` gives -1, otherwise +1, one matrix for the whole panel with
   n_blocks the number of 5-day blocks the panel's days touch
4. the bootstrap indices, one matrix per distinct series length of at least 30 days, in ascending order of length,
   `book.bootstrap_indices_fast(length, draws, rng, mean_block=20)`

Subcommands: `run` (modes `registered` and `trial`), `merge`, `timing`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import book, synth
from sandbox.runner import REVISION_FILE, RunnerError, read_commit

CALIBRATION_SEED = 20_261_203
TIMING_SEED = CALIBRATION_SEED + 1
REGISTERED_PANELS = 2_000
REGISTERED_DRAWS = 500
MEAN_BLOCK = 20.0
LEVELS = (0.01, 0.05)
LINES = {0.01: 40, 0.05: 142}
NO_FIGURE_LINE = 20
TOLERANCE = 1e-12
NULLS = ("bootstrap", "sign")
NULL_NAMES = {"bootstrap": "studentized-block-bootstrap", "sign": "book-sign-flip"}
BANNER = "SANDBOX, calibration on synthetic data, no market data read, nothing charged"
TRIAL_BANNER = "TRIAL, not the registered calibration"
FORMAT = 1
FILE_SIGNALS = ("ret", "res", "high")
FILE_DIRECTIONS = book.DIRECTIONS
FILE_LS = (1, 30, 180)
FILE_HS = (1, 28)
FILE_US = (30, 100)
PLACEBO_LS = (1, 180)


class CalibrationError(Exception):
    """A refusal or an inconsistency of the calibration command."""


# 1. Settings


@dataclass(frozen=True)
class Setting:
    """One setting of the calibration: skip 0, delay 0."""

    signal: str
    direction: str
    L: int
    H: int
    U: int
    weights: str

    @property
    def cell(self) -> book.Cell:
        return book.Cell(self.signal, self.L, 0, self.direction, self.H, self.U, self.weights, 0)

    @property
    def J(self) -> int:
        return book.window_j(self.cell)

    @property
    def setting_id(self) -> str:
        return book.cell_id(self.cell)

    @property
    def book_key(self) -> tuple[str, int, int, int, str]:
        return (self.signal, self.L, self.H, self.U, self.weights)


def build_settings() -> tuple[Setting, ...]:
    """The 94 settings: 72 with `q5`, 6 with `rk`, 16 placebo."""
    out: list[Setting] = []
    for signal in FILE_SIGNALS:
        for direction in FILE_DIRECTIONS:
            for L in FILE_LS:
                for H in FILE_HS:
                    for U in FILE_US:
                        out.append(Setting(signal, direction, L, H, U, "q5"))
    for signal in FILE_SIGNALS:
        for direction in FILE_DIRECTIONS:
            out.append(Setting(signal, direction, 180, 28, 100, "rk"))
    for direction in FILE_DIRECTIONS:
        for L in PLACEBO_LS:
            for H in FILE_HS:
                for U in FILE_US:
                    out.append(Setting("placebo", direction, L, H, U, "q5"))
    return tuple(out)


SETTINGS = build_settings()
N_SETTINGS = len(SETTINGS)
N_COMBOS = len(synth.KINDS) * len(synth.SHAPES)
N_CHECKS = N_COMBOS * N_SETTINGS * len(NULLS) * len(LEVELS)
if (N_SETTINGS, N_CHECKS) != (94, 1_504):
    raise RuntimeError(f"the design must have 94 settings and 1,504 checks, got {N_SETTINGS} and {N_CHECKS}")
if len({s.setting_id for s in SETTINGS}) != N_SETTINGS:
    raise RuntimeError("the settings must be distinct")

SEALED_INDEX = synth.SHAPES.index("sealed")


def combo_index(kind_index: int, shape_index: int) -> int:
    """Position of (kind, shape) in the arrays of a shard: kinds outer, shapes inner."""
    return kind_index * len(synth.SHAPES) + shape_index


def combos() -> list[tuple[int, int]]:
    return [(k, s) for k in range(len(synth.KINDS)) for s in range(len(synth.SHAPES))]


def design(draws: int = REGISTERED_DRAWS) -> dict[str, Any]:
    """Every constant of the calibration, the panels' and the settings' included (JSON serialisable)."""
    return {
        "study": "x1-calibration",
        "synth": synth.design(),
        "synthHash": synth.design_hash(),
        "settings": [
            {
                "id": s.setting_id,
                "signal": s.signal,
                "direction": s.direction,
                "L": s.L,
                "S": 0,
                "H": s.H,
                "U": s.U,
                "weights": s.weights,
                "delay": 0,
                "J": s.J,
            }
            for s in SETTINGS
        ],
        "checks": N_CHECKS,
        "draws": draws,
        "meanBlock": MEAN_BLOCK,
        "signBlockDays": book.SIGN_BLOCK_DAYS,
        "levels": list(LEVELS),
        "lines": {f"{level}": LINES[level] for level in LEVELS},
        "noFigureLine": NO_FIGURE_LINE,
        "registeredPanels": REGISTERED_PANELS,
        "tolerance": TOLERANCE,
        "seed": CALIBRATION_SEED,
        "costAndFunding": "zero",
        "floor": 250,
        "drawOrder": ["panel", "placebo L=1", "placebo L=180", "block signs", "bootstrap indices by ascending length"],
    }


def design_hash(draws: int = REGISTERED_DRAWS) -> str:
    return hashlib.sha256(synth.canonical_json(design(draws)).encode("ascii")).hexdigest()


# 2. One panel


def compute_combo(
    seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Run all settings on one panel of a kind and shape.

    Returns (p_bootstrap, p_sign, stat, floor_share), each of shape (94,) in the order of `SETTINGS`. A setting with
    no figure has NaN in all four. The seed of the registered calibration is accepted only with `registered=True`,
    which the registered mode of the command sets.
    """
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")
    if draws < 1:
        raise ValueError("draws must be positive")
    kind, shape = synth.KINDS[kind_index], synth.SHAPES[shape_index]
    rng = np.random.default_rng([seed, kind_index, shape_index, panel_index])
    sp = synth.make_panel(rng, kind, shape)
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in PLACEBO_LS}
    panel = sp.panel
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = book.zero_cost(panel)
    rate_open, rate_intraday = book.zero_funding(panel)
    residuals = book.residual_returns(panel)

    scores: dict[tuple[str, int], np.ndarray] = {}

    def score_of(signal: str, L: int) -> np.ndarray:
        key = (signal, L)
        if key not in scores:
            if signal == "placebo":
                scores[key] = placebo[L]
            else:
                scores[key] = book.signal(panel, signal, L, 0, residuals=residuals if signal == "res" else None)
        return scores[key]

    mom_books: dict[tuple[str, int, int, int, str], book.Book] = {}
    series_list: list[book.Series] = []
    for setting in SETTINGS:
        key = setting.book_key
        if key not in mom_books:
            mom_books[key] = book.run_book(
                panel,
                returns,
                last_bar,
                score_of(setting.signal, setting.L),
                rank,
                cost,
                rate_open,
                rate_intraday,
                H=setting.H,
                U=setting.U,
                weights=setting.weights,
                delay=0,
            )
        bk = mom_books[key]
        if setting.direction == "rev":
            bk = book.mirror(bk)
        series_list.append(book.build_series(bk, returns, setting.J, judge_from=sp.judge_from))

    all_blocks = book.sign_blocks(panel.days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)

    p_boot = np.full(N_SETTINGS, np.nan)
    p_sign = np.full(N_SETTINGS, np.nan)
    stat = np.full(N_SETTINGS, np.nan)
    floor_share = np.full(N_SETTINGS, np.nan)
    by_length: dict[int, list[int]] = {}
    for j, series in enumerate(series_list):
        length = len(series.net)
        if length >= book.MIN_STAT_DAYS:
            by_length.setdefault(length, []).append(j)
    for length in sorted(by_length):
        indices = book.bootstrap_indices_fast(length, draws, rng, mean_block=MEAN_BLOCK)
        for j in by_length[length]:
            series = series_list[j]
            p_b, t_obs = book.bootstrap_p(series.drift_free_net, indices)
            if math.isnan(t_obs):
                continue
            blocks = all_blocks[series.start :] - first_block
            p_s, _ = book.sign_flip_p(series.drift_free_gross, series.cost, series.funding, blocks, signs)
            p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
            held = series.held_coin_days
            if held > 0:
                floor_share[j] = series.floor_coin_days / held
    return p_boot, p_sign, stat, floor_share


# 3. Counts, lines and the verdict


def count_at_most(p: np.ndarray, level: float) -> np.ndarray:
    """Number of panels (axis 1 of a (combo, panel, setting) array) with p at most `level`, to a tolerance."""
    with np.errstate(invalid="ignore"):
        return (p <= level + TOLERANCE).sum(axis=1).astype(np.int64)


def summarize(p_boot: np.ndarray, p_sign: np.ndarray, stat: np.ndarray, floor_share: np.ndarray) -> dict[str, Any]:
    """Every count and summary of the report from the arrays of shape (combo, panel, setting)."""
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat), ("floor_share", floor_share)):
        if arr.ndim != 3 or arr.shape[0] != N_COMBOS or arr.shape[2] != N_SETTINGS:
            raise ValueError(f"{name} must have shape ({N_COMBOS}, panels, {N_SETTINGS})")
    stat64 = stat.astype(np.float64)
    floor64 = floor_share.astype(np.float64)
    with_figure = np.isfinite(stat64)
    n_figure = with_figure.sum(axis=1)
    counts = {
        "bootstrap": {level: count_at_most(p_boot, level) for level in LEVELS},
        "sign": {level: count_at_most(p_sign, level) for level in LEVELS},
    }
    with np.errstate(invalid="ignore"):
        both = ((p_boot <= LEVELS[0] + TOLERANCE) & (p_sign <= LEVELS[0] + TOLERANCE)).sum(axis=1).astype(np.int64)
    mean = np.full((N_COMBOS, N_SETTINGS), np.nan)
    sd = np.full((N_COMBOS, N_SETTINGS), np.nan)
    floor_mean = np.full((N_COMBOS, N_SETTINGS), np.nan)
    for c in range(N_COMBOS):
        for j in range(N_SETTINGS):
            values = stat64[c, with_figure[c, :, j], j]
            if len(values) >= 1:
                mean[c, j] = values.mean()
            if len(values) >= 2:
                sd[c, j] = values.std(ddof=1)
            shares = floor64[c, :, j]
            shares = shares[np.isfinite(shares)]
            if len(shares):
                floor_mean[c, j] = shares.mean()
    return {
        "panels": int(p_boot.shape[1]),
        "counts": counts,
        "noFigure": (p_boot.shape[1] - n_figure).astype(np.int64),
        "statMean": mean,
        "statSd": sd,
        "floorShare": floor_mean,
        "bothAt001": both,
    }


def failed_checks(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks of the 1,504 that fail, for a summary of the registered 2,000 panels.

    A check fails when its count is above the line of its level (40 of 2,000 at 0.01, 142 of 2,000 at 0.05), or when
    the setting has more than 20 panels without a figure, which fails all four of its checks.
    """
    if summary["panels"] != REGISTERED_PANELS:
        raise ValueError(f"the lines apply to {REGISTERED_PANELS} panels, the summary has {summary['panels']}")
    out: list[dict[str, Any]] = []
    for c, (k, s) in enumerate(combos()):
        for j, setting in enumerate(SETTINGS):
            no_figure = int(summary["noFigure"][c, j])
            for null in NULLS:
                for level in LEVELS:
                    count = int(summary["counts"][null][level][c, j])
                    reasons = []
                    if count > LINES[level]:
                        reasons.append("count above the line")
                    if no_figure > NO_FIGURE_LINE:
                        reasons.append("noFigure above the line")
                    if reasons:
                        out.append(
                            {
                                "kind": synth.KINDS[k],
                                "shape": synth.SHAPES[s],
                                "setting": setting.setting_id,
                                "null": NULL_NAMES[null],
                                "level": level,
                                "count": count,
                                "line": LINES[level],
                                "noFigure": no_figure,
                                "reasons": reasons,
                            }
                        )
    return out


# 4. Files


def _publish(tmp: Path, final: Path) -> None:
    """Move a finished temporary file to its final name, refusing to overwrite."""
    try:
        os.link(tmp, final)
    except FileExistsError as exc:
        tmp.unlink(missing_ok=True)
        raise CalibrationError(f"{final.name} already exists") from exc
    tmp.unlink()


def _write_bytes_atomic(final: Path, data: bytes) -> None:
    tmp = final.with_name(f".{final.name}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _publish(tmp, final)


SHARD_RE = re.compile(r"^shard-(\d+)-of-(\d+)\.json$")


def shard_paths(out: Path, index: int, count: int) -> tuple[Path, Path]:
    return out / f"shard-{index}-of-{count}.json", out / f"shard-{index}-of-{count}.npz"


def expected_panels(index: int, count: int, total: int) -> list[int]:
    return [p for p in range(total) if p % count == index]


def parse_shard_spec(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if match is None:
        raise CalibrationError("--shard must read <i>/<n>")
    index, count = int(match.group(1)), int(match.group(2))
    if count < 1 or index >= count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return index, count


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CalibrationError(f"cannot read {path.name}") from exc
    if not isinstance(data, dict):
        raise CalibrationError(f"{path.name} is not a shard record")
    return data


def _meta(mode: str, seed: int, index: int, count: int, total: int, draws: int, commit: str) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "mode": mode,
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "seed": seed,
        "shard": index,
        "of": count,
        "panelsTotal": total,
        "draws": draws,
        "designHash": design_hash(draws),
        "commit": commit,
    }


def check_directory(out: Path, meta: dict[str, Any]) -> None:
    """Refuse to start a shard when its files or a result exist, or when the shards present do not match."""
    index, count = meta["shard"], meta["of"]
    json_path, npz_path = shard_paths(out, index, count)
    if (out / "calibration.json").exists() or (out / "calibration.md").exists():
        raise CalibrationError("calibration.json exists, the calibration is done and is not rerun")
    if json_path.exists() or npz_path.exists():
        raise CalibrationError(f"{json_path.name} or its data file already exists, nothing is overwritten")
    for other in sorted(out.glob("shard-*-of-*.json")):
        if SHARD_RE.fullmatch(other.name) is None:
            continue
        record = _read_json(other)
        for key in ("mode", "of", "designHash", "commit", "seed", "panelsTotal", "draws"):
            if record.get(key) != meta[key]:
                raise CalibrationError(f"{other.name} has another {key}, this directory belongs to another run")


def write_shard(
    out: Path,
    meta: dict[str, Any],
    panels: Sequence[int],
    p_boot: np.ndarray,
    p_sign: np.ndarray,
    stat: np.ndarray,
    floor_share: np.ndarray,
) -> Path:
    """Write the data file, then the JSON that names it (the JSON is the marker of a complete shard)."""
    json_path, npz_path = shard_paths(out, meta["shard"], meta["of"])
    shape = (N_COMBOS, len(panels), N_SETTINGS)
    for name, arr in (("p_boot", p_boot), ("p_sign", p_sign), ("stat", stat), ("floor_share", floor_share)):
        if arr.shape != shape:
            raise ValueError(f"{name} must have shape {shape}")
    tmp = npz_path.with_name(f".{npz_path.name}.tmp")
    with open(tmp, "wb") as handle:
        np.savez(
            handle,
            panels=np.asarray(panels, dtype=np.int64),
            p_boot=p_boot.astype(np.float64),
            p_sign=p_sign.astype(np.float64),
            stat=stat.astype(np.float32),
            floor_share=floor_share.astype(np.float32),
        )
        handle.flush()
        os.fsync(handle.fileno())
    sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
    _publish(tmp, npz_path)
    record = {**meta, "panels": [int(p) for p in panels], "npzSha256": sha, "settings": N_SETTINGS}
    _write_bytes_atomic(json_path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    return json_path


def _run_shard(
    out: Path,
    mode: str,
    seed: int,
    total: int,
    draws: int,
    index: int,
    count: int,
    revision_file: str | os.PathLike[str],
) -> Path:
    commit = read_commit(revision_file)
    meta = _meta(mode, seed, index, count, total, draws, commit)
    out.mkdir(parents=True, exist_ok=True)
    check_directory(out, meta)
    panels = expected_panels(index, count, total)
    shape = (N_COMBOS, len(panels), N_SETTINGS)
    p_boot, p_sign = np.full(shape, np.nan), np.full(shape, np.nan)
    stat, floor_share = np.full(shape, np.nan), np.full(shape, np.nan)
    for a, p in enumerate(panels):
        for k, s in combos():
            c = combo_index(k, s)
            p_boot[c, a], p_sign[c, a], stat[c, a], floor_share[c, a] = compute_combo(
                seed, k, s, p, draws, registered=mode == "registered"
            )
    return write_shard(out, meta, panels, p_boot, p_sign, stat, floor_share)


def run_registered(
    out: str | os.PathLike[str],
    shard_index: int,
    shard_count: int,
    *,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The registered mode: the fixed seed, 2,000 panels per kind and shape, 500 draws. No seed, no panel option."""
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(
        Path(out),
        "registered",
        CALIBRATION_SEED,
        REGISTERED_PANELS,
        REGISTERED_DRAWS,
        shard_index,
        shard_count,
        revision_file,
    )


def run_trial(
    out: str | os.PathLike[str],
    seed: int,
    panels: int,
    shard_index: int = 0,
    shard_count: int = 1,
    *,
    draws: int = REGISTERED_DRAWS,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
) -> Path:
    """The trial mode, for tests and trials: any seed but the registered one."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("the registered seed is not a trial seed")
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    return _run_shard(Path(out), "trial", seed, panels, draws, shard_index, shard_count, revision_file)


# 5. Merge


def load_shards(out: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Read every shard of one run, check them against each other, and return (record, arrays by name).

    The arrays have shape (combo, panel, setting) with the panels in ascending order of panel index.
    """
    records: dict[int, dict[str, Any]] = {}
    count = None
    for path in sorted(out.glob("shard-*-of-*.json")):
        match = SHARD_RE.fullmatch(path.name)
        if match is None:
            continue
        index, of = int(match.group(1)), int(match.group(2))
        record = _read_json(path)
        if record.get("shard") != index or record.get("of") != of:
            raise CalibrationError(f"{path.name} names another shard than its file")
        if count is None:
            count = of
        if of != count:
            raise CalibrationError("the shards in the directory have different n")
        records[index] = record
    if count is None:
        raise CalibrationError("no shard in the directory")
    missing = [i for i in range(count) if i not in records]
    if missing:
        raise CalibrationError(f"missing shards {missing} of {count}")
    first = records[0]
    for index, record in records.items():
        for key in ("format", "mode", "seed", "panelsTotal", "draws", "designHash", "commit"):
            if record.get(key) != first.get(key):
                raise CalibrationError(f"shard {index} differs from shard 0 in {key}")
    mode, seed, total, draws = first["mode"], first["seed"], first["panelsTotal"], first["draws"]
    if mode not in ("registered", "trial"):
        raise CalibrationError("unknown mode")
    if first["designHash"] != design_hash(draws):
        raise CalibrationError("the design hash of the shards is not the design of this code")
    if mode == "registered" and (seed != CALIBRATION_SEED or total != REGISTERED_PANELS or draws != REGISTERED_DRAWS):
        raise CalibrationError("registered shards must carry the registered seed, panels and draws")
    if mode == "trial" and seed == CALIBRATION_SEED:
        raise CalibrationError("trial shards must not carry the registered seed")
    parts: dict[str, list[np.ndarray]] = {"p_boot": [], "p_sign": [], "stat": [], "floor_share": []}
    panels: list[np.ndarray] = []
    for index in range(count):
        record = records[index]
        _, npz_path = shard_paths(out, index, count)
        try:
            raw = npz_path.read_bytes()
        except OSError as exc:
            raise CalibrationError(f"cannot read {npz_path.name}") from exc
        if hashlib.sha256(raw).hexdigest() != record.get("npzSha256"):
            raise CalibrationError(f"{npz_path.name} does not match its record")
        with np.load(npz_path) as data:
            shard_panels = np.asarray(data["panels"], dtype=np.int64)
            arrays = {name: np.asarray(data[name]) for name in parts}
        want = expected_panels(index, count, total)
        if shard_panels.tolist() != want or record.get("panels") != want:
            raise CalibrationError(f"shard {index} does not hold exactly its panels")
        for name, arr in arrays.items():
            if arr.shape != (N_COMBOS, len(want), N_SETTINGS):
                raise CalibrationError(f"{name} of shard {index} has the wrong shape")
            parts[name].append(arr)
        panels.append(shard_panels)
    every = np.concatenate(panels)
    if len(np.unique(every)) != len(every) or sorted(every.tolist()) != list(range(total)):
        raise CalibrationError("every panel index must be present exactly once")
    order = np.argsort(every, kind="stable")
    merged = {name: np.concatenate(chunks, axis=1)[:, order, :] for name, chunks in parts.items()}
    return first, merged


def _num(x: float) -> float | None:
    return None if not math.isfinite(x) else float(x)


def build_result(record: dict[str, Any], arrays: dict[str, np.ndarray]) -> dict[str, Any]:
    """The content of `calibration.json` from the shard record and the merged arrays."""
    mode, draws = record["mode"], record["draws"]
    summary = summarize(arrays["p_boot"], arrays["p_sign"], arrays["stat"], arrays["floor_share"])
    combo_rows = []
    pooled = []
    for c, (k, s) in enumerate(combos()):
        shape_name = synth.SHAPES[s]
        settings_rows = []
        for j, setting in enumerate(SETTINGS):
            row: dict[str, Any] = {
                "id": setting.setting_id,
                "noFigure": int(summary["noFigure"][c, j]),
                "counts": {
                    NULL_NAMES[null]: {f"{level}": int(summary["counts"][null][level][c, j]) for level in LEVELS}
                    for null in NULLS
                },
                "statMean": _num(summary["statMean"][c, j]),
                "statSd": _num(summary["statSd"][c, j]),
                "floorShareMean": _num(summary["floorShare"][c, j]),
            }
            if shape_name == "sealed":
                row["bothNullsAt0.01"] = int(summary["bothAt001"][c, j])
            settings_rows.append(row)
        combo_rows.append({"kind": synth.KINDS[k], "shape": shape_name, "settings": settings_rows})
        for null in NULLS:
            pooled.append(
                {
                    "kind": synth.KINDS[k],
                    "shape": shape_name,
                    "null": NULL_NAMES[null],
                    **{f"count{level}": int(summary["counts"][null][level][c].sum()) for level in LEVELS},
                    "panelSettings": int(summary["panels"] * N_SETTINGS),
                    "panelSettingsWithFigure": int(summary["panels"] * N_SETTINGS - summary["noFigure"][c].sum()),
                }
            )
    result: dict[str, Any] = {
        "banner": BANNER if mode == "registered" else f"{BANNER}. {TRIAL_BANNER}",
        "mode": mode,
        "design": design(draws),
        "designHash": record["designHash"],
        "commit": record["commit"],
        "seed": record["seed"],
        "panels": record["panelsTotal"],
        "draws": draws,
        "checks": N_CHECKS,
        "lines": {f"{level}": LINES[level] for level in LEVELS} | {"noFigure": NO_FIGURE_LINE},
        "pooled": pooled,
        "combos": combo_rows,
    }
    if mode == "registered":
        failed = failed_checks(summary)
        result["failedChecks"] = failed
        result["verdict"] = "PASS" if not failed else "FAIL"
    else:
        result["verdict"] = "trial"
    return result


def _fmt(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def render_markdown(result: dict[str, Any]) -> str:
    """The tables and the verdict in plain words."""
    trial = result["mode"] == "trial"
    lines = [f"# {BANNER}", ""]
    if trial:
        lines += [
            f"{TRIAL_BANNER}. The counts below come from {result['panels']} panels and are tested against no line.",
            "",
        ]
    lines += [
        f"Commit: {result['commit']}",
        "",
        f"Design hash: {result['designHash']}",
        "",
        f"Seed: {result['seed']}. Panels per kind and shape: {result['panels']}. Draws per null: {result['draws']}.",
        "",
    ]
    if trial:
        lines += ["Verdict: none, this is a trial.", ""]
    else:
        failed = result["failedChecks"]
        if not failed:
            lines += [f"Verdict: PASS. All {result['checks']:,} checks keep their lines.", ""]
        else:
            lines += [f"Verdict: FAIL. {len(failed)} of {result['checks']:,} checks fail their lines.", ""]
            lines += ["| Kind | Shape | Setting | Null | Level | Count | Line | noFigure | Reason |"]
            lines += ["| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- |"]
            for f in failed:
                lines.append(
                    f"| {f['kind']} | {f['shape']} | {f['setting']} | {f['null']} | {f['level']} "
                    f"| {f['count']} | {f['line']} | {f['noFigure']} | {', '.join(f['reasons'])} |"
                )
            lines.append("")
    lines += [
        "## Pooled over settings",
        "",
        "Counts of panels with p at most the level, summed over the 94 settings.",
        "",
        "| Kind | Shape | Null | At 0.01 | At 0.05 | Panel-settings with a figure | Panel-settings |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
    ]
    for row in result["pooled"]:
        lines.append(
            f"| {row['kind']} | {row['shape']} | {row['null']} | {row['count0.01']} | {row['count0.05']} "
            f"| {row['panelSettingsWithFigure']} | {row['panelSettings']} |"
        )
    lines.append("")
    for combo in result["combos"]:
        sealed = combo["shape"] == "sealed"
        lines += [
            f"## {combo['kind']}, {combo['shape']}",
            "",
            "Counts of panels per null and level, panels without a figure, mean and standard deviation of the observed "
            "statistic over panels with a figure, mean share of held coin-days under the 250-day floor"
            + (", and panels in which both nulls give p at most 0.01." if sealed else "."),
            "",
        ]
        head = (
            "| Setting | noFigure | Bootstrap 0.01 | Bootstrap 0.05 | Sign 0.01 | Sign 0.05 "
            "| Stat mean | Stat sd | Floor share |"
        )
        align = "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
        if sealed:
            head += " Both at 0.01 |"
            align += " ---: |"
        lines += [head, align]
        for row in combo["settings"]:
            boot = row["counts"][NULL_NAMES["bootstrap"]]
            sign = row["counts"][NULL_NAMES["sign"]]
            text = (
                f"| {row['id']} | {row['noFigure']} | {boot['0.01']} | {boot['0.05']} "
                f"| {sign['0.01']} | {sign['0.05']} "
                f"| {_fmt(row['statMean'])} | {_fmt(row['statSd'])} | {_fmt(row['floorShareMean'])} |"
            )
            if sealed:
                text += f" {row['bothNullsAt0.01']} |"
            lines.append(text)
        lines.append("")
    return "\n".join(lines)


def merge(out: str | os.PathLike[str]) -> dict[str, Any]:
    """Merge the shards of a directory into `calibration.json` and `calibration.md`. Refuses to overwrite."""
    out_dir = Path(out)
    json_path, md_path = out_dir / "calibration.json", out_dir / "calibration.md"
    if json_path.exists() or md_path.exists():
        raise CalibrationError("calibration.json or calibration.md exists, nothing is overwritten")
    record, arrays = load_shards(out_dir)
    result = build_result(record, arrays)
    _write_bytes_atomic(md_path, render_markdown(result).encode("utf-8"))
    _write_bytes_atomic(json_path, (json.dumps(result, indent=2, allow_nan=False) + "\n").encode("utf-8"))
    return result


# 6. Timing


def timing_lines(panels: int) -> list[str]:
    """Run `panels` panels of each kind and shape on the timing seed stream and describe the seconds only."""
    if panels < 1:
        raise CalibrationError("--panels must be positive")
    lines = [f"timing, panels per kind and shape: {panels}"]
    total_hours = 0.0
    for k, s in combos():
        began = time.perf_counter()
        for p in range(panels):
            compute_combo(TIMING_SEED, k, s, p, REGISTERED_DRAWS)
        per_panel = (time.perf_counter() - began) / panels
        total_hours += per_panel * REGISTERED_PANELS / 3600.0
        lines.append(f"{synth.KINDS[k]} {synth.SHAPES[s]}: {per_panel:.2f} s per panel")
    lines.append(f"projected core-hours of the registered design: {total_hours:.1f}")
    return lines


# 7. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_x1")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="compute the panels of one shard")
    run.add_argument("--mode", choices=("registered", "trial"), required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--shard", default=None, help="<i>/<n>, required in the registered mode")
    run.add_argument("--seed", type=int, default=None, help="trial mode only")
    run.add_argument("--panels", type=int, default=None, help="trial mode only")
    run.add_argument("--draws", type=int, default=None, help="trial mode only")
    run.add_argument("--revision-file", default=None, help="trial mode only")
    merge_parser = sub.add_parser("merge", help="merge the shards of a directory")
    merge_parser.add_argument("--out", required=True)
    timing = sub.add_parser("timing", help="print seconds per panel, no count")
    timing.add_argument("--panels", type=int, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            if args.mode == "registered":
                extras = [n for n in ("seed", "panels", "draws", "revision_file") if getattr(args, n) is not None]
                if extras:
                    raise CalibrationError(
                        "the registered mode has no "
                        + ", no ".join(f"--{n.replace('_', '-')}" for n in extras)
                        + " option"
                    )
                if args.shard is None:
                    raise CalibrationError("--shard <i>/<n> is required in the registered mode")
                index, count = parse_shard_spec(args.shard)
                path = run_registered(args.out, index, count)
            else:
                if args.seed is None or args.panels is None:
                    raise CalibrationError("the trial mode needs --seed and --panels")
                index, count = parse_shard_spec(args.shard) if args.shard else (0, 1)
                path = run_trial(
                    args.out,
                    args.seed,
                    args.panels,
                    index,
                    count,
                    draws=args.draws if args.draws is not None else REGISTERED_DRAWS,
                    revision_file=args.revision_file if args.revision_file is not None else REVISION_FILE,
                )
            print(f"shard written: {path}")
        elif args.command == "merge":
            result = merge(args.out)
            print(f"merged: {Path(args.out) / 'calibration.json'} (verdict {result['verdict']})")
        else:
            for line in timing_lines(args.panels):
                print(line)
    except (CalibrationError, RunnerError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`. The module imported elsewhere is the same code, so call the entry point here.
    raise SystemExit(main())
