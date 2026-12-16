"""The registered synthetic check of Amendment 6, A6.5 items 2, 3 and 5 (build brief 55b, draft 5).

SANDBOX, exploration, no claim. The check is charged to no trial and reads no market data: every number comes from a
seeded generator. It runs once on the reserved seeds, through the server lead, on the research lead's written word.

A panel is ten coins on 1,767 days, one bar a day. `make_panel` plants simple returns R with a constant mean m given
the past (so that a position that follows the volatility state has a true mean of zero), Student t innovations with 8
degrees of freedom clipped at 6, a pairwise correlation of 0.6 between the coins, a stochastic volatility path shared
by the ten coins, and a planted two-state path that the calm-period and volatile-period kinds follow. The nine kinds
differ in their position only. Every generator is `np.random.default_rng([seed, kind_index, panel])` and the draws run
in one fixed order, whatever the kind.

`python -m sandbox.calibrate_a6 --part PART --out DIR` runs one resumable part (`level`, `sharpe-plain`,
`sharpe-long90`, `sharpe-signs80`) and appends one JSON line per panel to `DIR/a6-<part>.jsonl` after a header line.
`--verdict --out DIR` reads the four files and writes `DIR/a6-check.json` once. `--probe --out DIR` times one panel of
each kind on the probe seed. The verdict is never printed and no exit code carries it. Progress goes to standard error
as a count and the seconds so far.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn

import numpy as np

from r4 import stats as r4_stats
from sandbox import scan

MARK = "SANDBOX, exploration, no claim"

# The seeds, reserved through the coordinator at 04:45:52Z on 2026-12-15. The parts read the three check seeds from
# this module at call time, so that a test can replace them. No default argument of any function holds one.
LEVEL_SEED = 20270281
SHARPE_SEED = 20270282
BOOT_SEED = 20270283
PROBE_SEED = 47950

DAYS = 1767
COINS = 10
N_LEVEL = 2000
N_SHARPE = 1000
RESAMPLES = 10_000
T_DF = 8
CLIP = 6.0
BETA = 0.6
SV_PHI = 0.95
SV_SD = 0.10
V_MAX = 3.0
STATE_SWITCH = 0.1
SIGMA = tuple(0.004 + 0.0004 * i for i in range(10))
Z_LINE = 1.645
LEVEL_BAND = (60, 130)
SPREAD_BAND = (0.95, 1.05)
SHARPE_BAND = (20, 71)
IDENTITY_TOLERANCE = 1e-12
# CHOICE: the line of item 5 ("p of part (a) at most 0.05", A6.5 item 5) is a named constant, `P_LINE`, so that the
# verdict reads it from one place.
P_LINE = 0.05

DRIFT_DIVISOR = 40
DAY_MS = 86_400_000
REVERSAL_LOOKBACK = 100
START_SHARE = 0.5
FLIP_PROBABILITY = 0.1
LONG_SHARE = 0.9
LEAVE_PROBABILITY = 0.02
ENTER_PROBABILITY = 0.18
EXIT_PROBABILITY = 0.2
GAP_MIN, GAP_SPAN = 10, 31
HOLD_MIN, HOLD_SPAN = 30, 71

PLAIN, CALM2, CALM5, VOL5, LONG90, SIGNS80, HOLDS, EXITS, REVERSAL = range(9)
KIND_NAMES = ("plain", "calm2", "calm5", "vol5", "long90", "signs80", "holds", "exits", "reversal")
KIND_K = (1.0, 2.0, 5.0, 0.2, 1.0, 1.0, 1.0, 1.0, 1.0)
LEVEL_KINDS = tuple(range(8))
SHARPE_PARTS = {"sharpe-plain": PLAIN, "sharpe-long90": LONG90, "sharpe-signs80": SIGNS80}
PART_NAMES = ("level", *SHARPE_PARTS)

CHECK_FILE = "a6-check.json"
PROBE_FILE = "a6-probe.json"


class CheckError(Exception):
    """A refusal of the check, with the exit code it carries (2 a refused folder or argument, 3 a part not whole)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def finite_or_none(value: object) -> float | None:
    """`value` as a float when it is a finite number, else None (written as JSON null)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


# The generator.


@dataclass(frozen=True, eq=False)
class Draws:
    """The random draws of one panel, in the order the generator makes them, whatever the kind.

    `g`, `e`, `g2` and `e2` are the Student t draws already scaled to unit variance and clipped.
    """

    h0: float
    eta: np.ndarray
    u_state: np.ndarray
    g: np.ndarray
    e: np.ndarray
    g2: np.ndarray
    e2: np.ndarray
    u_pos: np.ndarray
    u_exit: np.ndarray


@dataclass(frozen=True, eq=False)
class Panel:
    """A panel: ten coins on `len(v)` days. The arrays are (days,) or (days, COINS), `m` is (COINS,).

    `v` the volatility path, `a` the planted state, `c` its scale factor, `s` the scale of each coin and day,
    `g` the common innovation, `z` and `z2` the innovations of coin and day (the second for an exit day), `w` the
    position, `q` the fraction of the day an exit-day position is held (1.0 on every other day), `exit_day` the exit
    days, `R` the day's simple return, `R1` and `R2` its held part and its unheld part (`R2` is 0.0 off an exit day).
    """

    kind: int
    panel: int
    m: np.ndarray
    v: np.ndarray
    a: np.ndarray
    c: np.ndarray
    s: np.ndarray
    g: np.ndarray
    z: np.ndarray
    z2: np.ndarray
    w: np.ndarray
    q: np.ndarray
    exit_day: np.ndarray
    R: np.ndarray
    R1: np.ndarray
    R2: np.ndarray
    draws: Draws


def _check_kind(kind_index: int) -> None:
    if isinstance(kind_index, bool) or not isinstance(kind_index, (int, np.integer)):
        raise ValueError("kind_index must be a whole number")
    if not 0 <= int(kind_index) < len(KIND_NAMES):
        raise ValueError(f"kind_index must be 0 to {len(KIND_NAMES) - 1}")


def draw_panel(seed: int, kind_index: int, panel: int, days: int) -> Draws:
    """The draws of a panel from `np.random.default_rng([seed, kind_index, panel])`, in the brief's order."""
    _check_kind(kind_index)
    if isinstance(days, bool) or not isinstance(days, (int, np.integer)) or days < 1:
        raise ValueError("days must be a whole number of at least 1")
    rng = np.random.default_rng([seed, kind_index, panel])
    h0 = float(rng.standard_normal())
    eta = rng.standard_normal(days)
    u_state = rng.random(days)
    scale = math.sqrt((T_DF - 2) / T_DF)
    g = np.clip(rng.standard_t(T_DF, days) * scale, -CLIP, CLIP)
    e = np.clip(rng.standard_t(T_DF, (days, COINS)) * scale, -CLIP, CLIP)
    g2 = np.clip(rng.standard_t(T_DF, days) * scale, -CLIP, CLIP)
    e2 = np.clip(rng.standard_t(T_DF, (days, COINS)) * scale, -CLIP, CLIP)
    u_pos = rng.random((days, COINS))
    u_exit = rng.random((days, COINS))
    return Draws(h0, eta, u_state, g, e, g2, e2, u_pos, u_exit)


