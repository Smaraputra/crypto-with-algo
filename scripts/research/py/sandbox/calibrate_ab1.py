"""The calibration of the two nulls of study AB1: the design, its hash, the per-panel compute, the shards, the merge,
the checks with their report, the timing run and the CI smoke command. SANDBOX, calibration on synthetic data, no
market data read, nothing charged.

The specification is "Calibration before the run" of `briefs/AB1-absorption-and-retest-draft4.md` and build brief 37h
(draft 2). It is T1's command (`calibrate_t1.py`, ported by copy) with four kinds instead of three, AB1's cells, the
profiles of `ab1_synth` carried through the surrogates, the study `studies.ab1_absorption_retest`, the fixed divisors
192 and 384, and one more rule: a cell with too many panels that make no trade fails. `compute` and `merge` make and
merge the per-panel records and decide nothing about the checks. `check` reads what `merge` writes.

One panel is the 1h panel of `t1_synth.make_panel` (ten coins, 1,500 days, the bars law of `BARS_KIND`) whose
`takerBuyVolume` is replaced by the 48-bucket profiles of `ab1_synth.draw_profiles_1h`, with the 4h and 1d panels built
from it (`t1_synth.panels_for`, `ab1_synth.coarse_profiles`) and a not flow-usable flag drawn per timeframe. For each
timeframe of the part, the cells of the part (delay 0, size `f`, no funding, the study's own cost of a side per coin)
are scored by the study's `score_real` on the real panel and its profiles, then on 100 block-shuffle draws and 100 sign
draws that every cell of the panel shares, each draw carrying the profile of the real bar it was rebuilt from. The
record of a panel, kind and timeframe holds, per cell, the real figure, the figures of both nulls' draws, the real
trade count and the mean trade count over each null's draws, and per coin the mean share of blocks the block shuffle
skipped.

The engine gives a line with no trade a figure of 0.0 (a flat bar counts as zero, as the study's draws do), so a cell
always has a figure. The specification's no-figure clauses are dropped, as T1's are, and the trade counts are kept so
that part 3 can check and print the panels with no trade.

Kinds, by the code of the seed streams: 0 is kind (i), zero mean and the plain flow law, 1 is kind (ii), a drift of 0.1%
a day and the plain law, 2 is kind (iii), asymmetric volatility and the persistent law, printed only, and 3 is kind
(iv), zero mean and the persistent law, on the flow cells only. In names, `kind3` means kind (iii), the printed-only
kind of code 2, as in T1's file, and kind (iv) is always called by its code.

Seed streams: the bars of a panel are `default_rng([seed, kind code, panel, 0])`, the 1h profiles `[seed, kind code,
panel, 1]` and the flags of a timeframe `[seed, kind code, panel, 2, timeframe code]` (`ab1_synth.bars_rng`,
`profile_rng`, `flag_rng`), and a draw is `default_rng([seed, kind code, timeframe code, panel, null code, draw])`, the
null code 0 for the block shuffle and 1 for the sign flip, the timeframe codes those of the study (1h 0, 4h 1, 1d 2).
Every stream of a call is built from the one seed the call was given. Panel `k` of a kind uses the generator setting
`1` (half-life 240 bars) when `k` is even and `2` (120 bars) when it is odd.

Files of a run, in one folder, with the prefix `notregistered-` on every name when the seed is not the registered one:

- `shard-<i>-of-<n>-k<kind>-<timeframe>.npz`, one per kind with panels and timeframe of the part, written first
- `shard-<i>-of-<n>.json`, the provenance, written last, the marker of a complete shard
- after `merge`: `merged.npz`, `merged.json` and `SHA256SUMS`, which `merge` writes last

Subcommands: `design` (prints the design hash and the design, computes nothing), `compute` (one shard), `merge`,
`check` (the lines and the report of one merged part), `timing` (seconds, memory and projections only, writes nothing),
`smoke` (the machinery on two panels per kind, not a calibration) and `lines` (the lines at 1,000, 600 and 300 panels).
The registered mode, the fixed seed, runs only with the exact `--commit` and `--design-hash` that the server lead
supplies and refuses to start otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import resource
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from r4 import stats as r4_stats
from sandbox import (
    ab1_declaration,
    ab1_profile,
    ab1_signals,
    ab1_synth,
    calibrate_t1_lines,
    surrogates,
    t1_synth,
)
from sandbox import calibrate_t1 as t1cal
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
from sandbox.studies import ab1_absorption_retest as study
from sandbox.synth import canonical_json

# The three seeds of this command are the declaration's own. The module writes no seed number and does no arithmetic
# on a seed: `_check_own_seeds` below checks them at import.
CALIBRATION_SEED = ab1_declaration.CALIBRATION_SEED
REGISTERED_DRAWS = 100
PANEL_DAYS = 1_500
FORMAT = 1
BANNER = "SANDBOX, calibration on synthetic data, no market data read, nothing charged"
NOT_REGISTERED = "NOT REGISTERED"
FILE_PREFIX = "notregistered-"
# The kind codes of the seed streams, for kinds (i) to (iv).
KINDS = (0, 1, 2, 3)
# The kind that `t1_synth.make_panel` is given for each kind code: kind (iv) has the bars law of kind (i).
BARS_KIND = {0: 0, 1: 1, 2: 2, 3: 0}
# The `law` of `ab1_synth.draw_profiles_1h` for each kind code.
FLOW_LAW = {0: "plain", 1: "plain", 2: "persistent", 3: "persistent"}
NULL_CODES = {"block": 0, "sign": 1}
NULLS = tuple(NULL_CODES)
# The order of the timeframes inside a part, and the codes of the seed streams (the study's, copied by name).
TIMEFRAME_ORDER = ("1d", "4h", "1h")
SIZE = "f"
DELAY = 0
# The kind code that runs the flow cells only.
FLOW_KIND = 3

# The 16 cells of the specification's table, entry then exit, in the order of the table.
CELLS_16: tuple[tuple[str, str], ...] = (
    ("fp20", "t10"),
    ("fp20", "tr2"),
    ("fp55", "s2tp4"),
    ("fp55", "s2t40"),
    ("abs20", "t10"),
    ("abs20", "s2tp4"),
    ("abs55", "tr2"),
    ("abs55", "s2t40"),
    ("exh20", "tr2"),
    ("exh20", "s2t40"),
    ("exh55", "t10"),
    ("exh55", "s2tp4"),
    ("rt20", "s2tp4"),
    ("rt20", "s2t40"),
    ("rt55", "t10"),
    ("rt55", "tr2"),
)
# The 8-cell subset the specification names for the 1h part if 16 cells do not fit: every entry once, every exit twice.
CELLS_8: tuple[tuple[str, str], ...] = (
    ("fp20", "t10"),
    ("fp55", "s2t40"),
    ("abs20", "s2tp4"),
    ("abs55", "tr2"),
    ("exh20", "s2t40"),
    ("exh55", "t10"),
    ("rt20", "s2tp4"),
    ("rt55", "tr2"),
)
# The two cells of the smoke run, in the order of the table: one price cell and one flow cell (so that kind 3 has one).
SMOKE_CELLS: tuple[tuple[str, str], ...] = (("fp20", "t10"), ("abs20", "s2tp4"))
CELL_SETS = {"16": CELLS_16, "8": CELLS_8}


def is_flow(entry: str) -> bool:
    """True for the entries that read the flow inside the bar: the ids that start with `abs` or `exh`."""
    return entry.startswith(("abs", "exh"))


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
    panels: tuple[int, int, int, int]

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
        if self.panels[FLOW_KIND] > 0 and not self.pairs_of(FLOW_KIND):
            raise CalibrationError("the cell set has no flow cell, so it cannot carry panels of kind 3")

    def pairs_of(self, kind: int) -> tuple[tuple[str, str], ...]:
        """The (entry, exit) pairs of one kind: every pair of the cell set for kinds 0, 1 and 2, and only the flow pairs
        (`abs` and `exh` entries), in table order, for kind 3."""
        pairs = CELL_SETS[self.cell_set]
        if kind == FLOW_KIND:
            return tuple(pair for pair in pairs if is_flow(pair[0]))
        return pairs

    def cells(self, timeframe: str, kind: int) -> tuple[ab1_declaration.Cell, ...]:
        """The cells of the part on one timeframe for one kind, delay 0, in the order of the table."""
        return tuple(
            ab1_declaration.Cell(entry, exit_id, timeframe, SIZE, DELAY) for entry, exit_id in self.pairs_of(kind)
        )

    def cell_ids(self, timeframe: str, kind: int) -> tuple[str, ...]:
        return tuple(ab1_declaration.cell_id(cell) for cell in self.cells(timeframe, kind))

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


def parse_kind_panels(text: str) -> tuple[int, int, int, int]:
    """`1000,1000,300,1000` to the panels of kinds 0, 1, 2 and 3."""
    items = text.split(",")
    if len(items) != len(KINDS) or any(re.fullmatch(r"0|[1-9][0-9]*", item) is None for item in items):
        raise CalibrationError(f"--kind-panels must read {len(KINDS)} non-negative integers, kind 0 first")
    return (int(items[0]), int(items[1]), int(items[2]), int(items[3]))


def cell_ids_by_kind(part: Part, kinds: Sequence[int]) -> dict[str, dict[str, list[str]]]:
    """The cell ids of the given kinds of a part: `{kind as a decimal string: {timeframe: [cell ids]}}`."""
    return {str(kind): {tf: list(part.cell_ids(tf, kind)) for tf in part.timeframes} for kind in kinds}


def setting_of(panel: int) -> int:
    """The generator setting of panel `k` of a kind: 1 (half-life 240 bars) when `k` is even, 2 (120 bars) when odd.

    # CHOICE: the specification has two settings and counts 144 checks that do not multiply by settings, so the checks
    # pool the two settings and each has half the panels. Part 3 prints the offset means per setting, with no line.
    """
    return 1 if panel % 2 == 0 else 2


def _flow_synth_source_sha256() -> str:
    return hashlib.sha256(Path(ab1_synth.__file__).read_bytes()).hexdigest()


def _flow_synth_constants() -> dict[str, Any]:
    """Every constant of `ab1_synth` that enters a draw, read at the time of the call, each under its own name."""
    return {
        "k": ab1_synth.K,
        "laws": list(ab1_synth.LAWS),
        "dirichletTotal": ab1_synth.DIRICHLET_TOTAL,
        "shareNoiseSd": ab1_synth.SHARE_NOISE_SD,
        "plainC": ab1_synth.PLAIN_C,
        "plainTau": ab1_synth.PLAIN_TAU,
        "zWeight": ab1_synth.Z_WEIGHT,
        "vWeight": ab1_synth.V_WEIGHT,
        "tauBase": ab1_synth.TAU_BASE,
        "tauLogScale": ab1_synth.TAU_LOG_SCALE,
        "tauCap": ab1_synth.TAU_CAP,
        "regimeHalfLifeBars": ab1_synth.REGIME_HALF_LIFE_BARS,
        "rangeLookbackBars": ab1_synth.RANGE_LOOKBACK_BARS,
        "unusableShare": ab1_synth.UNUSABLE_SHARE,
        "streamBars": ab1_synth.STREAM_BARS,
        "streamProfiles": ab1_synth.STREAM_PROFILES,
        "streamFlags": ab1_synth.STREAM_FLAGS,
        "flaggedReason": ab1_synth.FLAGGED_REASON,
        "hourMs": ab1_synth.HOUR_MS,
    }


def _signal_constants() -> dict[str, Any]:
    """The constants of the signals and the profile that the calibration reads, at the time of the call."""
    return {
        "lookbacks": list(ab1_signals.LOOKBACKS),
        "referenceMin": ab1_signals.M_REFERENCE,
        "retestWindow": ab1_signals.RETEST_WINDOW,
        "buckets": ab1_profile.K,
    }


def _line_constants() -> dict[str, Any]:
    """The constants of the lines of part 3: the fixed divisors of this module and the rest from `calibrate_t1_lines`,
    at the time of the call."""
    return {
        "tailChecks": TAIL_CHECKS,
        "offsetChecks": OFFSET_CHECKS,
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
    # CHOICE: T1's key "panel" (`default_rng([seed, kind code, panel])`) is not kept: AB1's panel bars come from the
    # "bars" stream below, and a design that named the T1 stream would state a stream this command never uses.
    return {
        "study": "ab1-calibration",
        "format": FORMAT,
        "seed": seed,
        "draws": draws,
        "part": part.as_mapping(),
        "partCellIds": cell_ids_by_kind(part, KINDS),
        "cellTable16": [list(pair) for pair in CELLS_16],
        "cellTable8": [list(pair) for pair in CELLS_8],
        "size": SIZE,
        "delay": DELAY,
        "kinds": list(KINDS),
        "barsKind": {str(kind): BARS_KIND[kind] for kind in KINDS},
        "flowLaw": {str(kind): FLOW_LAW[kind] for kind in KINDS},
        "nullCodes": dict(NULL_CODES),
        "streams": {
            "draw": "default_rng([seed, kind code, timeframe code, panel, null code, draw])",
            "bars": "default_rng([seed, kind code, panel, 0])",
            "profiles": "default_rng([seed, kind code, panel, 1])",
            "flags": "default_rng([seed, kind code, panel, 2, timeframe code])",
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
        "noTradeFailPercent": NO_TRADE_FAIL_PERCENT,
        "synth": t1cal._synth_constants(),
        "synthSourceSha256": t1cal._synth_source_sha256(),
        "flowSynth": _flow_synth_constants(),
        "flowSynthSourceSha256": _flow_synth_source_sha256(),
        "signal": _signal_constants(),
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


def build_panel(
    seed: int, kind: int, panel: int, days: int, timeframes: Sequence[str]
) -> tuple[dict[str, dict[str, pd.DataFrame]], dict[str, dict[str, ab1_profile.Profiles]]]:
    """The bars and the profiles of one panel on the given timeframes, from the one `seed`: `({timeframe: {coin: bars}},
    {timeframe: {coin: profiles}})`, the coins in the order of `t1_synth.SIGNAL_COINS`.

    The 1h bars are `t1_synth.make_panel` on `ab1_synth.bars_rng(seed, kind, panel)` with the bars kind and the setting
    of the panel. `ab1_synth.draw_profiles_1h` on `profile_rng(seed, kind, panel)` and the law of the kind returns a new
    1h panel, whose `takerBuyVolume` it replaced, and the 48 buckets. The 4h and 1d panels are `t1_synth.panels_for`
    of that returned panel and their profiles `ab1_synth.coarse_profiles` of its frames and buckets. The not
    flow-usable flags of every timeframe, 1h included, come from `flag_rng(seed, kind, panel, timeframe code)`, column
    j for coin j, and `ab1_synth.as_profiles` makes the profiles of a coin and a timeframe.
    """
    panel_1h = t1_synth.make_panel(
        ab1_synth.bars_rng(seed, kind, panel),
        BARS_KIND[kind],
        setting_of(panel),
        days=days,
        coins=len(t1_synth.SIGNAL_COINS),
    )
    frames_1h, buckets = ab1_synth.draw_profiles_1h(ab1_synth.profile_rng(seed, kind, panel), panel_1h, FLOW_LAW[kind])
    by_timeframe = t1_synth.panels_for(frames_1h)
    bars = {timeframe: by_timeframe[timeframe] for timeframe in timeframes}
    profiles: dict[str, dict[str, ab1_profile.Profiles]] = {}
    for timeframe in timeframes:
        n_bars = len(bars[timeframe][t1_synth.SIGNAL_COINS[0]])
        flags = ab1_synth.draw_flags(
            ab1_synth.flag_rng(seed, kind, panel, study.TIMEFRAME_CODES[timeframe]), n_bars, len(t1_synth.SIGNAL_COINS)
        )
        by_coin: dict[str, ab1_profile.Profiles] = {}
        for j, symbol in enumerate(t1_synth.SIGNAL_COINS):
            volume, taker = buckets[symbol]
            if timeframe != "1h":
                volume, taker = ab1_synth.coarse_profiles(
                    frames_1h[symbol], volume, taker, bars[timeframe][symbol], INTERVAL_MS[timeframe]
                )
            by_coin[symbol] = ab1_synth.as_profiles(volume, taker, flags[:, j])
        profiles[timeframe] = by_coin
    return bars, profiles


def draw_frames(
    bars: Mapping[str, Any],
    profiles: Mapping[str, ab1_profile.Profiles],
    timeframe: str,
    null: str,
    rng: np.random.Generator,
) -> tuple[dict[str, Any], dict[str, ab1_profile.Profiles], dict[str, float]]:
    """The surrogate bars of one draw, the profile each surrogate bar carries, and the share of blocks each coin skipped
    (empty for a sign draw). The frames and the profiles come back in the order of `bars`.

    # CHOICE: a copy of the body of `studies.ab1_absorption_retest.surrogate_frames`, which builds its own stream from
    # `draw_stream` and so cannot take the calibration's stream. The same two surrogate functions with `with_source`
    # on, the same block lengths and the default `from_idx`, and `study.carry_profiles` per coin. A test ties the copy
    # to the study's function on the study's own stream.
    """
    step = INTERVAL_MS[timeframe]
    if null == "block":
        frames, usage, sources = surrogates.joint_surrogates(
            dict(bars), step, surrogates.BLOCK_BARS[timeframe], rng, with_source=True
        )
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
    elif null == "sign":
        frames, sources = surrogates.joint_sign_surrogates(dict(bars), step, rng, with_source=True)
        skipped = {}
    else:
        raise ValueError(f"unknown null {null!r}")
    order = list(bars)
    carried = {symbol: study.carry_profiles(profiles[symbol], sources[symbol]) for symbol in order}
    return {symbol: frames[symbol] for symbol in order}, carried, skipped


def draw_rng(seed: int, kind: int, timeframe: str, panel: int, null: str, draw: int) -> np.random.Generator:
    """The stream of one draw: `default_rng([seed, kind code, timeframe code, panel, null code, draw])`."""
    return np.random.default_rng([seed, kind, study.TIMEFRAME_CODES[timeframe], panel, NULL_CODES[null], draw])


def _score(
    bars: Mapping[str, Any],
    profiles: Mapping[str, ab1_profile.Profiles],
    timeframe: str,
    cells: Sequence[ab1_declaration.Cell],
) -> tuple[np.ndarray, np.ndarray]:
    """The figures and the trade counts of `cells` on `bars` and their `profiles`, by the study's `score_real`, no
    funding, no baseline."""
    costs = {symbol: study.cost_of(symbol) for symbol in bars}
    scored = study.score_real(bars, timeframe, costs, None, profiles_by_symbol=profiles, lines=cells, baseline=False)
    figures = np.empty(len(cells), dtype=np.float64)
    trades = np.empty(len(cells), dtype=np.int64)
    for j, cell in enumerate(cells):
        result = scored[ab1_declaration.cell_id(cell)]
        if not math.isfinite(result.figure):
            raise CalibrationError(f"{ab1_declaration.cell_id(cell)} gave a figure that is not finite")
        figures[j] = float(result.figure)
        count = result.extras["trades"]
        if count is None or count != int(count) or count < 0:
            raise CalibrationError(f"{ab1_declaration.cell_id(cell)} gave no trade count")
        trades[j] = int(count)
    return figures, trades


def compute_panel(
    design_: Mapping[str, Any], kind: int, panel: int, *, registered: bool = False
) -> dict[str, PanelRecord]:
    """The records of one panel of a kind, by timeframe of the part.

    The bars and profiles of the panel come from `build_panel`. For each timeframe the cells of the kind are scored on
    the real panel, then on `draws` block-shuffle draws and `draws` sign draws, each draw re-scored through the study's
    `score_real` on the surrogate bars and the profiles they carry (the draws rebuild the bars, and the entries, the
    ranks, `u` and the exits are re-run on them, as the study's `surrogate_draw` does). The registered seed is accepted
    only with `registered=True`, which the registered mode of the command sets, and the refusal comes before any draw.
    """
    seed, draws = int(design_["seed"]), int(design_["draws"])
    if seed == CALIBRATION_SEED and not registered:
        raise CalibrationError("the registered seed is used by the registered mode only")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if isinstance(panel, bool) or not isinstance(panel, int) or panel < 0:
        raise ValueError("panel must be a non-negative integer")
    part = Part.from_mapping(design_["part"])
    days = int(design_["panelDays"])
    bars_by_timeframe, profiles_by_timeframe = build_panel(seed, kind, panel, days, part.timeframes)
    out: dict[str, PanelRecord] = {}
    for timeframe in part.timeframes:
        bars = bars_by_timeframe[timeframe]
        profiles = profiles_by_timeframe[timeframe]
        cells = part.cells(timeframe, kind)
        real, real_trades = _score(bars, profiles, timeframe, cells)
        figures = {null: np.empty((len(cells), draws), dtype=np.float64) for null in NULLS}
        counts = {null: np.empty((len(cells), draws), dtype=np.int64) for null in NULLS}
        skipped = np.zeros((draws, len(t1_synth.SIGNAL_COINS)), dtype=np.float64)
        for null in NULLS:
            for draw in range(draws):
                rng = draw_rng(seed, kind, timeframe, panel, null, draw)
                frames, carried, share = draw_frames(bars, profiles, timeframe, null, rng)
                figures[null][:, draw], counts[null][:, draw] = _score(frames, carried, timeframe, cells)
                if null == "block":
                    skipped[draw] = [share[symbol] for symbol in t1_synth.SIGNAL_COINS]
        out[timeframe] = PanelRecord(
            cell_ids=part.cell_ids(timeframe, kind),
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
            arrays = _stack(collected.get((kind, timeframe), []), panels_of[kind], len(part.pairs_of(kind)), draws)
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
    """The registered mode: the fixed seed and 100 draws, only with the exact commit and design hash, and only for a
    part that `check` can judge (kinds 0, 1 and 3 present). The part is refused here, before any draw, because a
    registered shard of a part that `check` refuses would spend the seed on a result nothing can read (review of
    2026-12-13, finding 1)."""
    require_level_kinds(part)
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    named = check_registered_arguments(part, commit, design_hash_, revision_file)
    return _run_shard(Path(out), True, CALIBRATION_SEED, part, REGISTERED_DRAWS, shard_index, shard_count, named)


def check_trial_seed(seed: int) -> None:
    """Refuse a trial seed that is the registered seed, another seed of AB1 or a seed reserved by another study
    (`ab1_declaration.refuse_reserved`, review of 2026-12-13, finding 2). Nobody computes on a registered or reserved
    seed outside its own run. The timing and the smoke run do not come here: they have their own seeds and entries."""
    if seed == CALIBRATION_SEED:
        raise CalibrationError("the registered seed is not a trial seed")
    try:
        ab1_declaration.refuse_reserved(seed)
    except ValueError as exc:
        raise CalibrationError(f"not a trial seed: {exc}") from exc


def _run_unregistered(
    part: Part,
    out: str | os.PathLike[str],
    seed: int,
    shard_index: int,
    shard_count: int,
    draws: int,
    revision_file: str | os.PathLike[str] | None,
) -> Path:
    if shard_count < 1 or not 0 <= shard_index < shard_count:
        raise CalibrationError("--shard needs 0 <= i < n")
    commit = read_commit(REVISION_FILE if revision_file is None else revision_file)
    return _run_shard(Path(out), False, seed, part, draws, shard_index, shard_count, commit)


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
    """A run with another seed: marked NOT REGISTERED in its provenance and its file names. The seed must pass
    `check_trial_seed`, and the refusal comes before any file or draw."""
    check_trial_seed(seed)
    return _run_unregistered(part, out, seed, shard_index, shard_count, draws, revision_file)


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
                _check_arrays(path.name, arrays, want, len(part.pairs_of(kind)), draws)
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
        "cellIds": cell_ids_by_kind(part, part.kinds()),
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


# 5. The checks


# The divisors of the lines are fixed whatever cells and panel counts run (study brief: 192 offset checks, 384 tail
# checks), and are this module's, not those of `calibrate_t1_lines`, whose functions are called with them.
TAIL_CHECKS = 384
OFFSET_CHECKS = 192
LEVELS = calibrate_t1_lines.LEVELS
LINES_DRAWS = calibrate_t1_lines.DRAWS
# The panels of a cell, in percent, that may make no trade before the cell fails a kind that has a line.
NO_TRADE_FAIL_PERCENT = 10
# The panel counts the `lines` subcommand prints.
LINES_PANEL_COUNTS = (1_000, 600, 300)
TITLE = "SANDBOX, exploration, no claim"
SUBTITLE = "calibration, synthetic panels, no real data"
REGISTERED_STATUS = "REGISTERED"
KIND_LABELS = {
    0: "kind (i), zero mean, plain flow law",
    1: "kind (ii), drift of 0.1% a day, plain flow law",
    2: "kind (iii), asymmetric volatility response, persistent flow law, printed only",
    3: "kind (iv), zero mean, persistent flow law, flow cells only",
}
NULL_LABELS = {"block": "block shuffle", "sign": "sign flip", "real": "real panel"}
STOP_SENTENCE = (
    "A failed calibration stops AB1: the nulls go back to the gate, and the calibration is never rerun with another "
    "seed."
)
TRIAL_SENTENCE = "NOT REGISTERED: a trial run of the machinery, it decides nothing for AB1."
KIND3_SENTENCE = (
    "On kind (iii) the sign null's count at 0.05 exceeds the line it would have at its panel count, so the level of "
    "pSign is not shown under an asymmetric volatility response. Kind (iii) has no line and never fails the run."
)
NO_TRADE_SENTENCE = (
    "A cell whose real panel makes no trade in more than 10% of the panels of a kind fails that kind where the kind "
    "has a line, because a pile of zero figures can hide a shift. On kind (iii) the count is printed and fails nothing."
)
SIGN_CONVENTION = (
    "u is 1 plus the number of draws at or above the real figure, so p is u / (draws + 1), the study's own "
    "`r4.stats.p_value`, and a tie with a draw counts against the real figure. The normal score s is minus the normal "
    "quantile of (u - 0.5) / (draws + 1): a positive s means that the real figure sits above its draws, toward "
    "rejection, and the mean of s is 0 under an exact null. The offset line is one-sided: a negative mean is printed "
    "and has no line."
)


def has_line(kind: int, null: str) -> bool:
    """Kinds 0 and 3 have a line under both nulls, kind 1 under the block shuffle only, kind 2 under neither."""
    return kind in (0, FLOW_KIND) or (kind == 1 and null == "block")


def kind_has_line(kind: int) -> bool:
    """True when the kind has a line under at least one null: every kind but kind (iii), the one of code 2."""
    return any(has_line(kind, null) for null in NULLS)


def rank_positions(real: np.ndarray, draws: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`u` and the study's `p` of every panel: `real` is (panels,), `draws` is (panels, draws).

    # CHOICE: `u = 1 + #(draws >= real)`, ties at or above, the study's convention (`r4.stats.p_value`). `p` comes from
    # that function and `u` from the same comparison, and a mismatch raises, so the offset and the tail share one rank.
    """
    n_draws = draws.shape[1]
    u = 1 + (draws >= real[:, None]).sum(axis=1)
    p = np.array([r4_stats.p_value(float(real[i]), draws[i]) for i in range(len(real))], dtype=np.float64)
    if not np.array_equal(p, u / (n_draws + 1)):
        raise CalibrationError("the study's p-value function and the position of the real figure disagree")
    return u, p


def normal_scores(u: np.ndarray, n_draws: int) -> np.ndarray:
    """`s = -Phi^-1((u - 0.5) / (draws + 1))`, positive when the real figure sits above its draws.

    # CHOICE: the sign is the negative of the quantile of the position from the top, so that a shift of the real
    # figure upward (toward rejection) raises the mean, and the one-sided offset line catches it.
    """
    return -scipy_stats.norm.ppf((u - 0.5) / (n_draws + 1))


def _num(x: Any) -> float:
    value = float(x)
    if not math.isfinite(value):
        raise CalibrationError("a result is not finite")
    return value


def cell_row(
    kind: int,
    timeframe: str,
    cell: str,
    null: str,
    real: np.ndarray,
    draws: np.ndarray,
    real_trades: np.ndarray,
    draw_trades: np.ndarray,
    panels: np.ndarray,
) -> dict[str, Any]:
    """Everything printed for one cell, timeframe, kind and null, over the panels of that kind of the part."""
    u, p = rank_positions(real, draws)
    s = normal_scores(u, draws.shape[1])
    settings = np.array([setting_of(int(k)) for k in panels])
    by_setting = {
        str(setting): (_num(s[settings == setting].mean()) if (settings == setting).any() else None)
        for setting in t1_synth.SETTINGS
    }
    n = len(real)
    no_trade = int((real_trades == 0).sum())
    row: dict[str, Any] = {
        "kind": kind,
        "timeframe": timeframe,
        "cell": cell,
        "null": null,
        "panels": n,
        "hasLine": has_line(kind, null),
        "offsetMean": _num(s.mean()),
        "offsetBySetting": by_setting,
        "realTrades": _num(real_trades.mean()),
        "drawTrades": _num(draw_trades.mean()),
        "meanFigure": _num(real.mean()),
        "noTradePanels": no_trade,
        "noTradeNote": no_trade * 100 > NO_TRADE_FAIL_PERCENT * n,
    }
    for level in LEVELS:
        row[f"count{level}"] = int((p <= level).sum())
    return row


def _check_entry(row: Mapping[str, Any], name: str, value: float | int, line: float | int | None) -> dict[str, Any]:
    return {
        "kind": row["kind"],
        "timeframe": row["timeframe"],
        "cell": row["cell"],
        "null": row["null"],
        "check": name,
        "panels": row["panels"],
        "value": value,
        "line": line,
        "holds": None if line is None else bool(value <= line),
        "excess": None if line is None else value - line,
    }


def checks_of(row: Mapping[str, Any], apply_lines: bool) -> list[dict[str, Any]]:
    """The offset check and the two tail checks of a row that has a line. The line of a check uses the panels of that
    kind of the part, and the divisors are fixed at `TAIL_CHECKS` and `OFFSET_CHECKS` whatever part runs."""
    if not row["hasLine"]:
        return []
    n = row["panels"]
    offset_line = calibrate_t1_lines.offset_line(n, OFFSET_CHECKS) if apply_lines else None
    out = [_check_entry(row, "offset", row["offsetMean"], offset_line)]
    for level in LEVELS:
        line = calibrate_t1_lines.tail_line(n, level, TAIL_CHECKS) if apply_lines else None
        out.append(_check_entry(row, f"tail{level}", row[f"count{level}"], line))
    return out


def no_trade_checks(rows: Sequence[Mapping[str, Any]], apply_lines: bool) -> list[dict[str, Any]]:
    """The no-trade check of every kind that has a line, timeframe and cell of that kind, made once per cell (on the
    real panel, so the null is "real"). The value is the count of panels whose real line makes no trade, the line is
    the largest count that still holds, `NO_TRADE_FAIL_PERCENT` of the panels rounded down, and the check holds when
    `count * 100 <= NO_TRADE_FAIL_PERCENT * panels`. Nothing is made when the lines are not applied."""
    if not apply_lines:
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if row["null"] != NULLS[0] or not kind_has_line(row["kind"]):
            continue
        panels = row["panels"]
        entry = _check_entry(row, "noTrade", row["noTradePanels"], NO_TRADE_FAIL_PERCENT * panels // 100)
        entry["null"] = "real"
        entry["holds"] = row["noTradePanels"] * 100 <= NO_TRADE_FAIL_PERCENT * panels
        out.append(entry)
    return out


def kind3_note(rows: Sequence[Mapping[str, Any]], apply_lines: bool) -> dict[str, Any]:
    """The kind (iii) note: the sign null's count at 0.05 against the line it would have at its panel count."""
    sign_rows = [r for r in rows if r["kind"] == 2 and r["null"] == "sign"]
    exceeds: list[dict[str, Any]] = []
    if apply_lines:
        for row in sign_rows:
            line = calibrate_t1_lines.tail_line(row["panels"], 0.05, TAIL_CHECKS)
            if row["count0.05"] > line:
                exceeds.append(
                    {"timeframe": row["timeframe"], "cell": row["cell"], "count": row["count0.05"], "line": line}
                )
    return {
        "present": bool(sign_rows),
        "applied": apply_lines,
        "exceeds": exceeds,
        "sentence": KIND3_SENTENCE if exceeds else None,
    }


def build_check_result(
    record: Mapping[str, Any],
    arrays: Mapping[tuple[int, str], Mapping[str, np.ndarray]],
    *,
    smoke: bool = False,
    apply_lines: bool = True,
) -> dict[str, Any]:
    """The result of `check`: every printed number, every check with its line and flag, the verdict."""
    part = Part.from_mapping(record["part"])
    draws_n = int(record["draws"])
    rows: list[dict[str, Any]] = []
    for kind in part.kinds():
        for timeframe in part.timeframes:
            data = arrays[(kind, timeframe)]
            for j, cell in enumerate(part.cell_ids(timeframe, kind)):
                for null in NULLS:
                    draw_trades = data[f"{null}_trades"][:, j]
                    rows.append(
                        cell_row(
                            kind,
                            timeframe,
                            cell,
                            null,
                            data["real"][:, j],
                            data[null][:, j, :],
                            data["real_trades"][:, j],
                            draw_trades,
                            data["panels"],
                        )
                    )
    checks = [entry for row in rows for entry in checks_of(row, apply_lines)]
    checks += no_trade_checks(rows, apply_lines)
    failed = [entry for entry in checks if entry["holds"] is False]
    registered = bool(record["registered"]) and not smoke
    if smoke:
        verdict = f"{SMOKE_SENTENCE}, the lines are for the registered panel counts and are not applied"
    elif failed:
        verdict = f"FAILED: {len(failed)} checks"
    else:
        verdict = "ALL CHECKS HOLD"
    made = sum(row["hasLine"] for row in rows)
    made_no_trade = sum(1 for row in rows if row["null"] == NULLS[0] and kind_has_line(row["kind"]))
    result: dict[str, Any] = {
        "title": TITLE,
        "subtitle": SUBTITLE,
        "status": REGISTERED_STATUS if registered else NOT_REGISTERED,
        "registered": registered,
        "smoke": smoke,
        "part": record["part"],
        "designHash": record["designHash"],
        "commit": record["commit"],
        "codeDigest": record["codeDigest"],
        "environment": record["environment"],
        "seed": record["seed"],
        "draws": draws_n,
        "panelsByKind": {str(kind): part.panels[kind] for kind in part.kinds()},
        "levels": list(LEVELS),
        "fixedDivisors": {"tail": TAIL_CHECKS, "offset": OFFSET_CHECKS},
        "checksMade": {
            "offset": made,
            "tail": made * len(LEVELS),
            "noTrade": made_no_trade,
            "total": made * (1 + len(LEVELS)) + made_no_trade,
        },
        "linesApplied": apply_lines,
        "linesNote": (
            None
            if draws_n == LINES_DRAWS or not apply_lines
            else f"the lines are derived for {LINES_DRAWS} draws and this run has {draws_n}: an approximation"
        ),
        "convention": SIGN_CONVENTION,
        "rows": rows,
        "checks": checks,
        "failed": failed,
        "kind3": kind3_note(rows, apply_lines),
        "noTradeNotes": [
            {
                "kind": r["kind"],
                "timeframe": r["timeframe"],
                "cell": r["cell"],
                "null": r["null"],
                "panels": r["noTradePanels"],
                "of": r["panels"],
            }
            for r in rows
            # CHOICE: a note is printed only for a kind without a line (kind (iii)). On a kind that has a line the same
            # count is a check that fails the run, and "not a failure" would be wrong for it.
            if r["noTradeNote"] and r["null"] == NULLS[0] and not kind_has_line(r["kind"])
        ],
        "verdict": verdict,
        "stop": None if smoke or not failed else (STOP_SENTENCE if registered else TRIAL_SENTENCE),
    }
    return result


def merged_files(out: Path) -> tuple[bool, Path, Path, Path]:
    """(registered, merged.json, merged.npz, SHA256SUMS) of the one run in a folder."""
    found = [r for r in (True, False) if (out / f"{_prefix(r)}merged.json").exists()]
    if not found:
        raise CalibrationError("no merged.json in the folder, run merge first")
    if len(found) != 1:
        raise CalibrationError("the folder holds the merged result of both modes, use another folder")
    registered = found[0]
    prefix = _prefix(registered)
    return registered, out / f"{prefix}merged.json", out / f"{prefix}merged.npz", out / f"{prefix}SHA256SUMS"


def require_level_kinds(part: Part) -> None:
    """A registered part carries panels of kinds 0, 1 and 3, the kinds that have lines. Without them `check` would
    report ALL CHECKS HOLD over zero checks (review of 2026-12-04, note C, for T1's two kinds)."""
    if part.panels[0] < 1 or part.panels[1] < 1 or part.panels[FLOW_KIND] < 1:
        raise CalibrationError("a registered part needs panels of kinds 0, 1 and 3, the kinds that carry lines")


def load_merged(
    out: str | os.PathLike[str], allow_unregistered: bool = False
) -> tuple[dict[str, Any], dict[tuple[int, str], dict[str, np.ndarray]]]:
    """Read the merged part of a folder and check it against this code: the same design and design hash, the
    registered seed in the registered mode only, the hashes of its files and the shape of its arrays. A NOT REGISTERED
    run is refused unless `allow_unregistered`."""
    out_dir = Path(out)
    registered, json_path, npz_path, sums_path = merged_files(out_dir)
    record = _read_json(json_path)
    if record.get("format") != FORMAT:
        raise CalibrationError(f"{json_path.name} has format {record.get('format')}, this code reads format {FORMAT}")
    _check_provenance_fields(json_path.name, record)
    if record.get("registered") is not registered:
        raise CalibrationError(f"{json_path.name} has a name of the other mode than its record")
    if not registered and not allow_unregistered:
        raise CalibrationError("this merged result is NOT REGISTERED, it is refused unless --allow-unregistered")
    seed, draws = record.get("seed"), record.get("draws")
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (seed, draws)) or seed < 0 or draws < 1:
        raise CalibrationError(f"{json_path.name} has no valid seed and draws")
    if registered and (seed != CALIBRATION_SEED or draws != REGISTERED_DRAWS):
        raise CalibrationError("a registered result must carry the registered seed and draws")
    if not registered and seed == CALIBRATION_SEED:
        raise CalibrationError("a NOT REGISTERED result must not carry the registered seed")
    part = Part.from_mapping(record.get("part"))
    if registered:
        require_level_kinds(part)
    if record.get("designHash") != design_hash(part, seed, draws) or record.get("design") != design(part, seed, draws):
        raise CalibrationError("the design of this merged result is not the design of this code and part")
    if record["codeDigest"] != code_digest():
        raise CalibrationError("the code that made this merged result is not the code that checks it")
    json_sha = hashlib.sha256(json_path.read_bytes()).hexdigest()
    try:
        npz_sha = hashlib.sha256(npz_path.read_bytes()).hexdigest()
        sums = sums_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CalibrationError("cannot read the merged files") from exc
    if (
        sums != f"{npz_sha}  {npz_path.name}\n{json_sha}  {json_path.name}\n"
        or record.get("mergedNpzSha256") != npz_sha
    ):
        raise CalibrationError("the merged files do not match their SHA256SUMS")
    if record.get("cellIds") != cell_ids_by_kind(part, part.kinds()):
        raise CalibrationError("the cell ids of the merged result are not those of its part")
    wanted = {
        merged_key(k, tf, name): (k, tf, name) for k in part.kinds() for tf in part.timeframes for name in FILE_ARRAYS
    }
    arrays: dict[tuple[int, str], dict[str, np.ndarray]] = {}
    with np.load(npz_path) as data:
        if sorted(data.files) != sorted(wanted):
            raise CalibrationError("the merged arrays are not those of its part")
        for key, (kind, timeframe, name) in wanted.items():
            arrays.setdefault((kind, timeframe), {})[name] = np.asarray(data[key])
    for (kind, timeframe), by_name in arrays.items():
        _check_arrays(
            f"{npz_path.name} k{kind} {timeframe}",
            by_name,
            list(range(part.panels[kind])),
            len(part.pairs_of(kind)),
            draws,
        )
    return record, arrays


def _f(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def _line_text(entry: Mapping[str, Any] | None) -> str:
    if entry is None or entry["line"] is None:
        return "no line"
    line = entry["line"]
    return _f(line) if isinstance(line, float) else str(line)


def _holds_text(entries: Sequence[Mapping[str, Any]], has_row_line: bool, applied: bool) -> str:
    if not has_row_line:
        return "no line"
    if not applied:
        return "not applied"
    return "yes" if all(e["holds"] for e in entries) else "NO"


def render_check_markdown(result: Mapping[str, Any]) -> str:
    """The report in plain words. No cell is ranked: the rows keep the order of the part."""
    part = result["part"]
    lines = [f"# {TITLE}", "", f"{SUBTITLE[0].upper()}{SUBTITLE[1:]}.", ""]
    if result["smoke"]:
        lines += [f"{SMOKE_SENTENCE}.", ""]
    lines += [
        f"Status: {result['status']}.",
        "",
        f"Part: timeframes {', '.join(part['timeframes'])}, {part['cellSet']} cells, panels per kind "
        f"{', '.join(str(n) for n in part['panels'])} (kinds 0, 1, 2 and 3).",
        "",
        f"Design hash: {result['designHash']}",
        "",
        f"Commit: {result['commit']}. Code digest: {result['codeDigest']}",
        "",
        f"Seed: {result['seed']}. Draws per null: {result['draws']}.",
        "",
        f"Verdict: {result['verdict']}.",
        "",
    ]
    if result["stop"]:
        lines += [result["stop"], ""]
    if result["linesNote"]:
        lines += [result["linesNote"], ""]
    made, fixed = result["checksMade"], result["fixedDivisors"]
    lines += [
        f"Checks made in this part: {made['tail']} tail checks, {made['offset']} offset checks and {made['noTrade']} "
        f"no-trade checks. The divisors are fixed at {fixed['tail']} for the tail lines and {fixed['offset']} for the "
        "offset line, whatever part runs.",
        "",
    ]
    if result["failed"]:
        lines += [
            "## Failed checks",
            "",
            "| Kind | Timeframe | Cell | Null | Check | Value | Line | By how much |",
            "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: |",
        ]
        for f in result["failed"]:
            lines.append(
                f"| {f['kind']} | {f['timeframe']} | {f['cell']} | {NULL_LABELS[f['null']]} | {f['check']} "
                f"| {_f(f['value']) if isinstance(f['value'], float) else f['value']} | {_line_text(f)} "
                f"| {_f(f['excess']) if isinstance(f['excess'], float) else f['excess']} |"
            )
        lines.append("")
    kind3 = result["kind3"]
    if kind3["sentence"]:
        lines += [kind3["sentence"], ""]
        lines += [f"- {e['timeframe']} {e['cell']}: count {e['count']}, line {e['line']}" for e in kind3["exceeds"]] + [
            ""
        ]
    for note in result["noTradeNotes"]:
        lines.append(
            f"Note, not a failure: kind {note['kind']}, {note['timeframe']}, {note['cell']} makes no trade in "
            f"{note['panels']} of {note['of']} panels, more than {NO_TRADE_FAIL_PERCENT}%."
        )
    if result["noTradeNotes"]:
        lines.append("")
    lines += ["## How the numbers are read", "", result["convention"], ""]
    lines += [
        "A line with no trade has the figure 0, so every panel has a figure and the specification's no-figure clauses "
        "are dropped. The two generator settings pool in the checks, and the offset mean of each setting is printed "
        "with no line.",
        "",
    ]
    by_key = {(e["kind"], e["timeframe"], e["cell"], e["null"]): [] for e in result["checks"]}
    for entry in result["checks"]:
        by_key[(entry["kind"], entry["timeframe"], entry["cell"], entry["null"])].append(entry)
    head = (
        "| Cell | Null | Count 0.01 | Line | Count 0.05 | Line | Offset mean | Line | Offset, setting 1 "
        "| Offset, setting 2 | Trades, real | Trades, draws | Mean figure | Panels with no trade | Holds |"
    )
    align = "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"
    seen: list[tuple[int, str]] = []
    for row in result["rows"]:
        key = (row["kind"], row["timeframe"])
        if key not in seen:
            seen.append(key)
    for kind, timeframe in seen:
        lines += [
            f"## {KIND_LABELS[kind]}, {timeframe}, {result['panelsByKind'][str(kind)]} panels",
            "",
            head,
            align,
        ]
        for row in result["rows"]:
            if (row["kind"], row["timeframe"]) != (kind, timeframe):
                continue
            entries = by_key.get((kind, timeframe, row["cell"], row["null"]), [])
            named = {e["check"]: e for e in entries}
            lines.append(
                f"| {row['cell']} | {NULL_LABELS[row['null']]} | {row['count0.01']} "
                f"| {_line_text(named.get('tail0.01'))} "
                f"| {row['count0.05']} | {_line_text(named.get('tail0.05'))} | {_f(row['offsetMean'])} "
                f"| {_line_text(named.get('offset'))} | {_f(row['offsetBySetting']['1'])} "
                f"| {_f(row['offsetBySetting']['2'])} | {_f(row['realTrades'], 1)} | {_f(row['drawTrades'], 1)} "
                f"| {_f(row['meanFigure'], 4)} | {row['noTradePanels']} "
                f"| {_holds_text(entries, row['hasLine'], result['linesApplied'])} |"
            )
        lines.append("")
    no_trade = [e for e in result["checks"] if e["check"] == "noTrade"]
    if no_trade:
        lines += [
            "## No-trade checks",
            "",
            NO_TRADE_SENTENCE,
            "",
            "| Kind | Timeframe | Cell | Panels with no trade | Panels | Line | Holds |",
            "| :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
        ]
        for e in no_trade:
            lines.append(
                f"| {e['kind']} | {e['timeframe']} | {e['cell']} | {e['value']} | {e['panels']} | {_line_text(e)} "
                f"| {'yes' if e['holds'] else 'NO'} |"
            )
        lines.append("")
    return "\n".join(lines)


def check_folder(
    out: str | os.PathLike[str], allow_unregistered: bool = False, *, smoke: bool = False
) -> dict[str, Any]:
    """Check the merged part of a folder and write `calibration.json` and `calibration.md` (with the prefix of a
    NOT REGISTERED run) beside it, refusing to overwrite. The result is written whether the checks hold or not."""
    out_dir = Path(out)
    record, arrays = load_merged(out_dir, allow_unregistered or smoke)
    prefix = _prefix(record["registered"])
    json_path, md_path = out_dir / f"{prefix}calibration.json", out_dir / f"{prefix}calibration.md"
    if json_path.exists() or md_path.exists():
        raise CalibrationError(f"{json_path.name} or {md_path.name} exists, nothing is overwritten")
    result = build_check_result(record, arrays, smoke=smoke, apply_lines=not smoke)
    md_bytes = render_check_markdown(result).encode("utf-8")
    json_bytes = (json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes_atomic(md_path, md_bytes)
    _write_bytes_atomic(json_path, json_bytes)
    return result


# 6. Timing

# The seeds of the timing run and of the smoke run, the declaration's own (none of the registered ones). The module
# writes no seed number: `_check_own_seeds` checks the three seeds of this command at import.
TIMING_SEED = ab1_declaration.CALIBRATION_TIMING_SEED
SMOKE_SEED = ab1_declaration.CALIBRATION_SMOKE_SEED
TIMING_DRAWS = 5
TIMING_CORES = 6
HOURS_LIMIT = 24.0
FIRST_PART_PANELS = (1_000, 1_000, 300, 1_000)
HOUR_OPTIONS: tuple[tuple[str, int], ...] = (
    ("16", 1_000),
    ("16", 600),
    ("16", 300),
    ("8", 1_000),
    ("8", 600),
    ("8", 300),
)
# In names, `kind3` is kind (iii), the printed-only kind of code 2 (see the module text).
KIND3_HOUR_PANELS = 300
# CHOICE: T1's constants with the specification's own estimate of core-hours are not kept: AB1's study brief gives no
# estimate range for the calibration, only "the same order of time" as T1's study, so the report prints the measurement
# alone. The first STOP text drops T1's "with no reduction pre-authorised", which AB1's brief does not say.
STOP_FIRST_PART = (
    "STOP: the 1d and 4h part projects more than 24 hours on six cores. Nothing starts, and the research lead decides "
    "before the registered seed is used."
)
STOP_HOUR_PART = (
    "STOP: 300 panels per kind of the 8 cells do not fit the 24 hours of the 1h part. Nothing starts. The research "
    "lead asks the owner."
)
SMOKE_DRAWS = 3
SMOKE_PANELS = (2, 2, 2, 2)
SMOKE_CELL_SET = "smoke"
SMOKE_COMMIT = "0" * 40
SMOKE_SENTENCE = "SMOKE, 2 panels per kind, 3 draws, not a calibration"


def _check_own_seeds() -> None:
    """Refuse the three seeds of this command unless they are three different seeds of the declaration and none of
    them is one of the four seeds of the study run and its causal cases and timing. Raises RuntimeError. Called at
    import. It reads the module's seed names and the declaration's at the time of the call."""
    chosen = (CALIBRATION_SEED, TIMING_SEED, SMOKE_SEED)
    if len(set(chosen)) != len(chosen) or any(seed not in ab1_declaration.OWN_SEEDS for seed in chosen):
        raise RuntimeError("the calibration, timing and smoke seeds must be three different seeds of the declaration")
    others = (
        ab1_declaration.MODULE_SEED,
        ab1_declaration.SIGN_SEED,
        ab1_declaration.CASE_SEED,
        ab1_declaration.STUDY_TIMING_SEED,
    )
    if any(seed in others for seed in chosen):
        raise RuntimeError("the calibration, timing and smoke seeds must be none of the seeds of the study run")


_check_own_seeds()


@dataclass(frozen=True)
class TimingMeasurement:
    """Seconds per panel on this machine, one worker.

    `generation[kind]` is the seconds to make the 1h panel with its profiles and build the 4h and 1d panels, their
    profiles and the flags of the three timeframes (`build_panel`).
    `scoring[(cells, kind, timeframe)]` is the seconds per panel at `REGISTERED_DRAWS` draws of one timeframe with the
    generation taken out.
    """

    draws: int
    days: int
    generation: dict[int, float]
    scoring: dict[tuple[str, int, str], float]
    peak_mb: float


def _peak_memory_mb() -> float:
    """# CHOICE: a copy of the study's private `_peak_memory_mb` for this process (bytes on macOS, KB on Linux)."""
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


def _time_panel(part: Part, kind: int, draws: int) -> float:
    began = time.perf_counter()
    compute_panel(design(part, TIMING_SEED, draws), kind, 0)
    return time.perf_counter() - began


def measure_timing(draws: int = TIMING_DRAWS, cell_sets: Sequence[str] = ("16", "8")) -> TimingMeasurement:
    """Time `compute_panel` on one synthetic panel per kind, timeframe and cell set, on `TIMING_SEED`.

    # CHOICE: each (kind, timeframe, cell set) is timed at 1 draw and at `draws` draws per null. The cost of one draw is
    # the difference over `draws - 1`, the fixed part (the real scoring and the generation) is what is left of the
    # 1-draw time, and the seconds at 100 draws is the fixed part without the generation plus 100 times the cost of a
    # draw. The generation is timed on its own and counted once per panel, as a part with several timeframes makes it.
    """
    if isinstance(draws, bool) or not isinstance(draws, int) or draws < 2:
        raise CalibrationError("--draws must be an integer of at least 2")
    generation: dict[int, float] = {}
    scoring: dict[tuple[str, int, str], float] = {}
    for kind in KINDS:
        began = time.perf_counter()
        build_panel(TIMING_SEED, kind, 0, PANEL_DAYS, TIMEFRAME_ORDER)
        generation[kind] = time.perf_counter() - began
        only = tuple(1 if k == kind else 0 for k in KINDS)
        for cells in cell_sets:
            for timeframe in TIMEFRAME_ORDER:
                part = Part((timeframe,), cells, only)
                one, many = _time_panel(part, kind, 1), _time_panel(part, kind, draws)
                per_draw = max((many - one) / (draws - 1), 0.0)
                fixed = max(one - per_draw - generation[kind], 0.0)
                scoring[(cells, kind, timeframe)] = fixed + REGISTERED_DRAWS * per_draw
    return TimingMeasurement(draws, PANEL_DAYS, generation, scoring, _peak_memory_mb())


def part_seconds(m: TimingMeasurement, cells: str, timeframes: Sequence[str]) -> dict[int, float]:
    """Seconds per panel of each kind for a part: the generation once and the scoring of each timeframe."""
    return {k: m.generation[k] + sum(m.scoring[(cells, k, tf)] for tf in timeframes) for k in KINDS}


def projected_hours(seconds_by_kind: Mapping[int, float], panels: Sequence[int], cores: int = TIMING_CORES) -> float:
    """Hours on `cores` cores for `panels` panels of each kind, assuming that the workers do not slow each other."""
    return sum(seconds_by_kind[k] * panels[k] for k in KINDS) / cores / 3600.0


def plan_hour_part(
    m: TimingMeasurement, limit: float = HOURS_LIMIT, cores: int = TIMING_CORES
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The options of the 1h part in the order of the specification and the first that fits `limit` hours.

    An option is the cell set and the panels of kinds 0, 1 and 3 (the kinds that carry lines). Kind 2 is added at
    `KIND3_HOUR_PANELS` panels to the 1,000 option only, and only if the projection with it still fits.
    """
    options: list[dict[str, Any]] = []
    for cells, n in HOUR_OPTIONS:
        seconds = part_seconds(m, cells, ("1h",))
        without = projected_hours(seconds, (n, n, 0, n), cores)
        with_kind3 = projected_hours(seconds, (n, n, KIND3_HOUR_PANELS, n), cores) if n == 1_000 else None
        options.append(
            {"cells": cells, "panels": n, "hours": without, "hoursWithKind3": with_kind3, "fits": without <= limit}
        )
    chosen = next((o for o in options if o["fits"]), None)
    if chosen is not None:
        chosen = {**chosen, "kind3": chosen["hoursWithKind3"] is not None and chosen["hoursWithKind3"] <= limit}
    return options, chosen


def timing_report(m: TimingMeasurement) -> tuple[list[str], int]:
    """The printed lines of the timing run and its exit code (1 when a stop of the specification applies). Seconds,
    memory and hours only, nothing of any panel's result."""
    out = [
        f"{TITLE}. AB1 calibration timing on synthetic panels, no real data. Seconds, memory and hours only, nothing "
        "is written.",
        f"timing seed {TIMING_SEED}, none of AB1's registered seeds ({ab1_declaration.MODULE_SEED}, "
        f"{ab1_declaration.SIGN_SEED}, {ab1_declaration.CALIBRATION_SEED}, {ab1_declaration.CASE_SEED}) and not the "
        f"study's timing seed {ab1_declaration.STUDY_TIMING_SEED}",
        f"one worker, one panel per kind of {m.days} days, timed at 1 draw and at {m.draws} draws per null and scaled "
        f"linearly to {REGISTERED_DRAWS} draws (the cost of a draw is the difference over {m.draws - 1}, the rest is "
        "fixed, the generation of the panels with their profiles and flags is added once per panel and timed apart)",
        "kind 3 runs the flow cells of the cell set only",
        "",
    ]
    for kind in KINDS:
        out.append(
            f"kind {kind}: generation of the 1h, 4h and 1d panels with their profiles {m.generation[kind]:.2f} s per "
            "panel"
        )
        for cells in ("16", "8"):
            per_tf = ", ".join(f"{tf} {m.scoring[(cells, kind, tf)]:.1f} s" for tf in ("1d", "4h", "1h"))
            out.append(f"kind {kind}, {cells} cells, seconds per panel at {REGISTERED_DRAWS} draws: {per_tf}")
    out.append(f"peak memory: {m.peak_mb:.0f} MB in this process (the carried profiles are in it)")
    out.append("")
    stop = False
    first = part_seconds(m, "16", ("1d", "4h"))
    hours = projected_hours(first, FIRST_PART_PANELS)
    core_hours = projected_hours(first, (1_000, 1_000, 0, 1_000), 1)
    out += [
        f"1d and 4h part, 16 cells, panels per kind {FIRST_PART_PANELS[0]}, {FIRST_PART_PANELS[1]}, "
        f"{FIRST_PART_PANELS[2]} and {FIRST_PART_PANELS[3]}: {hours:.1f} hours on {TIMING_CORES} cores, assuming that "
        f"the workers do not slow each other ({projected_hours(first, FIRST_PART_PANELS, 1):.1f} core-hours)",
        f"  measured for 1,000 panels of kinds 0, 1 and 3: {core_hours:.1f} core-hours, "
        f"{core_hours / TIMING_CORES:.1f} hours on {TIMING_CORES} cores",
    ]
    if hours > HOURS_LIMIT:
        out.append(STOP_FIRST_PART)
        stop = True
    options, chosen = plan_hour_part(m)
    sixteen = part_seconds(m, "16", ("1h",))
    hour_core = projected_hours(sixteen, (1_000, 1_000, 0, 1_000), 1)
    out.append(f"1h part, in at most {HOURS_LIMIT:g} hours on {TIMING_CORES} cores, in the order of the specification:")
    for option in options:
        extra = (
            f", with kind 2 at {KIND3_HOUR_PANELS}: {option['hoursWithKind3']:.1f} hours"
            if option["hoursWithKind3"] is not None
            else ""
        )
        out.append(
            f"  {option['cells']} cells, {option['panels']} panels of kinds 0, 1 and 3: {option['hours']:.1f} hours"
            f"{extra}, {'fits' if option['fits'] else 'does not fit'}"
        )
    out.append(
        f"  measured for 16 cells at 1,000 panels of kinds 0, 1 and 3: {hour_core:.1f} core-hours, "
        f"{hour_core / TIMING_CORES:.1f} hours on {TIMING_CORES} cores"
    )
    if chosen is None:
        out.append(STOP_HOUR_PART)
        stop = True
    else:
        kind3 = f", kind 2 at {KIND3_HOUR_PANELS} panels included" if chosen["kind3"] else ", kind 2 left out"
        out.append(f"  first that fits: {chosen['cells']} cells, {chosen['panels']} panels of kinds 0, 1 and 3{kind3}")
    return out, 1 if stop else 0


# 7. Smoke


@contextlib.contextmanager
def _smoke_cell_set() -> Iterator[None]:
    """# CHOICE: the smoke run has 2 cells, and a part names its cells through `CELL_SETS`, so the two are registered
    under a private name for the length of the run and removed after it. The design of every real part is untouched."""
    if SMOKE_CELL_SET in CELL_SETS:
        raise CalibrationError("the smoke cell set exists already")
    CELL_SETS[SMOKE_CELL_SET] = SMOKE_CELLS
    try:
        yield
    finally:
        del CELL_SETS[SMOKE_CELL_SET]


def run_smoke(out: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """2 panels per kind, 3 draws, 1d only, 2 cells, one shard, merge, check, on `SMOKE_SEED`. NOT REGISTERED, the
    lines are not applied. The files go to `out` when it is given, else to a folder that is removed."""
    with contextlib.ExitStack() as stack:
        if out is None:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ab1-smoke-"))) / "run"
        else:
            folder = Path(out)
        revision = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ab1-smoke-revision-"))) / "REVISION"
        revision.write_text(SMOKE_COMMIT + "\n", encoding="utf-8")
        stack.enter_context(_smoke_cell_set())
        part = Part(("1d",), SMOKE_CELL_SET, SMOKE_PANELS)
        # The smoke seed is a seed of the declaration, so it does not pass `check_trial_seed` and has this entry.
        _run_unregistered(part, folder, SMOKE_SEED, 0, 1, SMOKE_DRAWS, revision)
        merge(folder)
        return check_folder(folder, smoke=True)


# 8. Command line


def lines_table(panel_counts: Sequence[int] = LINES_PANEL_COUNTS) -> list[dict[str, float | int]]:
    """The lines of one kind at each panel count, with the fixed divisors of this module: the tail lines at 0.01 and
    0.05 (divisor `TAIL_CHECKS`) and the offset line to three decimals (divisor `OFFSET_CHECKS`)."""
    return [
        {
            "panels": panels,
            "tail0.01": calibrate_t1_lines.tail_line(panels, 0.01, TAIL_CHECKS),
            "tail0.05": calibrate_t1_lines.tail_line(panels, 0.05, TAIL_CHECKS),
            "offset": round(calibrate_t1_lines.offset_line(panels, OFFSET_CHECKS), 3),
        }
        for panels in panel_counts
    ]


def lines_text() -> list[str]:
    """The printed lines of the `lines` subcommand, computed from the definitions in `calibrate_t1_lines`."""
    out = [
        f"{TITLE}. AB1 calibration lines, recomputed from their definitions",
        f"tail checks {TAIL_CHECKS}, offset checks {OFFSET_CHECKS}, alpha {calibrate_t1_lines.ALPHA}, tolerance "
        f"{calibrate_t1_lines.TOLERANCE_FACTOR} x nominal, {LINES_DRAWS} draws",
        "panels  tail 0.01  tail 0.05  offset",
    ]
    for row in lines_table():
        out.append(f"{row['panels']:>6}  {row['tail0.01']:>9}  {row['tail0.05']:>9}  {row['offset']:.3f}")
    return out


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
    parser.add_argument("--kind-panels", default=None, help="panels of kinds 0, 1, 2 and 3, comma separated")
    parser.add_argument("--panels", type=int, default=None, help="the same panel count for the four kinds")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_ab1")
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
    check = sub.add_parser("check", help="apply the lines to a merged part and write calibration.json and .md")
    check.add_argument("--out", required=True, help="the folder of the merged part, the result is written there")
    check.add_argument(
        "--allow-unregistered", action="store_true", help="check a NOT REGISTERED run (the result says so)"
    )
    timing = sub.add_parser("timing", help="print seconds, memory and projections on synthetic panels, write nothing")
    timing.add_argument("--draws", type=int, default=TIMING_DRAWS, help="draws per null to time, scaled to 100")
    smoke = sub.add_parser("smoke", help="run the machinery on 2 panels per kind, not a calibration")
    smoke.add_argument("--out", default=None, help="keep the files of the smoke run in this folder")
    sub.add_parser("lines", help="print the tail and offset lines at 1,000, 600 and 300 panels, compute no panel")
    return parser


def _print_check(result: Mapping[str, Any], folder: str | os.PathLike[str]) -> None:
    prefix = _prefix(result["registered"])
    print(f"calibration result: {Path(folder) / f'{prefix}calibration.json'}")
    print(f"status: {result['status']}")
    print(f"verdict: {result['verdict']}")
    for f in result["failed"]:
        value, line = (f"{x:.4f}" if isinstance(x, float) else str(x) for x in (f["value"], f["line"]))
        print(
            f"failed: kind {f['kind']}, {f['timeframe']}, {f['cell']}, {f['null']}, {f['check']}: "
            f"{value} against the line {line}"
        )
    if result["stop"]:
        print(result["stop"])
    if result["kind3"]["sentence"]:
        print(result["kind3"]["sentence"])


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "merge":
            record = merge(args.out)
            print(f"merged: {Path(args.out) / record['mergedNpz']}")
            return 0
        if args.command == "check":
            result = check_folder(args.out, args.allow_unregistered)
            _print_check(result, args.out)
            return 1 if result["failed"] else 0
        if args.command == "lines":
            print("\n".join(lines_text()))
            return 0
        if args.command == "timing":
            lines, code = timing_report(measure_timing(args.draws))
            print("\n".join(lines))
            return code
        if args.command == "smoke":
            result = run_smoke(args.out)
            print(SMOKE_SENTENCE)
            print(f"status: {result['status']}")
            print("the lines are for the registered panel counts and are not applied here")
            print(f"machinery ran: {len(result['rows'])} rows, {len(result['checks'])} checks computed")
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
