"""Horizon-f1 pipeline stages (the fit, simulation and assemble stages of rules 5 to 8)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from horizon.f1 import gate, grid, lock, readings, report, stats, trade, verdict

__all__ = [
    "Decisions",
    "HorizonFits",
    "MODELS",
    "SimSpec",
    "SimStore",
    "assemble",
    "fit_all",
    "forecast_bps",
    "forecast_scale",
    "gate_table",
    "model_days",
    "sim_specs",
    "simulate_all",
]

MODELS = ("full", "baseline", "placebo")
EARLY_LABEL = "earlier than the venue allows"  # R8.2: a fill delay below VENUE_HOLD_MS + LATENCY_P90_MS


@dataclass(frozen=True)
class SimSpec:
    name: str
    horizon_s: int
    delay_ms: int
    threshold: float
    model: str  # one of MODELS


def sim_specs() -> tuple[SimSpec, ...]:
    """The 39 simulations, for each h of lock.HORIZONS_S in order, with tid = f"F-{h}":
    (tid, h, lock.FILL_DELAY_MS, 1.0, "full")                       the judged run of the trial
    (f"{tid}/late", h, lock.LATE_FILL_MS, 1.0, "full")              clause (e)
    (f"{tid}/delay-{D}", h, D, 1.0, "full") for D in readings.DESCRIPTIVE_FILL_DELAYS_MS
    (f"{tid}/threshold-{m}", h, lock.FILL_DELAY_MS, m, "full") for m in readings.THRESHOLD_MULTIPLES
        (m written with str(m), e.g. "F-5/threshold-0.5")
    (f"{tid}/baseline", h, lock.FILL_DELAY_MS, 1.0, "baseline")
    (f"{tid}/placebo", h, lock.FILL_DELAY_MS, 1.0, "placebo")"""
    specs: list[SimSpec] = []
    for h in lock.HORIZONS_S:
        tid = f"F-{h}"
        specs.append(SimSpec(tid, h, lock.FILL_DELAY_MS, 1.0, "full"))
        specs.append(SimSpec(f"{tid}/late", h, lock.LATE_FILL_MS, 1.0, "full"))
        for d in readings.DESCRIPTIVE_FILL_DELAYS_MS:
            specs.append(SimSpec(f"{tid}/delay-{d}", h, d, 1.0, "full"))
        for m in readings.THRESHOLD_MULTIPLES:
            specs.append(SimSpec(f"{tid}/threshold-{m}", h, lock.FILL_DELAY_MS, float(m), "full"))
        specs.append(SimSpec(f"{tid}/baseline", h, lock.FILL_DELAY_MS, 1.0, "baseline"))
        specs.append(SimSpec(f"{tid}/placebo", h, lock.FILL_DELAY_MS, 1.0, "placebo"))
    return tuple(specs)


@dataclass
class HorizonFits:
    real: gate.HorizonFit  # mode "usable", days kept
    full_null: np.ndarray  # float64 (draws, 3): r2_full, r2_base, increment of each draw of the full null, draw 1 first
    binance_null: np.ndarray  # float64 (draws,): the increment of each draw of the Binance-only null
    binance_real: gate.HorizonFit  # mode "binance_null" with every offset zero (R5.5), days not kept


def fit_all(
    provider: gate.Provider,
    kept: Mapping[dt.date, bool],
    *,
    draws: int = lock.FIT_NULL_DRAWS,
    days: Sequence[dt.date] | None = None,
    horizons: Sequence[int] = readings.NULL_HORIZONS_S,
    load: Callable[[str], list[float] | None] | None = None,
    save: Callable[[str, list[float]], None] | None = None,
) -> dict[int, HorizonFits]:
    """For each horizon h, in the given order: real = gate.run_fit(provider, h, kept=kept, days=days);
    binance_real = gate.run_fit(provider, h, "binance_null", zeros int64 of readings.SPAN_DAYS, kept=kept, days=days,
    keep_days=False); then for draw = 1 .. draws: the full null (gate.null_run(provider, h, "full_null", draw, ...))
    giving the row [r2_full, r2_base, increment], and the Binance-only null giving its increment.
    CHECKPOINTS (R5.7: a draw depends on its number alone): before computing a draw call load(key) when `load` is
    given, with key = f"full_null/{h}/{draw}" or f"binance_null/{h}/{draw}"; a returned list is used as that draw's
    numbers (3 floats for the full null, 1 for the Binance-only null) and nothing is computed; otherwise compute and
    call save(key, numbers) when `save` is given. draws must be between 0 and lock.FIT_NULL_DRAWS (ValueError)."""
    if isinstance(draws, bool) or not isinstance(draws, int) or not (0 <= draws <= lock.FIT_NULL_DRAWS):
        raise ValueError(f"draws must be between 0 and {lock.FIT_NULL_DRAWS}, got {draws}")

    zeros_offset = np.zeros(readings.SPAN_DAYS, dtype=np.int64)
    fits: dict[int, HorizonFits] = {}

    for h in horizons:
        real = gate.run_fit(provider, h, kept=kept, days=days)
        binance_real = gate.run_fit(
            provider,
            h,
            "binance_null",
            zeros_offset,
            kept=kept,
            days=days,
            keep_days=False,
        )

        full_null_rows: list[list[float]] = []
        binance_null_vals: list[float] = []

        for draw in range(1, draws + 1):
            fn_key = f"full_null/{h}/{draw}"
            fn_numbers: list[float] | None = load(fn_key) if load is not None else None
            if fn_numbers is not None:
                fn_row = [float(fn_numbers[0]), float(fn_numbers[1]), float(fn_numbers[2])]
            else:
                fn_fit = gate.null_run(provider, h, "full_null", draw, kept=kept, days=days)
                fn_row = [float(fn_fit.r2_full), float(fn_fit.r2_base), float(fn_fit.increment)]
                if save is not None:
                    save(fn_key, fn_row)
            full_null_rows.append(fn_row)

            bn_key = f"binance_null/{h}/{draw}"
            bn_numbers: list[float] | None = load(bn_key) if load is not None else None
            if bn_numbers is not None:
                bn_inc = float(bn_numbers[0])
            else:
                bn_fit = gate.null_run(provider, h, "binance_null", draw, kept=kept, days=days)
                bn_inc = float(bn_fit.increment)
                if save is not None:
                    save(bn_key, [bn_inc])
            binance_null_vals.append(bn_inc)

        if draws == 0:
            full_null = np.empty((0, 3), dtype=np.float64)
            binance_null = np.empty(0, dtype=np.float64)
        else:
            full_null = np.asarray(full_null_rows, dtype=np.float64).reshape((draws, 3))
            binance_null = np.asarray(binance_null_vals, dtype=np.float64)

        fits[h] = HorizonFits(
            real=real,
            full_null=full_null,
            binance_null=binance_null,
            binance_real=binance_real,
        )

    return fits


def gate_table(fits: Mapping[int, HorizonFits]) -> dict[str, dict]:
    """Per horizon (key str(h)): {"r2", "r2_baseline", "increment", "rows", "rows_without_forecast", "draws",
    "p_fit" = stats.null_p(real.r2_full, full_null[:, 0]), "p_baseline" = null_p(real.r2_base, full_null[:, 1]),
    "p_increment" = null_p(real.increment, full_null[:, 2]), "binance_increment" = binance_real.increment,
    "binance_rows" = binance_real.rows, "p_binance" = null_p(binance_real.increment, binance_null),
    "gate" = verdict.gate_holds(r2, p_fit), "k_full": {ISO day: k}, "k_baseline": {ISO day: k}}."""
    result: dict[str, dict] = {}
    for h, hf in fits.items():
        p_fit = float(stats.null_p(hf.real.r2_full, hf.full_null[:, 0]))
        p_baseline = float(stats.null_p(hf.real.r2_base, hf.full_null[:, 1]))
        p_increment = float(stats.null_p(hf.real.increment, hf.full_null[:, 2]))
        p_binance = float(stats.null_p(hf.binance_real.increment, hf.binance_null))
        gate_val = bool(verdict.gate_holds(hf.real.r2_full, p_fit))
        k_full = {d.day.isoformat(): float(d.models["full"].k) for d in hf.real.days}
        k_baseline = {d.day.isoformat(): float(d.models["baseline"].k) for d in hf.real.days}

        result[str(h)] = {
            "r2": float(hf.real.r2_full),
            "r2_baseline": float(hf.real.r2_base),
            "increment": float(hf.real.increment),
            "rows": int(hf.real.rows),
            "rows_without_forecast": int(hf.real.rows_without_forecast),
            "draws": int(hf.full_null.shape[0]),
            "p_fit": p_fit,
            "p_baseline": p_baseline,
            "p_increment": p_increment,
            "binance_increment": float(hf.binance_real.increment),
            "binance_rows": int(hf.binance_real.rows),
            "p_binance": p_binance,
            "gate": gate_val,
            "k_full": k_full,
            "k_baseline": k_baseline,
        }
    return result


def forecast_bps(day: gate.DayResult, coin: str, model: str) -> np.ndarray | None:
    """float64 (lock.DAY_S,), NaN everywhere except the coin's forecast seconds. None when the coin has no forecast
    that day (or, for the placebo, when its source coin has none).
    "full" / "baseline": day.forecasts[coin][model] * day.s_coin[coin] at day.forecasts[coin]["seconds"].
    "placebo" (R8.5): src = readings.PLACEBO_SOURCE[coin]; needs both coins in day.forecasts; the value at the
    SOURCE's seconds is day.forecasts[src]["full"] * day.s_coin[coin] (the source's standardised forecast times the
    traded coin's s_coin)."""
    if model not in MODELS:
        raise ValueError(f"unknown model {model}")

    if model in ("full", "baseline"):
        if coin not in day.forecasts or coin not in day.s_coin:
            return None
        arr = np.full(lock.DAY_S, np.nan, dtype=np.float64)
        seconds = day.forecasts[coin]["seconds"]
        arr[seconds] = day.forecasts[coin][model] * day.s_coin[coin]
        return arr

    # model == "placebo"
    src = readings.PLACEBO_SOURCE.get(coin)
    if src is None or coin not in day.forecasts or src not in day.forecasts or coin not in day.s_coin:
        return None
    arr = np.full(lock.DAY_S, np.nan, dtype=np.float64)
    seconds = day.forecasts[src]["seconds"]
    arr[seconds] = day.forecasts[src]["full"] * day.s_coin[coin]
    return arr