def flip_innovations(draws: Draws) -> Draws:
    """The same draws with the sign of every innovation flipped (`g`, `e`, `g2`, `e2`), for the test of symmetry."""
    return replace(draws, g=-draws.g, e=-draws.e, g2=-draws.g2, e2=-draws.e2)


def _volatility(h0: float, eta: np.ndarray) -> np.ndarray:
    """v = min(exp(h), V_MAX) with h an AR(1) path started in its stationary law."""
    steps = eta.tolist()
    path = [SV_PHI * h0 * SV_SD / math.sqrt(1 - SV_PHI**2) + SV_SD * steps[0]]
    for t in range(1, len(steps)):
        path.append(SV_PHI * path[-1] + SV_SD * steps[t])
    return np.minimum(np.exp(np.asarray(path)), V_MAX)


def _state(u_state: np.ndarray) -> np.ndarray:
    """a[0] is u_state[0] < 0.5, and a[t] is a[t - 1] flipped when u_state[t] < STATE_SWITCH."""
    flips = u_state < STATE_SWITCH
    flips[0] = False
    parity = (np.cumsum(flips) % 2).astype(bool)
    return (u_state[0] < START_SHARE) ^ parity


def _drift(level: bool) -> np.ndarray:
    m = np.zeros(COINS)
    if level:
        sigma = np.asarray(SIGMA)
        m[:8] = sigma[:8] / DRIFT_DIVISOR
        m[8] = -sigma[8] / DRIFT_DIVISOR
    return m


