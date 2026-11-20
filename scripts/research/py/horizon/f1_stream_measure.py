#!/usr/bin/env python3
"""Return-free measurement of the 100 ms tape streams for the horizon-f1 lock (rules 1, 2 and 6).

It reads timing fields (t, st, exch, recv), the ok flag and whether the quote fields form a PRESENT row
(positive finite bid, ask and sizes with bid < ask). It computes no mid, no price change, no forecast and
no return, and it refuses every day from READ_FIRST_DATE on. It lives beside horizon/f1 and not inside it, so it
is not part of lock_digest(). Run on the VPS in the research image (no network):

    python -m horizon.f1_stream_measure --tape /tape --out /out/<label>.json --days 2026-11-15,2026-11-16,...
    python -m horizon.f1_stream_measure --selftest

What it reports, per UTC day and coin (BTC, ETH, SOL):
  latency   recv - exch over distinct frames (distinct pairs of exch and recv), per venue, per coin and by hour
  rows      ticks with a row, not ok, late, present, stale (st - recv above 2,000 ms), duplicates
  usable    the share of usable decision seconds of rule 2, with the first failing reason and the share by hour
  fills     the share of fill ticks t + FILL_DELAY_MS whose row cannot fill an order sent at t (rule 6)
  gaps      the lines of gaps.jsonl that touch the day, by venue and reason
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import math
import os
import re
import tempfile
import time
import zlib

import numpy as np

try:  # faster when the image has it, same result
    import orjson

    _loads = orjson.loads
except Exception:
    _loads = json.loads

COINS = ("BTC", "ETH", "SOL")
READ_FIRST_DATE = dt.date(2026, 11, 22)  # the lock's first read day: nothing from here on is opened
TICK_MS = 100
DAY_MS = 86_400_000
SECONDS = 86_400
TICKS = 864_000
PRE = 3_400  # ticks kept before the day (300 s gap window + 30 s lookback + carry, with room)
POST = 60  # ticks after the day, never filled (the next day is not read): a fill tick there finds no row
N = PRE + TICKS + POST
STALE_ROW_MS = 2_000
CARRY_TICKS = 2  # CARRY_MS = 200
VENUE_HOLD_MS = 300
FILL_SEARCH_TICKS = 20  # FILL_SEARCH_MS = 2,000
DAY_MIN_USABLE = 0.80
GAP_WINDOW_S = 300
GAP_MIN_POINTS = 150
GAP_LINE_LOOKBACK_MS = 30_000
RET_LAGS = (1, 5, 10, 50, 300)  # 100 ms, 500 ms, 1 s, 5 s, 30 s in ticks
OFI_LAGS = (10, 50, 300)  # 1 s, 5 s, 30 s in ticks
DRAFT_P90_MS = 180
REASONS = (
    "lighter_row_absent",
    "lighter_row_late",
    "lighter_row_not_present",
    "binance_state",
    "lighter_ret",
    "lighter_ofi",
    "binance_ret",
    "binance_ofi",
    "gap_feature",
    "gap_line",
)
FILE_RE = re.compile(r"^(?P<stream>[a-z0-9-]+)-(?P<hour>\d\d)(?:\.part(?P<part>\d+))?\.jsonl\.gz$")


def day_start_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


def fill_delay_ms(p90: int) -> int:
    """Rule 6: VENUE_HOLD_MS + 2 x p90, raised to a multiple of 100 ms, at least 500."""
    return max(500, -(-(VENUE_HOLD_MS + 2 * p90) // 100) * 100)


class Arr:
    """One stream, coin and day on the tick grid [day - PRE, day + 24 h + POST)."""

    def __init__(self) -> None:
        self.seen = np.zeros(N, dtype=bool)
        self.ok = np.zeros(N, dtype=bool)
        self.late = np.zeros(N, dtype=bool)
        self.pres = np.zeros(N, dtype=bool)
        self.st = np.full(N, -1, dtype=np.int64)
        self.exch = np.full(N, -1, dtype=np.int64)
        self.recv = np.full(N, -1, dtype=np.int64)
        self.dups = 0

    def place(self, idx, ok, late, pres, st, exch, recv) -> None:
        if not idx:
            return
        i = np.asarray(idx, dtype=np.int64)
        _, first = np.unique(i, return_index=True)  # the first row of a tick in read order is used
        first.sort()
        keep = first[~self.seen[i[first]]]
        self.dups += len(i) - len(keep)
        j = i[keep]
        self.seen[j] = True
        self.ok[j] = np.asarray(ok, dtype=bool)[keep]
        self.late[j] = np.asarray(late, dtype=bool)[keep]
        self.pres[j] = np.asarray(pres, dtype=bool)[keep]
        self.st[j] = np.asarray(st, dtype=np.int64)[keep]
        self.exch[j] = np.asarray(exch, dtype=np.int64)[keep]
        self.recv[j] = np.asarray(recv, dtype=np.int64)[keep]


def _pos(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def is_present(r: dict) -> bool:
    """Rule 1: ok, positive finite bid, ask and sizes, bid < ask, st - recv at most STALE_ROW_MS."""
    if r.get("ok") is not True:
        return False
    bid, ask = r.get("bid"), r.get("ask")
    if not (_pos(bid) and _pos(ask) and _pos(r.get("bidSz")) and _pos(r.get("askSz"))):
        return False
    if not bid < ask:
        return False
    recv, st = r.get("recv"), r.get("st")
    if not isinstance(recv, int) or not isinstance(st, int):
        return False
    return st - recv <= STALE_ROW_MS


def stream_files(folder: str, stream: str, hours=None) -> list[str]:
    """Published files of one stream in read order (hour, part number). .tmp, .crashed-* and .failed-* never match."""
    found = []
    if not os.path.isdir(folder):
        return []
    for name in os.listdir(folder):
        m = FILE_RE.match(name)
        if not m or m.group("stream") != stream:
            continue
        hour = int(m.group("hour"))
        if hours is not None and hour not in hours:
            continue
        found.append((hour, int(m.group("part") or 1), os.path.join(folder, name)))
    found.sort()
    return [p for _, _, p in found]


def read_stream_day(tape: str, day: dt.date, stream: str, notes: list[str]) -> dict[str, Arr]:
    base = day_start_ms(day) - PRE * TICK_MS
    out = {c: Arr() for c in COINS}
    prev = (day - dt.timedelta(days=1)).isoformat()
    files = stream_files(os.path.join(tape, prev), stream, hours={23}) + stream_files(
        os.path.join(tape, day.isoformat()), stream
    )
    for path in files:
        cols = {c: ([], [], [], [], [], [], []) for c in COINS}
        try:
            with gzip.open(path, "rb") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    r = _loads(line)
                    col = cols.get(r.get("coin"))
                    if col is None:
                        continue
                    t = r.get("t")
                    st = r.get("st")
                    if not isinstance(t, int) or not isinstance(st, int) or t % TICK_MS:
                        continue
                    i = (t - base) // TICK_MS
                    if i < 0 or i >= N:
                        continue
                    exch, recv = r.get("exch"), r.get("recv")
                    col[0].append(i)
                    col[1].append(r.get("ok") is True)
                    col[2].append(r.get("reason") == "late")
                    col[3].append(is_present(r))
                    col[4].append(st)
                    col[5].append(exch if isinstance(exch, int) else -1)
                    col[6].append(recv if isinstance(recv, int) else -1)
        except (EOFError, OSError, zlib.error, ValueError) as err:
            notes.append(f"read stopped in {os.path.relpath(path, tape)}: {type(err).__name__}: {err}")
        for c in COINS:
            out[c].place(*cols[c])
    return out


def state_of(pres: np.ndarray) -> np.ndarray:
    """The state at tick i is defined when a present row exists at i, i - 1 or i - 2 (CARRY_MS = 200)."""
    s = pres.copy()
    for k in range(1, CARRY_TICKS + 1):
        s[k:] |= pres[:-k]
    return s


def gap_seconds(lines: list[dict], coin: str, day: dt.date) -> np.ndarray:
    """Rule 2: seconds t of the day with a qualifying gap line overlapping [t - 30 s, t]."""
    d0 = day_start_ms(day)
    diff = np.zeros(SECONDS + 1, dtype=np.int64)
    for g in lines:
        if g.get("venue") not in ("lighter", "tape"):
            continue
        if g.get("coin") is not None and g.get("coin") != coin:
            continue
        if g.get("stream") not in (None, "lighter-trades"):
            continue
        lo, hi = g.get("from"), g.get("to")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)):
            continue
        a = max(0, -(-(int(lo) - d0) // 1000))  # first whole second t with from <= t
        b = min(SECONDS - 1, (int(hi) + GAP_LINE_LOOKBACK_MS - d0) // 1000)  # last t with to >= t - 30 s
        if b < a:
            continue
        diff[a] += 1
        diff[b + 1] -= 1
    return np.cumsum(diff[:SECONDS]) > 0


def usable_flags(lit: Arr, bin_: Arr, gap_mask: np.ndarray):
    """Rule 2 for one coin and day. Returns the usable flag per second and the first failing reason per second."""
    si = PRE + 10 * np.arange(SECONDS, dtype=np.int64)
    s_l, s_b = state_of(lit.pres), state_of(bin_.pres)
    cum_l = np.concatenate(([0], np.cumsum(lit.pres, dtype=np.int64)))
    cum_b = np.concatenate(([0], np.cumsum(bin_.pres, dtype=np.int64)))

    row = lit.pres[si]
    ret_l = np.ones(SECONDS, dtype=bool)
    ret_b = np.ones(SECONDS, dtype=bool)
    for k in RET_LAGS:
        ret_l &= s_l[si - k]
        ret_b &= s_b[si - k]
    ofi_l = np.ones(SECONDS, dtype=bool)
    ofi_b = np.ones(SECONDS, dtype=bool)
    for n in OFI_LAGS:  # the state at t - w, the state at t, and at least 90% of the ticks of (t - w, t] present
        ofi_l &= s_l[si - n] & s_l[si] & ((cum_l[si + 1] - cum_l[si + 1 - n]) * 10 >= 9 * n)
        ofi_b &= s_b[si - n] & s_b[si] & ((cum_b[si + 1] - cum_b[si + 1 - n]) * 10 >= 9 * n)
    # gap: both states at t, and at least GAP_MIN_POINTS of the whole seconds of [t - 300 s, t - 1 s] with both states
    ext = PRE - 10 * GAP_WINDOW_S + 10 * np.arange(SECONDS + GAP_WINDOW_S, dtype=np.int64)
    both = s_l[ext] & s_b[ext]
    cum = np.concatenate(([0], np.cumsum(both, dtype=np.int64)))
    k = np.arange(SECONDS, dtype=np.int64)
    gap_feat = (cum[k + GAP_WINDOW_S] - cum[k] >= GAP_MIN_POINTS) & both[k + GAP_WINDOW_S]

    checks = (
        ("lighter_row_absent", lit.seen[si]),
        ("lighter_row_late", ~(lit.seen[si] & lit.late[si])),
        ("lighter_row_not_present", row),
        ("binance_state", s_b[si]),
        ("lighter_ret", ret_l),
        ("lighter_ofi", ofi_l),
        ("binance_ret", ret_b),
        ("binance_ofi", ofi_b),
        ("gap_feature", gap_feat),
        ("gap_line", ~gap_mask),
    )
    reason = np.full(SECONDS, -1, dtype=np.int8)
    usable = np.ones(SECONDS, dtype=bool)
    for idx, (name, good) in enumerate(checks):
        assert REASONS[idx] == name
        reason[usable & ~good] = idx
        usable &= good
    return usable, reason


def fill_stats(lit: Arr, usable: np.ndarray, p90: int, delay: int) -> dict:
    """Rule 6 on the usable seconds: can the row at T = t + delay fill an order sent at st(t)?"""
    si = PRE + 10 * np.arange(SECONDS, dtype=np.int64)[usable]
    n = int(si.size)
    if n == 0:
        return {"seconds": 0}
    earliest = lit.st[si] + VENUE_HOLD_MS + p90
    if delay // TICK_MS + FILL_SEARCH_TICKS >= POST:
        raise SystemExit(f"fill delay {delay} ms does not fit the {POST} ticks kept after the day")
    j = si + delay // TICK_MS
    at_t = lit.pres[j] & (lit.exch[j] >= earliest)
    old = lit.pres[j] & ~at_t
    later = np.zeros(n, dtype=bool)
    for k in range(1, FILL_SEARCH_TICKS + 1):
        later |= lit.pres[j + k] & (lit.exch[j + k] >= earliest)
    moved = ~at_t & later
    return {
        "seconds": n,
        "cannot_fill": int(n - at_t.sum()),
        "cannot_fill_share": float(1 - at_t.mean()),
        "row_not_present": int((~lit.pres[j]).sum()),
        "exch_too_old": int(old.sum()),
        "moved_within_2s": int(moved.sum()),
        "no_row_within_2s": int((~at_t & ~later).sum()),
    }


def frames_of(a: Arr) -> np.ndarray:
    """recv - exch of the distinct frames (distinct pairs of exch and recv) seen on the day's own ticks, with recv."""
    sl = slice(PRE, PRE + TICKS)
    sel = a.seen[sl] & (a.exch[sl] >= 0) & (a.recv[sl] >= 0)
    if not sel.any():
        return np.zeros((0, 2), dtype=np.int64)
    pairs = np.unique(np.stack([a.exch[sl][sel], a.recv[sl][sel]], axis=1), axis=0)
    return pairs


