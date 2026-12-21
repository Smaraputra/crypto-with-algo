"""The pin of Part A1c (phase 1): one sha256 over everything the A1b pass returns, on one synthetic fixture.

Part A1c extends `accumulate.run_pass` with view specs and account counts. It may not change a bit of what the A1b pass
returns, so this test fixes that result before any change: it builds ONE fixture, runs the return-free pass and the
priced pass with a fixed synthetic source and `eligible`, and compares the sha256 of their results with `PINNED_DIGEST`.
The fixture is synthetic and the test reads no real data.

THE FIXTURE. Eight consecutive day files from Monday 2025-01-20 (the span's first day, so the first judged week W1 runs
over the first seven) and market 1 and market 2, both perp. Day 1 to day 3 hold the blocks of the A1b hand tests: leg M
blocks and leg T blocks with a unit of every class (Z, P, PLUS, ADV and OTHER, two of Z and two of P in each M block),
a clip block of each leg (values far above CLIP, so the clipped counts of both legs and both classes are above zero),
lone prints whose references are undefined, one cell of leg M and one cell of leg T whose two units sit in two different
files (a cell that is pending after the first window and flushed by the second), and, in market 2, one jump (a price
ratio of 6.1 against the limit of 5). The days 4 to 7 hold one filler print each, so the day list stays consecutive and
the eighth day, a Monday, opens a second week W2 that is NOT in `eligible`: its units of classes Z and P are the judged
units outside the list, in both legs. `eligible` holds (market 1, W1) and (market 2, W1).

THE DIGEST covers, in this fixed order and each entry framed by its label, its dtype and shape (arrays) and its length:
1. the arrays of the `Tally` of the return-free pass (`tally_arrays` of the A1b support: week, market, judged_prints,
   covered, then for the legs M and T n_def_a, n_def_b, n_undef_a, n_undef_b, cells, units_by_class, w_sum), then its
   `market_scope`;
2. the same for the `Tally` of the priced pass;
3. the judged `Sums` of the priced pass, leg M then leg T (`sums_arrays` of the A1b support: week, market, sum_wd,
   sum_w, cells, s_star, n_def_a, n_def_b, n_undef_a, n_undef_b, sum_clip_a, sum_clip_b);
4. `clipped` of the priced pass (`json.dumps` of the sorted `[leg, class label, count]` lists);
5. `outside_eligible` of the priced pass (`json.dumps` of its sorted items);
6. the jump record (`json.dumps` of `[count, [[market, day, count], ...]]`);
7. `json.dumps(skeleton_counts.as_dict(), sort_keys=True)` of the return-free pass, then of the priced pass;
8. `complete` of the return-free pass, then of the priced pass, as text.

`PINNED_DIGEST` is the digest of the research image on the research server. The float bytes go through `numpy.log`,
which may differ by an ulp on another CPU, so a mismatch elsewhere is not by itself a defect. While `PINNED_DIGEST` is
None the test fails with the message `pin digest <hex>` (the digest of synthetic data), which is how it is read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import numpy as np

from horizon.zf1 import accumulate, estimate, fields, lock
from tests.test_horizon_zf1_a1_skeleton_support import consecutive, micros
from tests.test_horizon_zf1_a1b_support import (
    D1,
    D2,
    D3,
    FEE_ADV,
    FEE_OTHER,
    FEE_P,
    FEE_PLUS,
    FEE_Z,
    W1,
    Fill,
    Scenario,
    block,
    fill,
    sums_arrays,
    t_block,
    tally_arrays,
)

# Re-pinned for brief 07 (lock draft 25): the skeleton counts now hold `events_p_by_fee` and `events_p_fee_mixed`. With
# those two keys left out of the counts the digest is the earlier pin c2cb1ef60c1e13faddcde8a43cf9c4f18183f298a4b69976
# bf3b25577b0af1a5 (research lead, 2026-12-20, on the Mac, where the earlier pin also held), so nothing else changed.
PINNED_DIGEST: str | None = "b399298c21c99d4d170f726ccb3b37ab9cbd96d2d56c13891c27ec1fcb861b5b"

W2 = W1 + 7
D8 = D1 + dt.timedelta(days=7)  # a Monday: the first day of the week W2, which is not in `eligible`
FILLER_DAYS = consecutive(D3 + dt.timedelta(days=1), 4)
ELIGIBLE = {(1, W1): 2.5, (2, W1): 1.75}

_Units = list[tuple[int, int, int, float]]


# ---------------------------------------------------------------- the fixture


class _Ids:
    """Fresh print ids from one counter for the whole fixture, so no (market, id) pair repeats."""

    def __init__(self) -> None:
        self.last = 0

    def take(self, count: int) -> int:
        """The first of `count` fresh consecutive ids."""
        first = self.last + 1
        self.last += count
        return first


def _m_block(ids: _Ids, day: dt.date, t0: int, market: int, a: float, b: float, units: _Units) -> list[Fill]:
    """An M block of the A1b support. `units` are `(ms after t0, side, maker fee value, price)`, the references are a
    +1 print at `a` and a -1 print at `b`."""
    first = ids.take(len(units) + 2)
    numbered = [(first + k, ms, side, fee, price) for k, (ms, side, fee, price) in enumerate(units)]
    return block(day, t0, ref_id=first + len(units), a=a, b=b, units=numbered, market=market)


def _t_block(ids: _Ids, day: dt.date, t0: int, market: int, a: float, b: float, events: _Units) -> list[Fill]:
    """A T block of the A1b support. `events` are `(ms after t0, side, taker fee value, price)`, the references are a
    +1 print at `a` and a -1 print at `b`."""
    first = ids.take(len(events) + 2)
    numbered = [(first + k, ms, side, fee, price) for k, (ms, side, fee, price) in enumerate(events)]
    return t_block(day, t0, ref_id=first + len(events), a=a, b=b, events=numbered, market=market)


def _maker_units(p: int) -> _Units:
    """Seven units: two of Z, two of P, one each of PLUS, ADV and OTHER. With references p and p + 20, mid is p + 10."""
    return [
        (0, 1, FEE_Z, p),
        (5, -1, FEE_Z, p + 30),
        (10, 1, FEE_P, p + 40),
        (15, -1, FEE_P, p + 10),
        (20, 1, FEE_PLUS, p + 20),
        (25, -1, FEE_ADV, p + 15),
        (30, 1, FEE_OTHER, p + 5),
    ]


def _taker_events(p: int) -> _Units:
    """Five events, one of each taker class. With references p and p + 10, mid is p + 5."""
    return [
        (500, 1, FEE_Z, p + 20),
        (510, -1, FEE_P, p - 30),
        (520, 1, FEE_PLUS, p + 5),
        (530, -1, FEE_ADV, p + 12),
        (540, 1, FEE_OTHER, p + 8),
    ]


def _standard(ids: _Ids, day: dt.date, hour: int, market: int, p: int) -> list[Fill]:
    """An M block at `hour`:00 and a T block at `hour`:10 of one market, the prices around `p`."""
    return [
        *_m_block(ids, day, micros(day, hour), market, p, p + 20, _maker_units(p)),
        *_t_block(ids, day, micros(day, hour, 10), market, p, p + 10, _taker_events(p)),
    ]


def _clip_blocks(ids: _Ids, day: dt.date) -> list[Fill]:
    """Market 1, mid 10,000 in leg M and 10,005 in leg T: values of hundreds of bps in both legs and both classes."""
    maker = [
        (0, 1, FEE_Z, 10_000),
        (10, -1, FEE_Z, 10_150),
        (20, 1, FEE_P, 10_300),
        (30, -1, FEE_P, 9_700),
    ]
    taker = [
        (500, 1, FEE_Z, 10_300),
        (510, -1, FEE_P, 9_700),
    ]
    return [
        *_m_block(ids, day, micros(day, 13), 1, 10_300, 9_700, maker),
        *_t_block(ids, day, micros(day, 13, 10), 1, 10_000, 10_010, taker),
    ]


def _lone_prints(ids: _Ids, day: dt.date) -> list[Fill]:
    """Two prints of market 1 hours from any other: every reference of theirs is undefined, in both legs."""
    first = ids.take(2)
    return [
        fill(day, first, micros(day, 16), 10_000, side=1, maker_fee=FEE_Z, taker_fee=FEE_P),
        fill(day, first + 1, micros(day, 16, 30), 10_000, side=-1, maker_fee=FEE_P, taker_fee=FEE_Z),
    ]


def _cells_across_files(ids: _Ids, d1: dt.date, d2: dt.date) -> list[Fill]:
    """Market 1. Leg M: a Z unit in the file of d1 at 23:59:30 and a P unit in the file of d2 at 23:59:45 of d1, one
    minute, so its cell is pending after the window of d1 and is flushed by the window of d2. Leg T: the same with a Z
    event at 23:57:10.5 in the file of d1 and a P event at 23:57:20.55 in the file of d2. The two references of each
    unit sit in its own file, before it."""
    m = ids.take(6)
    t = ids.take(6)
    return [
        fill(d1, m, micros(d1, 23, 59, 30), 10_000, side=1, maker_fee=FEE_Z),
        fill(d1, m + 1, micros(d1, 23, 59, 30, 500_000), 10_000, side=1),
        fill(d1, m + 2, micros(d1, 23, 59, 30, 800_000), 10_010, side=-1),
        fill(d2, m + 3, micros(d1, 23, 59, 45), 10_040, side=-1, maker_fee=FEE_P),
        fill(d2, m + 4, micros(d1, 23, 59, 45, 200_000), 10_020, side=1),
        fill(d2, m + 5, micros(d1, 23, 59, 45, 500_000), 10_030, side=-1),
        fill(d1, t, micros(d1, 23, 57, 10), 10_000, side=1),
        fill(d1, t + 1, micros(d1, 23, 57, 10, 100_000), 10_010, side=-1),
        fill(d1, t + 2, micros(d1, 23, 57, 10, 500_000), 10_015, side=1, taker_fee=FEE_Z),
        fill(d2, t + 3, micros(d1, 23, 57, 20), 10_020, side=1),
        fill(d2, t + 4, micros(d1, 23, 57, 20, 100_000), 10_030, side=-1),
        fill(d2, t + 5, micros(d1, 23, 57, 20, 550_000), 10_040, side=-1, taker_fee=FEE_P),
    ]


def _jump(ids: _Ids, day: dt.date) -> list[Fill]:
    """Market 2 (prices near 20,000): a print at 5,000 (a ratio of 4 to the print before it) and one second later a
    print at 30,500 (a ratio of 6.1 to it, so one jump, and 1.5 to the market's next print)."""
    first = ids.take(2)
    return [
        fill(day, first, micros(day, 15), 5_000, market=2, side=1),
        fill(day, first + 1, micros(day, 15, 0, 1), 30_500, market=2, side=-1),
    ]


def _fixture_fills() -> list[Fill]:
    ids = _Ids()
    fills: list[Fill] = []
    # day 1: market 1 (prices near 10,000) and market 2 (near 20,000), the clip blocks, the cells across files
    fills += _standard(ids, D1, 12, 1, 10_000)
    fills += _clip_blocks(ids, D1)
    fills += _standard(ids, D1, 12, 2, 20_000)
    fills += _cells_across_files(ids, D1, D2)
    # day 2: another block of each market and the two prints with undefined references
    fills += _standard(ids, D2, 12, 1, 10_007)
    fills += _standard(ids, D2, 12, 2, 20_011)
    fills += _lone_prints(ids, D2)
    # day 3: the third window, and the jump of market 2
    fills += _standard(ids, D3, 12, 1, 10_013)
    fills += _standard(ids, D3, 11, 2, 20_017)
    fills += _jump(ids, D3)
    # days 4 to 7: one filler print each of market 1, class OTHER on both sides
    for day in FILLER_DAYS:
        fills.append(fill(day, ids.take(1), micros(day, 12), 10_000, side=1))
    # day 8, a Monday: market 2 in the week W2, which is not in `eligible`
    fills += _standard(ids, D8, 12, 2, 20_003)
    return fills


# ---------------------------------------------------------------- what the fixture must contain


def _usable_rows(sums: estimate.Sums) -> set[tuple[int, int]]:
    rows = zip(sums.week.tolist(), sums.market.tolist(), sums.cells.tolist(), strict=True)
    return {(week, market) for week, market, cells in rows if cells > 0}


def _assert_the_fixture_covers_the_pin(free: accumulate.PassResult, priced: accumulate.PassResult) -> None:
    assert free.sums is None
    assert priced.sums is not None
    assert priced.clipped is not None
    assert priced.outside_eligible is not None
    assert priced.jumps is not None
    # at least one clipped value in each leg, and in each class of each leg
    assert sorted(priced.clipped) == [("M", "P"), ("M", "Z"), ("T", "P"), ("T", "Z")]
    assert all(count > 0 for count in priced.clipped.values()), priced.clipped
    assert priced.jumps.count > 0
    assert all(count > 0 for count in priced.outside_eligible.values()), priced.outside_eligible
    assert sorted(priced.outside_eligible) == ["M", "T"]
    # a market-week with usable cells in both legs
    assert _usable_rows(priced.sums["M"]) & _usable_rows(priced.sums["T"])
    classes = list(range(fields.NULL_BEFORE_SPAN))
    for leg in lock.LEGS:
        counts = priced.tally.legs[leg]
        assert (counts.units_by_class[:, classes].sum(axis=0) > 0).all(), leg
        assert counts.n_def_a.sum() > 0 and counts.n_def_b.sum() > 0, leg
        assert counts.n_undef_a.sum() > 0 and counts.n_undef_b.sum() > 0, leg


# ---------------------------------------------------------------- the digest


def _feed(hasher: hashlib._Hash, label: str, payload: bytes) -> None:
    hasher.update(f"{label}|{len(payload)}|".encode())
    hasher.update(payload)


def _feed_text(hasher: hashlib._Hash, label: str, text: str) -> None:
    _feed(hasher, label, text.encode())


def _feed_arrays(hasher: hashlib._Hash, label: str, arrays: list[np.ndarray]) -> None:
    for i, array in enumerate(arrays):
        _feed(hasher, f"{label}[{i}]{array.dtype.str}{array.shape}", array.tobytes())


def _digest(free: accumulate.PassResult, priced: accumulate.PassResult) -> str:
    """The sha256 of the module docstring's list, in its order."""
    assert priced.sums is not None
    assert priced.clipped is not None
    assert priced.outside_eligible is not None
    assert priced.jumps is not None
    passes = (("free", free), ("priced", priced))
    hasher = hashlib.sha256()
    # 1 and 2: the Tally of each pass, then its scope
    for name, result in passes:
        _feed_arrays(hasher, f"{name}.tally", tally_arrays(result.tally))
        _feed_text(hasher, f"{name}.scope", result.tally.market_scope)
    # 3: the judged Sums of the priced pass, leg M then leg T
    for leg in lock.LEGS:
        _feed_arrays(hasher, f"priced.sums.{leg}", sums_arrays(priced.sums[leg]))
    # 4 and 5: the clipped counts and the count outside the list
    clipped = sorted([leg, label, count] for (leg, label), count in priced.clipped.items())
    _feed_text(hasher, "priced.clipped", json.dumps(clipped))
    _feed_text(hasher, "priced.outside_eligible", json.dumps(sorted(priced.outside_eligible.items())))
    # 6: the jump record
    jumps = [priced.jumps.count, [list(row) for row in priced.jumps.by_market_day]]
    _feed_text(hasher, "priced.jumps", json.dumps(jumps))
    # 7: the skeleton counts of each pass
    for name, result in passes:
        _feed_text(hasher, f"{name}.skeleton_counts", json.dumps(result.skeleton_counts.as_dict(), sort_keys=True))
    # 8: complete of each pass
    for name, result in passes:
        _feed_text(hasher, f"{name}.complete", str(result.complete))
    return hasher.hexdigest()


# ---------------------------------------------------------------- the test


def test_the_pass_returns_the_pinned_bytes_on_the_fixture(tmp_path: Path) -> None:
    scenario = Scenario(tmp_path, _fixture_fills())
    assert len(scenario.days) == 8
    assert scenario.days[-1] == D8
    free = scenario.free()
    priced = scenario.priced(ELIGIBLE)
    assert W2 not in {week for _, week in ELIGIBLE}
    _assert_the_fixture_covers_the_pin(free, priced)
    digest = _digest(free, priced)
    assert PINNED_DIGEST is not None, f"pin digest {digest}"
    assert digest == PINNED_DIGEST