def _position_plain(u_pos: np.ndarray) -> np.ndarray:
    """Each coin its own chain of signs, flipped on a day with u_pos < 0.1, held on every day."""
    start = np.where(u_pos[0] < START_SHARE, 1.0, -1.0)
    flips = u_pos < FLIP_PROBABILITY
    flips[0] = False
    parity = np.cumsum(flips, axis=0) % 2
    return start[None, :] * np.where(parity == 1, -1.0, 1.0)


def _held_chain(u_pos: np.ndarray) -> np.ndarray:
    """The chain of `long90`: long on 0.9 at the start, goes flat on u < 0.02, held again on u < 0.18."""
    days = u_pos.shape[0]
    held = np.empty((days, COINS), dtype=bool)
    held[0] = u_pos[0] < LONG_SHARE
    for t in range(1, days):
        held[t] = np.where(held[t - 1], u_pos[t] >= LEAVE_PROBABILITY, u_pos[t] < ENTER_PROBABILITY)
    return held


def _position_holds(u_pos: np.ndarray) -> np.ndarray:
    """Each coin: a gap of 10 + floor(31 u) days, then a hold of 30 + floor(71 u) days, again and again from day 0."""
    days = u_pos.shape[0]
    w = np.zeros((days, COINS))
    for i in range(COINS):
        t, row, holding = 0, 0, False
        while t < days:
            u = float(u_pos[row, i])
            row += 1
            length = (HOLD_MIN + math.floor(HOLD_SPAN * u)) if holding else (GAP_MIN + math.floor(GAP_SPAN * u))
            if holding:
                w[t : t + length, i] = 1.0
            t += length
            holding = not holding
    return w