# (st, spread, usable) of a coin and day
Decisions = Callable[[dt.date, str], tuple[np.ndarray, np.ndarray, np.ndarray]]


class SimStore(Mapping):
    """The simulated orders of one spec, on disk: read-only Mapping[(day, coin), report.OrderRows] that loads the
    npz file of a key on __getitem__ (an unknown key is a KeyError) and holds nothing but its key set in memory."""

    def __init__(self, spec_dir: Path, keys: Iterable[tuple[dt.date, str]]) -> None:
        self._dir = Path(spec_dir)
        self._keys = tuple(keys)
        self._set = set(self._keys)

    def __contains__(self, key: object) -> bool:
        # Mapping.__contains__ would call __getitem__ and load the npz just to answer membership
        return key in self._set

    def __getitem__(self, key: tuple[dt.date, str]) -> report.OrderRows:
        if key not in self._set:
            raise KeyError(key)
        day, coin = key
        with np.load(self._dir / f"{day.isoformat()}_{coin}.npz") as f:
            return report.OrderRows(
                k=f["k"],
                side=f["side"],
                entry_kind=f["entry_kind"],
                exit_kind=f["exit_kind"],
                net_bps=f["net_bps"],
                gross_bps=f["gross_bps"],
                crossed=f["crossed"],
                entry_sized=f["entry_sized"],
                exit_sized=f["exit_sized"],
                entry_send_ms=f["entry_send_ms"],
                exit_send_ms=f["exit_send_ms"],
                signals=int(f["signals"]),
            )

    def __iter__(self):
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)


