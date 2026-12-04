"""The lines of the calibration of study T1, recomputed exactly. A committed script, as X1's `gate5_lines.py` was.

SANDBOX, calibration on synthetic data, no market data read, nothing charged.

The specification is "Calibration before the run" of `briefs/T1-time-series-exits-draft4.md`. Its figures were the
gate's arithmetic, written once. This module derives them again from their definitions, so the calibration code
(brief 30f2) can take its lines from here and a reader can see them printed:

- the offset line: `0.156 + z sqrt(0.987 / n)` on the mean normal score of a cell's rank among its 100 draws, `z` the
  normal quantile at `1 - 0.05 / 144`;
- the exact variance of that normal score, 0.987 at 100 draws;
- the tail lines: the smallest count `c` of panels with p at most `a` such that `P(Binomial(panels, 1.5 a) > c)` is at
  most `0.05 / 288`;
- the power of a tail line against a true tail of `factor` times the nominal.

The divisors are fixed by the specification whatever cells and panel counts run (the 8-cell fallback has 240 tail and
120 offset checks and keeps the same lines), so `TAIL_CHECKS` and `OFFSET_CHECKS` are constants here and every
function takes `n_checks` as given.

`python -m sandbox.calibrate_t1_lines` prints the table of lines at 300, 600 and 1,000 panels.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence

from scipy import stats

TAIL_CHECKS = 288
OFFSET_CHECKS = 144
ALPHA = 0.05
LEVELS = (0.01, 0.05)
TOLERANCE_FACTOR = 1.5
# The shift of a normal statistic that turns a nominal 1% tail into 1.5%: z(0.99) - z(1 - 0.015), to three decimals as
# the specification writes it.
SHIFT_FOR_1_5X = 0.156
# The exact variance of the normal score at 100 draws, to three decimals as the specification writes it.
SCORE_VARIANCE_SPEC = 0.987
DRAWS = 100
PANEL_COUNTS = (300, 600, 1_000)
FACTORS = (2.0, 3.0)

SPEC_OFFSET = {300: 0.351, 600: 0.294, 1_000: 0.263}
SPEC_TAIL = {(300, 0.01): 14, (300, 0.05): 40, (600, 0.01): 21, (600, 0.05): 70, (1_000, 0.01): 30, (1_000, 0.05): 106}
SPEC_POWER_1000_AT_001 = {2.0: 0.013, 3.0: 0.45}


def _check_count(name: str, value: object, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}")
    return value


def _check_level(level: float, ceiling: float) -> float:
    if isinstance(level, bool) or not isinstance(level, (int, float)) or not 0.0 < float(level) < ceiling:
        raise ValueError(f"level must be a number above 0 and below {ceiling}")
    return float(level)


def exact_score_variance(draws: int = DRAWS) -> float:
    """The exact variance of `Phi^-1((r - 0.5) / (draws + 1))` for r uniform on 1 to `draws + 1`.

    The scores are symmetric about 0 (r and `draws + 2 - r` are mirror images), so the variance is the mean square.
    The specification states 0.987 at 100 draws.
    """
    draws = _check_count("draws", draws)
    ranks = range(1, draws + 2)
    scores = [stats.norm.ppf((r - 0.5) / (draws + 1)) for r in ranks]
    return float(sum(s * s for s in scores) / len(scores))


def offset_line(panels_with_figure: int, n_checks: int = OFFSET_CHECKS, alpha: float = ALPHA) -> float:
    """`0.156 + z sqrt(0.987 / n)`, `z` the normal quantile at `1 - alpha / n_checks`, `n` the panels with a figure.

    The mean normal score of a cell, timeframe, kind and null is held to at most this value.
    """
    n = _check_count("panels_with_figure", panels_with_figure)
    n_checks = _check_count("n_checks", n_checks)
    alpha = _check_level(alpha, 1.0)
    z = float(stats.norm.ppf(1.0 - alpha / n_checks))
    return SHIFT_FOR_1_5X + z * math.sqrt(SCORE_VARIANCE_SPEC / n)


def tail_line(panels: int, level: float, n_checks: int = TAIL_CHECKS, alpha: float = ALPHA) -> int:
    """The smallest count `c` with `P(Binomial(panels, 1.5 level) > c) <= alpha / n_checks`.

    A count of panels with p at most `level` above `c` fails its check.
    """
    panels = _check_count("panels", panels)
    n_checks = _check_count("n_checks", n_checks)
    alpha = _check_level(alpha, 1.0)
    level = _check_level(level, 1.0 / TOLERANCE_FACTOR)
    target = alpha / n_checks
    p = TOLERANCE_FACTOR * level
    # The survival function is decreasing in c and starts above the target at c = 0 for any realistic input; the
    # first c at or below the target is found by search from the mean.
    c = int(stats.binom.ppf(1.0 - target, panels, p))
    while c > 0 and stats.binom.sf(c - 1, panels, p) <= target:
        c -= 1
    while stats.binom.sf(c, panels, p) > target:
        c += 1
    return c


def power_of_tail_line(panels: int, level: float, factor: float) -> float:
    """The chance that the tail line is exceeded when the true tail is `factor` times the nominal `level`."""
    panels = _check_count("panels", panels)
    level = _check_level(level, 1.0)
    if isinstance(factor, bool) or not isinstance(factor, (int, float)) or factor <= 0.0 or factor * level >= 1.0:
        raise ValueError("factor must be positive with factor * level below 1")
    line = tail_line(panels, level)
    return float(stats.binom.sf(line, panels, float(factor) * level))


def lines_table(panel_counts: Sequence[int] = PANEL_COUNTS) -> list[dict[str, float | int]]:
    """One row per panel count: the offset line and the tail lines at 0.01 and 0.05, as the calibration holds them."""
    rows: list[dict[str, float | int]] = []
    for panels in panel_counts:
        rows.append(
            {
                "panels": panels,
                "offset": round(offset_line(panels), 3),
                "tail001": tail_line(panels, 0.01),
                "tail005": tail_line(panels, 0.05),
            }
        )
    return rows


def format_table() -> str:
    """The text that the command prints: the lines, the spec's figures beside them, and the power figures."""
    out = [
        "T1 calibration lines (SANDBOX, synthetic, recomputed from their definitions)",
        f"tail checks {TAIL_CHECKS}, offset checks {OFFSET_CHECKS}, alpha {ALPHA}, "
        f"tolerance {TOLERANCE_FACTOR} x nominal",
        f"exact variance of the normal score at {DRAWS} draws: {exact_score_variance(DRAWS):.6f} "
        f"(spec {SCORE_VARIANCE_SPEC})",
        "",
        "panels  offset (spec)   tail 0.01 (spec)   tail 0.05 (spec)",
    ]
    for row in lines_table():
        panels = int(row["panels"])
        out.append(
            f"{panels:>6}  {row['offset']:.3f} ({SPEC_OFFSET[panels]:.3f})"
            f"   {row['tail001']:>4} ({SPEC_TAIL[(panels, 0.01)]:>3})"
            f"          {row['tail005']:>4} ({SPEC_TAIL[(panels, 0.05)]:>3})"
        )
    out.append("")
    out.append("power of a tail line at the stated factor of the nominal tail")
    for panels in PANEL_COUNTS:
        for level in LEVELS:
            cells = "  ".join(f"x{factor:g} {power_of_tail_line(panels, level, factor):.3f}" for factor in FACTORS)
            out.append(f"  {panels:>5} panels, level {level}: {cells}")
    out.append(f"  spec, 1,000 panels at 0.01: x2 {SPEC_POWER_1000_AT_001[2.0]}, x3 {SPEC_POWER_1000_AT_001[3.0]}")
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the table. Takes no argument."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("calibrate_t1_lines takes no argument", file=sys.stderr)
        return 2
    print(format_table())
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`, the same code as the imported module.
    raise SystemExit(main())
