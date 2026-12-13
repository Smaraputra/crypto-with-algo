"""Tests for sandbox.dr1_book, the book of study DR1. SANDBOX, exploration, no claim.

The reference loop below is the research lead's own reading of the eight rules of the study brief DR1 (draft 5, "The
book"), pasted verbatim from build brief 41c. If a test that compares the module with it fails, the lead decides which
side is wrong.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from sandbox import dr1_book
from sandbox.dr1_book import BAND, DAY_MS, FEE_BPS, MIN_RANKED, BookResult, DailySeries, daily_series, run_book, targets

H = 3_600_000
DAY0 = 1_672_531_200_000  # 2023-01-01 00:00 UTC, epoch day 19358
NAN = float("nan")

# The reference loop of build brief 41c, character for character, except for the line of m and the `spans` list that
# feeds it (RULING 4b of build brief 41f). The format guard keeps its text as given, and the noqa on the first line is
# the only other addition (the signature line is longer than the line limit).
# fmt: off


def _reference_book(open_ms, opens, closes, readings, symbols, slip_bps, funding, length_ms, fee_bps=5.0, band=0.09, min_ranked=5):  # noqa: E501
    T, N = len(open_ms), len(symbols)
    fin = math.isfinite
    ret = [[math.nan] * N for _ in range(T)]
    span = [[0] * N for _ in range(T)]
    m = [0.0] * N
    for i in range(N):
        nxt = None
        vals = []
        spans = []
        for t in range(T - 1, -1, -1):
            if fin(opens[t][i]):
                if nxt is None:
                    ret[t][i] = closes[t][i] / opens[t][i] - 1.0
                    span[t][i] = 1
                else:
                    ret[t][i] = opens[nxt][i] / opens[t][i] - 1.0
                    span[t][i] = nxt - t
                vals.append(ret[t][i])
                spans.append(span[t][i])
                nxt = t
        vals.reverse()
        m[i] = math.fsum(vals) / math.fsum(spans) if vals else 0.0  # 41f, RULING 4b: over the bars the returns span
    order = sorted(range(N), key=lambda i: symbols[i])
    q = [0.0] * N
    latest = [0.0] * N
    pending = [False] * N
    last_close = [math.nan] * N
    last_open = [math.nan] * N
    end_ms = open_ms[-1] + length_ms
    events = sorted((s, i, rate) for i in range(N) for s, rate in funding.get(symbols[i], ()))
    ev = 0
    out = {k: [0.0] * T for k in ("gross", "free", "cost", "traded", "long", "short")}
    out["rebalanced"] = [False] * T
    out["ranked"] = [0] * T
    out["weights"] = [[0.0] * N for _ in range(T)]
    out["funding"] = []
    out["m"] = m
    for t in range(T):
        f = open_ms[t]
        while ev < len(events) and events[ev][0] <= f:
            s, i, rate = events[ev]
            ev += 1
            if s < open_ms[0] or q[i] == 0.0:
                continue
            price = opens[t][i] if (s == f and fin(opens[t][i])) else last_open[i]
            out["funding"].append((s, i, rate * q[i] * price))
        if t >= 1:
            for i in range(N):
                if fin(closes[t - 1][i]):
                    last_close[i] = closes[t - 1][i]
            ranked = [i for i in order if fin(readings[t - 1][i])]
            n = len(ranked)
            out["ranked"][t] = n
            if n >= min_ranked:
                ranked.sort(key=lambda i: readings[t - 1][i])
                denom = math.fsum(abs((n + 1) / 2 - r) for r in range(1, n + 1))
                target = [0.0] * N
                for r, i in enumerate(ranked, 1):
                    target[i] = ((n + 1) / 2 - r) / denom
                held = [q[i] * last_close[i] if q[i] != 0.0 else 0.0 for i in range(N)]
                gap = max(abs(target[i] - held[i]) for i in range(N))
                stale = any(q[i] != 0.0 and not fin(readings[t - 1][i]) for i in range(N))
                if gap > band or stale:
                    out["rebalanced"][t] = True
                    latest = target
                    pending = [True] * N
        for i in range(N):
            if pending[i] and fin(opens[t][i]):
                before = q[i] * opens[t][i]
                moved = abs(latest[i] - before)
                out["traded"][t] += moved
                out["cost"][t] += moved * (fee_bps + slip_bps[i]) / 1e4
                q[i] = latest[i] / opens[t][i]
                pending[i] = False
        for i in range(N):
            if fin(opens[t][i]):
                last_open[i] = opens[t][i]
                w = q[i] * opens[t][i]
                out["weights"][t][i] = w
                out["gross"][t] += w * ret[t][i]
                if w > 0.0:
                    out["long"][t] += w * ret[t][i]
                elif w < 0.0:
                    out["short"][t] += w * ret[t][i]
                out["free"][t] += w * (ret[t][i] - span[t][i] * m[i])
    while ev < len(events) and events[ev][0] < end_ms:
        s, i, rate = events[ev]
        ev += 1
        if q[i] != 0.0:
            out["funding"].append((s, i, rate * q[i] * last_open[i]))
    return out


def _reference_daily(open_ms, out):
    day_ms = 86_400_000
    first = None
    for t, row in enumerate(out["weights"]):
        if any(w != 0.0 for w in row):
            first = open_ms[t] // day_ms
            break
    if first is None:
        return [], {}
    days = list(range(first, open_ms[-1] // day_ms + 1))
    cols = {k: [0.0] * len(days) for k in ("gross", "free", "cost", "funding")}
    for t, o in enumerate(open_ms):
        d = o // day_ms - first
        if d >= 0:
            for k in ("gross", "free", "cost"):
                cols[k][d] += out[k][t]
    for s, _i, charge in out["funding"]:
        d = s // day_ms - first
        if d >= 0:
            cols["funding"][d] += charge
    cols["net"] = [g - c - fu for g, c, fu in zip(cols["gross"], cols["cost"], cols["funding"], strict=True)]
    cols["net_free"] = [g - c - fu for g, c, fu in zip(cols["free"], cols["cost"], cols["funding"], strict=True)]
    return days, cols


# fmt: on

# The worked example of build brief 41c (1h bars, seven bars, six coins), under EX_ names so that nothing shadows the
# parameters of the functions above. The values are as given, with shorter row comments.
# fmt: off
EX_T0 = DAY0 + 21 * H  # 2023-01-01 21:00 UTC
EX_SYMBOLS = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
EX_OPEN_MS = [EX_T0 + k * H for k in range(7)]
EX_OPENS = [
    [100.0, 50.0, 10.0, 20.0, 5.0, 8.0],
    [101.0, 50.0, 10.0, 20.0, 5.0, 8.0],
    [102.0, 51.0, 10.5, 20.0, 5.0, 8.0],
    [102.0, 52.0, NAN, 19.0, 5.0, 8.2],
    [103.0, 52.0, 11.0, 19.0, 5.1, 8.2],
    [104.0, 53.0, 11.0, 18.0, 5.1, 8.0],
    [104.0, 53.0, 11.5, 18.0, 5.2, 8.0],
]
EX_CLOSES = [
    [101.0, 50.0, 10.0, 20.0, 5.0, 8.0],
    [102.0, 51.0, 10.5, 20.0, 5.0, 8.0],
    [102.0, 52.0, 10.8, 19.0, 5.0, 8.2],
    [103.0, 52.0, NAN, 19.0, 5.1, 8.2],
    [104.0, 53.0, 11.0, 18.0, 5.1, 8.0],
    [104.0, 53.0, 11.5, 18.0, 5.2, 8.0],
    [105.0, 53.0, 12.0, 18.0, 5.0, 8.1],
]
EX_READINGS = [
    [0.10, -0.20, 0.30, 0.00, -0.10, 0.20],  # at bar 1's open: six ranked, the first rebalance
    [0.10, -0.20, 0.30, 0.00, -0.10, 0.20],  # at bar 2's open: same ranks, inside the band, nothing trades
    [0.10, -0.20, 0.30, 0.00, -0.10, NAN],   # at bar 3's open: FFF has no reading and is held, so rebalance
    [0.10, NAN, NAN, 0.00, -0.10, NAN],      # at bar 4's open: three ranked, no decision, CCC trades to bar 3's target
    [0.30, -0.20, 0.10, 0.00, -0.10, 0.20],  # at bar 5's open: ranks change, rebalance
    [0.30, -0.20, 0.10, 0.00, -0.10, 0.20],  # at bar 6's open: inside the band
    [NAN] * 6,
]
EX_SLIP = [1.0, 2.0, 3.0, 2.0, 5.0, 3.0]
EX_FUNDING = {
    "AAA": [(EX_T0 + 2 * H, 0.0001), (EX_T0 + 7 * H, 0.0005)],
    "BBB": [(EX_T0 + 2 * H, 0.0001), (EX_T0 + 5 * H, -0.0003)],
    "CCC": [(EX_T0 + 3 * H, -0.0002)],
    "FFF": [(EX_T0, 0.01), (EX_T0 + 1 * H, 0.01), (EX_T0 + 4 * H, 0.01)],
}
# fmt: on

# The figures the lead computed from the reference loop on the worked example (build brief 41c).
PINNED_RANKED = [0, 6, 6, 5, 3, 6, 6]
PINNED_REBALANCED = [False, True, False, True, False, True, False]
PINNED_TRADED = [0.0, 1.0, 0.0, 0.378616611661166, 0.027777777777777735, 0.6731422825540473, 0.0]
PINNED_COST = [
    0.0,
    0.0007888888888888888,
    0.0,
    0.00027105885588558844,
    2.2222222222222186e-05,
    0.0005058597285067873,
    0.0,
]
PINNED_GROSS = [
    0.0,
    -0.00888338833883389,
    -0.015277777777777802,
    0.0016993464052287668,
    0.004776269482151813,
    0.0007427213309566527,
    -0.013815473741944327,
]
# 41f, RULING 4b (the drift constant is the sum of a coin's bar returns over the bars they span). CCC, index 2, is the
# only coin of the example with a missing bar (none at bar 3), so only its m moves. Its six bar returns are 0 at bar 0,
# 10.5 / 10 - 1 = 1/20 at bar 1, 11 / 10.5 - 1 = 1/21 at bar 2 (the next open is at bar 4, so it spans 2), 0 at bar 4,
# 11.5 / 11 - 1 = 1/22 at bar 5 and 12 / 11.5 - 1 = 1/23 at bar 6 (its own close). Their sum is
# S = 1/20 + 1/21 + 1/22 + 1/23 = 0.18655185394. They span 1 + 1 + 2 + 1 + 1 + 1 = 7 bars, so the new m is
# S / 7 = 0.02665026485 (the old rule gave S / 6 = 0.03109197566, the pinned figure of before 41f) and the move of m is
# S / 7 - S / 6 = -S / 42 = -0.00444171082.
_CCC_RETURN_SUM = 1 / 20 + 1 / 21 + 1 / 22 + 1 / 23
_CCC_M_MOVE = _CCC_RETURN_SUM / 7 - _CCC_RETURN_SUM / 6


def _ccc_free_move(weight: float, span: int) -> float:
    """The move of a bar's free figure: the weight of CCC times its span times minus the move of m."""
    return -weight * span * _CCC_M_MOVE