def _save_order_rows(spec_dir: Path, day: dt.date, coin: str, rows: report.OrderRows) -> None:
    """np.savez (NOT compressed) at spec_dir / "{day}_{coin}.npz", written to a temporary name in the same folder and
    renamed, like store.save_features. An existing file is a ValueError (a simulation is written once)."""
    path = spec_dir / f"{day.isoformat()}_{coin}.npz"
    if path.exists():
        raise ValueError(f"simulation file already exists: {path}")
    spec_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = spec_dir / f".tmp_{path.name}"
    try:
        np.savez(
            tmp_path,
            k=rows.k,
            side=rows.side,
            entry_kind=rows.entry_kind,
            exit_kind=rows.exit_kind,
            net_bps=rows.net_bps,
            gross_bps=rows.gross_bps,
            crossed=rows.crossed,
            entry_sized=rows.entry_sized,
            exit_sized=rows.exit_sized,
            entry_send_ms=rows.entry_send_ms,
            exit_send_ms=rows.exit_send_ms,
            signals=rows.signals,
        )
        tmp_path.replace(path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def simulate_all(
    real: Mapping[int, gate.HorizonFit],
    decisions: Decisions,
    grids: Iterable[tuple[dt.date, Mapping[str, grid.VenueGrid]]],
    specs: Sequence[SimSpec] | None = None,
    *,
    store_dir: Path | None = None,
) -> dict[str, Mapping[tuple[dt.date, str], trade.DayOrders | report.OrderRows]]:
    """`real[h]` = the real fit of horizon h with its days kept. `grids` yields (day, {coin: Lighter grid of that day
    and the next}) in date order (store.trade_grids). For every yielded day, every spec (default sim_specs()) and
    every coin of lock.COINS: find the DayResult of that day in real[spec.horizon_s].days (none: the day has no
    model, nothing is simulated); f = forecast_bps(dayresult, coin, spec.model) (None: skip the coin); st, spread,
    usable = decisions(day, coin) (called once per coin and day, not once per spec); the orders are
    trade.simulate_day(g, day, f, spread, st, usable, trade.Settings(spec.horizon_s, spec.delay_ms, spec.threshold),
    state) with ONE trade.CoinState per (spec.name, coin) that lives across the days (R6.2). Result:
    {spec.name: {(day, coin): DayOrders}} with an entry for every simulated (day, coin), also when it has no order.
    With store_dir (which must not exist yet, ValueError otherwise): the same result on disk, one npz file per
    (spec index, day, coin) under store_dir / "{spec index:02d}", and {spec.name: SimStore} is returned; nothing but
    the key sets is kept in memory. Simulations restart from day one (a CoinState lives across days), so a store_dir
    left by a killed attempt is never continued: remove it before the call."""
    all_specs = sim_specs() if specs is None else tuple(specs)
    states: dict[tuple[str, str], trade.CoinState] = {
        (spec.name, coin): trade.CoinState() for spec in all_specs for coin in lock.COINS
    }
    results: dict[str, dict[tuple[dt.date, str], trade.DayOrders]] | None = (
        None if store_dir is not None else {spec.name: {} for spec in all_specs}
    )
    store_keys: dict[str, list[tuple[dt.date, str]]] | None = None
    store_path: Path | None = None
    if store_dir is not None:
        store_path = Path(store_dir)
        if store_path.exists():
            raise ValueError(f"store_dir already exists: {store_path}")
        store_path.mkdir(parents=True)
        store_keys = {spec.name: [] for spec in all_specs}

    horizon_days: dict[int, dict[dt.date, gate.DayResult]] = {
        h: {dr.day: dr for dr in hf.days} for h, hf in real.items()
    }

    for day, coin_grids in grids:
        coin_decisions: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        for spec_index, spec in enumerate(all_specs):
            dr = horizon_days.get(spec.horizon_s, {}).get(day)
            if dr is None:
                continue
            settings = trade.Settings(spec.horizon_s, spec.delay_ms, spec.threshold)
            for coin in lock.COINS:
                f = forecast_bps(dr, coin, spec.model)
                if f is None:
                    continue
                if coin not in coin_decisions:
                    coin_decisions[coin] = decisions(day, coin)
                st, spread, usable = coin_decisions[coin]
                g = coin_grids[coin]
                state = states[(spec.name, coin)]
                orders = trade.simulate_day(g, day, f, spread, st, usable, settings, state)
                if store_keys is not None:
                    assert store_path is not None
                    _save_order_rows(store_path / f"{spec_index:02d}", day, coin, report.order_rows(orders))
                    store_keys[spec.name].append((day, coin))
                else:
                    assert results is not None
                    results[spec.name][(day, coin)] = orders

    if store_keys is not None:
        assert store_path is not None
        spec_dirs = {spec.name: store_path / f"{i:02d}" for i, spec in enumerate(all_specs)}
        return {name: SimStore(spec_dirs[name], keys) for name, keys in store_keys.items()}
    assert results is not None
    return results


def forecast_scale(real: Mapping[int, gate.HorizonFit], decisions: Decisions) -> dict[str, dict]:
    """R8.11, "the forecast's standard deviation in bps against the spread": for each horizon of `real` and each
    coin, over the seconds with a forecast of the days with a model: n, "forecast_std_bps" (the standard deviation
    of the full model's forecast in bps around its own mean, n in the divisor), "spread_mean_bps" (the mean of the
    spread c_t of rule 6 at the same seconds) and "ratio" (the first over the second). NaN where n is 0, and a NaN
    ratio when the mean spread is 0. Result {str(h): {coin: {...}}}. decisions is called once per day and coin."""
    sums = {h: {coin: [0, 0.0, 0.0, 0.0] for coin in lock.COINS} for h in real}
    by_day: dict[dt.date, list[tuple[int, gate.DayResult]]] = {}
    for h, hf in real.items():
        for dr in hf.days:
            by_day.setdefault(dr.day, []).append((h, dr))
    for day in sorted(by_day):
        for coin in lock.COINS:
            spread: np.ndarray | None = None
            for h, dr in by_day[day]:
                if coin not in dr.forecasts or coin not in dr.s_coin:
                    continue
                if spread is None:
                    spread = np.asarray(decisions(day, coin)[1], dtype=np.float64)
                seconds = dr.forecasts[coin]["seconds"]
                f = np.asarray(dr.forecasts[coin]["full"], dtype=np.float64) * float(dr.s_coin[coin])
                acc = sums[h][coin]
                acc[0] += len(seconds)
                acc[1] += float(np.sum(f))
                acc[2] += float(np.sum(f * f))
                acc[3] += float(np.sum(spread[seconds]))

    result: dict[str, dict] = {}
    for h in real:
        per_coin: dict[str, dict[str, float | int]] = {}
        for coin in lock.COINS:
            n, f_sum, f_sq, c_sum = sums[h][coin]
            if n == 0:
                std, c_mean = float("nan"), float("nan")
            else:
                mean = f_sum / n
                std = float(np.sqrt(max(f_sq / n - mean * mean, 0.0)))
                c_mean = float(c_sum / n)
            ratio = std / c_mean if n > 0 and c_mean != 0.0 else float("nan")
            per_coin[coin] = {"n": int(n), "forecast_std_bps": std, "spread_mean_bps": c_mean, "ratio": float(ratio)}
        result[str(h)] = per_coin
    return result


def model_days(kept: Mapping[dt.date, bool], days: Sequence[dt.date] | None = None) -> list[dt.date]:
    """The judged days (default gate.judged_days()) that have a model: gate.training_days(kept, d) is not None."""
    eval_days = gate.judged_days() if days is None else days
    return [d for d in eval_days if gate.training_days(kept, d) is not None]


def assemble(
    fits: Mapping[int, HorizonFits],
    sims: Mapping[str, Mapping[tuple[dt.date, str], trade.DayOrders | report.OrderRows]],
    kept: Mapping[dt.date, bool],
    usable_counts: Mapping[tuple[dt.date, str], int],
    days: Sequence[dt.date] | None = None,
) -> dict:
    """md = model_days(kept, days). usable_seconds = the sum of usable_counts[(d, coin)] over d in md and the coins
    of lock.COINS (R2.7; a missing key is a KeyError). gates = gate_table(fits).
    For each trial id tid = f"F-{h}" of lock.TRIAL_IDS: table = report.build_table(sims[tid], md), late =
    report.build_table(sims[f"{tid}/late"], md), ti = report.trial_input(tid, table, late, usable_seconds,
    fits[h].real.r2_full, gates[str(h)]["p_fit"]). verdicts = verdict.judge([the three ti in order]).
    Returns {
      "model_days": [ISO], "kept_days": [ISO of the span days with kept True], "usable_seconds": int,
      "gates": gates,
      "trials": {tid: {"verdict", "clauses", "trades", "mean_net_bps", "late_mean_net_bps", "lost_share", "bound",
                       "counts_as_fail", "rows_without_forecast" (R4.6, of the trial's horizon)}},
      "route_closed": verdict.route_closed(verdicts),
      "simulations": {spec name: report.summary(report.build_table(sims[name], md))} for every name in sims, with
                     "label": EARLY_LABEL added for a spec whose delay is below readings.EARLIEST_MATCH_MS (R8.2),
      "subsets": {tid: {"kept_coverage": summary of the judged table restricted (report.select_days) to the model
                        days that are kept training days, "without_busiest_3": summary restricted with
                        report.without_busiest_days(table, 3)}},
    }."""
    md = model_days(kept, days)
    usable_seconds = sum(usable_counts[(d, coin)] for d in md for coin in lock.COINS)
    gates = gate_table(fits)

    trial_inputs: list[verdict.TrialInput] = []
    trial_tables: dict[str, report.Table] = {}
    for h in lock.HORIZONS_S:
        tid = f"F-{h}"
        table = report.build_table(sims[tid], md)
        late = report.build_table(sims[f"{tid}/late"], md)
        ti = report.trial_input(
            tid,
            table,
            late,
            int(usable_seconds),
            float(fits[h].real.r2_full),
            float(gates[str(h)]["p_fit"]),
        )
        trial_inputs.append(ti)
        trial_tables[tid] = table

    verdicts = verdict.judge(trial_inputs)

    trials: dict[str, dict] = {}
    for tv in verdicts:
        trials[tv.trial_id] = {
            "verdict": tv.verdict,
            "clauses": tv.clauses,
            "trades": int(tv.trades),
            "mean_net_bps": float(tv.mean_net_bps),
            "late_mean_net_bps": float(tv.late_mean_net_bps),
            "lost_share": float(tv.lost_share),
            "bound": tv.bound,
            "counts_as_fail": bool(tv.counts_as_fail),
            # R4.6: counting seconds whose coin was left out of the final fit, named beside the verdict
            "rows_without_forecast": int(gates[tv.trial_id.removeprefix("F-")]["rows_without_forecast"]),
        }

    simulations: dict[str, dict] = {name: report.summary(report.build_table(sims[name], md)) for name in sims}
    for spec in sim_specs():
        if spec.name in simulations and spec.delay_ms < readings.EARLIEST_MATCH_MS:
            simulations[spec.name]["label"] = EARLY_LABEL  # R8.2

    subsets: dict[str, dict] = {}
    kept_mask = np.array([kept.get(d, False) for d in md], dtype=bool) if len(md) > 0 else np.zeros(0, dtype=bool)
    for h in lock.HORIZONS_S:
        tid = f"F-{h}"
        table = trial_tables[tid]
        kept_table = report.select_days(table, kept_mask)
        drop_mask = report.without_busiest_days(table, 3)
        drop_table = report.select_days(table, drop_mask)
        subsets[tid] = {
            "kept_coverage": report.summary(kept_table, kept_mask),
            "without_busiest_3": report.summary(drop_table, drop_mask),
        }

    span_days = [lock.READ_FIRST_DATE + dt.timedelta(days=i) for i in range(readings.SPAN_DAYS)]
    kept_days = [d.isoformat() for d in span_days if kept.get(d, False)]

    return {
        "model_days": [d.isoformat() for d in md],
        "kept_days": kept_days,
        "usable_seconds": int(usable_seconds),
        "gates": gates,
        "trials": trials,
        "route_closed": bool(verdict.route_closed(verdicts)),
        "simulations": simulations,
        "subsets": subsets,
    }