def lat_summary(lag: np.ndarray) -> dict:
    if lag.size == 0:
        return {"frames": 0}
    p = np.percentile(lag, [50, 90, 99])
    return {
        "frames": int(lag.size),
        "min": int(lag.min()),
        "p50": float(p[0]),
        "p90": float(p[1]),
        "p99": float(p[2]),
        "share_over_1s": float((lag > 1000).mean()),
    }


def age_summary(age: np.ndarray) -> dict:
    """st - exch over present rows: how old the frame behind a row is when the row is sampled."""
    if age.size == 0:
        return {"rows": 0}
    p = np.percentile(age, [50, 90, 99])
    return {
        "rows": int(age.size),
        "p50": float(p[0]),
        "p90": float(p[1]),
        "p99": float(p[2]),
        "share_over_1s": float((age > 1000).mean()),
    }


def row_stats(a: Arr) -> dict:
    sl = slice(PRE, PRE + TICKS)
    seen = a.seen[sl]
    n = int(seen.sum())
    grid = PRE + np.arange(TICKS, dtype=np.int64)
    base_free = a.st[sl] - (grid - PRE) * TICK_MS  # st minus the tick, up to the day's start
    known = seen & a.ok[sl] & (a.recv[sl] >= 0)  # ok rows only: a not-ok row keeps an old recv
    return {
        "ticks": TICKS,
        "rows": n,
        "no_row": TICKS - n,
        "not_ok": int((seen & ~a.ok[sl]).sum()),
        "late": int((seen & a.late[sl]).sum()),
        "present": int(a.pres[sl].sum()),
        "stale_over_2s": int((known & (a.st[sl] - a.recv[sl] > STALE_ROW_MS)).sum()),
        "duplicates": a.dups,
        "_st_base": base_free,  # removed by the caller after the lateness is read
    }


