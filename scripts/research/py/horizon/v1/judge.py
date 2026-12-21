"""Verdict and rule 12 reporting for horizon-v1 (rules 9 to 12)."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from horizon.v1.data import Bars, Settlements
from horizon.v1.null import (
    CIRCULAR_SHIFT_DRAWS,
    DRAWS,
    circular_shift_p,
    null_metrics,
    p_value,
    run_lengths,
)
from horizon.v1.state import (
    STATE_HIGH,
    coin_forecasts,
    day_rv,
    flag_ranks,
    spells,
)
from horizon.v1.stream import (
    ANNUAL_DAYS,
    COST,
    SHARPE_DDOF,
    align_basket_and_states,
    basket,
    calmar,
    coin_day_returns,
    filtered_stream,
    mark_ms,
    marks,
    max_drawdown,
    mean_log_wealth,
    sharpe,
)

KILL_P_MAX: float = 0.10  # Rule 9 / 10: p above 0.10 fails
MIN_HIGH_SPELLS: int = 15  # Rule 9 / 10 / 11a: fewer than 15 high-volatility spells
MAX_VOID_SHARE: float = 0.02  # Rule 11b: more than 2% of judged days are void days
MAX_NO_READING_SHARE: float = 0.02  # Rule 11c: more than 2% of judged days have no reading
MIN_HIGH_SHARE: float = 0.10  # Rule 11d: HIGH days under 10% of judged days
MAX_HIGH_SHARE: float = 0.60  # Rule 11d: HIGH days over 60% of judged days
MIN_JUDGED_DAYS: int = 1400  # Rule 11e: N is under 1,400

EPISODE_MERGE_GAP_DAYS: int = 30  # Rule 12: spells merged when fewer than 30 NORMAL days apart
TOP_SPELLS_COUNT: int = 5  # Rule 12: five largest spells
MAX_SETTLEMENT_GAP_MS: int = (8 * 60 + 1) * 60 * 1000  # Rule 12: 8 h 1 min = 28,860,000 ms

VERDICT_PASS: str = "PASS"  # Rule 10: pass verdict
VERDICT_FAIL: str = "FAIL"  # Rule 10: fail verdict
VERDICT_CANNOT_BE_DECIDED: str = "CANNOT_BE_DECIDED"  # Rule 11: cannot-be-decided verdict

TRIAL_M: str = "M"  # Rule 5d state (the model)
TRIAL_F: str = "F"  # Rule 5f state (the flag)
TRIALS: tuple[str, ...] = (TRIAL_M, TRIAL_F)

_EPOCH_DATE = dt.date(1970, 1, 1)


@dataclass(frozen=True)
class Verdict:
    """Judgement outcome and triggering reasons under rules 9 to 11."""

    status: str
    reasons: tuple[str, ...]
    p: float
    n_days: int
    k_spells: int
    void_days: int
    no_reading_days: int
    high_days: int
    void_share: float
    no_reading_share: float
    high_share: float
    circular_p: float | None = None


@dataclass(frozen=True)
class YearMetrics:
    """Per-calendar-year Sharpe and p-value under the null draws (rule 12)."""

    year: int
    n_days: int
    s: float
    s_annual: float
    p: float


@dataclass(frozen=True)
class ReportedMetrics:
    """All rule 12 diagnostic and view quantities alongside the rule 9-11 verdict."""

    n_days: int
    k_spells: int
    judge_first: int
    judge_last: int
    high_days: int
    high_share: float
    high_run_lengths: tuple[int, ...]
    normal_run_lengths: tuple[int, ...]
    episodes: int
    s: float
    s_annual: float
    unfiltered_s: float
    unfiltered_s_annual: float
    p: float
    opposite_tail_p: float
    b_high_mean: float
    b_high_var: float
    b_normal_mean: float
    b_normal_var: float
    mean_log_wealth: float
    mean_log_wealth_p: float
    max_drawdown: float
    max_drawdown_p: float
    calmar: float
    calmar_p: float
    by_year: dict[int, YearMetrics]
    coin_shares: dict[str, float]
    circular_shift_p: float
    top5_spells_share: float
    void_days: int
    invalid_marks_per_coin: dict[str, int]
    invalid_days_per_coin: dict[str, int]
    invalid_return_days_per_coin: dict[str, int]
    days_without_forecast_per_coin: dict[str, int]
    days_without_reading: int
    settlement_gaps_per_coin: dict[str, int]
    verdict: Verdict
    trial: str = TRIAL_M
    # Trial F only: per coin, days of the judged span on which the coin has no flag rank u(D) (rule 5f). Empty for
    # trial M, whose per-coin count of days without a forecast is `days_without_forecast_per_coin` (empty for F).
    days_without_flag_rank_per_coin: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class DaySet:
    """Count, mean and variance (n - 1) of B on one of the four side-by-side day sets (rule 12)."""

    n_days: int
    b_mean: float
    b_var: float


@dataclass(frozen=True)
class SideBySide:
    """The two states side by side (rule 12, first bullet). No p is computed for the difference."""

    both_high: DaySet
    only_model: DaySet
    only_flag: DaySet
    neither: DaySet
    s_model: float
    s_flag: float
    s_difference: float
    s_annual_difference: float


def verdict(
    p: float,
    n_days: int,
    k_spells: int,
    void_days: int,
    no_reading_days: int,
    high_days: int,
    *,
    circular_required: bool = False,
    circular_p: float | None = None,
) -> Verdict:
    """Return PASS, FAIL or CANNOT_BE_DECIDED with reasons per rules 9 to 11.

    With `circular_required` (rule 10, when rule 14 (b) missed its gate for the trial) a PASS also needs
    `circular_p <= 0.10`, and p <= 0.10 with a circular-shift p above 0.10 reads FAIL. Rule 11 still comes first.
    """
    if min(n_days, k_spells, void_days, no_reading_days, high_days) < 0:
        raise ValueError("counts must be non-negative")
    if circular_required and circular_p is None:
        raise ValueError("circular_required needs circular_p")

    if n_days == 0:
        void_share = 0.0
        no_reading_share = 0.0
        high_share = 0.0
    else:
        void_share = void_days / n_days
        no_reading_share = no_reading_days / n_days
        high_share = high_days / n_days

    reasons: list[str] = []
    if k_spells < MIN_HIGH_SPELLS:
        reasons.append("rule_11a_k_under_15")
    if n_days > 0 and void_share > MAX_VOID_SHARE:
        reasons.append("rule_11b_void_over_2pct")
    if n_days > 0 and no_reading_share > MAX_NO_READING_SHARE:
        reasons.append("rule_11c_no_reading_over_2pct")
    if n_days > 0 and high_share < MIN_HIGH_SHARE:
        reasons.append("rule_11d_high_share_under_10pct")
    if n_days > 0 and high_share > MAX_HIGH_SHARE:
        reasons.append("rule_11d_high_share_over_60pct")
    if n_days < MIN_JUDGED_DAYS:
        reasons.append("rule_11e_n_under_1400")
    if not math.isfinite(p):
        # CHOICE: non-finite p produces CANNOT_BE_DECIDED rather than FAIL or PASS.
        reasons.append("non_finite_p")
    if circular_required and circular_p is not None and not math.isfinite(circular_p):
        # CHOICE: a non-finite circular-shift p, when rule 10 requires it, is CANNOT_BE_DECIDED like a non-finite p.
        reasons.append("non_finite_circular_p")

    if reasons:
        status = VERDICT_CANNOT_BE_DECIDED
    elif p <= KILL_P_MAX and (not circular_required or (circular_p is not None and circular_p <= KILL_P_MAX)):
        status = VERDICT_PASS
    else:
        status = VERDICT_FAIL
        if p > KILL_P_MAX:
            reasons.append("rule_10_p_above_0.10")
        else:
            reasons.append("rule_10_circular_p_above_0.10")

    return Verdict(
        status=status,
        reasons=tuple(reasons),
        p=float(p),
        n_days=n_days,
        k_spells=k_spells,
        void_days=void_days,
        no_reading_days=no_reading_days,
        high_days=high_days,
        void_share=void_share,
        no_reading_share=no_reading_share,
        high_share=high_share,
        circular_p=None if circular_p is None else float(circular_p),
    )


def count_episodes(high_spells: Sequence[tuple[int, int]]) -> int:
    """Count episodes by merging HIGH spells fewer than 30 NORMAL days apart (rule 12)."""
    if not high_spells:
        return 0
    episodes = 1
    prev_start, prev_len = high_spells[0]
    for start, length in high_spells[1:]:
        normal_gap = start - (prev_start + prev_len)
        if normal_gap >= EPISODE_MERGE_GAP_DAYS:
            episodes += 1
        prev_start, prev_len = start, length
    return episodes


def count_settlement_gaps(settlements: Settlements | None, start_ms: int, end_ms: int) -> int:
    """Count gaps > 8 h 1 min between consecutive settlements touching (start_ms, end_ms] (rule 12)."""
    if settlements is None or len(settlements) == 0:
        return 0
    t = settlements.t
    lo = int(np.searchsorted(t, start_ms, side="right"))
    hi = int(np.searchsorted(t, end_ms, side="right"))
    # CHOICE: settlements more than 8 h 1 min apart per coin counts consecutive gaps > 28,860,000 ms
    # across settlements in (MARK(judge_first), MARK(judge_last + 1)] prepended by the latest
    # settlement <= MARK(judge_first) if one exists.
    win_start = max(0, lo - 1)
    t_win = t[win_start:hi]
    if len(t_win) < 2:
        return 0
    return int(np.count_nonzero(np.diff(t_win) > MAX_SETTLEMENT_GAP_MS))


def _mean_and_var(values: np.ndarray) -> tuple[float, float]:
    n = len(values)
    if n == 0:
        return (float("nan"), float("nan"))
    mean_val = float(np.mean(values))
    if n < 2:
        return (mean_val, float("nan"))
    # CHOICE: sample variance with ddof=1 for B on HIGH and NORMAL days, consistent with rule 7.
    var_val = float(np.var(values, ddof=SHARPE_DDOF))
    return (mean_val, var_val)


def reported(
    bars_by_coin: Mapping[str, Bars],
    settlements_by_coin: Mapping[str, Settlements],
    states: Mapping[int, int],
    readings: Mapping[int, float],
    rng: np.random.Generator,
    *,
    rv_by_coin: Mapping[str, Mapping[int, float]] | None = None,
    forecasts_by_coin: Mapping[str, Mapping[int, float]] | None = None,
    draws: int = DRAWS,
    circular_draws: int = CIRCULAR_SHIFT_DRAWS,
    trial: str = TRIAL_M,
    circular_required: bool = False,
) -> ReportedMetrics:
    """Compute all rule 12 reported numbers and the rule 9-11 verdict for one trial.

    `rng` is the trial's own generator (trial M: default_rng(SEED), trial F: default_rng(SEED_F)), created by the
    caller and never here. For trial F `readings` are the flag's w(D), `forecasts_by_coin` (when given) are the
    flag's coin ranks u(D), and the per-coin count of days without one is `days_without_flag_rank_per_coin`.
    `circular_required` is the trial's lock constant from rule 14: when true the verdict also needs the
    circular-shift p computed here (rule 10). The draws are the same either way.
    """
    if trial not in TRIALS:
        raise ValueError(f"trial must be one of {TRIALS}, got {trial!r}")
    if not states:
        raise ValueError("states must not be empty")
    days = sorted(states.keys())
    judge_first_day = days[0]
    judge_last_day = days[-1]
    if days != list(range(judge_first_day, judge_last_day + 1)):
        raise ValueError("states days must be contiguous")

    n_days = len(days)
    high_lengths, normal_lengths, _ = run_lengths(states)
    high_spells = spells(states)
    k_spells = len(high_spells)
    high_days = sum(high_lengths)
    high_share = high_days / n_days
    episodes = count_episodes(high_spells)

    coin_names = tuple(bars_by_coin.keys())
    n_coins = len(coin_names)
    b_list: list[float] = []
    void_days = 0
    coin_contrib = {c: 0.0 for c in coin_names}
    invalid_return_days = {c: 0 for c in coin_names}

    prev_g: float | None = None
    for idx, d in enumerate(days):
        coin_rets = coin_day_returns(bars_by_coin, settlements_by_coin, d)
        # CHOICE: the run hands this function the ten signal coins of rule 1, so the exact-ten guard is on here.
        b_val, is_void = basket(coin_rets, exact_signal_coins=True)
        b_list.append(b_val)
        if is_void:
            void_days += 1

        g_val = 0.0 if states[d] == STATE_HIGH else 1.0
        k_val = 1.0 if (idx > 0 and prev_g is not None and g_val != prev_g) else 0.0
        prev_g = g_val

        valid_coins: list[tuple[str, float]] = []
        for c in coin_names:
            r_c = coin_rets[c]
            if r_c is None or not math.isfinite(r_c):
                invalid_return_days[c] += 1
            else:
                valid_coins.append((c, float(r_c)))

        if not is_void:
            m_d = len(valid_coins)
            for c, r_val in valid_coins:
                coin_contrib[c] += g_val * r_val / m_d

        if n_coins > 0 and k_val != 0.0:
            # CHOICE: each coin's contribution to sum(X) splits basket transition costs equally
            # (-COST * k(D) / N_coins) so per-coin contributions sum identically to sum(X).
            cost_per_coin = COST * k_val / n_coins
            for c in coin_names:
                coin_contrib[c] -= cost_per_coin

    b_arr = np.array(b_list, dtype=np.float64)
    s_arr = np.array([states[d] for d in days], dtype=np.int64)
    x_arr = filtered_stream(b_arr, s_arr)

    obs_s = sharpe(x_arr)
    obs_s_annual = obs_s * math.sqrt(ANNUAL_DAYS) if math.isfinite(obs_s) else float("nan")
    unf_s = sharpe(b_arr)
    unf_s_annual = unf_s * math.sqrt(ANNUAL_DAYS) if math.isfinite(unf_s) else float("nan")

    b_high_mean, b_high_var = _mean_and_var(b_arr[s_arr == STATE_HIGH])
    b_normal_mean, b_normal_var = _mean_and_var(b_arr[s_arr != STATE_HIGH])

    obs_mlw = mean_log_wealth(x_arr)
    obs_mdd = max_drawdown(x_arr)
    obs_calmar = calmar(x_arr, annual_days=ANNUAL_DAYS)

    year_indices: dict[int, list[int]] = {}
    for idx, d in enumerate(days):
        yr = (_EPOCH_DATE + dt.timedelta(days=d)).year
        year_indices.setdefault(yr, []).append(idx)
    year_slices = {yr: np.array(idxs, dtype=np.int64) for yr, idxs in year_indices.items()}

    # CHOICE: S and p by calendar year slice X and each of the 10,000 full-span null streams X*
    # to the days of that UTC calendar year (no extra RNG draws; preserves year-boundary transitions).
    null_res = null_metrics(b_arr, s_arr, rng, draws=draws, year_slices=year_slices)
    circ_p = circular_shift_p(b_arr, s_arr, rng, draws=circular_draws)

    p_main = p_value(obs_s, null_res.sharpes)
    p_opp = p_value(obs_s, null_res.sharpes, opposite_tail=True)
    mlw_p = p_value(obs_mlw, null_res.mean_log_wealths)
    # CHOICE: max_drawdown p-value is lower-tail (null <= observed, smaller drawdown is better).
    mdd_p = p_value(obs_mdd, null_res.max_drawdowns, opposite_tail=True)
    calmar_p = p_value(obs_calmar, null_res.calmars)

    by_year: dict[int, YearMetrics] = {}
    for yr, idx_arr in year_slices.items():
        s_y = sharpe(x_arr[idx_arr])
        s_y_ann = s_y * math.sqrt(ANNUAL_DAYS) if math.isfinite(s_y) else float("nan")
        p_y = p_value(s_y, null_res.sharpes_by_year[yr])
        by_year[yr] = YearMetrics(
            year=yr,
            n_days=int(len(idx_arr)),
            s=s_y,
            s_annual=s_y_ann,
            p=p_y,
        )

    total_x = float(np.sum(x_arr))
    if total_x == 0.0:
        coin_shares = {c: float("nan") for c in coin_names}
    else:
        coin_shares = {c: contrib / total_x for c, contrib in coin_contrib.items()}

    if not high_spells:
        top5_share = 0.0
    else:
        # Rule 12: "the five spells with the largest stay-out gain net of their entry and exit costs".
        # CHOICE: each spell's contribution is its net stay-out gain sum(-B(D)) minus its entry/exit
        # COSTs (summing across all K spells to sum(X - B)); top-5 share is top 5 gains / sum(X - B).
        total_filter_gain = float(np.sum(x_arr - b_arr))
        if total_filter_gain == 0.0:
            top5_share = float("nan")
        else:
            spell_gains: list[float] = []
            for start, length in high_spells:
                i0 = start - judge_first_day
                i1 = i0 + length
                avoided = float(np.sum(-b_arr[i0:i1]))
                entry_cost = COST if start > judge_first_day else 0.0
                exit_cost = COST if (start + length) <= judge_last_day else 0.0
                spell_gains.append(avoided - entry_cost - exit_cost)
            top5_sum = sum(sorted(spell_gains, reverse=True)[:TOP_SPELLS_COUNT])
            top5_share = top5_sum / total_filter_gain

    # CHOICE: invalid_marks counts None marks over [judge_first, judge_last + 1] (every mark used by judged returns).
    invalid_marks = {
        c: sum(1 for d in range(judge_first_day, judge_last_day + 2) if marks(bars_by_coin[c], d) is None)
        for c in coin_names
    }
    rv_map = {c: day_rv(bars_by_coin[c]) for c in coin_names} if rv_by_coin is None else rv_by_coin
    if forecasts_by_coin is not None:
        fc_map = forecasts_by_coin
    elif trial == TRIAL_F:
        fc_map = {c: flag_ranks(dict(rv_map.get(c, {}))) for c in coin_names}
    else:
        fc_map = {c: coin_forecasts(rv_map.get(c, {})) for c in coin_names}
    invalid_days = {c: sum(1 for d in days if d not in rv_map.get(c, {})) for c in coin_names}
    days_missing_coin_value = {c: sum(1 for d in days if d not in fc_map.get(c, {})) for c in coin_names}
    days_without_forecast = days_missing_coin_value if trial == TRIAL_M else {}
    days_without_flag_rank = days_missing_coin_value if trial == TRIAL_F else {}
    days_without_reading = sum(1 for d in days if d not in readings)

    start_ms = mark_ms(judge_first_day)
    end_ms = mark_ms(judge_last_day + 1)
    settlement_gaps = {c: count_settlement_gaps(settlements_by_coin.get(c), start_ms, end_ms) for c in coin_names}

    verdict_res = verdict(
        p=p_main,
        n_days=n_days,
        k_spells=k_spells,
        void_days=void_days,
        no_reading_days=days_without_reading,
        high_days=high_days,
        circular_required=circular_required,
        circular_p=circ_p if circular_required else None,
    )

    return ReportedMetrics(
        n_days=n_days,
        k_spells=k_spells,
        judge_first=judge_first_day,
        judge_last=judge_last_day,
        high_days=high_days,
        high_share=high_share,
        high_run_lengths=tuple(high_lengths),
        normal_run_lengths=tuple(normal_lengths),
        episodes=episodes,
        s=obs_s,
        s_annual=obs_s_annual,
        unfiltered_s=unf_s,
        unfiltered_s_annual=unf_s_annual,
        p=p_main,
        opposite_tail_p=p_opp,
        b_high_mean=b_high_mean,
        b_high_var=b_high_var,
        b_normal_mean=b_normal_mean,
        b_normal_var=b_normal_var,
        mean_log_wealth=obs_mlw,
        mean_log_wealth_p=mlw_p,
        max_drawdown=obs_mdd,
        max_drawdown_p=mdd_p,
        calmar=obs_calmar,
        calmar_p=calmar_p,
        by_year=by_year,
        coin_shares=coin_shares,
        circular_shift_p=circ_p,
        top5_spells_share=top5_share,
        void_days=void_days,
        invalid_marks_per_coin=invalid_marks,
        invalid_days_per_coin=invalid_days,
        invalid_return_days_per_coin=invalid_return_days,
        days_without_forecast_per_coin=days_without_forecast,
        days_without_reading=days_without_reading,
        settlement_gaps_per_coin=settlement_gaps,
        verdict=verdict_res,
        trial=trial,
        days_without_flag_rank_per_coin=days_without_flag_rank,
    )


def side_by_side(
    b: Sequence[float] | np.ndarray | Mapping[int, float],
    states_m: Sequence[int] | np.ndarray | Mapping[int, int],
    states_f: Sequence[int] | np.ndarray | Mapping[int, int],
) -> SideBySide:
    """Split the judged days by the two states and compare the two filtered Sharpe ratios (rule 12, first bullet).

    The four sets are both HIGH, only the model's state (trial M), only the flag (trial F) and neither. Each reports
    its number of days and the mean and variance (n - 1) of B. S of trial M less S of trial F uses `filtered_stream`
    with each trial's own state, so each trial's own position changes are charged. No p is computed.
    """
    if isinstance(states_m, Mapping) and isinstance(states_f, Mapping) and set(states_m) != set(states_f):
        raise ValueError("states_m and states_f must cover the same days")
    b_arr, s_m = align_basket_and_states(b, states_m)
    b_arr_f, s_f = align_basket_and_states(b, states_f)
    if len(b_arr_f) != len(b_arr):
        raise ValueError("states_m and states_f must have the same length")

    m_high = s_m == STATE_HIGH
    f_high = s_f == STATE_HIGH
    sets = {
        "both_high": m_high & f_high,
        "only_model": m_high & ~f_high,
        "only_flag": ~m_high & f_high,
        "neither": ~m_high & ~f_high,
    }
    day_sets: dict[str, DaySet] = {}
    for name, mask in sets.items():
        mean_val, var_val = _mean_and_var(b_arr[mask])
        day_sets[name] = DaySet(n_days=int(np.count_nonzero(mask)), b_mean=mean_val, b_var=var_val)

    s_model = sharpe(filtered_stream(b_arr, s_m))
    s_flag = sharpe(filtered_stream(b_arr, s_f))
    diff = s_model - s_flag
    # CHOICE: the difference is reported in daily S units (as `sharpe` returns it) and times sqrt(365), the
    # annualization rule 12 uses for the other S figures. A NaN S on either side gives NaN.
    diff_annual = diff * math.sqrt(ANNUAL_DAYS) if math.isfinite(diff) else float("nan")
    return SideBySide(
        both_high=day_sets["both_high"],
        only_model=day_sets["only_model"],
        only_flag=day_sets["only_flag"],
        neither=day_sets["neither"],
        s_model=s_model,
        s_flag=s_flag,
        s_difference=diff,
        s_annual_difference=diff_annual,
    )
