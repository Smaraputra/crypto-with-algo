"""The constants of rules 2 to 11 of horizon-zf1 (lock draft 12) and the brackets of its text, in one place.

`estimate.py` and `skeleton.py` define no number of these rules themselves: every one comes from here. The floor, the
cap and the line of rule 4, and the span, the spread rule and the reference symbols, are defined once, in `spread.py`
and `data.py`, and re-exported here (a re-export is the other module's own object). A later part extends this file and
never defines a constant a second time.

THE BRACKETS are the values of the text that the lead fills from the checks C1 to C11 and the dry run before the
signature. Each is `None` until then. `bracket_problems()` names those still `None`, and `hold_problems()` names a hold
of rule 10 that disagrees with the hold of rule 6. Nothing reads a bracket from this module at run time in Part A1a:
every function that needs one takes it as an argument.

IMPORTS: the standard library, `horizon.zf1.spread` and `horizon.zf1.data`, nothing else of the package.
"""

from __future__ import annotations

import datetime as dt
from fractions import Fraction
from typing import Any

from horizon.zf1 import data, spread

# Rule 8 item 2, the same 0.10 as rule 4 item 4.
LINE = spread.SIZE_LINE_BPS
# Rule 4 item 5, the floor and the cap of S*_kv as parts of S_ref.
FLOOR_FACTOR = spread.FLOOR_FACTOR
CAP_FACTOR = spread.CAP_FACTOR
# Rule 7 item 3, the usable cells a week needs to be kept.
MIN_CELLS_WEEK = 5_000
# Rule 9 item 1 (x), the kept weeks a leg needs.
MIN_WEEKS = 12
# Rules 5 and 6, the clip of a unit's value, `[-CLIP, CLIP]` in bps.
CLIP = 50
# Rule 7 item 4, the upper bound of r+.
R_PLUS_MAX = 0.8
# Rule 7 item 5, the family level of the two legs.
FAMILY_ALPHA = 0.05
# Rule 7 item 5, `t.ppf(1 - FAMILY_ALPHA / INTERVAL_SPLIT, n - 1)`: two sides, two legs.
INTERVAL_SPLIT = 4
# Rule 9 item 1 (y), the largest share of units with an undefined reference in a class (20%).
UNDEFINED_SHARE_MAX = Fraction(1, 5)
# Rule 9 item 1 (y), the largest gap between the two classes' shares (5 points).
UNDEFINED_GAP_MAX = Fraction(1, 20)
# Rule 9 item 1 (z) and rule 11 item 6, the smallest recovery factor of a judged leg.
RECOVERY_MIN = 0.5
# Rule 10, the width of a histogram bin in bps.
MEDIAN_BIN_BPS = Fraction(1, 100)
# Rule 7 item 7, the legs: M the maker markout, T the taker delay drift.
LEGS = ("M", "T")

# ---------------------------------------------------------------- Part A1a: rules 2 to 11