def _position_exits(u_pos: np.ndarray, u_exit: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The chain of `exits`: returns (w, q, exit_day). A held coin leaves inside a day with u_pos < 0.2."""
    days = u_pos.shape[0]
    w = np.zeros((days, COINS))
    q = np.ones((days, COINS))
    exit_day = np.zeros((days, COINS), dtype=bool)
    held = u_pos[0] < START_SHARE
    w[0] = np.where(held, 1.0, 0.0)
    for t in range(1, days):
        trigger = u_pos[t] < EXIT_PROBABILITY
        leave = held & trigger
        enter = ~held & trigger
        stay = held & ~trigger
        w[t] = np.where(stay | enter, 1.0, 0.0)
        w[t] = np.where(leave, u_exit[t], w[t])
        q[t] = np.where(leave, u_exit[t], 1.0)
        exit_day[t] = leave
        held = stay | enter
    return w, q, exit_day


def _position_reversal(returns: np.ndarray) -> np.ndarray:
    """+1 when the sum of R over the 100 days before t is below zero, -1 above, 0 under 100 days or at zero."""
    days = returns.shape[0]
    w = np.zeros((days, COINS))
    if days > REVERSAL_LOOKBACK:
        windows = np.lib.stride_tricks.sliding_window_view(returns, REVERSAL_LOOKBACK, axis=0).sum(axis=-1)
        sums = windows[: days - REVERSAL_LOOKBACK]
        w[REVERSAL_LOOKBACK:] = np.where(sums < 0, 1.0, np.where(sums > 0, -1.0, 0.0))
    return w


def panel_from_draws(draws: Draws, kind_index: int, panel: int, *, level: bool = True) -> Panel:
    """Build the panel of a kind from draws. `level` False plants m 0.0 for every coin (the Sharpe panels).

    The scale is s = (SIGMA * c) * v, the innovation z = sqrt(BETA) g + sqrt(1 - BETA) e, and the day's return is
    R = R1 + R2 with R1 = q m + (s sqrt(q)) z and R2 = (1 - q) m + (s sqrt(1 - q)) z2, q being 1.0 off an exit day.
    """
    _check_kind(kind_index)
    days = len(draws.u_state)
    m = _drift(level)
    v = _volatility(draws.h0, draws.eta)
    a = _state(draws.u_state)
    c = np.where(a, 1.0, KIND_K[kind_index])
    s = np.asarray(SIGMA)[None, :] * c[:, None] * v[:, None]
    z = math.sqrt(BETA) * draws.g[:, None] + math.sqrt(1 - BETA) * draws.e
    z2 = math.sqrt(BETA) * draws.g2[:, None] + math.sqrt(1 - BETA) * draws.e2
    q = np.ones((days, COINS))
    exit_day = np.zeros((days, COINS), dtype=bool)
    w = np.zeros((days, COINS))
    if kind_index == PLAIN:
        w = _position_plain(draws.u_pos)
    elif kind_index in (CALM2, CALM5, VOL5):
        w = np.repeat(a.astype(float)[:, None], COINS, axis=1)
    elif kind_index == LONG90:
        w = _held_chain(draws.u_pos).astype(float)
    elif kind_index == SIGNS80:
        w = np.where(_held_chain(draws.u_pos), 1.0, -1.0)
    elif kind_index == HOLDS:
        w = _position_holds(draws.u_pos)
    elif kind_index == EXITS:
        w, q, exit_day = _position_exits(draws.u_pos, draws.u_exit)
    r1 = q * m + s * np.sqrt(q) * z
    r2 = (1 - q) * m + s * np.sqrt(1 - q) * z2
    returns = r1 + r2
    if kind_index == REVERSAL:
        w = _position_reversal(returns)
    return Panel(kind_index, panel, m, v, a, c, s, draws.g, z, z2, w, q, exit_day, returns, r1, r2, draws)


def make_panel(seed: int, kind_index: int, panel: int, days: int = DAYS, *, level: bool = True) -> Panel:
    """One panel of a kind from `np.random.default_rng([seed, kind_index, panel])` (see `panel_from_draws`)."""
    return panel_from_draws(draw_panel(seed, kind_index, panel, days), kind_index, panel, level=level)


# The series of a panel and its reading.


def series_of(panel: Panel) -> scan.SeriesBuild:
    """The cell's series of a panel with fee, slippage and funding zero (A6.2).

    A coin's term is `w R` (on an exit day `R1`, the held part of the day), its drift-free term that term less
    `w` times the mean of its simple return, its centered term that term less `pbar` times the simple return, the
    centered series formed by `scan.centered_series`. `values` and `drift_free` are the sums over the coins over 10.
    """
    days_count = len(panel.v)
    days = np.arange(days_count, dtype=np.int64) * DAY_MS
    net = np.where(panel.exit_day, panel.R1, panel.w * panel.R1)
    simple = panel.R
    drift_free_terms = net - panel.w * simple.mean(axis=0)[None, :]
    pbar = panel.w.mean(axis=0)
    terms = {
        f"C{i}": scan.CoinTerms(
            days, np.ascontiguousarray(net[:, i]), np.ascontiguousarray(simple[:, i]), float(pbar[i])
        )
        for i in range(COINS)
    }
    centered = scan.centered_series(days, terms, COINS)
    return scan.SeriesBuild(
        coins=tuple(f"C{i}" for i in range(COINS)),
        days=days,
        values=net.sum(axis=1) / COINS,
        drift_free=drift_free_terms.sum(axis=1) / COINS,
        held_coin_days=int(np.count_nonzero(panel.w)),
        uncovered_coin_days=0,
        centered=centered,
    )


def _refuse_config(run_dir: Path) -> NoReturn:
    raise scan.ScanError("the synthetic check of Amendment 6 has no run folder")


def _refuse_load(config: dict[str, Any], row: Any) -> NoReturn:
    raise scan.ScanError("the synthetic check of Amendment 6 loads no market data")


# CHOICE: `StudySpec` has ten required fields. `item_2_of` reads the spec through `scan.is_covered` only (build brief
# 55a), so none of them enters z. Each takes the plainest value its type allows: the name for the logged name, 0
# planned cells, not fitted, no keys, eras, timeframes or cells, and callables that raise. `neighbours` stays at its
# default. The spec is never registered in `scan.STUDIES`.
SPEC = scan.StudySpec(
    name="a6_synthetic_check",
    logged_name="a6_synthetic_check",
    planned_cells=0,
    fitted=False,
    fitted_keys=(),
    eras=(),
    timeframes=(),
    cells=(),
    config_of=_refuse_config,
    load=_refuse_load,
    selection=scan.SELECTION_MODULE,
    place=1,
    centered=True,
)
LINE = scan.ModuleLine(scan.MODULE_FLOOR, scan.MODULE_LEVEL, (), 1)


def read_level(panel: Panel) -> dict[str, Any]:
    """The identity, the corrected z, the z on the drift-free series and the plain ratio of a level panel.

    `z` and `zOld` come from `scan.item_2_of` (the scan's own call path, N 1,000 and a program count of 0, neither of
    which enters z). `plain` is the mean of the centered series over its sample standard deviation (ddof 1) times the
    root of its number of days. A figure that is not a finite number is None. The kind is recorded by its index.
    """
    series = series_of(panel)
    centered = series.centered
    if centered is None:
        raise scan.ScanError("the series of the panel holds no centered series")
    identity = bool(
        len(centered) == len(series.drift_free)
        and abs(float(np.mean(centered)) - float(np.mean(series.drift_free))) <= IDENTITY_TOLERANCE
    )
    item, _ = scan.item_2_of(SPEC, series, 1000, 0, LINE)
    z = finite_or_none(item.figure.get("z"))
    z_old = finite_or_none(item.figure.get("onDriftFree", {}).get("z"))
    spread = float(np.std(centered, ddof=1)) if len(centered) > 1 else 0.0
    plain = finite_or_none(float(np.mean(centered)) / spread * math.sqrt(len(centered))) if spread > 0 else None
    # CHOICE: `kind` in a record is the kind's index (0 to 8), not its name, because the resume rule and the verdict
    # match each line to the next (kind, panel) in order. A `plain` of a series with no spread is null.
    return {"kind": panel.kind, "panel": panel.panel, "identity": identity, "z": z, "zOld": z_old, "plain": plain}


def read_sharpe(panel: Panel, boot_seed: int) -> dict[str, Any]:
    """The p of A6.3 part (a) for the cell of a panel against the ten coins held on every day at weight 1 / N."""
    series = series_of(panel)
    baseline = panel.R.mean(axis=1)
    p, _, _, _ = scan.sharpe_difference_p(series.values, baseline, seed=boot_seed)
    return {"kind": panel.kind, "panel": panel.panel, "p": float(p)}


# The parts.


def _part_total(part: str) -> int:
    return len(KIND_NAMES) * N_LEVEL if part == "level" else N_SHARPE


def _expected_at(part: str, index: int) -> tuple[int, int]:
    """The (kind, panel) of the `index`-th panel line of a part."""
    if part == "level":
        return index // N_LEVEL, index % N_LEVEL
    return SHARPE_PARTS[part], index


def _record_at(part: str, kind: int, panel: int) -> dict[str, Any]:
    if part == "level":
        return read_level(make_panel(LEVEL_SEED, kind, panel, days=DAYS))
    return read_sharpe(make_panel(SHARPE_SEED, kind, panel, days=DAYS, level=False), BOOT_SEED)


def _sha256_of(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def header_for(part: str) -> dict[str, Any]:
    """The header line of a part's file: what the running code would write."""
    # CHOICE: `seeds` is an object with the keys `level`, `sharpe` and `boot` (the module's `LEVEL_SEED`,
    # `SHARPE_SEED` and `BOOT_SEED`), all three whatever the part.
    return {
        "part": part,
        "seeds": {"level": LEVEL_SEED, "sharpe": SHARPE_SEED, "boot": BOOT_SEED},
        "days": DAYS,
        "resamples": scan.RESAMPLES,
        "calibrateSha256": _sha256_of(__file__),
        "scanSha256": _sha256_of(scan.__file__),
        "statsSha256": _sha256_of(r4_stats.__file__),
        "numpy": np.__version__,
    }


def _line_of(value: object) -> bytes:
    return (json.dumps(value, allow_nan=False) + "\n").encode("utf-8")


def _whole_lines(data: bytes) -> tuple[list[bytes], bool]:
    """The whole lines of `data` (each without its newline) and whether the data ends on a newline."""
    pieces = data.split(b"\n")
    return pieces[:-1], pieces[-1] == b""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_next(record: object, part: str, index: int) -> bool:
    if not isinstance(record, dict):
        return False
    kind, panel = _expected_at(part, index)
    return (
        _is_int(record.get("kind"))
        and _is_int(record.get("panel"))
        and record["kind"] == kind
        and record["panel"] == panel
    )


def _resume(path: Path, part: str, header: dict[str, Any]) -> int:
    """Check the part's file, drop a last line without its newline, write the header when none is there.

    Returns the number of panel lines already whole. Refuses the folder (exit 2) for a header that differs from the
    running code's, a line that does not parse, a line that is not the next panel in order, or too many lines.
    """
    if not path.exists():
        path.write_bytes(_line_of(header))
        return 0
    data = path.read_bytes()
    lines, complete = _whole_lines(data)
    if not complete:
        with path.open("r+b") as handle:
            handle.truncate(sum(len(line) + 1 for line in lines))
    if not lines:
        path.write_bytes(_line_of(header))
        return 0
    try:
        first = json.loads(lines[0].decode("utf-8"))
    except ValueError as exc:
        raise CheckError(2, f"{path.name}: the header line does not parse") from exc
    if first != header:
        raise CheckError(2, f"{path.name}: the header differs from the header of the running code")
    panel_lines = lines[1:]
    if len(panel_lines) > _part_total(part):
        raise CheckError(2, f"{path.name}: more lines than the part holds")
    for index, raw in enumerate(panel_lines):
        try:
            record = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise CheckError(2, f"{path.name}: line {index + 2} does not parse") from exc
        if not _is_next(record, part, index):
            raise CheckError(2, f"{path.name}: line {index + 2} is not the next panel in order")
    return len(panel_lines)


def run_part(part: str, out_dir: str | Path) -> int:
    """Run one part into `out_dir`, resuming after the last whole line. Returns 0 when the part is whole."""
    if part not in PART_NAMES:
        raise CheckError(2, f"unknown part {part}")
    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        raise CheckError(2, f"{out} is not a folder")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"a6-{part}.jsonl"
    total = _part_total(part)
    done = _resume(path, part, header_for(part))
    started = time.perf_counter()
    # CHOICE: progress goes to standard error once for every hundredth of the part (a count and the seconds so far,
    # no figure), and once more when the part is whole.
    step = max(1, total // 100)
    with path.open("ab") as handle:
        for index in range(done, total):
            kind, panel = _expected_at(part, index)
            handle.write(_line_of(_record_at(part, kind, panel)))
            handle.flush()
            if (index + 1) % step == 0 and index + 1 < total:
                print(f"{part}: {index + 1} of {total} panels, {time.perf_counter() - started:.0f} s", file=sys.stderr)
    print(f"{part}: {total} of {total} panels, {time.perf_counter() - started:.0f} s", file=sys.stderr)
    return 0


# The verdict.


def _is_number(value: object) -> bool:
    return finite_or_none(value) is not None


def _valid_record(part: str, record: dict[str, Any]) -> bool:
    if part == "level":
        return (
            isinstance(record.get("identity"), bool)
            and all(key in record for key in ("z", "zOld", "plain"))
            and all(record[key] is None or _is_number(record[key]) for key in ("z", "zOld", "plain"))
        )
    return _is_number(record.get("p"))


def _read_records(path: Path, part: str, total: int) -> list[dict[str, Any]]:
    """The panel records of a whole part file, or a refusal with exit 3."""
    if not path.exists():
        raise CheckError(3, f"{path.name}: the part is not whole (no file)")
    data = path.read_bytes()
    lines, complete = _whole_lines(data)
    if not complete or len(lines) < 1 + total:
        raise CheckError(3, f"{path.name}: the part is not whole")
    if len(lines) > 1 + total:
        raise CheckError(3, f"{path.name}: more lines than the part holds")
    records: list[dict[str, Any]] = []
    for index, raw in enumerate(lines[1:]):
        try:
            record = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise CheckError(3, f"{path.name}: line {index + 2} does not parse") from exc
        if not _is_next(record, part, index):
            raise CheckError(3, f"{path.name}: line {index + 2} is not the next panel in order")
        if not _valid_record(part, record):
            raise CheckError(3, f"{path.name}: line {index + 2} does not hold the figures of a panel")
        records.append(record)
    return records


def _level_figures(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    count = sum(1 for r in records if r["z"] is not None and r["z"] >= Z_LINE)
    count_old = sum(1 for r in records if r["zOld"] is not None and r["zOld"] >= Z_LINE)
    plains = [r["plain"] for r in records]
    spread = None
    if n > 1 and all(p is not None for p in plains):
        spread = finite_or_none(float(np.std(np.asarray(plains, dtype=float), ddof=1)))
    return {
        "identityMisses": sum(1 for r in records if r["identity"] is not True),
        "count": count,
        "countOld": count_old,
        "share": count / n,
        "shareOld": count_old / n,
        "spread": spread,
    }


# CHOICE: the checks of exit 2 (the file of the verdict exists already, or a header differs from the running code's)
# run before those of exit 3 (a part is not whole, holds more lines than its count, a line does not parse or is not
# the next panel in order), the suggestion of the last review of the brief (note 2), which the brief's text does not
# forbid. A header line that does not parse counts as a header that differs, so it is exit 2. A middle line that does
# not parse is exit 3 (note 3), and so is a file that does not end on a newline, a missing file and a line whose
# figures are missing or are not numbers.
def run_verdict(out_dir: str | Path) -> Path:
    """Read the four files and write `a6-check.json` once. Prints nothing of the verdict."""
    out = Path(out_dir)
    target = out / CHECK_FILE
    if target.exists():
        raise CheckError(2, f"{CHECK_FILE} exists already")
    headers = {part: header_for(part) for part in PART_NAMES}
    for part in PART_NAMES:
        path = out / f"a6-{part}.jsonl"
        if not path.exists():
            continue
        lines, _ = _whole_lines(path.read_bytes())
        if not lines:
            continue
        try:
            first = json.loads(lines[0].decode("utf-8"))
        except ValueError:
            first = None
        if first != headers[part]:
            raise CheckError(2, f"{path.name}: the header differs from the header of the running code")
    records = {part: _read_records(out / f"a6-{part}.jsonl", part, _part_total(part)) for part in PART_NAMES}
    level_records = records["level"]
    level: dict[str, Any] = {}
    printed: dict[str, Any] = {}
    sharpe: dict[str, Any] = {}
    for kind, name in enumerate(KIND_NAMES):
        figures = _level_figures(level_records[kind * N_LEVEL : (kind + 1) * N_LEVEL])
        if kind == REVERSAL:
            printed[name] = figures
            continue
        figures["levelPass"] = LEVEL_BAND[0] <= figures["count"] <= LEVEL_BAND[1]
        figures["spreadPass"] = figures["spread"] is not None and SPREAD_BAND[0] <= figures["spread"] <= SPREAD_BAND[1]
        level[name] = figures
    for part, kind in SHARPE_PARTS.items():
        count = sum(1 for r in records[part] if r["p"] <= P_LINE)
        sharpe[KIND_NAMES[kind]] = {"count": count, "sharpePass": SHARPE_BAND[0] <= count <= SHARPE_BAND[1]}
    passed = all(
        figures["identityMisses"] == 0 and figures["levelPass"] and figures["spreadPass"] for figures in level.values()
    ) and all(figures["sharpePass"] for figures in sharpe.values())
    result = {
        "mark": MARK,
        "constants": {
            "days": DAYS,
            "coins": COINS,
            "nLevel": N_LEVEL,
            "nSharpe": N_SHARPE,
            "resamples": scan.RESAMPLES,
            "tDf": T_DF,
            "clip": CLIP,
            "beta": BETA,
            "svPhi": SV_PHI,
            "svSd": SV_SD,
            "vMax": V_MAX,
            "stateSwitch": STATE_SWITCH,
            "sigma": list(SIGMA),
            "zLine": Z_LINE,
            "pLine": P_LINE,
            "levelBand": list(LEVEL_BAND),
            "spreadBand": list(SPREAD_BAND),
            "sharpeBand": list(SHARPE_BAND),
            "identityTolerance": IDENTITY_TOLERANCE,
        },
        "seeds": {"level": LEVEL_SEED, "sharpe": SHARPE_SEED, "boot": BOOT_SEED},
        "headers": headers,
        "level": level,
        "printed": printed,
        "sharpe": sharpe,
        "verdict": "PASS" if passed else "FAIL",
    }
    text = json.dumps(result, indent=2, allow_nan=False) + "\n"
    try:
        with target.open("x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError as exc:
        raise CheckError(2, f"{CHECK_FILE} exists already") from exc
    return target


# The probe.


def run_probe(out_dir: str | Path) -> Path:
    """Time one level panel of each kind and one Sharpe panel of kind 0 on `PROBE_SEED`, and write seconds only."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    make_seconds: dict[str, float] = {}
    read_seconds: dict[str, float] = {}
    for kind, name in enumerate(KIND_NAMES):
        began = time.perf_counter()
        panel = make_panel(PROBE_SEED, kind, 0, days=DAYS)
        made = time.perf_counter()
        read_level(panel)
        make_seconds[name] = made - began
        read_seconds[name] = time.perf_counter() - made
    began = time.perf_counter()
    sharpe_panel = make_panel(PROBE_SEED, PLAIN, 0, days=DAYS, level=False)
    made = time.perf_counter()
    read_sharpe(sharpe_panel, PROBE_SEED)
    sharpe_make = made - began
    sharpe_read = time.perf_counter() - made
    # CHOICE: the file also holds the seconds a whole part would take on one core at the probe's rates, per part
    # (`level`: the nine kinds, `N_LEVEL` panels each, and the three Sharpe parts: `N_SHARPE` panels each), because the
    # brief says the lead's estimate is to be replaced by the probe. They are seconds like the rest.
    level_one = sum(make_seconds.values()) + sum(read_seconds.values())
    sharpe_one = sharpe_make + sharpe_read
    projected = {"level": level_one * N_LEVEL}
    projected.update({part: sharpe_one * N_SHARPE for part in SHARPE_PARTS})
    result = {
        "mark": MARK,
        "seconds": {
            "makePanel": make_seconds,
            "readLevel": read_seconds,
            "makeSharpePanel": sharpe_make,
            "readSharpe": sharpe_read,
            "projectedPart": projected,
        },
    }
    target = out / PROBE_FILE
    target.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.calibrate_a6", description=MARK)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--part", choices=PART_NAMES, help="run one resumable part of the check")
    mode.add_argument("--verdict", action="store_true", help="read the four part files and write a6-check.json once")
    mode.add_argument("--probe", action="store_true", help="time one panel of each kind on the probe seed")
    parser.add_argument("--out", required=True, help="the folder of the part files")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.probe:
            run_probe(args.out)
            return 0
        if args.verdict:
            target = run_verdict(args.out)
            print(f"written: {target}")
            return 0
        return run_part(args.part, args.out)
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    # `-m` runs this file as `__main__`. The module imported elsewhere is the same code, so call the entry point here.
    raise SystemExit(main())