# CCC's weight at the open and its span, bar by bar. Bar 1: -2.5 / 9 = -5/18, spans 1. Bar 2: no trade, so the contracts
# stay and the weight is -5/18 * 10.5 / 10 = -7/24, spans 2. Bar 3: no bar. Bar 4: the fill to the target of the
# rebalance at bar 3, (3 - 5) / 6 = -1/3, spans 1. Bar 5: the rebalance of bar 5, (3.5 - 4) / 9 = -1/18, spans 1. Bar 6:
# no trade, -1/18 * 11.5 / 11 = -23/396 (the pinned weight -0.058080808), its last bar, spans 1.
_FREE_MOVE = [
    0.0,
    _ccc_free_move(-5 / 18, 1),
    _ccc_free_move(-7 / 24, 2),
    0.0,
    _ccc_free_move(-1 / 3, 1),
    _ccc_free_move(-1 / 18, 1),
    _ccc_free_move(-23 / 396, 1),
]
# Before 41f, from the reference loop of build brief 41c. The new figures are these plus the move of the same bar.
_FREE_BEFORE_41F = [
    0.0,
    -0.0010930942632653344,
    0.0019699975481620637,
    3.757270845102922e-05,
    0.013489386497577699,
    0.0031801647572156284,
    -0.011300050381886431,
]
PINNED_FREE = [before + move for before, move in zip(_FREE_BEFORE_41F, _FREE_MOVE, strict=True)]
PINNED_M = [
    0.00700414773529994,
    0.00840551605257486,
    _CCC_RETURN_SUM / 7,  # 0.02665026485, was 0.031091975657193054 before 41f
    -0.01466165413533836,
    0.00016375781081664646,
    0.0018728222996515617,
]
PINNED_W1 = [
    -0.05555555555555555,
    0.2777777777777778,
    -0.2777777777777778,
    0.05555555555555555,
    0.16666666666666666,
    -0.16666666666666666,
]
# Bar 3: CCC has no bar and shows 0.0 although it still holds contracts. DDD and FFF are unranked there.
PINNED_W3 = [-0.16666666666666666, 0.3333333333333333, 0.0, 0.0, 0.16666666666666666, 0.0]
PINNED_W4 = [
    -0.16830065359477123,
    0.3333333333333333,
    -0.3333333333333333,
    0.0,
    0.16999999999999998,
    0.0,
]
PINNED_W6 = [
    -0.2777777777777778,
    0.2777777777777778,
    -0.05808080808080807,
    0.05555555555555555,
    0.16993464052287582,
    -0.16666666666666666,
]
# FFF's settlements at EX_T0 and EX_T0 + 1h are not charged (nothing is held before the fill at bar 1). CCC's
# settlement at EX_T0 + 3h is charged at its last open 10.5 because it has no bar there. AAA's settlement at
# EX_T0 + 7h is the study's end and is not charged.
PINNED_FUNDING = [
    (EX_T0 + 2 * H, 0, -5.610561056105611e-06),
    (EX_T0 + 2 * H, 1, 2.8333333333333335e-05),
    (EX_T0 + 3 * H, 2, 5.833333333333333e-05),
    (EX_T0 + 5 * H, 1, -0.00010192307692307692),
]
PINNED_LONG = [
    0.0,
    0.005555555555555561,
    0.0027777777777777558,
    0.003333333333333336,
    0.0064102564102563875,
    0.0032679738562091756,
    -0.006535947712418316,
]
PINNED_SHORT = [
    0.0,
    -0.014438943894389452,
    -0.018055555555555557,
    -0.0016339869281045694,
    -0.0016339869281045743,
    -0.002525252525252523,
    -0.007279526029526011,
]
PINNED_DAYS = [19358, 19359]
# 41f: bars 0 to 2 (21:00 to 23:00) fall on the first day and bars 3 to 6 on the second, so the free figure and the net
# free figure of each day move by the sum of the moves of its bars (`_FREE_MOVE`): bars 1 and 2 on day one, bars 4, 5
# and 6 on day two (bar 3 has no CCC bar and moves nothing). The figures before 41f are 0.0008769032848967293 and
# 0.005407073581357925 for free, 6.529162373061281e-05 and 0.004651522518333071 for net free.
PINNED_DAILY = {
    "gross": [-0.02416116611661169, -0.006597136523607095],
    "free": [0.0008769032848967293 + sum(_FREE_MOVE[:3]), 0.005407073581357925 + sum(_FREE_MOVE[3:])],
    "cost": [0.0007888888888888888, 0.000799140806614598],
    "funding": [2.2722772277227726e-05, -4.358974358974359e-05],
    "net": [-0.024972777777777806, -0.00735268758663195],
    "net_free": [6.529162373061281e-05 + sum(_FREE_MOVE[:3]), 0.004651522518333071 + sum(_FREE_MOVE[3:])],
}

