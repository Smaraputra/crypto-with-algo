"""The constants of rules 7 to 10 of horizon-zf1 (lock draft 12), in one place.

`estimate.py` defines no number of these rules itself: every one comes from here. The floor, the cap and the line of
rule 4 are defined once, in `spread.py`, and re-exported here under the names `estimate.py` uses.

IMPORTS: the standard library and `horizon.zf1.spread`, nothing else of the package. A later part extends this file and
never defines a constant a second time.
"""

from __future__ import annotations

from fractions import Fraction

from horizon.zf1 import spread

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