def read_gaps(tape: str) -> list[dict]:
    out = []
    path = os.path.join(tape, "gaps.jsonl")
    if not os.path.exists(path):
        return out
    with open(path, "rb") as fh:
        for line in fh:
            try:
                g = json.loads(line)
            except ValueError:
                continue
            if isinstance(g, dict):
                out.append(g)
    return out


def gap_inventory(lines: list[dict], day: dt.date) -> dict:
    d0, d1 = day_start_ms(day), day_start_ms(day) + DAY_MS
    inv: dict[str, dict] = {}
    for g in lines:
        lo, hi = g.get("from"), g.get("to")
        if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or hi < d0 or lo >= d1:
            continue
        coin = g.get("coin")
        scope = "all" if coin is None else ("fast" if coin in COINS else "other")
        key = f"{g.get('venue')}|{g.get('reason')}|{scope}"
        e = inv.setdefault(key, {"lines": 0, "seconds_in_day": 0.0, "longest_s": 0.0, "hours": []})
        e["lines"] += 1
        span = (min(hi, d1) - max(lo, d0)) / 1000
        e["seconds_in_day"] += span
        e["longest_s"] = max(e["longest_s"], span)
        h = int((max(lo, d0) - d0) // 3_600_000)
        if h not in e["hours"]:
            e["hours"].append(h)
    for e in inv.values():
        e["seconds_in_day"] = round(e["seconds_in_day"], 1)
        e["longest_s"] = round(e["longest_s"], 1)
        e["hours"].sort()
    return inv


def measure_day(tape: str, day: dt.date, gaps: list[dict], keep: dict) -> dict:
    notes: list[str] = []
    d0 = day_start_ms(day)
    lit = read_stream_day(tape, day, "lighter-100ms", notes)
    bnc = read_stream_day(tape, day, "binance-100ms", notes)
    res: dict = {
        "day": day.isoformat(),
        "notes": notes,
        "coins": {},
        "latency": {},
        "row_age": {},
        "gaps": gap_inventory(gaps, day),
    }
    for venue, arrs in (("lighter", lit), ("binance", bnc)):
        lags, recvs = [], []
        per = {}
        for c in COINS:
            pairs = frames_of(arrs[c])
            lag = pairs[:, 1] - pairs[:, 0] if pairs.size else np.zeros(0, dtype=np.int64)
            per[c] = lat_summary(lag)
            lags.append(lag)
            recvs.append(pairs[:, 1] if pairs.size else np.zeros(0, dtype=np.int64))
        lag_all = np.concatenate(lags)
        recv_all = np.concatenate(recvs)
        hour = np.clip((recv_all - d0) // 3_600_000, 0, 23)
        by_hour = []
        for h in range(24):
            s = lat_summary(lag_all[hour == h])
            by_hour.append({"hour": h, **{k: s.get(k) for k in ("frames", "p50", "p90", "share_over_1s")}})
        res["latency"][venue] = {"pooled": lat_summary(lag_all), "by_coin": per, "by_hour": by_hour}
        keep.setdefault(venue, []).append(lag_all)
        # The age of the book a present row shows, st - exch: what the fill check of rule 6 leans on.
        sl = slice(PRE, PRE + TICKS)
        age = np.concatenate(
            [(arrs[c].st[sl] - arrs[c].exch[sl])[arrs[c].pres[sl] & (arrs[c].exch[sl] >= 0)] for c in COINS]
        )
        res["row_age"][venue] = age_summary(age)
        keep.setdefault("age_" + venue, []).append(age)
    kept = True
    for c in COINS:
        gm = gap_seconds(gaps, c, day)
        usable, reason = usable_flags(lit[c], bnc[c], gm)
        rows = {}
        for venue, a in (("lighter", lit[c]), ("binance", bnc[c])):
            rs = row_stats(a)
            lateness = rs.pop("_st_base") - d0
            seen = a.seen[PRE : PRE + TICKS]
            rs["sampled_over_50ms_late"] = int((seen & (lateness > 50)).sum())
            rows[venue] = rs
        share = float(usable.mean())
        kept &= share >= DAY_MIN_USABLE
        res["coins"][c] = {
            "usable_seconds": int(usable.sum()),
            "usable_share": share,
            "reasons": {REASONS[i]: int((reason == i).sum()) for i in range(len(REASONS))},
            "gap_line_seconds": int(gm.sum()),
            "usable_share_by_hour": [round(float(x), 4) for x in usable.reshape(24, 3600).mean(axis=1)],
            "rows": rows,
        }
        keep.setdefault("fill", {})[(day.isoformat(), c)] = (lit[c], usable)
    res["kept_training_day"] = bool(kept)
    return res


def run(tape: str, days: list[dt.date], out_path: str, allow_partial: bool) -> dict:
    now_ms = int(time.time() * 1000)
    for d in days:
        if d >= READ_FIRST_DATE:
            raise SystemExit(f"refused: {d} is on or after READ_FIRST_DATE {READ_FIRST_DATE}")
        if not allow_partial and now_ms < day_start_ms(d) + DAY_MS + 15 * 60_000:
            raise SystemExit(f"refused: {d} is not over yet (use --allow-partial for a preview)")
    gaps = read_gaps(tape)
    gaps_read = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    keep: dict = {}
    result: dict = {
        "what": "horizon-f1 return-free measurement of the 100 ms streams (timing fields and row counts only)",
        "generated_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "days": [d.isoformat() for d in days],
        "partial_days_allowed": allow_partial,
        "gaps_file_read_utc": gaps_read,  # a gap line is written when its gap ends: one still open then has no line
        "gap_lines": len(gaps),
        "by_day": [],
    }
    for d in days:
        t0 = time.time()
        r = measure_day(tape, d, gaps, keep)
        r["seconds_to_measure"] = round(time.time() - t0, 1)
        result["by_day"].append(r)
        print(
            f"{d} kept={r['kept_training_day']} " + " ".join(f"{c}={r['coins'][c]['usable_share']:.4f}" for c in COINS),
            flush=True,
        )
    pooled = {}
    for venue in ("lighter", "binance"):
        pooled[venue] = lat_summary(np.concatenate(keep[venue]))
    result["pooled_latency"] = pooled
    result["pooled_row_age"] = {v: age_summary(np.concatenate(keep["age_" + v])) for v in ("lighter", "binance")}
    measured = int(math.ceil(pooled["lighter"]["p90"]))
    p90s = sorted({DRAFT_P90_MS, measured})
    result["latency_p90_ms_measured"] = measured
    result["fill_delay_ms_from_measured"] = fill_delay_ms(measured)
    result["kept_training_days"] = int(sum(r["kept_training_day"] for r in result["by_day"]))
    fills = []
    for p90 in p90s:
        delay = fill_delay_ms(p90)
        entry = {"latency_p90_ms": p90, "fill_delay_ms": delay, "by_day_coin": {}, "by_coin": {}}
        for c in COINS:
            tot = {
                "seconds": 0,
                "cannot_fill": 0,
                "row_not_present": 0,
                "exch_too_old": 0,
                "moved_within_2s": 0,
                "no_row_within_2s": 0,
            }
            for d in days:
                fs = fill_stats(*keep["fill"][(d.isoformat(), c)], p90, delay)
                entry["by_day_coin"][f"{d.isoformat()}|{c}"] = fs
                for k in tot:
                    tot[k] += fs.get(k, 0)
            tot["cannot_fill_share"] = tot["cannot_fill"] / tot["seconds"] if tot["seconds"] else None
            entry["by_coin"][c] = tot
        fills.append(entry)
    result["fill_ticks"] = fills
    tmp = out_path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(result, fh, indent=1)
    os.replace(tmp, out_path)
    return result


# ----------------------------------------------------------------------------------------------------------------
# Self test: synthetic arrays and a synthetic tape folder with known answers.


def _full(st_lag: int = 0, exch_lag: int = 120) -> Arr:
    a = Arr()
    a.seen[:] = True
    a.ok[:] = True
    a.pres[:] = True
    grid = np.arange(N, dtype=np.int64) * TICK_MS
    a.st[:] = grid + st_lag
    a.exch[:] = grid - exch_lag
    a.recv[:] = grid - 10
    return a


def _drop(a: Arr, ticks) -> None:
    for i in ticks:
        a.seen[i] = a.ok[i] = a.pres[i] = False


def _count(reason: np.ndarray) -> dict:
    return {REASONS[i]: int((reason == i).sum()) for i in range(len(REASONS)) if (reason == i).any()}


def selftest() -> None:
    none = np.zeros(SECONDS, dtype=bool)
    sec = lambda k: PRE + 10 * k  # noqa: E731

    # 1. A complete tape: every second usable.
    u, r = usable_flags(_full(), _full(), none)
    assert u.all() and _count(r) == {}, _count(r)

    # 2. One Lighter row missing on a whole second: that second only (carry and 90% rules absorb it elsewhere).
    lit = _full()
    _drop(lit, [sec(1000)])
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_row_absent": 1} and not u[1000] and u.sum() == SECONDS - 1, _count(r)

    # 2b. The same row there but late, and one there but not present.
    lit = _full()
    lit.ok[sec(1000)] = lit.pres[sec(1000)] = False
    lit.late[sec(1000)] = True
    lit.pres[sec(2000)] = False
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_row_late": 1, "lighter_row_not_present": 1}, _count(r)

    # 3. Two Lighter ticks missing inside one second: 8 of 10 ticks, the 1 s flow window of the next second fails.
    lit = _full()
    _drop(lit, [sec(1000) + 3, sec(1000) + 4])
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_ofi": 1} and not u[1001], _count(r)

    # 4. Three Binance ticks missing up to a whole second u: the state at u is undefined, so u fails, and so do
    #    the seconds whose 1 s, 5 s and 30 s lookbacks land on u.
    bnc = _full()
    _drop(bnc, [sec(1000) - 2, sec(1000) - 1, sec(1000)])
    u, r = usable_flags(_full(), bnc, none)
    assert _count(r) == {"binance_state": 1, "binance_ret": 3}, _count(r)
    assert [int(x) for x in np.flatnonzero(~u)] == [1000, 1001, 1005, 1030]

    # 4b. The carry is 200 ms: two Lighter ticks missing at a whole second cost that second only, because the
    #     state one second later is still carried from the tick 200 ms before.
    lit = _full()
    _drop(lit, [sec(3000) - 11, sec(3000) - 10])
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_row_absent": 1} and not u[2999] and u[3000], _count(r)
    # 4c. Three ticks missing 500 ms and 100 ms before a second: the state at that lookback is undefined, and the
    #     return feature is the first reason (the flow window fails as well).
    for lag in (5, 1):
        lit, bnc = _full(), _full()
        _drop(lit, [sec(4000) - lag - k for k in range(3)])
        _drop(bnc, [sec(6000) - lag - k for k in range(3)])
        u, r = usable_flags(lit, bnc, none)
        assert _count(r) == {"lighter_ret": 1, "binance_ret": 1} and not u[4000] and not u[6000], (lag, _count(r))

    # 4d. Six ticks missing inside one second: its own second fails on the 500 ms lookback, and the 5 s flow window
    #     (44 of 50 ticks) fails for the four seconds after it.
    lit = _full()
    _drop(lit, range(sec(7000) + 2, sec(7000) + 8))
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_ret": 1, "lighter_ofi": 4}, _count(r)
    assert [int(x) for x in np.flatnonzero(~u)] == [7001, 7002, 7003, 7004, 7005]
    # 4e. 31 ticks missing in a row (3.1 s): three rows absent, seven seconds whose lookbacks land in the hole, and
    #     the 30 s flow window (269 of 300 ticks) fails until the hole has left it.
    bnc = _full()
    _drop(bnc, range(sec(8000) + 2, sec(8000) + 33))
    lit = _full()
    _drop(lit, range(sec(8000) + 2, sec(8000) + 33))
    u, r = usable_flags(lit, _full(), none)
    assert _count(r) == {"lighter_row_absent": 3, "lighter_ret": 7, "lighter_ofi": 23}, _count(r)
    assert u[8034] and not u[8030] and int((~u).sum()) == 33
    u, r = usable_flags(_full(), bnc, none)
    assert _count(r) == {"binance_state": 3, "binance_ret": 7, "binance_ofi": 23}, _count(r)

    # 5. Both venues silent for 200 s from second a: 200 absent rows, 30 s of the 30 s lookback, then the gap
    #    feature until 150 of the last 300 seconds have both states again (350 unusable seconds in all).
    lit, bnc = _full(), _full()
    a0 = 5000
    silent = range(sec(a0), sec(a0 + 200))
    _drop(lit, silent)
    _drop(bnc, silent)
    u, r = usable_flags(lit, bnc, none)
    assert _count(r) == {"lighter_row_absent": 200, "lighter_ret": 30, "gap_feature": 120}, _count(r)
    assert not u[a0 + 349] and u[a0 + 350] and u[a0 - 1]

    # 6. Gap lines: venue lighter or tape, this coin or no coin, reaching 30 s past their end.
    day = dt.date(2026, 11, 16)
    d0 = day_start_ms(day)
    lines = [
        {"venue": "lighter", "coin": None, "reason": "disconnect", "from": d0 + 100_000, "to": d0 + 105_000},
        {"venue": "binance", "coin": None, "reason": "disconnect", "from": d0 + 200_000, "to": d0 + 205_000},
        {"venue": "lighter", "coin": "NEAR", "reason": "resubscribe", "from": d0 + 300_000, "to": d0 + 305_000},
        {"venue": "lighter", "coin": "ETH", "reason": "resubscribe", "from": d0 + 400_000, "to": d0 + 400_500},
        {"venue": "tape", "coin": None, "reason": "process-start", "from": d0 - 10_000, "to": d0 + 2_300},
    ]
    gm_btc, gm_eth = gap_seconds(lines, "BTC", day), gap_seconds(lines, "ETH", day)
    assert int(gm_btc.sum()) == 36 + 33 and gm_btc[100] and gm_btc[135] and not gm_btc[136] and not gm_btc[99]
    assert gm_btc[0] and gm_btc[32] and not gm_btc[33] and not gm_btc[200] and not gm_btc[300]
    assert int(gm_eth.sum()) == 36 + 33 + 31 and gm_eth[400] and gm_eth[430] and not gm_eth[431]
    u, r = usable_flags(_full(), _full(), gm_btc)
    assert _count(r) == {"gap_line": 69}, _count(r)
    inv = gap_inventory(lines, day)
    assert inv["tape|process-start|all"]["seconds_in_day"] == 2.3 and inv["lighter|resubscribe|other"]["lines"] == 1

    # 7. Fill ticks. Rows carry exch = tick - 120 and decisions are sampled on the tick: with p90 180 the earliest
    #    match is t + 480 and the row at t + 700 shows exch t + 580, so every usable second fills at its tick.
    assert fill_delay_ms(180) == 700 and fill_delay_ms(100) == 500 and fill_delay_ms(60) == 500
    assert fill_delay_ms(200) == 700 and fill_delay_ms(201) == 800 and fill_delay_ms(150) == 600
    assert fill_delay_ms(40) == 500 and fill_delay_ms(0) == 500
    lit = _full()
    u = np.ones(SECONDS, dtype=bool)
    fs = fill_stats(lit, u, 180, 700)
    assert fs["cannot_fill"] == 0 and fs["seconds"] == SECONDS, fs
    lit.exch[sec(10) + 7] = (
        sec(10)
    ) * TICK_MS + 400  # an old book at the fill tick of second 10: moved to the next row
    _drop(lit, range(sec(20) + 7, sec(20) + 7 + 21))  # no row for 2.1 s from the fill tick of second 20
    lit.pres[sec(30) + 7] = False  # the fill tick of second 30 not present, the next row can fill
    fs = fill_stats(lit, u, 180, 700)
    # The 2.1 s hole also holds the fill ticks of seconds 21 and 22, which find a later row inside 2 s.
    assert fs["cannot_fill"] == 5 and fs["exch_too_old"] == 1 and fs["row_not_present"] == 4, fs
    assert fs["moved_within_2s"] == 4 and fs["no_row_within_2s"] == 1, fs
    # A decision sampled 40 ms late moves the earliest match to t + 520: the row at t + 700 (exch t + 580) still fills,
    # and with exch = tick - 200 (t + 500) it no longer does.
    assert fill_stats(_full(st_lag=40), u, 180, 700)["cannot_fill"] == 0
    assert fill_stats(_full(st_lag=40, exch_lag=200), u, 180, 700)["cannot_fill"] == SECONDS
    assert fill_stats(_full(exch_lag=200), u, 180, 700)["cannot_fill"] == 0  # exch t + 500 against t + 480
    assert fill_stats(_full(), np.zeros(SECONDS, dtype=bool), 180, 700) == {"seconds": 0}

    # 8. Reading a tape folder: parts in order, the first row of a tick wins, .tmp and .crashed files are skipped,
    #    rows of other coins and off-grid ticks are dropped, the last hour of the day before is read.
    with tempfile.TemporaryDirectory() as tape:
        d0 = day_start_ms(day)

        def row(t, coin="BTC", **kw):
            base = {
                "t": t,
                "st": t,
                "coin": coin,
                "exch": t - 120,
                "recv": t - 10,
                "bid": 10.0,
                "ask": 10.1,
                "bidSz": 1.0,
                "askSz": 2.0,
                "rt100": 0.5,
                "ok": True,
            }
            base.update(kw)
            return base

        def write(folder, name, rows):
            os.makedirs(os.path.join(tape, folder), exist_ok=True)
            with gzip.open(os.path.join(tape, folder, name), "wb") as fh:
                for x in rows:
                    fh.write(json.dumps(x).encode() + b"\n")

        null_px = {"bid": None, "ask": None, "bidSz": None, "askSz": None}
        write(
            "2026-11-16",
            "lighter-100ms-00.jsonl.gz",
            [
                row(d0),
                row(d0 + 100, exch=d0 - 20, recv=d0 + 90),
                row(d0 + 200, ok=False, reason="late", st=d0 + 270, **null_px),
                row(d0 + 300, bid=10.2),  # crossed: not present
                row(d0 + 400, exch=d0 - 3520, recv=d0 - 1700),  # stale by 2,100 ms: not present
                row(d0 + 500, coin="DOGE"),
                row(d0 + 650),  # another coin, an off-grid tick
                row(d0 + 700, askSz=0),
                row(d0 + 800, exch=d0 - 20, recv=d0 + 90),  # zero size, a repeated frame
                row(d0 + 900, coin="ETH"),
                # not ok with an old recv: it is no stale row (only ok rows are counted) and it still is a frame
                row(d0 + 1100, ok=False, exch=d0 - 1120, recv=d0 - 1000, **null_px),
            ],
        )
        write("2026-11-16", "lighter-100ms-00.part2.jsonl.gz", [row(d0, bid=None), row(d0 + 1000)])
        write("2026-11-16", "lighter-100ms-00.jsonl.gz.tmp", [row(d0 + 2000)])
        write("2026-11-16", "lighter-100ms-01.jsonl.gz.crashed-123", [row(d0 + 3000)])
        write("2026-11-16", "binance-100ms-00.jsonl.gz", [row(d0 + 4000)])
        write("2026-11-15", "lighter-100ms-23.jsonl.gz", [row(d0 - 100), row(d0 - 400_000)])
        write("2026-11-15", "lighter-100ms-22.jsonl.gz", [row(d0 - 200)])
        notes: list[str] = []
        got = read_stream_day(tape, day, "lighter-100ms", notes)
        btc = got["BTC"]
        at = lambda ms: PRE + ms // TICK_MS  # noqa: E731
        assert notes == [] and btc.dups == 1 and int(btc.seen.sum()) == 10, (notes, btc.dups, int(btc.seen.sum()))
        assert [bool(btc.pres[at(ms)]) for ms in (0, 100, 200, 300, 400, 700, 800, 1000)] == [
            True,
            True,
            False,
            False,
            False,
            False,
            True,
            True,
        ]
        assert btc.late[at(200)] and not btc.ok[at(200)] and btc.st[at(200)] == d0 + 270
        assert btc.pres[at(-100)] and not btc.seen[at(-200)] and not btc.seen[at(2000)] and not btc.seen[at(3000)]
        assert int(got["ETH"].seen.sum()) == 1 and int(got["SOL"].seen.sum()) == 0
        rs = row_stats(btc)
        rs.pop("_st_base")
        assert rs == {
            "ticks": TICKS,
            "rows": 9,
            "no_row": TICKS - 9,
            "not_ok": 2,
            "late": 1,
            "present": 4,
            "stale_over_2s": 1,
            "duplicates": 1,
        }, rs
        # 9. Latency over distinct frames: the frame (d0 - 20, d0 + 90) was sampled twice and counts once.
        pairs = frames_of(btc)
        lag = pairs[:, 1] - pairs[:, 0]
        assert len(lag) == 8 and sorted(int(x) for x in lag) == [110, 110, 110, 110, 110, 110, 120, 1820], sorted(lag)
        s = lat_summary(lag)
        assert s["frames"] == 8 and s["p50"] == 110.0 and s["min"] == 110 and abs(s["share_over_1s"] - 1 / 8) < 1e-12
        assert lat_summary(np.zeros(0, dtype=np.int64)) == {"frames": 0}

        # 10. The whole run on the tiny tape, and the span guard.
        with open(os.path.join(tape, "gaps.jsonl"), "w") as fh:
            fh.write(
                json.dumps(
                    {
                        "t": 1,
                        "venue": "tape",
                        "coin": None,
                        "reason": "process-start",
                        "from": d0 + 5_000,
                        "to": d0 + 6_000,
                    }
                )
                + "\n"
            )
            fh.write("not json\n")
        res = run(tape, [day], os.path.join(tape, "out.json"), allow_partial=False)
        assert res["kept_training_days"] == 0 and res["by_day"][0]["coins"]["BTC"]["usable_seconds"] == 0
        assert res["by_day"][0]["coins"]["BTC"]["gap_line_seconds"] == 32
        assert res["by_day"][0]["gaps"] == {
            "tape|process-start|all": {"lines": 1, "seconds_in_day": 1.0, "longest_s": 1.0, "hours": [0]}
        }
        assert res["pooled_latency"]["lighter"]["frames"] == 9 and res["latency_p90_ms_measured"] >= 110
        # Row age over the five present Lighter rows (four of BTC, one of ETH): 120 ms each but the repeated frame.
        age = res["by_day"][0]["row_age"]["lighter"]
        assert age == {"rows": 5, "p50": 120.0, "p90": age["p90"], "p99": age["p99"], "share_over_1s": 0.0}, age
        assert 120 < age["p90"] < 820 and res["pooled_row_age"]["lighter"]["rows"] == 5
        assert (
            res["by_day"][0]["row_age"]["binance"]["rows"] == 1
            and res["gap_lines"] == 1
            and "gaps_file_read_utc" in res
        )
        assert json.load(open(os.path.join(tape, "out.json")))["days"] == ["2026-11-16"]
        for bad in (dt.date(2026, 11, 22), dt.date(2026, 12, 1)):
            try:
                run(tape, [bad], os.path.join(tape, "x.json"), allow_partial=True)
            except SystemExit as err:
                assert "READ_FIRST_DATE" in str(err)
            else:
                raise AssertionError("a read-span day was not refused")
        today = dt.datetime.now(dt.UTC).date()
        if today < READ_FIRST_DATE:
            try:
                run(tape, [today], os.path.join(tape, "x.json"), allow_partial=False)
            except SystemExit as err:
                assert "not over yet" in str(err)
            else:
                raise AssertionError("an unfinished day was not refused")
    print("selftest ok")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--tape")
    ap.add_argument("--out")
    ap.add_argument("--days", help="comma separated UTC days, YYYY-MM-DD")
    ap.add_argument(
        "--allow-partial", action="store_true", help="preview a day that is not over (never for the lock's numbers)"
    )
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return
    if not (args.tape and args.out and args.days):
        ap.error("--tape, --out and --days are required")
    days = [dt.date.fromisoformat(x) for x in args.days.split(",") if x]
    if days != sorted(set(days)):
        ap.error("--days must be distinct and in date order")
    run(args.tape, days, args.out, args.allow_partial)


if __name__ == "__main__":
    main()