# Seeds of the random panels, literals from 41,100 to 41,199 and no arithmetic on them.
PANEL_SEEDS = (
    41101,
    41102,
    41103,
    41104,
    41105,
    41106,
    41107,
    41108,
    41109,
    41110,
    41111,
    41112,
    41113,
    41114,
    41115,
    41116,
    41117,
    41118,
    41119,
    41120,
)
TIE_SEEDS = (41104, 41108, 41112, 41116, 41120)  # these panels have readings rounded to one decimal
NO_LATER_SEEDS = (41121, 41122, 41123, 41124, 41125)

SYMS5 = ["AAA", "BBB", "CCC", "DDD", "EEE"]
SYMS6 = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF"]
SYMS10 = [f"S{k:02d}" for k in range(10)]
R1 = [-0.4, -0.3, 0.0, 0.2, 0.3]  # ranks 1 to 5 in the order of the five coins
T5 = np.array([2.0, 1.0, 0.0, -1.0, -2.0]) / 6.0  # the targets of R1
R6 = [0.10, -0.20, 0.30, 0.00, -0.10, 0.20]
T6 = np.array([-0.5, 2.5, -2.5, 0.5, 1.5, -1.5]) / 9.0  # the targets of R6


# Helpers


def _book_dict(res: BookResult) -> dict:
    """The result in the shape of the reference loop's output."""
    return {
        "gross": res.gross.tolist(),
        "free": res.free.tolist(),
        "cost": res.cost.tolist(),
        "traded": res.traded.tolist(),
        "long": res.long.tolist(),
        "short": res.short.tolist(),
        "rebalanced": res.rebalanced.tolist(),
        "ranked": res.ranked.tolist(),
        "weights": res.weights.tolist(),
        "funding": list(res.funding),
        "m": res.m.tolist(),
    }


def _daily_pair(ds: DailySeries) -> tuple[list, dict]:
    cols = {k: getattr(ds, k).tolist() for k in ("gross", "free", "cost", "funding", "net", "net_free")}
    return ds.days.tolist(), cols


def _check_pinned_book(out: dict) -> None:
    assert out["ranked"] == PINNED_RANKED
    assert out["rebalanced"] == PINNED_REBALANCED
    for key, expected in (
        ("traded", PINNED_TRADED),
        ("cost", PINNED_COST),
        ("gross", PINNED_GROSS),
        ("free", PINNED_FREE),
        ("long", PINNED_LONG),
        ("short", PINNED_SHORT),
        ("m", PINNED_M),
    ):
        assert list(out[key]) == pytest.approx(expected, abs=1e-12), key
    for bar, expected in ((1, PINNED_W1), (3, PINNED_W3), (4, PINNED_W4), (6, PINNED_W6)):
        assert list(out["weights"][bar]) == pytest.approx(expected, abs=1e-12), bar
    assert len(out["funding"]) == len(PINNED_FUNDING)
    for got, want in zip(out["funding"], PINNED_FUNDING, strict=True):
        assert got[0] == want[0]
        assert got[1] == want[1]
        assert got[2] == pytest.approx(want[2], abs=1e-12)


def _check_pinned_daily(days: list, cols: dict) -> None:
    assert list(days) == PINNED_DAYS
    for key, expected in PINNED_DAILY.items():
        assert list(cols[key]) == pytest.approx(expected, abs=1e-12), key


def _example_funding_arrays() -> dict:
    return {
        sym: (np.array([s for s, _ in rows], dtype=np.int64), np.array([r for _, r in rows]))
        for sym, rows in EX_FUNDING.items()
    }


def _run_example() -> BookResult:
    return run_book(
        np.array(EX_OPEN_MS, dtype=np.int64),
        np.array(EX_OPENS),
        np.array(EX_CLOSES),
        np.array(EX_READINGS),
        EX_SYMBOLS,
        np.array(EX_SLIP),
        _example_funding_arrays(),
        H,
    )


def _closes_from(opens: np.ndarray, last_factor: float = 1.0) -> np.ndarray:
    """A bar closes at the coin's next available open, its last bar at its own open times `last_factor`."""
    closes = np.full_like(opens, np.nan)
    for i in range(opens.shape[1]):
        idx = np.flatnonzero(~np.isnan(opens[:, i]))
        for a, b in zip(idx[:-1], idx[1:], strict=True):
            closes[a, i] = opens[b, i]
        if idx.size:
            closes[idx[-1], i] = opens[idx[-1], i] * last_factor
    return closes


def _readings_array(n_bars: int, n_coins: int, rows: dict[int, list[float]]) -> np.ndarray:
    out = np.full((n_bars, n_coins), np.nan)
    for bar, row in rows.items():
        out[bar] = row
    return out