# Rule 2 item 2, the last day the study opens (re-export of `data.HARD_LAST`).
HARD_LAST = data.HARD_LAST
# Rule 2 item 3, the first millisecond that is never opened (re-export of `data.NOTHING_FROM_MS`).
NOTHING_FROM_MS = data.NOTHING_FROM_MS
# Rule 4 item 2, the minutes a market-week needs for a measured spread (re-export).
SPREAD_MIN_MINUTES = spread.SPREAD_MIN_MINUTES
# Rule 4 item 2 and rule 11 item 1, the largest gap in ms between the last buy and last sell of a minute (re-export).
MAX_TS_GAP_MS = spread.MAX_TS_GAP_MS
# Rule 4 item 3, the symbols whose median spread is S_ref (re-export).
REFERENCE_SYMBOLS = spread.REFERENCE_SYMBOLS
# Rule 2 item 6 (a), the coverage a market-week needs, exact so that the boundary at 0.80 is exact in Part A2.
COVER_MIN = Fraction(4, 5)
# Rule 4 item 1, STALE in microseconds.
STALE_US = 5_000_000
# Rule 5, H in microseconds.
H_US = 1_000_000
# Rule 7 item 1, the length of a cell's minute in microseconds.
MINUTE_US = 60_000_000
# Rule 9 item 2, two consecutive prints whose prices differ by more than this factor are counted and listed.
JUMP_FACTOR = 5
# Brief zf1-03 Part A1a, the window guard: an event clock lies within six hours of its block time, else the run stops.
# Carried to the next lock errata draft.
CLOCK_SLACK_US = 21_600_000_000
# Rule 6, the two forms of the C6 bracket: the taker event by order id, or by taker account, side and clock.
EVENT_RULES = ("order", "side")
# Rule 10, "both at 300 ms, both at 140 ms": leg T with both classes at one hold.
VIEW_T_HOLDS_US = (300_000, 140_000)
# Rule 10 (c), class Z at 600 ms.
Z_LONG_HOLD_US = 600_000
# Rule 10 (e), the levels of g for PLUS, ADV and OTHER at their documented taker hold, 300 ms.
OTHER_CLASS_HOLD_US = 300_000
# Rule 10, the spread-free drift starts "one microsecond before the event".
DRIFT_EDGE_US = 1
# Rule 10, "Leg M at 100 ms, 5 s and 30 s".
M_VIEW_HORIZONS_US = (100_000, 5_000_000, 30_000_000)
# Rule 10, the band edges of the size cut in USD.
# CHOICE: each band is `[lower, upper)`: the text's "under 1,000" puts 1,000 in the next band, and "100,000 USD and
# above" puts 100,000 in the top band, so each band holds its lower edge.
SIZE_BANDS_USD = (1_000, 10_000, 100_000)
# Rule 10, "without 2025-10-10".
VIEW_DROPPED_DAY = dt.date(2025, 10, 10)
# Rule 10, the ten markets with the most weight.
TOP_MARKETS = 10
# Rule 10, the line in bps of the twenty markets with the most weight.
LINE_MARKETS = 20
# Rule 10, the ten largest accounts of each class.
TOP_ACCOUNTS = 10
# Rule 11 item 2, setting N (narrow) and W (wide), each `(VOL, HALF)`.
DRY_SETTINGS = {"N": (1.0, 0.3), "W": (3.0, 2.5)}
# Rule 11 item 2, `HALF_k = HALF x (1 + (market_id mod 4))` and the same for VOL.
DRY_MARKET_MOD = 4
# Rule 11 item 2, the price of a print is `round(10^9 x exp(...))`.
DRY_PRICE_SCALE = 10**9
# Rule 11 item 3, the null runs: seeds 1 to 20 at setting N and 27 to 36 at setting W.
NULL_SEEDS = {"N": tuple(range(1, 21)), "W": tuple(range(27, 37))}
# Rule 11 item 3, the most intervals that may exclude zero per setting (at most 2 of 20, at most 1 of 10).
NULL_MAX_EXCLUDING = {"N": 2, "W": 1}
# Rule 11 item 4, the planted maker runs, seeds 21 to 23 at setting N.
PLANT_M_SEEDS = (21, 22, 23)
# Rule 11 item 5, the planted taker runs, seeds 24 to 26 at setting N.
PLANT_T_SEEDS = (24, 25, 26)
# Rule 11 items 4 and 5, the plant is 0.20 on the scaled values.
PLANT_SIZE = 0.20
# Rule 11 item 4, the maker plant starts 100 ms after the print.
PLANT_M_DELAY_US = 100_000
# Rule 11 item 5, the taker plant starts 150 ms before the event.
PLANT_T_LEAD_US = 150_000

# ---------------------------------------------------------------- the brackets (the lead fills them before signing)

