"""Sandbox trading costs by point-in-time volume rank. SANDBOX, exploration, no claim.

Tiers and the ranking median follow `scripts/research/broad-trend.ts` (ranks 1-10 at 2 bps, 11-25 at 5 bps,
26-50 at 10 bps, median daily quote volume over 30 days with at least 20 traded bars). The ten signal coins
keep `r4.costs.coin_slippage_bps`. This ranking has no eligibility rule and no asset dedupe: it prices a
coin, it does not choose a universe.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from r4.costs import BINANCE_FUTURES_MAKER_FEE, BINANCE_FUTURES_TAKER_FEE, COIN_SLIPPAGE_BPS, coin_slippage_bps
from sandbox.series import as_ms

DAY_MS = 86_400_000
SLIPPAGE_TIERS = ((10, 2.0), (25, 5.0), (50, 10.0))  # (highest rank of the tier, bps per side)
RANKING_WINDOW_DAYS = 30
MIN_RANKING_BARS = 20
RANK_COLUMNS = ("closeMs", "symbol", "rank", "medianQuoteVolume")

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_REQUIRED_DAILY_COLUMNS = frozenset({"symbol", "openTime", "volume", "quoteVolume"})
_REQUIRED_RANK_COLUMNS = frozenset({"closeMs", "symbol", "rank"})

__all__ = [
    "BINANCE_FUTURES_MAKER_FEE",
    "BINANCE_FUTURES_TAKER_FEE",
    "COIN_SLIPPAGE_BPS",
    "DAY_MS",
    "MIN_RANKING_BARS",
    "RANKING_WINDOW_DAYS",
    "RANK_COLUMNS",
    "SLIPPAGE_TIERS",
    "coin_slippage_bps",
    "cost_per_side",
    "monthly_volume_ranks",
    "rank_at",
    "slippage_bps",
    "tier_slippage_bps",
]


def _validate_tail_bps(tail_bps: float | None) -> float | None:
    if tail_bps is None:
        return None
    if isinstance(tail_bps, (bool, np.bool_)) or not isinstance(tail_bps, (int, float, np.integer, np.floating)):
        raise ValueError(f"tail_bps must be a finite number >= {SLIPPAGE_TIERS[-1][1]}, got {type(tail_bps).__name__}")
    val = float(tail_bps)
    if not math.isfinite(val) or val < SLIPPAGE_TIERS[-1][1]:
        raise ValueError(f"tail_bps must be finite and >= {SLIPPAGE_TIERS[-1][1]}, got {val}")
    return val


def _validate_fee(fee: float) -> float:
    if isinstance(fee, (bool, np.bool_)) or not isinstance(fee, (int, float, np.integer, np.floating)):
        raise ValueError(f"fee must be a finite number in [0, 0.01), got {type(fee).__name__}")
    val = float(fee)
    if not math.isfinite(val) or val < 0.0 or val >= 0.01:
        raise ValueError(f"fee must be finite, >= 0, and < 0.01, got {val}")
    return 0.0 if val == 0.0 else val


def _parse_rank(rank: object) -> int | None:
    if rank is None:
        return None
    if isinstance(rank, (bool, np.bool_)):
        raise ValueError("rank cannot be a bool")
    if isinstance(rank, (int, np.integer)):
        val = int(rank)
        if val <= 0:
            raise ValueError(f"rank must be a positive whole number, got {val}")
        return val
    if isinstance(rank, (float, np.floating)):
        val_f = float(rank)
        if math.isnan(val_f):
            return None
        if not math.isfinite(val_f) or val_f <= 0.0 or not val_f.is_integer():
            raise ValueError(f"rank must be a positive whole number, got {val_f}")
        return int(val_f)
    raise ValueError(f"rank must be a positive whole number, None, or NaN, got {type(rank).__name__}")


def tier_slippage_bps(rank: object, *, tail_bps: float | None) -> float:
    """Return taker slippage in bps per side from volume rank tiers."""
    tail_val = _validate_tail_bps(tail_bps)
    rank_int = _parse_rank(rank)

    if rank_int is not None:
        for max_rank, bps in SLIPPAGE_TIERS:
            if rank_int <= max_rank:
                return float(bps)

    if tail_val is None:
        raise ValueError("rank is outside the top 50 or unranked; the study must state tail_bps")
    return tail_val


def slippage_bps(symbol: str, rank: object, *, tail_bps: float | None) -> float:
    """Return taker slippage in bps per side for symbol at the given volume rank."""
    _validate_tail_bps(tail_bps)
    if symbol in COIN_SLIPPAGE_BPS:
        return coin_slippage_bps(symbol)
    return tier_slippage_bps(rank, tail_bps=tail_bps)


def cost_per_side(symbol: str, rank: object, *, fee: float, tail_bps: float | None) -> float:
    """Return total one-way trading cost (fee + slippage) as a fraction of notional."""
    fee_val = _validate_fee(fee)
    return fee_val + slippage_bps(symbol, rank, tail_bps=tail_bps) / 10_000.0


def _numeric_float64(column: pd.Series, name: str) -> np.ndarray:
    arr = np.asarray(column)
    if np.issubdtype(arr.dtype, np.bool_):
        raise ValueError(f"{name} must be numeric, got bool")
    if np.issubdtype(arr.dtype, np.integer) or np.issubdtype(arr.dtype, np.floating):
        return arr.astype(np.float64, copy=False)
    if arr.dtype == object:
        items = column.tolist()
        out = np.empty(len(items), dtype=np.float64)
        for i, item in enumerate(items):
            if item is None or item is pd.NA:
                out[i] = np.nan
            elif isinstance(item, (bool, np.bool_)) or not isinstance(item, (int, float, np.integer, np.floating)):
                raise ValueError(f"{name} must be numeric")
            else:
                out[i] = float(item)
        return out
    raise ValueError(f"{name} must be numeric, got {arr.dtype}")


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def _month_start_ms(year: int, month: int) -> int:
    dt = datetime(year, month, 1, tzinfo=UTC)
    return int((dt - _EPOCH_UTC) // timedelta(milliseconds=1))


def _next_month_start_ms(close_ms: int) -> int:
    dt = _EPOCH_UTC + timedelta(milliseconds=close_ms)
    year, month = _next_month(dt.year, dt.month)
    return _month_start_ms(year, month)


def _monthly_closes(min_open_ms: int, max_open_ms: int) -> list[int]:
    lo = min_open_ms + DAY_MS
    hi = max_open_ms + DAY_MS
    lo_dt = _EPOCH_UTC + timedelta(milliseconds=lo)
    year = lo_dt.year
    month = lo_dt.month
    close_ms = _month_start_ms(year, month)
    if close_ms < lo:
        year, month = _next_month(year, month)
        close_ms = _month_start_ms(year, month)

    closes: list[int] = []
    while close_ms <= hi:
        closes.append(close_ms)
        year, month = _next_month(year, month)
        close_ms = _month_start_ms(year, month)
    return closes


def _empty_ranks_frame(closes: list[int]) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "closeMs": np.empty(0, dtype=np.int64),
            "symbol": pd.Series([], dtype="str"),
            "rank": np.empty(0, dtype=np.int64),
            "medianQuoteVolume": np.empty(0, dtype=np.float64),
        }
    )
    out.attrs["closes"] = closes
    return out


def monthly_volume_ranks(daily: pd.DataFrame) -> pd.DataFrame:
    """Compute point-in-time monthly volume rankings from daily bars."""
    missing_cols = _REQUIRED_DAILY_COLUMNS - set(daily.columns)
    if missing_cols:
        raise ValueError(f"missing required columns: {sorted(missing_cols)}")

    if len(daily) == 0:
        return _empty_ranks_frame([])

    symbols = daily["symbol"].tolist()
    if not all(isinstance(s, str) and len(s) > 0 for s in symbols):
        raise ValueError("symbol must be a non-empty string in every row")

    open_times = as_ms(daily["openTime"], "openTime")
    if (open_times % DAY_MS != 0).any():
        raise ValueError(f"openTime values must be whole multiples of DAY_MS ({DAY_MS})")

    volumes = _numeric_float64(daily["volume"], "volume")
    quote_volumes = _numeric_float64(daily["quoteVolume"], "quoteVolume")

    if pd.DataFrame({"symbol": symbols, "openTime": open_times}).duplicated().any():
        raise ValueError("duplicate (symbol, openTime) rows are not allowed")

    closes = _monthly_closes(int(open_times.min()), int(open_times.max()))
    if not closes:
        return _empty_ranks_frame([])

    traded_mask = (volumes > 0.0) & np.isfinite(quote_volumes)
    by_symbol: dict[str, tuple[list[int], list[float]]] = {}
    for sym, ot, qv, is_traded in zip(
        symbols,
        open_times.tolist(),
        quote_volumes.tolist(),
        traded_mask.tolist(),
        strict=True,
    ):
        if not is_traded:
            continue
        bucket = by_symbol.get(sym)
        if bucket is None:
            by_symbol[sym] = ([ot], [qv])
        else:
            bucket[0].append(ot)
            bucket[1].append(qv)

    sorted_by_symbol: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for sym, (ot_list, qv_list) in by_symbol.items():
        if len(ot_list) < MIN_RANKING_BARS:
            continue
        ot_arr = np.array(ot_list, dtype=np.int64)
        qv_arr = np.array(qv_list, dtype=np.float64)
        order = np.argsort(ot_arr, kind="mergesort")
        sorted_by_symbol[sym] = (ot_arr[order], qv_arr[order])

    out_close_ms: list[int] = []
    out_symbols: list[str] = []
    out_ranks: list[int] = []
    out_medians: list[float] = []

    window_ms = RANKING_WINDOW_DAYS * DAY_MS
    for close_ms in closes:
        win_start = close_ms - window_ms
        # A daily bar closes at openTime + DAY_MS, so openTime + DAY_MS <= close_ms iff openTime <= close_ms - DAY_MS.
        win_end = close_ms - DAY_MS
        candidates: list[tuple[str, float]] = []
        for sym, (ot_sorted, qv_sorted) in sorted_by_symbol.items():
            if ot_sorted[-1] < win_start or ot_sorted[0] > win_end:
                continue
            lo_idx = int(np.searchsorted(ot_sorted, win_start, side="left"))
            hi_idx = int(np.searchsorted(ot_sorted, win_end, side="right"))
            if hi_idx - lo_idx < MIN_RANKING_BARS:
                continue
            med = float(np.median(qv_sorted[lo_idx:hi_idx]))
            candidates.append((sym, med))

        candidates.sort(key=lambda item: (-item[1], item[0]))
        for rank_idx, (sym, med) in enumerate(candidates, start=1):
            out_close_ms.append(close_ms)
            out_symbols.append(sym)
            out_ranks.append(rank_idx)
            out_medians.append(med)

    if not out_close_ms:
        return _empty_ranks_frame(closes)

    out = pd.DataFrame(
        {
            "closeMs": np.array(out_close_ms, dtype=np.int64),
            "symbol": pd.Series(out_symbols, dtype="str"),
            "rank": np.array(out_ranks, dtype=np.int64),
            "medianQuoteVolume": np.array(out_medians, dtype=np.float64),
        }
    )
    out.attrs["closes"] = closes
    return out


def rank_at(ranks: pd.DataFrame, symbol: str, decision_times: object) -> np.ndarray:
    """Return the symbol's point-in-time rank at each decision time as a float64 array."""
    if "closes" not in ranks.attrs or ranks.attrs["closes"] is None:
        raise ValueError("ranks.attrs['closes'] is required")
    missing_cols = _REQUIRED_RANK_COLUMNS - set(ranks.columns)
    if missing_cols:
        raise ValueError(f"ranks missing required columns: {sorted(missing_cols)}")
    if not isinstance(symbol, str) or len(symbol) == 0:
        raise ValueError("symbol must be a non-empty string")

    dt = as_ms(decision_times, "decision_times")
    closes_raw = ranks.attrs["closes"]
    closes_arr = np.sort(as_ms(closes_raw, "closes"))

    if len(dt) == 0:
        return np.empty(0, dtype=np.float64)
    if len(closes_arr) == 0:
        return np.full(len(dt), np.nan, dtype=np.float64)

    sub = ranks[ranks["symbol"] == symbol]
    rank_by_close: dict[int, float] = {}
    if len(sub) > 0:
        for close_val, rank_val in zip(
            sub["closeMs"].to_numpy(dtype=np.int64).tolist(),
            sub["rank"].to_numpy(dtype=np.float64).tolist(),
            strict=True,
        ):
            rank_by_close[close_val] = rank_val

    expiries = np.array([_next_month_start_ms(int(c)) for c in closes_arr], dtype=np.int64)
    close_ranks = np.array([rank_by_close.get(int(c), np.nan) for c in closes_arr], dtype=np.float64)

    pos = np.searchsorted(closes_arr, dt, side="right") - 1
    has_close = pos >= 0
    safe_pos = np.where(has_close, pos, 0)
    in_window = has_close & (dt < expiries[safe_pos])
    out = np.where(in_window, close_ranks[safe_pos], np.nan)
    return out.astype(np.float64, copy=False)