def _run(
    opens: np.ndarray,
    readings: np.ndarray,
    *,
    closes: np.ndarray | None = None,
    symbols: list[str] | None = None,
    slip: list[float] | None = None,
    funding: dict | None = None,
    start: int = DAY0,
    length: int = H,
    **kwargs: float,
) -> tuple[np.ndarray, BookResult]:
    n_bars, n_coins = opens.shape
    ms = start + length * np.arange(n_bars, dtype=np.int64)
    names = {5: SYMS5, 6: SYMS6}[n_coins] if symbols is None else symbols
    res = run_book(
        ms,
        opens,
        _closes_from(opens) if closes is None else closes,
        readings,
        names,
        np.zeros(n_coins) if slip is None else np.array(slip),
        {} if funding is None else funding,
        length,
        **kwargs,
    )
    return ms, res


def _funding_arrays(instants: list[int], rates: list[float]) -> tuple[np.ndarray, np.ndarray]:
    return np.array(instants, dtype=np.int64), np.array(rates)


@dataclass(frozen=True)
class Panel:
    open_ms: np.ndarray
    opens: np.ndarray
    closes: np.ndarray
    readings: np.ndarray
    symbols: list[str]
    slippage: np.ndarray
    funding: dict


def _random_panel(seed: int, ties: bool = False, missing_rate: float = 0.02) -> Panel:
    rng = np.random.default_rng(seed)
    n_bars, n_coins = 240, 10
    order = rng.permutation(n_coins)
    symbols = [f"S{k:02d}" for k in order]
    start = rng.uniform(5.0, 50.0, n_coins)
    opens = start * np.exp(np.cumsum(rng.normal(0.0, 0.01, (n_bars, n_coins)), axis=0))
    closes = np.empty_like(opens)
    closes[:-1] = opens[1:]
    closes[-1] = opens[-1]
    closes = closes * np.exp(rng.normal(0.0, 0.002, (n_bars, n_coins)))
    missing = rng.random((n_bars, n_coins)) < missing_rate
    opens[missing] = np.nan
    closes[missing] = np.nan
    # Readings with memory, so that ranks persist and the band decides most bars.
    noise = rng.normal(size=(n_bars, n_coins))
    readings = np.empty_like(noise)
    readings[0] = noise[0]
    for t in range(1, n_bars):
        readings[t] = 0.9 * readings[t - 1] + math.sqrt(1.0 - 0.81) * noise[t]
    if ties:
        readings = np.round(readings, 1)
    readings[rng.random((n_bars, n_coins)) < 0.10] = np.nan
    slippage = rng.choice(np.array([1.0, 2.0, 3.0, 5.0]), size=n_coins)
    funding = {}
    for sym in symbols:
        base = [DAY0 + j * 8 * H for j in range(-1, n_bars // 8 + 2)]
        extra = [int(DAY0 + k * H + rng.integers(1, H)) for k in rng.integers(0, n_bars, size=2)]
        instants = np.array(sorted(base + extra), dtype=np.int64)
        funding[sym] = (instants, rng.normal(0.0, 0.0002, instants.size))
    return Panel(DAY0 + H * np.arange(n_bars, dtype=np.int64), opens, closes, readings, symbols, slippage, funding)


def _run_panel(p: Panel) -> BookResult:
    return run_book(p.open_ms, p.opens, p.closes, p.readings, p.symbols, p.slippage, p.funding, H)


def _run_reference(p: Panel) -> dict:
    ref_funding = {sym: list(zip(s.tolist(), r.tolist(), strict=True)) for sym, (s, r) in p.funding.items()}
    return _reference_book(
        p.open_ms.tolist(),
        p.opens.tolist(),
        p.closes.tolist(),
        p.readings.tolist(),
        p.symbols,
        p.slippage.tolist(),
        ref_funding,
        H,
    )


def _assert_books_match(res: BookResult, out: dict) -> None:
    for key in ("gross", "free", "cost", "traded", "long", "short", "m"):
        np.testing.assert_allclose(getattr(res, key), out[key], rtol=0, atol=1e-12, err_msg=key)
    np.testing.assert_allclose(res.weights, np.array(out["weights"]), rtol=0, atol=1e-12, err_msg="weights")
    assert res.rebalanced.tolist() == out["rebalanced"]
    assert res.ranked.tolist() == out["ranked"]
    assert len(res.funding) == len(out["funding"])
    for got, want in zip(res.funding, out["funding"], strict=True):
        assert got[0] == want[0]
        assert got[1] == want[1]
        assert got[2] == pytest.approx(want[2], abs=1e-12)


def _assert_daily_matches(ds: DailySeries, open_ms: np.ndarray, out: dict) -> None:
    ref_days, ref_cols = _reference_daily(open_ms.tolist(), out)
    if not ref_days:
        assert ds.days.size == 0
        return
    assert ds.days.tolist() == ref_days
    for key in ("gross", "free", "cost", "funding", "net", "net_free"):
        np.testing.assert_allclose(getattr(ds, key), ref_cols[key], rtol=0, atol=1e-12, err_msg=key)


# 1. targets


def test_constants():
    assert FEE_BPS == 5.0
    assert BAND == 0.09
    assert MIN_RANKED == 5
    assert DAY_MS == 86_400_000


def test_targets_ten_coins_largest_weight_and_sums():
    readings = np.array([0.3, -0.5, 0.9, 0.1, -0.2, 0.7, -0.9, 0.5, 0.0, -0.4])
    w = targets(readings, SYMS10)
    assert w is not None
    assert w[6] == pytest.approx(0.18, abs=1e-15)  # the lowest reading, the largest long
    assert w[2] == pytest.approx(-0.18, abs=1e-15)  # the highest reading, the largest short
    assert abs(float(w.sum())) < 1e-15
    assert abs(float(np.abs(w).sum()) - 1.0) < 1e-15
    ranks = np.empty(10)
    ranks[np.argsort(readings)] = np.arange(1, 11)
    np.testing.assert_allclose(w, (5.5 - ranks) / 25.0, rtol=0, atol=1e-15)


def test_targets_five_coins():
    w = targets(np.array([0.3, -0.1, 0.0, 0.2, -0.4]), SYMS5)
    assert w is not None
    np.testing.assert_allclose(w, np.array([-2.0, 1.0, 0.0, -1.0, 2.0]) / 6.0, rtol=0, atol=1e-15)


def test_targets_tie_goes_to_the_earlier_symbol_in_either_symbol_order():
    by_symbol = {"A": 0.1, "B": 0.1, "C": 0.5, "D": -0.5, "E": 0.3, "F": -0.3}
    results = []
    for symbols in (["A", "B", "C", "D", "E", "F"], ["F", "E", "D", "C", "B", "A"]):
        w = targets(np.array([by_symbol[s] for s in symbols]), symbols)
        assert w is not None
        results.append(dict(zip(symbols, w.tolist(), strict=True)))
    for got in results:
        assert got["A"] == pytest.approx(0.5 / 9.0, abs=1e-15)  # rank 3, the lower rank, the larger long
        assert got["B"] == pytest.approx(-0.5 / 9.0, abs=1e-15)  # rank 4
        assert got["D"] == pytest.approx(2.5 / 9.0, abs=1e-15)
        assert got["C"] == pytest.approx(-2.5 / 9.0, abs=1e-15)


def test_targets_nan_reading_gets_zero():
    w = targets(np.array([0.1, NAN, 0.3, -0.2, 0.0, 0.2]), SYMS6)
    assert w is not None
    assert w[1] == 0.0
    np.testing.assert_allclose(np.delete(w, 1), np.array([0.0, -2.0, 2.0, 1.0, -1.0]) / 6.0, rtol=0, atol=1e-15)


def test_targets_fewer_than_five_gives_none():
    assert targets(np.array([0.1, 0.2, 0.3, 0.4]), SYMS5[:4]) is None
    assert targets(np.array([0.1, NAN, 0.3, 0.4, NAN, 0.2]), SYMS6) is None
    assert targets(np.array([0.1, 0.2, 0.3, 0.4]), SYMS5[:4], min_ranked=4) is not None


# 2 and 3. The worked example


def test_worked_example_module():
    res = _run_example()
    _check_pinned_book(_book_dict(res))
    open_ms = np.array(EX_OPEN_MS, dtype=np.int64)
    days, cols = _daily_pair(daily_series(open_ms, res))
    _check_pinned_daily(days, cols)


def test_worked_example_reference_loop_pins_the_figures():
    ref_funding = {sym: list(rows) for sym, rows in EX_FUNDING.items()}
    out = _reference_book(EX_OPEN_MS, EX_OPENS, EX_CLOSES, EX_READINGS, EX_SYMBOLS, EX_SLIP, ref_funding, H)
    _check_pinned_book(out)
    days, cols = _reference_daily(EX_OPEN_MS, out)
    _check_pinned_daily(days, cols)


# 4. Random panels against the reference loop


@pytest.mark.parametrize("seed", PANEL_SEEDS)
def test_random_panel_matches_reference(seed):
    panel = _random_panel(seed, ties=seed in TIE_SEEDS)
    res = _run_panel(panel)
    out = _run_reference(panel)
    _assert_books_match(res, out)
    _assert_daily_matches(daily_series(panel.open_ms, res), panel.open_ms, out)
    # The panel is not degenerate: the book decided, rebalanced and paid funding.
    assert int(res.ranked.max()) >= MIN_RANKED
    assert bool(res.rebalanced.any())
    assert len(res.funding) > 0


# 5. The band is strict


def _swap_case(band: float) -> BookResult:
    """Five coins at flat prices, the second decision swaps the readings of the coins of ranks 3 and 4."""
    opens = np.full((3, 5), 10.0)
    first = [-0.4, -0.3, -0.2, 0.2, 0.3]
    second = [-0.4, -0.3, 0.2, -0.2, 0.3]
    readings = _readings_array(3, 5, {0: first, 1: second})
    _, res = _run(opens, readings, band=band)
    return res


def test_band_is_strict():
    first = targets(np.array([-0.4, -0.3, -0.2, 0.2, 0.3]), SYMS5)
    second = targets(np.array([-0.4, -0.3, 0.2, -0.2, 0.3]), SYMS5)
    assert first is not None and second is not None
    # The held weight after the first fill is the contracts times the flat price, in the module's own arithmetic.
    held = (first / 10.0) * 10.0
    gap = float(np.max(np.abs(second - held)))
    assert gap > 0.09  # the gap here is 1 / 6, the test moves the band to it instead of building 0.09 in floats
    at_band = _swap_case(gap)
    assert at_band.rebalanced.tolist() == [False, True, False]  # difference exactly at the band: nothing trades
    above_band = _swap_case(gap - 1e-9)
    assert above_band.rebalanced.tolist() == [False, True, True]  # difference above the band by 1e-9: trades
    assert above_band.traded[2] > 0.0
    assert at_band.traded[2] == 0.0


# 6. Fewer than five ranked


def test_fewer_than_five_ranked_trades_nothing_but_a_waiting_coin_fills():
    opens = np.full((4, 6), 10.0)
    opens[2:, 0] = 11.0  # AAA moves up, so its held weight drifts
    opens[1, 5] = NAN  # FFF has no bar at bar 1 and waits
    readings = _readings_array(
        4, 6, {0: R6, 1: [0.1, -0.2, NAN, NAN, -0.1, 0.2], 2: R6}
    )  # at bar 2's open only four coins have a reading
    _, res = _run(opens, readings)
    assert res.rebalanced.tolist() == [False, True, False, False]
    assert res.ranked.tolist() == [0, 6, 4, 6]
    assert res.traded[1] == pytest.approx(1.0 - 1.5 / 9.0, abs=1e-12)  # FFF did not trade at bar 1
    assert res.traded[2] == pytest.approx(1.5 / 9.0, abs=1e-12)  # only FFF trades at bar 2, to the old target
    assert res.traded[3] == 0.0
    assert res.weights[2][0] == pytest.approx(T6[0] * 1.1, abs=1e-12)  # drift, no trade
    assert res.weights[2][5] == pytest.approx(T6[5], abs=1e-12)
    assert res.weights[3][0] == pytest.approx(T6[0] * 1.1, abs=1e-12)


# 7. A waiting coin trades to the latest rebalance target


def test_waiting_coin_trades_to_the_rebalance_target_not_to_an_unused_decision():
    # Ten coins at flat prices. S04 has no bar at bars 1 and 2 and comes back at bar 3.
    first = (np.arange(10) / 10.0).tolist()
    swapped = list(first)
    swapped[4], swapped[5] = first[5], first[4]  # S04 and S05 swap ranks, every change stays inside the band
    opens = np.full((5, 10), 10.0)
    opens[1:3, 4] = NAN
    readings = _readings_array(5, 10, {0: first, 1: swapped, 2: first})
    _, res = _run(opens, readings, symbols=SYMS10)
    unused = targets(readings[1], SYMS10)
    assert unused is not None
    assert unused[4] == pytest.approx(-0.02, abs=1e-15)  # the decision at bar 2 would give S04 a short
    assert res.rebalanced.tolist() == [False, True, False, False, False]
    assert res.weights[1][4] == 0.0
    assert res.weights[2][4] == 0.0
    assert res.weights[3][4] == pytest.approx(0.02, abs=1e-12)  # the target of the rebalance at bar 1
    assert res.traded[3] == pytest.approx(0.02, abs=1e-12)


def test_waiting_coin_trades_to_the_newer_target_after_a_second_rebalance():
    first = (np.arange(10) / 10.0).tolist()
    reversed_row = (-(np.arange(10) / 10.0)).tolist()  # every rank flips, so the book rebalances again at bar 2
    opens = np.full((5, 10), 10.0)
    opens[1:3, 4] = NAN
    readings = _readings_array(5, 10, {0: first, 1: reversed_row, 2: reversed_row})
    _, res = _run(opens, readings, symbols=SYMS10)
    assert res.rebalanced.tolist() == [False, True, True, False, False]
    assert res.weights[2][3] == pytest.approx(-0.06, abs=1e-12)  # S03 is now rank 7 of 10
    assert res.weights[3][4] == pytest.approx(-0.02, abs=1e-12)  # the target of the rebalance at bar 2
    assert res.traded[3] == pytest.approx(0.02, abs=1e-12)


# 8. Costs


def test_cost_of_one_fill_and_zero_fee():
    opens = np.full((2, 5), 10.0)
    readings = _readings_array(2, 5, {0: R1})
    slip = [1.0, 2.0, 3.0, 4.0, 5.0]
    _, res = _run(opens, readings, slip=slip)
    traded = float(np.abs(T5).sum())
    assert res.traded[1] == pytest.approx(traded, abs=1e-12)
    expected = float(np.sum(np.abs(T5) * (5.0 + np.array(slip))) / 1e4)
    assert expected == pytest.approx(8e-4, abs=1e-15)  # (12 + 7 + 0 + 9 + 20) / 6 basis points
    assert res.cost[1] == pytest.approx(expected, abs=1e-15)
    assert res.cost[0] == 0.0
    _, free_res = _run(opens, readings, slip=[0.0] * 5, fee_bps=0.0)
    assert free_res.cost.tolist() == [0.0, 0.0]
    assert np.array_equal(free_res.weights, res.weights)


# 9. Funding


def test_funding_two_settlements_at_one_instant_and_sign():
    opens = np.full((4, 5), 10.0)
    readings = _readings_array(4, 5, {0: R1})
    s = DAY0 + 2 * H
    funding = {
        "AAA": _funding_arrays([s, s], [0.0003, 0.0001]),  # a long, descending rates to show the order given
        "DDD": _funding_arrays([s], [0.001]),  # a short receives a positive rate
    }
    _, res = _run(opens, readings, funding=funding)
    assert [(a, b) for a, b, _ in res.funding] == [(s, 0), (s, 0), (s, 3)]
    assert res.funding[0][2] == pytest.approx(0.0003 * T5[0], abs=1e-15)  # positive, the long pays
    assert res.funding[1][2] == pytest.approx(0.0001 * T5[0], abs=1e-15)
    assert res.funding[2][2] == pytest.approx(0.001 * T5[3], abs=1e-15)
    assert res.funding[2][2] < 0.0


def test_funding_uses_the_contracts_before_the_fill_and_the_open_of_that_bar():
    opens = np.full((4, 5), 10.0)
    opens[2:, 1] = 11.0  # BBB opens at 11 at the settlement instant
    readings = _readings_array(4, 5, {0: R1, 1: [-x for x in R1]})  # the book flips at bar 2
    s = DAY0 + 2 * H
    funding = {"AAA": _funding_arrays([s], [0.001]), "BBB": _funding_arrays([s], [0.001])}
    _, res = _run(opens, readings, funding=funding)
    assert res.rebalanced.tolist() == [False, True, True, False]
    assert res.weights[2][0] == pytest.approx(-T5[0], abs=1e-12)  # the new weight after the fill
    assert res.funding[0][2] == pytest.approx(0.001 * T5[0], abs=1e-15)  # the old long, not the new short
    assert res.funding[1][2] == pytest.approx(0.001 * (T5[1] / 10.0) * 11.0, abs=1e-15)


def test_funding_inside_a_bar_before_the_start_and_at_or_after_the_end():
    opens = np.full((4, 5), 10.0)
    readings = _readings_array(4, 5, {0: R1})
    end = DAY0 + 4 * H
    instants = [
        DAY0 - H,  # before the first bar
        DAY0,  # at the first bar, nothing held
        DAY0 + H,  # at bar 1's open, before the fill
        DAY0 + H + H // 2,  # strictly inside bar 1: charged on the weight at bar 1's open
        DAY0 + 3 * H + H // 2,  # strictly inside the last bar: charged
        end,  # the end instant: not charged
        end + H,  # after the end: not charged
    ]
    rates = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3]
    funding = {
        "AAA": _funding_arrays(instants, rates),
        "CCC": _funding_arrays([DAY0 + 2 * H], [0.5]),  # CCC holds nothing (target 0), nothing is charged
    }
    _, res = _run(opens, readings, funding=funding)
    assert len(res.funding) == 2
    assert res.funding[0][:2] == (DAY0 + H + H // 2, 0)
    assert res.funding[0][2] == pytest.approx(0.6 * T5[0], abs=1e-15)
    assert res.funding[1][:2] == (DAY0 + 3 * H + H // 2, 0)
    assert res.funding[1][2] == pytest.approx(0.5 * T5[0], abs=1e-15)


# 10. Returns


@pytest.mark.parametrize("seed", PANEL_SEEDS)
def test_long_plus_short_equals_gross_on_random_panels(seed):
    res = _run_panel(_random_panel(seed, ties=seed in TIE_SEEDS))
    np.testing.assert_allclose(res.long + res.short, res.gross, rtol=0, atol=1e-12)


def test_last_bar_uses_its_own_close():
    opens = np.full((3, 5), 10.0)
    readings = _readings_array(3, 5, {0: R1})
    closes = _closes_from(opens)
    closes[2] = [11.0, 10.0, 10.0, 9.0, 10.0]
    _, res = _run(opens, readings, closes=closes)
    expected = float(res.weights[2] @ (closes[2] / opens[2] - 1.0))
    assert expected == pytest.approx(T5[0] * 0.1 + T5[3] * -0.1, abs=1e-12)
    assert res.gross[2] == pytest.approx(expected, abs=1e-12)


def test_missing_bar_makes_the_earlier_return_span_two_bars():
    opens = 10.0 + np.outer(np.array([0.0, 1.0, 2.0, 1.0, 3.0]), np.array([0.5, 1.0, 1.5, 2.0, 2.5]))
    opens[:, 0] = [10.0, 11.0, NAN, 12.1, 13.31]
    closes = _closes_from(opens, last_factor=1.05)
    readings = _readings_array(5, 5, {0: R1})
    _, res = _run(opens, readings, closes=closes)
    ret1 = opens[2] / opens[1] - 1.0
    ret1[0] = opens[3, 0] / opens[1, 0] - 1.0  # AAA has no bar at 2, so its bar 1 spans bars 1 and 2
    span1 = np.ones(5)
    span1[0] = 2.0
    w1 = res.weights[1]
    assert res.gross[1] == pytest.approx(float(w1 @ ret1), abs=1e-12)
    assert res.free[1] == pytest.approx(float(w1 @ (ret1 - span1 * res.m)), abs=1e-12)
    aaa = [11.0 / 10.0 - 1.0, 12.1 / 11.0 - 1.0, 13.31 / 12.1 - 1.0, 0.05]  # bars 0, 1, 3 and 4 of AAA
    # 41f, RULING 4b: the four returns span 1 + 2 + 1 + 1 = 5 bars (bar 2 counts in the divisor), the old divisor was 4.
    assert res.m[0] == pytest.approx(sum(aaa) / 5.0, abs=1e-12)


def test_without_missing_bars_the_returns_less_m_sum_to_zero():
    panel = _random_panel(41101, missing_rate=0.0)
    res = _run_panel(panel)
    ret = np.empty_like(panel.opens)
    ret[:-1] = panel.opens[1:] / panel.opens[:-1] - 1.0
    ret[-1] = panel.closes[-1] / panel.opens[-1] - 1.0
    np.testing.assert_allclose((ret - res.m).sum(axis=0), 0.0, rtol=0, atol=1e-12)


def _drift_grid(missing: dict[int, list[int]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Opens, closes and the mask of existing bars for three coins on a 40-bar grid, with the given bars left out.

    Every coin trends up by about one percent a bar with a sine on top, so the sum of its bar returns is far from zero.
    """
    t = np.arange(40, dtype=np.float64)
    opens = np.column_stack(
        [(10.0 + 5.0 * i) * (1.0 + 0.01 * t) * (1.0 + 0.004 * np.sin(t * (i + 2))) for i in range(3)]
    )
    for coin, bars in missing.items():
        opens[bars, coin] = np.nan
    return opens, _closes_from(opens, last_factor=1.02), ~np.isnan(opens)


def test_reduced_returns_of_a_coin_sum_to_zero():
    # The second coin has no bar at bar 7, none at bars 19 and 20 (a run of two) and none at bar 33. The first and the
    # third coin have every bar.
    opens, closes, has = _drift_grid({1: [7, 19, 20, 33]})
    ret, span, m = dr1_book._bar_returns(opens, closes, has)
    for coin in range(3):
        idx = np.flatnonzero(has[:, coin])
        reduced = [float(ret[b, coin] - span[b, coin] * m[coin]) for b in idx]
        assert abs(math.fsum(reduced)) < 1e-12, coin
    # The bars of every coin span the whole grid, the 36 bars of the second coin included, which is the new divisor.
    for coin in range(3):
        assert float(span[:, coin].sum()) == 40.0, coin
    idx = np.flatnonzero(has[:, 1])
    assert idx.size == 36
    old_rule = math.fsum(ret[idx, 1].tolist()) / idx.size
    assert abs(float(m[1]) - old_rule) > 1e-9


def test_m_is_unchanged_without_missing_bars():
    opens, closes, has = _drift_grid({})
    assert bool(has.all())
    _, span, m = dr1_book._bar_returns(opens, closes, has)
    assert np.all(span == 1.0)
    for coin in range(3):
        r = opens[1:, coin] / opens[:-1, coin] - 1.0
        returns = [*r.tolist(), float(closes[-1, coin] / opens[-1, coin] - 1.0)]
        assert abs(float(m[coin]) - math.fsum(returns) / 40) < 1e-15, coin


# 11. No later data


@pytest.mark.parametrize("seed", NO_LATER_SEEDS)
def test_nothing_after_the_decision_enters_the_figures_up_to_it(seed):
    panel = _random_panel(seed)
    base = _run_panel(panel)
    rng = np.random.default_rng(seed)
    n_bars = panel.opens.shape[0]
    for k in rng.integers(2, n_bars - 2, size=3).tolist():
        has = ~np.isnan(panel.opens)
        shape = panel.opens.shape
        opens = panel.opens.copy()
        closes = panel.closes.copy()
        readings = panel.readings.copy()
        opens[k + 1 :] = np.where(has[k + 1 :], rng.uniform(1.0, 100.0, shape)[k + 1 :], np.nan)
        closes[k:] = np.where(has[k:], rng.uniform(1.0, 100.0, shape)[k:], np.nan)
        readings[k:] = np.where(np.isnan(readings[k:]), np.nan, rng.normal(size=shape)[k:])
        changed = run_book(panel.open_ms, opens, closes, readings, panel.symbols, panel.slippage, panel.funding, H)
        for name in ("weights", "traded", "cost", "rebalanced", "ranked"):
            assert np.array_equal(getattr(base, name)[: k + 1], getattr(changed, name)[: k + 1]), (name, k)


# 12. The daily series


def test_daily_series_of_a_book_that_never_holds_is_empty():
    opens = np.full((3, 5), 10.0)
    ms, res = _run(opens, np.full((3, 5), np.nan))
    ds = daily_series(ms, res)
    for name in ("days", "gross", "free", "cost", "funding", "net", "net_free"):
        assert getattr(ds, name).size == 0, name


def test_daily_series_starts_on_the_first_held_day():
    n_bars = 48
    opens = np.full((n_bars, 5), 10.0)
    opens += np.arange(n_bars)[:, None] * np.array([0.01, 0.02, 0.03, 0.04, 0.05])
    readings = _readings_array(n_bars, 5, {20: R1})  # decided at bar 21, 2023-01-02 09:00 UTC
    ms, res = _run(opens, readings, start=DAY0 + 12 * H)
    ds = daily_series(ms, res)
    assert ds.days.tolist() == [19359, 19360]  # bars on 2023-01-01 are not in the series
    assert ds.gross.sum() == pytest.approx(res.gross.sum(), abs=1e-12)
    assert ds.cost.sum() == pytest.approx(res.cost.sum(), abs=1e-12)


def test_daily_series_day_without_a_holding_is_zero():
    n_bars = 6
    opens = 10.0 + np.arange(n_bars)[:, None] * np.array([0.1, 0.2, 0.3, 0.4, 0.5])
    opens[3] = np.nan  # no coin has a bar on the day of bar 3
    readings = _readings_array(n_bars, 5, {0: R1})
    ms, res = _run(opens, readings, length=DAY_MS)
    ds = daily_series(ms, res)
    assert ds.days.tolist() == [19359, 19360, 19361, 19362, 19363]
    assert ds.gross[2] == ds.free[2] == ds.cost[2] == ds.funding[2] == ds.net[2] == ds.net_free[2] == 0.0
    assert ds.gross.sum() == pytest.approx(res.gross.sum(), abs=1e-12)
    assert abs(ds.gross[1]) > 0.0


def test_daily_series_books_funding_on_the_day_of_the_settlement():
    opens = np.full((6, 5), 10.0)
    readings = _readings_array(6, 5, {0: R1})
    start = DAY0 + 22 * H  # bars at 22:00, 23:00, 00:00, 01:00, 02:00, 03:00
    funding = {"AAA": _funding_arrays([DAY0 + 23 * H + H // 2, DAY0 + 24 * H], [0.0007, 0.0002])}
    ms, res = _run(opens, readings, funding=funding, start=start)
    # Both are charged at bar 2 (00:00), the first is booked on the day before it, the second (at 00:00) on the new day.
    assert [c[0] for c in res.funding] == [DAY0 + 23 * H + H // 2, DAY0 + 24 * H]
    ds = daily_series(ms, res)
    assert ds.days.tolist() == [19358, 19359]
    assert ds.funding[0] == pytest.approx(0.0007 * T5[0], abs=1e-15)
    assert ds.funding[1] == pytest.approx(0.0002 * T5[0], abs=1e-15)
    np.testing.assert_allclose(ds.net, ds.gross - ds.cost - ds.funding, rtol=0, atol=1e-15)
    np.testing.assert_allclose(ds.net_free, ds.free - ds.cost - ds.funding, rtol=0, atol=1e-15)


# 13. Bad input


def _valid() -> dict:
    n_bars = 4
    opens = np.full((n_bars, 5), 10.0)
    return {
        "open_ms": DAY0 + H * np.arange(n_bars, dtype=np.int64),
        "opens": opens,
        "closes": opens.copy(),
        "readings": _readings_array(n_bars, 5, {0: R1}),
        "symbols": list(SYMS5),
        "slippage_bps": np.zeros(5),
        "funding": {"AAA": (np.array([DAY0 + 2 * H], dtype=np.int64), np.array([0.0001]))},
        "length_ms": H,
    }


def _set(key: str, index, value) -> Callable[[dict], None]:
    def mutate(kw: dict) -> None:
        kw[key][index] = value

    return mutate


def _one_bar(kw: dict) -> None:
    for key in ("open_ms", "opens", "closes", "readings"):
        kw[key] = kw[key][:1]


BAD_INPUT = [
    ("readings_shape", lambda kw: kw.update(readings=kw["readings"][:, :3]), "readings has shape"),
    ("opens_shape", lambda kw: kw.update(opens=kw["opens"][:3]), "opens has shape"),
    ("irregular_grid", _set("open_ms", 2, DAY0 + 2 * H + 1), "regular grid"),
    ("wrong_length_ms", lambda kw: kw.update(length_ms=H + 1), "regular grid"),
    ("one_bar", _one_bar, "at least 2 bars"),
    ("open_zero", _set("opens", (1, 0), 0.0), "above zero"),
    ("open_negative", _set("opens", (1, 0), -1.0), "above zero"),
    ("open_infinite", _set("opens", (1, 0), float("inf")), "above zero"),
    ("open_without_close", _set("closes", (1, 0), NAN), "finite close"),
    ("close_without_open", _set("opens", (1, 0), NAN), "close where the open"),
    ("repeated_symbols", lambda kw: kw.update(symbols=["AAA", "AAA", "CCC", "DDD", "EEE"]), "not distinct"),
    ("negative_slippage", _set("slippage_bps", 2, -0.5), "zero or above"),
    ("nan_slippage", _set("slippage_bps", 2, NAN), "zero or above"),
    ("infinite_slippage", _set("slippage_bps", 2, float("inf")), "zero or above"),
    (
        "unknown_funding_symbol",
        lambda kw: kw.update(funding={"ZZZ": (np.array([DAY0 + 2 * H], dtype=np.int64), np.array([0.0001]))}),
        "not in symbols",
    ),
    (
        "decreasing_funding_instants",
        lambda kw: kw.update(
            funding={"AAA": (np.array([DAY0 + 2 * H, DAY0 + H], dtype=np.int64), np.array([0.0001, 0.0002]))}
        ),
        "decrease",
    ),
    (
        "funding_lengths_differ",
        lambda kw: kw.update(
            funding={"AAA": (np.array([DAY0 + 2 * H, DAY0 + 3 * H], dtype=np.int64), np.array([0.0001]))}
        ),
        "differ in length",
    ),
]


def test_valid_input_runs():
    assert isinstance(run_book(**_valid()), BookResult)


@pytest.mark.parametrize(("mutate", "message"), [(m, msg) for _, m, msg in BAD_INPUT], ids=[b[0] for b in BAD_INPUT])
def test_bad_input_raises_value_error(mutate, message):
    kw = _valid()
    mutate(kw)
    with pytest.raises(ValueError, match=message):
        run_book(**kw)


def test_targets_bad_input_raises_value_error():
    with pytest.raises(ValueError, match="min_ranked"):
        targets(np.array([0.1, 0.2, 0.3, 0.4, 0.5]), SYMS5, min_ranked=1)
    with pytest.raises(ValueError, match="one value per symbol"):
        targets(np.array([0.1, 0.2, 0.3, 0.4]), SYMS5)


# 14. No file access and no study import


def test_module_opens_no_file_and_imports_no_study():
    text = Path(dr1_book.__file__).read_text(encoding="utf-8")
    for needle in ("open(", "Path(", "import os", "sandbox.studies"):
        assert needle not in text, needle


# 15. A held coin without a reading


def _held_without_reading(second_row: list[float], **kwargs: float) -> BookResult:
    opens = np.full((3, 6), 10.0)
    readings = _readings_array(3, 6, {0: R6, 1: second_row})
    return _run(opens, readings, **kwargs)[1]


def test_held_coin_without_a_reading_forces_a_rebalance_inside_the_band():
    unranked = list(R6)
    unranked[3] = NAN  # DDD loses its reading while holding 0.5 / 9
    res = _held_without_reading(unranked)
    assert res.weights[1][3] == pytest.approx(0.5 / 9.0, abs=1e-12)
    assert res.ranked.tolist() == [0, 6, 5]
    new_targets = targets(np.array(unranked), SYMS6)
    assert new_targets is not None
    gaps = np.abs(new_targets - res.weights[1])
    assert float(gaps.max()) == pytest.approx(0.5 / 9.0, abs=1e-12)  # below 0.09 for every coin
    assert float(gaps.max()) < 0.09
    assert res.rebalanced.tolist() == [False, True, True]
    assert res.weights[2][3] == 0.0
    expected = {0: 0.0, 1: 2.0, 2: -2.0, 4: 1.0, 5: -1.0}  # the other five by reading, in sixths
    for coin, sixths in expected.items():
        assert res.weights[2][coin] == pytest.approx(sixths / 6.0, abs=1e-12)


def test_held_coin_keeps_its_reading_with_band_half_gives_no_second_rebalance():
    # The largest target on six coins is 2.5 / 9, below 0.5, so with this band the book never rebalances at all.
    res = _held_without_reading(list(R6), band=0.5)
    assert res.rebalanced.tolist() == [False, False, False]
    assert not res.weights.any()


def test_unranked_held_coin_rebalances_whatever_the_band():
    # Band 0.2 lets the first decision trade (2.5 / 9 is above it), and the second gap of 0.5 / 9 is far inside it.
    unranked = list(R6)
    unranked[3] = NAN
    res = _held_without_reading(unranked, band=0.2)
    assert res.rebalanced.tolist() == [False, True, True]
    assert res.weights[2][3] == 0.0