# Rule 2 item 2, `SPAN_FIRST = [a Monday, from C2]`, moved later where C10 says so (checks C2, C10).
SPAN_FIRST: dt.date | None = None
# Rule 2 item 2, `EXCLUDED_MONTHS = [months from C4 and C7, or NONE]` (checks C4, C7). `()` is the answer NONE.
EXCLUDED_MONTHS: tuple[str, ...] | None = None
# Rule 3 item 1, `[transaction_time ..., from C4]`, the name of the event clock column (check C4).
CLOCK_COLUMN: str | None = None
# Rule 3 item 1, `[unit, from C4]`, the unit of the event clock, `us` or `ms` (check C4).
CLOCK_UNIT: str | None = None
# Rule 3 item 5, `[maker fee column name, C1]` (check C1).
MAKER_FEE_COLUMN: str | None = None
# Rule 3 item 5, `[taker fee column name, C1]` (check C1).
TAKER_FEE_COLUMN: str | None = None
# Rule 3 item 5, the four sets `[PREMIUM_MAKER set, C2]`, `[PREMIUM_TAKER set, C2]`, `[PLUS set, C2]` and
# `[ADV set, C2]` (check C2), as a mapping in the form of the sets file: {"maker": {"P": [...], "PLUS": [...], "ADV":
# [...]}, "taker": {...}}.
FEE_SETS: dict[str, dict[str, list[str]]] | None = None
# Rule 6, `[C6: kept as written, or market, taker account, side and x]`, one of EVENT_RULES (check C6).
TAKER_EVENT_RULE: str | None = None
# Rule 6, `D_Z = 300,000` microseconds as documented, `[C10: kept as documented, or the dated values C10 finds]`. Filled
# from check C10 and never defaulted: the documented value is 300_000.
D_Z: int | None = None
# Rule 6, `D_P = 140,000` microseconds as documented (check C10). Filled from the check, never defaulted: the documented
# value is 140_000.
D_P: int | None = None
# Rule 8 item 6, `[M and T, or M alone, or T alone, from C4 and C8]` (checks C4, C8).
REGISTERED_LEGS: tuple[str, ...] | None = None
# Rule 2 item 4, `NON_CRYPTO = [market ids with their symbols, from C5]` (check C5).
NON_CRYPTO: dict[int, str] | None = None
# Rule 4 item 3, `S_REF = [bps, from C11]` (check C11).
S_REF: float | None = None
# Rule 4 item 4, `SHARE = 0.10 / S_ref = [number, from C11]` (check C11).
SHARE: float | None = None
# Rule 9 item 1 (z), `RECOVERY_M = [from the dry run]` (rule 11).
RECOVERY_M: float | None = None
# Rule 9 item 1 (z), `RECOVERY_T = [from the dry run]` (rule 11).
RECOVERY_T: float | None = None
# Rule 9 item 1 (z), `RECOVERY_M_BES = [from the dry run]`, BTC, ETH and SOL alone (rule 11).
RECOVERY_M_BES: float | None = None
# Rule 9 item 1 (z), `RECOVERY_T_BES = [from the dry run]`, BTC, ETH and SOL alone (rule 11).
RECOVERY_T_BES: float | None = None
# Rule 12, `[tag and image id]`, the tag of the research image.
IMAGE_TAG: str | None = None
# Rule 12, `[tag and image id]`, the id of the research image.
IMAGE_ID: str | None = None
# Rule 12, `--memory [cap]`.
MEMORY_CAP: str | None = None
# Rule 12, the archive folder `[path]`.
ARCHIVE_PATH: str | None = None
# Rule 12, the writable output folder `[output path]`.
OUTPUT_PATH: str | None = None
# `STRUCK_LEGS` is Part D1's and is not defined here.

BRACKETS = (
    "SPAN_FIRST",
    "EXCLUDED_MONTHS",
    "CLOCK_COLUMN",
    "CLOCK_UNIT",
    "MAKER_FEE_COLUMN",
    "TAKER_FEE_COLUMN",
    "FEE_SETS",
    "TAKER_EVENT_RULE",
    "D_Z",
    "D_P",
    "REGISTERED_LEGS",
    "NON_CRYPTO",
    "S_REF",
    "SHARE",
    "RECOVERY_M",
    "RECOVERY_T",
    "RECOVERY_M_BES",
    "RECOVERY_T_BES",
    "IMAGE_TAG",
    "IMAGE_ID",
    "MEMORY_CAP",
    "ARCHIVE_PATH",
    "OUTPUT_PATH",
)


def _current(name: str) -> Any:
    return globals()[name]


def bracket_problems() -> tuple[str, ...]:
    """The names of the brackets whose value is still `None`, in `BRACKETS` order."""
    return tuple(name for name in BRACKETS if _current(name) is None)


def hold_problems() -> tuple[str, ...]:
    """Check C10: a dated change of a hold changes "every place that states a hold". When `D_Z` and `D_P` are both
    filled, the names of the constants that no longer agree with them: `VIEW_T_HOLDS_US` when it differs from
    `(D_Z, D_P)` and `OTHER_CLASS_HOLD_US` when it differs from `D_Z`. `Z_LONG_HOLD_US` (rule 10 (c)) names no hold, so
    it is not checked. `()` while either hold is `None`."""
    # CHOICE: a problem word is the name of the constant that disagrees.
    d_z, d_p = _current("D_Z"), _current("D_P")
    if d_z is None or d_p is None:
        return ()
    out: list[str] = []
    if _current("VIEW_T_HOLDS_US") != (d_z, d_p):
        out.append("VIEW_T_HOLDS_US")
    if _current("OTHER_CLASS_HOLD_US") != d_z:
        out.append("OTHER_CLASS_HOLD_US")
    return tuple(out)
