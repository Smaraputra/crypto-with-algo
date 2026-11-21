"""horizon-f1 synthetic tape for the dry run (rule 9)."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from horizon.f1 import data, grid, lock

__all__ = [
    "BASE_PRICE",
    "BINANCE_HALF_SPREAD_BPS",
    "BINANCE_NOISE_BPS",
    "ANCHOR_SCALE",
    "ANCHOR_TICK",
    "BOOK_USD",
    "CANARY_ROW_TICK",
    "CANARY_SCALE",
    "CANARY_TICK",
    "JUMP_TICK",
    "LOOK_SCALE",
    "LOOK_TICK",
    "LIGHTER_HALF_SPREAD_BPS",
    "NO_TIME",
    "PatternDay",
    "PrintPattern",
    "QuotePattern",
    "SEED",
    "SEEDS",
    "SIGMA_TICK_BPS",
    "SynthCoinDay",
    "Z_MAX",
    "beta_bps",
    "build_coin_day",
    "shift_gaps",
    "write_day",
    "write_gaps",
    "write_oracle",
]

SEED = 20_261_122
SEEDS = (SEED, SEED + 1)  # R9.6: the registered dry run and its one repeat
SIGMA_TICK_BPS = 0.3
Z_MAX = 0.9
JUMP_TICK = lock.FILL_DELAY_MS // lock.TICK_MS + 1
CANARY_TICK = JUMP_TICK + 1
CANARY_ROW_TICK = 1
# R9.5, the traps. Sizes are multiples of beta_bps(). The canary is larger than the planted jump, so a pipeline that
# swaps one for the other shows an R2 above the oracle. LOOK: a factor q(t) moves the mid at tick t + 100 (where no
# correct feature of second t can see it) and again inside the target window, so a feature that reads a mid after t
# gains. ANCHOR: z(t) also moves the mid at tick t + 300, before the fill tick, so a target measured from t in
# place of t + FILL_DELAY_MS gains.
CANARY_SCALE = 1.5
LOOK_TICK = 1
LOOK_SCALE = 0.5
ANCHOR_TICK = 3
ANCHOR_SCALE = 0.5
BASE_PRICE = {"BTC": 60_000.0, "ETH": 1_800.0, "SOL": 75.0}
BOOK_USD = 1_000.0
LIGHTER_HALF_SPREAD_BPS = 0.05
BINANCE_HALF_SPREAD_BPS = 0.10
BINANCE_NOISE_BPS = 0.02
NO_TIME = int(np.iinfo(np.int32).min)


def beta_bps() -> float:
    """R9.4: the size of the planted jump per unit of z, for the planted tape. v = Z_MAX ** 2 / 3 is the variance of
    z, c and q, and a, L, C are ANCHOR_SCALE, LOOK_SCALE, CANARY_SCALE. The 10-second target of second k holds the
    increments of ticks 10k + 7 to 10k + 106: 100 ticks of noise; of z, the planted jump of second k (1), both jumps
    of seconds k + 1 to k + 9 ((1 + a) ** 2 each, the same z twice) and the anchor of second k + 10 (a ** 2); of q,
    the second jump of second k (L ** 2), both of seconds k + 1 to k + 9 ((2L) ** 2 each) and the first of second
    k + 10 (L ** 2); the canary of seconds k to k + 9 (C ** 2 each). So var(y_10) = 100 * SIGMA_TICK_BPS ** 2 +
    beta ** 2 * v * m with m = 1 + 9 (1 + a) ** 2 + a ** 2 + 38 L ** 2 + 10 C ** 2, and beta ** 2 * v =
    PLANTED_R2 * var(y_10) gives beta = SIGMA_TICK_BPS / math.sqrt(v * (1 - PLANTED_R2 * m) / (100 * PLANTED_R2))."""
    v = Z_MAX**2 / 3.0
    a, look, can = ANCHOR_SCALE, LOOK_SCALE, CANARY_SCALE
    m = 1.0 + 9.0 * (1.0 + a) ** 2 + a**2 + 38.0 * look**2 + 10.0 * can**2
    r2 = 0.01  # readings.PLANTED_R2 (readings imports nothing from here; a test holds the two equal)
    return float(SIGMA_TICK_BPS / math.sqrt(v * (1.0 - r2 * m) / (100.0 * r2)))


@dataclass
class QuotePattern:
    """One stream and coin of one pattern day, arrays of grid.N_TICKS."""

    claimed: np.ndarray
    present: np.ndarray
    dst: np.ndarray
    dexch: np.ndarray
    drecv: np.ndarray


@dataclass
class PrintPattern:
    """The prints of one coin of one pattern day."""

    t_rel: np.ndarray
    recv_rel: np.ndarray
    liq: np.ndarray
    has_tfee: np.ndarray


@dataclass
class PatternDay:
    """One pattern day across venues and coins."""

    lighter: dict[str, QuotePattern]
    binance: dict[str, QuotePattern]
    prints: dict[str, PrintPattern]
    gaps: list[dict]


@dataclass
class SynthCoinDay:
    """One coin and day in memory."""

    lighter: grid.VenueGrid
    binance: grid.VenueGrid
    prints: data.PrintRows
    print_px: np.ndarray
    print_tfee: np.ndarray
    z: np.ndarray
    c: np.ndarray
    q: np.ndarray
    beta: float
    end_log_mid: float


def build_coin_day(
    day: dt.date,
    coin: str,
    pattern: PatternDay,
    planted: bool,
    start_log_mid: float = 0.0,
    seed: int = SEED,
) -> SynthCoinDay:
    """Builds one synthetic coin-day in memory."""
    if not (lock.READ_FIRST_DATE <= day <= lock.HARD_LAST_DATE):
        raise ValueError(f"day {day} is outside read span {lock.READ_FIRST_DATE}..{lock.HARD_LAST_DATE}")
    if coin not in lock.COINS:
        raise ValueError(f"unknown coin {coin}")

    N = grid.N_TICKS
    S = lock.DAY_S
    i = (day - lock.READ_FIRST_DATE).days
    ci = lock.COINS.index(coin)
    d0 = data.day_start_ms(day)

    # 1. Random numbers
    rng = np.random.default_rng([seed, i, ci, 0])
    eps = rng.normal(0.0, SIGMA_TICK_BPS, N)
    z = rng.uniform(-Z_MAX, Z_MAX, S)
    c = rng.uniform(-Z_MAX, Z_MAX, S)
    imb_l = rng.uniform(-Z_MAX, Z_MAX, N)
    imb_b = rng.uniform(-Z_MAX, Z_MAX, N)
    noise_b = rng.normal(0.0, BINANCE_NOISE_BPS, N)
    q = rng.uniform(-Z_MAX, Z_MAX, S)

    # 2. Latent log mid in bps. Only the planted jump depends on `planted`: the traps are in both tapes.
    beta = beta_bps() if planted else 0.0
    unit = beta_bps()
    k_sec = np.arange(S)
    inc = eps.copy()
    inc[10 * k_sec + JUMP_TICK] += beta * z
    inc[10 * k_sec + CANARY_TICK] += CANARY_SCALE * unit * c
    inc[10 * k_sec + LOOK_TICK] += LOOK_SCALE * unit * q
    inc[10 * k_sec + JUMP_TICK] += LOOK_SCALE * unit * q
    inc[10 * k_sec + ANCHOR_TICK] += ANCHOR_SCALE * unit * z
    x = start_log_mid + np.cumsum(inc)
    end_log_mid = float(x[-1])

    # 3. Mids
    base_px = BASE_PRICE[coin]
    mid_l = base_px * np.exp(x / 10_000.0)
    mid_b = base_px * np.exp((x + noise_b) / 10_000.0)

    # 4. Imbalances per tick
    imb_l[10 * k_sec] = z
    imb_l[10 * k_sec + CANARY_ROW_TICK] = c
    imb_b[10 * k_sec + CANARY_ROW_TICK] = c

    # 5. Books
    hl = LIGHTER_HALF_SPREAD_BPS
    bid_l = mid_l * (1.0 - hl / 10_000.0)
    ask_l = mid_l * (1.0 + hl / 10_000.0)
    total_l = BOOK_USD / mid_l
    bid_sz_l = total_l * (1.0 + imb_l) / 2.0
    ask_sz_l = total_l * (1.0 - imb_l) / 2.0
    rt100_l = np.full(N, 2.0 * hl, dtype=np.float64)

    hb = BINANCE_HALF_SPREAD_BPS
    bid_b = mid_b * (1.0 - hb / 10_000.0)
    ask_b = mid_b * (1.0 + hb / 10_000.0)
    total_b = BOOK_USD / mid_b
    bid_sz_b = total_b * (1.0 + imb_b) / 2.0
    ask_sz_b = total_b * (1.0 - imb_b) / 2.0
    rt100_b = np.full(N, 2.0 * hb, dtype=np.float64)

    # 6. Grids
    t_ticks = d0 + np.arange(N, dtype=np.int64) * lock.TICK_MS

    pat_l = pattern.lighter[coin]
    st_l = np.where(pat_l.claimed, t_ticks + pat_l.dst, data.MISSING_TIME).astype(np.int64)
    exch_l = np.where(pat_l.claimed & (pat_l.dexch != NO_TIME), t_ticks + pat_l.dexch, data.MISSING_TIME).astype(
        np.int64
    )
    recv_l = np.where(pat_l.claimed & (pat_l.drecv != NO_TIME), t_ticks + pat_l.drecv, data.MISSING_TIME).astype(
        np.int64
    )

    lighter_grid = grid.VenueGrid(
        start_ms=d0,
        claimed=pat_l.claimed.copy(),
        present=pat_l.present.copy(),
        st=st_l,
        exch=exch_l,
        recv=recv_l,
        bid=np.where(pat_l.present, bid_l, np.nan),
        ask=np.where(pat_l.present, ask_l, np.nan),
        bid_sz=np.where(pat_l.present, bid_sz_l, np.nan),
        ask_sz=np.where(pat_l.present, ask_sz_l, np.nan),
        rt100=np.where(pat_l.present, rt100_l, np.nan),
        duplicates=0,
    )

    pat_b = pattern.binance[coin]
    st_b = np.where(pat_b.claimed, t_ticks + pat_b.dst, data.MISSING_TIME).astype(np.int64)
    exch_b = np.where(pat_b.claimed & (pat_b.dexch != NO_TIME), t_ticks + pat_b.dexch, data.MISSING_TIME).astype(
        np.int64
    )
    recv_b = np.where(pat_b.claimed & (pat_b.drecv != NO_TIME), t_ticks + pat_b.drecv, data.MISSING_TIME).astype(
        np.int64
    )

    binance_grid = grid.VenueGrid(
        start_ms=d0,
        claimed=pat_b.claimed.copy(),
        present=pat_b.present.copy(),
        st=st_b,
        exch=exch_b,
        recv=recv_b,
        bid=np.where(pat_b.present, bid_b, np.nan),
        ask=np.where(pat_b.present, ask_b, np.nan),
        bid_sz=np.where(pat_b.present, bid_sz_b, np.nan),
        ask_sz=np.where(pat_b.present, ask_sz_b, np.nan),
        rt100=np.where(pat_b.present, rt100_b, np.nan),
        duplicates=0,
    )

    # 7. Pattern prints of the coin
    pat_p = pattern.prints[coin]
    n_pat = len(pat_p.t_rel)
    rng_p = np.random.default_rng([seed, i, ci, 1])
    pat_usd = np.round(np.exp(rng_p.normal(5.0, 1.5, n_pat)), 2) + 1.0
    pat_buy = rng_p.random(n_pat) < 0.5
    pat_t = d0 + pat_p.t_rel
    pat_recv = d0 + pat_p.recv_rel
    pat_liq = pat_p.liq
    pat_has_tfee = pat_p.has_tfee

    if n_pat > 0:
        pat_tick_idx = np.clip(pat_p.t_rel // lock.TICK_MS, 0, N - 1).astype(np.int64)
        pat_px = mid_l[pat_tick_idx]
    else:
        pat_px = np.zeros(0, dtype=np.float64)

    # 8. Canary prints
    k_can = np.arange(1, S)
    can_ticks = 10 * k_can
    can_mask = pat_l.claimed[can_ticks] & pat_l.present[can_ticks]
    k_sel = k_can[can_mask]
    ticks_sel = 10 * k_sel
    n_can = len(k_sel)

    can_t = d0 + lock.SECOND_MS * k_sel.astype(np.int64) - 50
    can_recv = lighter_grid.st[ticks_sel] + 1
    can_usd = 1.0 + 1_000.0 * np.abs(c[k_sel])
    can_buy = c[k_sel] > 0
    can_liq = np.zeros(n_can, dtype=bool)
    can_has_tfee = np.zeros(n_can, dtype=bool)
    can_px = mid_l[ticks_sel]

    # 9. Prints combined
    all_t = np.concatenate([pat_t, can_t])
    all_recv = np.concatenate([pat_recv, can_recv])
    all_usd = np.concatenate([pat_usd, can_usd])
    all_buy = np.concatenate([pat_buy, can_buy])
    all_liq = np.concatenate([pat_liq, can_liq])
    all_trade = ~all_liq
    all_has_tfee = np.concatenate([pat_has_tfee, can_has_tfee])
    all_fee_class = np.where(all_has_tfee, np.int8(1), np.int8(0))

    prints = data.PrintRows(
        t=all_t,
        recv=all_recv,
        usd=all_usd,
        buy=all_buy,
        liq=all_liq,
        trade=all_trade,
        fee_class=all_fee_class,
    )
    print_px = np.concatenate([pat_px, can_px])
    print_tfee = all_has_tfee

    return SynthCoinDay(
        lighter=lighter_grid,
        binance=binance_grid,
        prints=prints,
        print_px=print_px,
        print_tfee=print_tfee,
        z=z,
        c=c,
        q=q,
        beta=beta,
        end_log_mid=end_log_mid,
    )


def write_day(
    tape: Path,
    day: dt.date,
    coins: Mapping[str, SynthCoinDay],
    gaps: list[dict] | None = None,
) -> dict[str, str]:
    """Writes the three streams of one day in the recorder's layout, `tape/YYYY-MM-DD/<stream>-HH.jsonl.gz`, one
    file per stream and hour 00 to 23 (an hour without a row gets no file), and returns {rel name: sha256} for the
    files written (data.sha256_file). The day folder must not exist yet (ValueError).
    Quote rows (streams "lighter-100ms" and "binance-100ms"), for every CLAIMED tick, in tick order and within a
    tick in lock.COINS order: {"t", "st", "coin", "exch", "recv", "ok", "bid", "ask", "bidSz", "askSz", "rt100"}
    with exch and recv null where they are data.MISSING_TIME; a present row has "ok": true and the five numbers as
    Python floats; a claimed row that is not present has "ok": false and null for the five numbers. A row goes to
    the hour of its t.
    Print rows (stream "lighter-trades"), all coins merged and sorted by t (stable): {"t", "recv", "coin", "px",
    "sz", "usd", "buy", "type"} with sz = usd / px, type "liquidation" where liq else "trade", plus "tfee": 0.0
    where print_tfee. A print goes to the hour of its t; a print whose t is before the day start is skipped.
    json.dumps with default settings (it writes floats so that they read back exactly). gzip compresslevel 1.
    When `gaps` is given nothing is written for them here (see write_gaps)."""
    tape_path = Path(tape)
    day_folder = tape_path / day.isoformat()
    if day_folder.exists():
        raise ValueError(f"day folder already exists: {day_folder}")
    day_folder.mkdir(parents=True, exist_ok=False)

    out_hashes: dict[str, str] = {}
    d0 = data.day_start_ms(day)

    # 1. Quote streams: lighter-100ms and binance-100ms
    for stream_name in ("lighter-100ms", "binance-100ms"):
        venue_grids = [
            (c, coins[c].lighter if stream_name == "lighter-100ms" else coins[c].binance) for c in lock.COINS
        ]
        for h in range(24):
            tick_start = h * 36_000
            tick_end = tick_start + 36_000

            lines: list[str] = []
            for tick_idx in range(tick_start, tick_end):
                t_val = int(d0 + tick_idx * lock.TICK_MS)
                for coin, g in venue_grids:
                    if not g.claimed[tick_idx]:
                        continue
                    is_pres = bool(g.present[tick_idx])
                    st_val = int(g.st[tick_idx])
                    exch_raw = g.exch[tick_idx]
                    recv_raw = g.recv[tick_idx]
                    exch_val = int(exch_raw) if exch_raw != data.MISSING_TIME else None
                    recv_val = int(recv_raw) if recv_raw != data.MISSING_TIME else None

                    if is_pres:
                        row_obj: dict[str, object] = {
                            "t": t_val,
                            "st": st_val,
                            "coin": coin,
                            "exch": exch_val,
                            "recv": recv_val,
                            "ok": True,
                            "bid": float(g.bid[tick_idx]),
                            "ask": float(g.ask[tick_idx]),
                            "bidSz": float(g.bid_sz[tick_idx]),
                            "askSz": float(g.ask_sz[tick_idx]),
                            "rt100": float(g.rt100[tick_idx]),
                        }
                    else:
                        row_obj = {
                            "t": t_val,
                            "st": st_val,
                            "coin": coin,
                            "exch": exch_val,
                            "recv": recv_val,
                            "ok": False,
                            "bid": None,
                            "ask": None,
                            "bidSz": None,
                            "askSz": None,
                            "rt100": None,
                        }
                    lines.append(json.dumps(row_obj))

            if lines:
                file_name = f"{stream_name}-{h:02d}.jsonl.gz"
                file_path = day_folder / file_name
                with gzip.open(file_path, "wt", encoding="utf-8", compresslevel=1) as fh:
                    fh.write("\n".join(lines) + "\n")
                rel_name = f"{day.isoformat()}/{file_name}"
                out_hashes[rel_name] = data.sha256_file(file_path)

    # 2. Print rows: lighter-trades
    merged_prints: list[dict[str, object]] = []
    for coin in lock.COINS:
        scd = coins[coin]
        p = scd.prints
        p_px = scd.print_px
        p_tfee = scd.print_tfee
        n_p = len(p.t)
        for j in range(n_p):
            t_val = int(p.t[j])
            if t_val < d0:
                continue
            usd_val = float(p.usd[j])
            px_val = float(p_px[j])
            p_obj: dict[str, object] = {
                "t": t_val,
                "recv": int(p.recv[j]),
                "coin": coin,
                "px": px_val,
                "sz": float(usd_val / px_val),
                "usd": usd_val,
                "buy": bool(p.buy[j]),
                "type": "liquidation" if p.liq[j] else "trade",
            }
            if bool(p_tfee[j]):
                p_obj["tfee"] = 0.0
            merged_prints.append(p_obj)

    # All coins merged and sorted by t (stable)
    merged_prints.sort(key=lambda r: int(r["t"]))

    hourly_prints: dict[int, list[str]] = {h: [] for h in range(24)}
    for r in merged_prints:
        h = int((int(r["t"]) - d0) // 3_600_000)
        if 0 <= h <= 23:
            hourly_prints[h].append(json.dumps(r))

    for h in range(24):
        p_lines = hourly_prints[h]
        if not p_lines:
            continue
        file_name = f"{data.TRADE_STREAM}-{h:02d}.jsonl.gz"
        file_path = day_folder / file_name
        with gzip.open(file_path, "wt", encoding="utf-8", compresslevel=1) as fh:
            fh.write("\n".join(p_lines) + "\n")
        rel_name = f"{day.isoformat()}/{file_name}"
        out_hashes[rel_name] = data.sha256_file(file_path)

    return out_hashes


def shift_gaps(gaps: list[dict], day: dt.date) -> list[dict]:
    """The pattern day's gap lines moved to `day`: a copy of each dict with "from" and "to" replaced by
    data.day_start_ms(day) + the relative values, and "t" (when present) set to the new "to"."""
    d0 = data.day_start_ms(day)
    shifted: list[dict] = []
    for gap in gaps:
        item = dict(gap)
        new_from = int(d0 + gap["from"])
        new_to = int(d0 + gap["to"])
        item["from"] = new_from
        item["to"] = new_to
        if "t" in item:
            item["t"] = new_to
        shifted.append(item)
    return shifted


def write_gaps(path: Path, lines: list[dict]) -> None:
    """Writes gap lines to path as one JSON object per line, plain text; the file must not exist."""
    p = Path(path)
    if p.exists():
        raise ValueError(f"gaps file already exists: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        for line in lines:
            fh.write(json.dumps(line) + "\n")


def write_oracle(path: Path, coins: Mapping[str, SynthCoinDay]) -> None:
    """np.savez at `path` (must not exist) with, for each coin, the arrays f"{coin}_z", f"{coin}_c", f"{coin}_q" and
    the scalar f"{coin}_beta": what the dry run needs to compute the oracle of R9.6."""
    p = Path(path)
    target = p if p.name.endswith(".npz") else p.with_name(f"{p.name}.npz")
    if p.exists() or target.exists():
        raise ValueError(f"oracle file already exists: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    arrays: dict[str, np.ndarray | float] = {}
    for coin, scd in coins.items():
        arrays[f"{coin}_z"] = scd.z
        arrays[f"{coin}_c"] = scd.c
        arrays[f"{coin}_q"] = scd.q
        arrays[f"{coin}_beta"] = np.float64(scd.beta)
    np.savez(target, **arrays)
