"""The clauses and verdicts of rule 7 of the horizon-f1 lock."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from horizon.f1 import lock, stats

__all__ = [
    "FAIL",
    "INCONCLUSIVE",
    "PASS",
    "TrialInput",
    "TrialVerdict",
    "gate_holds",
    "judge",
    "route_closed",
]

PASS = "PASS"
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class TrialInput:
    trial_id: str
    day_values: np.ndarray
    net_bps: np.ndarray
    late_net_bps: np.ndarray
    entry_orders: int
    lost_orders: int
    usable_seconds: int
    r2: float
    p_fit: float


@dataclass(frozen=True)
class TrialVerdict:
    trial_id: str
    verdict: str
    clauses: dict[str, bool]
    trades: int
    mean_net_bps: float
    late_mean_net_bps: float
    lost_share: float
    bound: dict
    counts_as_fail: bool


def gate_holds(r2: float, p_fit: float) -> bool:
    """Rule 5: R2(h) > 0 and p_fit(h) <= lock.FIT_ALPHA. False when either is NaN."""
    r = float(r2)
    p = float(p_fit)
    if math.isnan(r) or math.isnan(p):
        return False
    return r > 0.0 and p <= lock.FIT_ALPHA


def judge(trials: Sequence[TrialInput]) -> list[TrialVerdict]:
    """Rule 7: judge the three trials in lock.TRIAL_IDS order."""
    if len(trials) != len(lock.TRIAL_IDS) or tuple(t.trial_id for t in trials) != lock.TRIAL_IDS:
        raise ValueError(f"trials must hold exactly the three trials in lock.TRIAL_IDS order: {lock.TRIAL_IDS}")

    rng = np.random.default_rng(lock.BOOT_SEED)
    verdicts: list[TrialVerdict] = []

    for t in trials:
        bound_dict = stats.lower_bound(t.day_values, rng)

        x = bool(t.usable_seconds >= lock.MIN_USABLE_SECONDS)
        y = bool(t.entry_orders == 0 or t.lost_orders <= lock.MAX_LOST_SHARE * t.entry_orders)

        trades = len(t.net_bps)
        if trades == 0:
            mean_net_bps = float("nan")
        else:
            mean_net_bps = float(np.mean(t.net_bps))

        a = bool(not math.isnan(mean_net_bps) and mean_net_bps >= lock.PASS_MIN_MEAN_BPS)

        bound_val = float(bound_dict["bound"])
        b = bool(not math.isnan(bound_val) and bound_val > 0.0)

        c = bool(trades >= lock.MIN_TRADES)

        d = gate_holds(t.r2, t.p_fit)

        late_trades = len(t.late_net_bps)
        if late_trades == 0:
            late_mean_net_bps = float("nan")
        else:
            late_mean_net_bps = float(np.mean(t.late_net_bps))

        e = bool(not math.isnan(late_mean_net_bps) and late_mean_net_bps >= lock.LATE_MIN_MEAN_BPS)

        if t.entry_orders == 0:
            lost_share = float("nan")
        else:
            lost_share = float(t.lost_orders / t.entry_orders)

        clauses = {
            "x": x,
            "y": y,
            "a": a,
            "b": b,
            "c": c,
            "d": d,
            "e": e,
        }

        if not (x and y):
            verdict_str = INCONCLUSIVE
        elif a and b and c and d and e:
            verdict_str = PASS
        else:
            verdict_str = FAIL

        if verdict_str == FAIL:
            counts_as_fail = True
        elif verdict_str == PASS:
            counts_as_fail = False
        else:
            counts_as_fail = trades == 0 or math.isnan(mean_net_bps) or mean_net_bps <= 0.0

        verdicts.append(
            TrialVerdict(
                trial_id=t.trial_id,
                verdict=verdict_str,
                clauses=clauses,
                trades=trades,
                mean_net_bps=mean_net_bps,
                late_mean_net_bps=late_mean_net_bps,
                lost_share=lost_share,
                bound=bound_dict,
                counts_as_fail=counts_as_fail,
            )
        )

    return verdicts


def route_closed(verdicts: Sequence[TrialVerdict]) -> bool:
    """True when every one of the three verdicts has counts_as_fail True."""
    if len(verdicts) != 3:
        raise ValueError(f"route_closed expects exactly 3 verdicts, got {len(verdicts)}")
    return all(v.counts_as_fail for v in verdicts)
