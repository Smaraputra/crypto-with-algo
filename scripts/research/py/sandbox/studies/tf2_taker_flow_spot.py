"""Study TF2: the fixed weekly taker flow rule on Binance spot Bitcoin pairs of 2018 and 2019, and its made-up check.

SANDBOX, exploration, no claim.

The words of the study brief (`tf2/TF2-taker-flow-spot-2018-2019-draft4.md`), of its two errata, of build brief 65
(part C), of its addendum 1 and of `tf2/artifact-format.md` govern. The books are those of `sandbox.tf2_market`, the
checks of sums and weights are TF1's, and the three files that the comparison reads have the names and headers of
`sandbox.tf2_compare`. `sandbox.runner` runs the study, which prints nothing itself.

The made-up check draws panels with a known truth and counts the outcomes. It reads no data:

    python -m sandbox.studies.tf2_taker_flow_spot --synthetic --panels 400 --workers W --out DIR

Line 1 is the mean weight of the five books times the return, line 2 is line 1 less the netted cost of one account, line
3 is line 1 less the mean of the fifteen stale books' gross, less that cost. Day d is the daily bar that opens at 00:00
UTC of day d.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import re
import sys
import traceback
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import r4
import sandbox
from sandbox import book, pulls, runlog, tf2_compare, tf2_market, xs2_features
from sandbox.calibrate_xs2 import SHARE_PROCESS, VOLUME_FACTOR, ar1_matrix, flow_from_draws
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies.tf1_taker_flow_checks import (
    ConfigError,
    NotReadable,
    check_cost,
    check_idle,
    check_rate,
    check_rebuild,
    check_turnover,
    netted,
)

# 1. Constants

STUDY_ID = "tf2_taker_flow_spot"  # build brief 65, part C
DATASET = tf2_market.DATASET
DATASET_KINDS = {DATASET: "sums"}  # addendum 1, point 1
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "datasets", "fingerprint")  # addendum 1, point 1
LOOKBACKS = tf2_market.LOOKBACKS

BOOT_SEED = 20270321  # study brief, "Count, seeds and level"
SYNTH_SEED = 20270322  # study brief, "Count, seeds and level"
DRAWS = 10_000  # study brief, "Line 1"
MEAN_BLOCK = 5.0  # study brief, "Line 1"
YEAR_DAYS = 365  # `tf2/artifact-format.md`
P_PASS = 0.05  # study brief, "PASS needs both"
TOP = 5  # study brief, "Shown beside"
CHARGED_LINES = 3  # study brief, "Count, seeds and level"

PASS = "PASS"
AGAINST = "AGAINST"
NOT_DECIDED = "NOT DECIDED"
# Study brief, "The outcomes, set before any price is read": the condition of each row.
OUTCOME_RULES = {
    PASS: "p of line 1 is 0.05 or less and the average of line 3 is above zero",
    AGAINST: "The average of line 1 is zero or below",
    NOT_DECIDED: "Every other readable result",
}

# Addendum 1, point 5.
RECORD_IDS = ("tf2-line1-before-costs", "tf2-line2-after-cost", "tf2-line3-fresh-less-stale")
SPAN = (
    tf2_market.day_number("2018-01-01") * book.DAY_MS,  # build brief 65, part C
    tf2_market.day_number("2020-01-01") * book.DAY_MS,
)
INPUT = "volume-taker-flow"
HORIZON = "1d"
# CHOICE: the runner asks for a universe text and no document gives one.
UNIVERSE = "top-30-btc-pairs-by-btc-volume"
SEGMENT_LABEL = "book"
# CHOICE: the note of a record is TF1's, with a sentence on what the two sums hold (addendum 1, point 5).
_NOTE = (
    "The kind is control because no p value is declared (the runner demands one of a trial). The record is charged "
    "like a trial, and it is still a finding of the study."
)
RECORD_NOTES = (
    f"{_NOTE} Gross and net hold the same sum, that of line 1, before costs.",
    f"{_NOTE} Gross holds the sum of line 1, net the sum of line 2.",
    f"{_NOTE} Gross and net hold the same sum, that of line 3.",
)
# CHOICE: the cost texts of the records, the history line and the layout of the report are not given.
RECORD_COSTS = (
    "no cost (line 1 is before costs), no funding on spot",
    "5 bps fee and the slippage of the volume rank tier on the net trade of the five books in one account, no funding",
    "the netted cost of the rule's own net trades, stale books pay none, no funding",
)
HEADER_LINES = (f"{runlog.MARK}.", "History ends 2019-12-31. No figure here is a sealed read.")
# Study brief, "What the archive lacks": the report says so beside the outcome. So it stands there and among the limits.
CTR_LIMIT = (
    "One coin is missing: CTR (Centra), removed on 2018-04-08 after a fraud charge, has no file in the archive. If all "
    "five books had held it on the wrong side, it alone could have cost about 8 to 30 of the about 50 points that a "
    "pass needs over the two years."
)
# Addendum 1, point 7, word for word, and the one on a coin's whole flow from the study brief, "What it cannot show".
LIMITS = (
    "A PASS is no claim and opens no book. It lets the lead draft one amendment for one sealed read, and nothing else.",
    "The test ends in 2019. It does not show whether the effect is there today.",
    "Half of the book could not be sold short on spot then.",
    "These years are not fresh for the idea. A published study of 2018 to mid 2022 supports the direction. So a "
    "useless rule with this origin passes more often than one chosen blind, which passes about one time in "
    "twenty-five.",
    "Line 2 is no figure of what spot trading cost then. It takes the cost of the rule on perpetuals.",
    "The funding of the rule on perpetuals, about a fifth of its net there, is not in this test.",
    "Prices were coarse. For a cheap coin one price step can be a move of several percent.",
    "In early 2018 some books hold only two to four coins on each side, so single coins weigh much.",
    "The score does not see a coin's whole flow. In 2019 a growing part of the trading in large coins was in USDT "
    "pairs.",
    CTR_LIMIT,
    "On 2019-05-08 Binance reported irregular trading on some APIs. The notice names no pair, no time and no reversal. "
    "So no day was taken out, and nobody can tell which pair it was.",
    "The result counts only after the rebuild agrees.",
)

# The made-up check: build brief 65, "The made-up check", and addendum 1.
SYNTH_COINS = 120
SYNTH_DAYS = 900
SYNTH_FIRST_DAY = "2017-07-15"
SYNTH_EARLY_COINS = 40
SYNTH_EARLY_STARTS = 121  # first days 0 to 120
SYNTH_LATE_STARTS = 781  # first days 0 to 780
SYNTH_ENDING = 20
SYNTH_LIVES = (120, 721)  # lives of 120 to 720 days
SYNTH_DAY_SD = 0.04
SYNTH_RETURN_CLIP = (-0.5, 1.0)
SYNTH_SIZE_SD = 1.5
SYNTH_NOISE_SD = 0.5
SYNTH_WICK_SD = 0.01
SYNTH_LOW_CAP = 0.5
SYNTH_LEVEL_SD = 0.04
SYNTH_SHARPE = 2.0
SYNTH_DRAWS = 2_000
SYNTH_PANELS = 400
SYNTH_TEST_SEEDS = (51000, 51999)
TRUTHS = ("nothing", "fresh", "lasting")
# The five lines of build brief 65, as counts of 400 panels.
NOTHING_PASS_MOST = 33
NOTHING_AGAINST_RANGE = (170, 230)
FRESH_PASS_LEAST = 280
FRESH_AGAINST_MOST = 12
LASTING_LINE3_MOST = 230
SYNTH_JSON = "tf2-synthetic.json"
SYNTH_MD = "tf2-synthetic.md"

_HEX64 = re.compile(r"[0-9a-f]{64}")


class StudyError(RuntimeError):
    """An error that left `run`. It holds the type, the file and the line of the error and never its text."""


class SyntheticError(ValueError):
    """A made-up panel or command that the made-up check refuses."""


# 2. The figures


@dataclass(frozen=True, eq=False)
class Lines:
    """The three daily lines on the judged days, and the weights they come from.

    `first` is the panel index of the first judged day, `days` the judged days (ms), `weights` the weights of the twenty
    books on those days by the names of `tf2_compare.BOOKS`, `W_mean` the mean of the five books of the rule, `contrib`
    that mean times R by day and coin.
    """

    first: int
    days: np.ndarray
    symbols: tuple[str, ...]
    weights: Mapping[str, np.ndarray]
    W_mean: np.ndarray
    contrib: np.ndarray
    line1: np.ndarray
    line2: np.ndarray
    line3: np.ndarray


@dataclass(frozen=True, eq=False)
class Figures:
    """The lines, the t and p of lines 1 and 3 and the outcome."""

    lines: Lines
    t1: float
    p1: float
    t3: float
    p3: float
    outcome: str


def _check_turnover(name: str, cell: book.Book, R: np.ndarray, last_bar: np.ndarray, start: int) -> None:
    """TF1's check 2 with the exit days that the engine counted.

    TF1's plan names "every day without a missing-bar exit", and its function finds an exit from the weight of the cell.
    Two tranches that hold a coin with opposite weights of one size leave a weight of zero, which is easy at coarse
    prices, because a day without a price step keeps both sizes equal. If the coin ends on that day, the function sees
    no exit and refuses a sound book (hunt of audit rule A, finding 1). So a marker column is added that holds a weight
    and a last bar on the exit days of `Book.exits` alone. The function itself is unchanged, and no other day is
    touched: the marker arrives as zero on the day after an exit day.
    """
    exits = (cell.exits > 0)[:, None]
    nothing = np.zeros(exits.shape)
    check_turnover(
        name,
        np.hstack([cell.W, exits.astype(np.float64)]),
        np.hstack([R, nothing]),
        np.hstack([last_bar, exits]),
        np.hstack([cell.traded, nothing]),
        start,
    )


def _lines(market: tf2_market.SpotMarket) -> Lines:
    """The books, TF1's checks and the three lines. A failed check raises before any line exists."""
    panel = market.panel
    R, last_bar = book.daily_returns(panel)
    books = tf2_market.run_books(market, R, last_bar)
    for length in LOOKBACKS:
        if books.start[length] >= len(panel.days):
            raise NotReadable(f"NOT READABLE: book L{length} never invests")
    symbols = panel.symbols
    cells = [books.cells[length] for length in LOOKBACKS]
    cost_coins = [tf2_market.cost_per_coin(cell, books.cost) for cell in cells]
    no_funding = np.zeros(panel.open.shape)
    for length, cell, cost_coin in zip(LOOKBACKS, cells, cost_coins, strict=True):
        s = books.start[length]
        check_rebuild(
            f"L{length}",
            cell.W[s:],
            R[s:],
            cost_coin[s:],
            no_funding[s:],
            cell.gross[s:],
            cell.cost[s:],
            cell.funding[s:],
        )
    for length, cell in zip(LOOKBACKS, cells, strict=True):
        _check_turnover(f"L{length}", cell, R, last_bar, books.start[length])

    first = max(books.start.values())
    traded = np.stack([cell.traded[first:] for cell in cells])
    charged = np.stack([cost_coin[first:] for cost_coin in cost_coins])
    rate = check_rate(traded, charged, symbols)
    W_full = np.mean([cell.W for cell in cells], axis=0)
    # On the whole panel, so that the account arrives at the first judged day with the weights of the day before.
    open_trade, close_trade = netted(W_full, R, last_bar)
    open_trade, close_trade = check_idle(open_trade[first:], close_trade[first:], traded, symbols)
    netted_cost = (open_trade + close_trade) * rate
    check_cost(netted_cost, charged.mean(axis=0), symbols)

    W_mean = W_full[first:]
    contrib = W_mean * np.where(np.isfinite(R[first:]), R[first:], 0.0)
    line1 = contrib.sum(axis=1)
    netted_day = netted_cost.sum(axis=1)
    stale_gross = np.mean([b.gross[first:] for length in LOOKBACKS for b in books.stale[length]], axis=0)
    weights: dict[str, np.ndarray] = {}
    for length in LOOKBACKS:
        weights[f"L{length}"] = books.cells[length].W[first:]
        for number, stale in enumerate(books.stale[length], start=1):
            weights[f"L{length}-s{number}"] = stale.W[first:]
    return Lines(
        first=first,
        days=panel.days[first:],
        symbols=symbols,
        weights=weights,
        W_mean=W_mean,
        contrib=contrib,
        line1=line1,
        line2=line1 - netted_day,
        line3=line1 - stale_gross - netted_day,
    )


def outcome(p1: float, mean1: float, mean3: float) -> str:
    """The row of the study brief that fires, from the p of line 1 and the averages of lines 1 and 3."""
    if not all(math.isfinite(value) for value in (p1, mean1, mean3)):
        raise NotReadable("NOT READABLE: a figure of the outcome lines is not finite")
    if mean1 <= 0.0:
        return AGAINST
    if p1 <= P_PASS and mean3 > 0.0:
        return PASS
    return NOT_DECIDED


def compute(market: tf2_market.SpotMarket, *, draws: int = DRAWS, rng: np.random.Generator | None = None) -> Figures:
    """The lines, then one set of bootstrap indices for lines 1 and 3, then the outcome."""
    lines = _lines(market)
    generator = np.random.default_rng(BOOT_SEED) if rng is None else rng
    indices = book.bootstrap_indices(len(lines.line1), draws, generator, mean_block=MEAN_BLOCK)
    p1, t1 = book.bootstrap_p(lines.line1, indices)
    p3, t3 = book.bootstrap_p(lines.line3, indices)
    verdict = outcome(p1, float(lines.line1.mean()), float(lines.line3.mean()))
    # CHOICE: the study brief names a NaN of the outcome figures only, but `tf2.json` cannot hold one of line 3 either.
    if not (math.isfinite(t3) and math.isfinite(p3)):
        raise NotReadable("NOT READABLE: the t or the p of line 3 is not finite")
    return Figures(lines=lines, t1=t1, p1=p1, t3=t3, p3=p3, outcome=verdict)


# 3. The files and the report


def _yearly(values: np.ndarray) -> float:
    return float(np.mean(values) * YEAR_DAYS)


def _day_text(ms: int) -> str:
    return tf2_market.iso_day(int(ms) // book.DAY_MS)


def _share(part: float, total: float) -> float | None:
    return part / total if total > 0.0 else None


def _parts(days: np.ndarray, line1: np.ndarray, contrib: np.ndarray, symbols: Sequence[str]) -> dict[str, Any]:
    """The parts of line 1 by calendar year and quarter, and the five coins with the largest sums."""
    total = float(line1.sum())
    months = np.asarray(days, dtype=np.int64).astype("datetime64[ms]").astype("datetime64[M]").astype(np.int64)

    def rows(key: str, labels: np.ndarray, name: Any) -> list[dict[str, Any]]:
        out = []
        for label in np.unique(labels):
            picked = line1[labels == label]
            part = float(picked.sum())
            out.append({key: name(int(label)), "days": len(picked), "sum": part, "share": _share(part, total)})
        return out

    sums = contrib.sum(axis=0)
    # The columns are in ascending symbol order, so a stable sort breaks a tie by name.
    best = np.argsort(-sums, kind="stable")[:TOP]
    return {
        "years": rows("year", months // 12, lambda n: 1970 + n),
        "quarters": rows("quarter", months // 3, lambda n: f"{1970 + n // 4}Q{n % 4 + 1}"),
        "topCoins": [
            {"pair": symbols[int(i)], "sum": float(sums[i]), "share": _share(float(sums[i]), total)} for i in best
        ],
    }


def _summary(figures: Figures) -> dict[str, Any]:
    """The document of `tf2.json`."""
    lines = figures.lines
    return {
        "firstDay": _day_text(lines.days[0]),
        "lastDay": _day_text(lines.days[-1]),
        "days": len(lines.days),
        "line1": {"yearlyAverage": _yearly(lines.line1), "t": figures.t1, "p": figures.p1},
        "line2": {"yearlyAverage": _yearly(lines.line2)},
        "line3": {"yearlyAverage": _yearly(lines.line3), "t": figures.t3, "p": figures.p3},
        "outcome": figures.outcome,
        "outcomeRule": OUTCOME_RULES[figures.outcome],
        "parts": _parts(lines.days, lines.line1, lines.contrib, lines.symbols),
        "chargedLines": CHARGED_LINES,
    }


def _csv(header: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    return "".join(",".join(row) + "\n" for row in (header, *rows))


def _daily_csv(lines: Lines) -> str:
    rows = [
        [_day_text(day), repr(float(one)), repr(float(two)), repr(float(three))]
        for day, one, two, three in zip(lines.days, lines.line1, lines.line2, lines.line3, strict=True)
    ]
    return _csv(tf2_compare.DAILY_HEADER, rows)


def _weights_csv(lines: Lines) -> str:
    """Every weight that is not zero, sorted by day, book in the order of the comparison and pair."""
    rows = []
    for i, day in enumerate(lines.days):
        text = _day_text(day)
        for name in tf2_compare.BOOKS:
            row = lines.weights[name][i]
            rows.extend([text, name, lines.symbols[j], repr(float(row[j]))] for j in np.nonzero(row)[0])
    return _csv(tf2_compare.WEIGHTS_HEADER, rows)


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.6g}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(":---" for _ in headers) + " |"]
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(out)


def _sections(document: Mapping[str, Any]) -> list[str]:
    one, two, three = document["line1"], document["line2"], document["line3"]
    parts = document["parts"]
    line_rows = [
        ["Line 1, the rule before costs", _fmt(one["yearlyAverage"]), _fmt(one["t"]), _fmt(one["p"])],
        ["Line 2, after its cost on perpetuals, on net trades", _fmt(two["yearlyAverage"]), "n/a", "n/a"],
        ["Line 3, fresh less stale, after cost", _fmt(three["yearlyAverage"]), _fmt(three["t"]), _fmt(three["p"])],
    ]
    span = f"Judged days: {document['days']}, from {document['firstDay']} to {document['lastDay']}."

    def part_table(head: str, key: str, rows: Sequence[Mapping[str, Any]]) -> str:
        cells = [[str(r[key]), str(r["days"]), _fmt(r["sum"]), _fmt(r["share"])] for r in rows]
        return _table([head, "Days", "Sum", "Share of line 1"], cells)

    coins = [[c["pair"], _fmt(c["sum"]), _fmt(c["share"])] for c in parts["topCoins"]]
    return [
        "## Lines\n\n" + _table(["Line", "Yearly average", "t", "p"], line_rows) + "\n\n" + span,
        "\n\n".join(
            [
                "## Parts of line 1",
                part_table("Year", "year", parts["years"]),
                part_table("Quarter", "quarter", parts["quarters"]),
                _table(["Coin", "Sum", "Share of line 1"], coins),
            ]
        ),
        "\n".join(["## Limits", "", *(f"- {text}" for text in LIMITS)]),
    ]


def _results(lines: Lines) -> list[Result]:
    years = lines.days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    series = ((lines.line1, lines.line1), (lines.line1, lines.line2), (lines.line3, lines.line3))
    out = []
    for position, (record_id, (gross, net)) in enumerate(zip(RECORD_IDS, series, strict=True)):
        rows = []
        for year in np.unique(years):
            of_year = years == year
            # Only line 1 is split by year. No other split was declared.
            rows.append(
                Year(
                    year=int(year),
                    n=int(of_year.sum()),
                    gross=float(gross[of_year].sum()) if position == 0 else None,
                    net=float(net[of_year].sum()) if position == 0 else None,
                )
            )
        segment = Segment(label=SEGMENT_LABEL, years=tuple(rows), gross=float(gross.sum()), net=float(net.sum()))
        out.append(
            Result(record_id=record_id, cost=RECORD_COSTS[position], segments=(segment,), notes=RECORD_NOTES[position])
        )
    return out


# 4. The study for the runner


def parse_config(config: object) -> None:
    """Refuse any config but the two flags (true), the bootstrap seed, the one dataset and its fingerprint."""
    if not isinstance(config, dict):
        raise ConfigError("config must be a dict")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(str(key) for key in config if key not in CONFIG_KEYS)
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true")
    seed = config["seed"]
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != BOOT_SEED:
        raise ConfigError(f"config['seed'] must be the bootstrap seed {BOOT_SEED}")
    datasets = config["datasets"]
    if not (
        isinstance(datasets, list)
        and len(datasets) == len(DATASET_KINDS)
        and all(isinstance(d, dict) and isinstance(d.get("id"), str) for d in datasets)
        and {d["id"]: d.get("kind") for d in datasets} == DATASET_KINDS
    ):
        raise ConfigError(f"config['datasets'] must hold exactly the datasets {DATASET_KINDS}")
    fingerprint = config["fingerprint"]
    if not isinstance(fingerprint, str) or not _HEX64.fullmatch(fingerprint):
        raise ConfigError("config['fingerprint'] must be 64 lowercase hex characters")


def plan(context: Context) -> list[Planned]:
    """The three records, after the config and the fingerprint of the pull. No file of the pull is read here."""
    parse_config(context.config)
    found = {entry["id"]: entry["sha256"] for entry in context.datasets}
    if found.get(DATASET) != context.config["fingerprint"]:
        raise ConfigError(f"the fingerprint of dataset {DATASET} differs from the one of the config")
    return [
        Planned(
            record_id=record_id,
            kind="control",
            universe=UNIVERSE,
            span=SPAN,
            input=INPUT,
            horizon=HORIZON,
            target="control",
            configurations=1,
        )
        for record_id in RECORD_IDS
    ]


# The look-ahead cases

_CAUSAL_DAYS = 300  # the cuts of the check lie at days 150, 225 and 270, and the 30-day book invests from day 128
_CAUSAL_COINS = 14
_CAUSAL_FIRST_DAY = "2018-01-01"


def _causal_frame() -> pd.DataFrame:
    """A deterministic wide frame of daily bars with the taker-buy volume.

    `nextBar_<i>` on row d says whether coin i has a bar on day d + 1. So when the check alters every row after d, the
    has-bar flags of d and of d + 1 stay as they are and those of later days change.
    """
    rows = np.arange(_CAUSAL_DAYS, dtype=np.float64)
    first = tf2_market.day_number(_CAUSAL_FIRST_DAY)
    columns: dict[str, np.ndarray] = {"dayTime": (first + np.arange(_CAUSAL_DAYS, dtype=np.int64)) * book.DAY_MS}
    for i in range(_CAUSAL_COINS):
        opens = 10.0 + i + np.sin(0.17 * rows + i)
        close = opens * (1.0 + 0.03 * np.sin(0.61 * rows + 2.3 * i))
        volume = np.full(_CAUSAL_DAYS, 100.0)
        following = np.ones(_CAUSAL_DAYS, dtype=bool)
        if i == _CAUSAL_COINS - 2:
            following[200:] = False  # a pair that ends
        if i == _CAUSAL_COINS - 1:
            following[60] = False  # a day without a bar
        columns[f"open_{i}"] = opens
        columns[f"high_{i}"] = np.maximum(opens, close) * 1.01
        columns[f"low_{i}"] = np.minimum(opens, close) * 0.99
        columns[f"close_{i}"] = close
        columns[f"volume_{i}"] = volume
        columns[f"quote_{i}"] = 1000.0 * (_CAUSAL_COINS - i) * (1.0 + 0.1 * np.sin(0.05 * rows + i))
        columns[f"taker_{i}"] = volume * (0.5 + 0.3 * np.sin(0.37 * rows + 1.7 * i))
        columns[f"nextBar_{i}"] = following
    return pd.DataFrame(columns)


def _causal_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The mean weight of the five books of the rule on the frame's bars, one column per coin."""

    def stack(prefix: str) -> np.ndarray:
        return np.column_stack([frame[f"{prefix}_{i}"].to_numpy() for i in range(_CAUSAL_COINS)])

    following = stack("nextBar").astype(bool)
    bar = np.ones_like(following)
    bar[1:] = following[:-1]
    fields = {
        name: np.where(bar, stack(name).astype(np.float64), np.nan)
        for name in ("open", "high", "low", "close", "volume", "quote", "taker")
    }
    panel = book.Panel(
        days=frame["dayTime"].to_numpy(dtype=np.int64),
        symbols=tuple(f"C{i:02d}BTC" for i in range(_CAUSAL_COINS)),
        open=fields["open"],
        high=fields["high"],
        low=fields["low"],
        close=fields["close"],
        volume=fields["volume"],
        quote_volume=fields["quote"],
    )
    market = tf2_market.SpotMarket(panel, fields["taker"], {}, {}, {}, {})
    with np.errstate(all="ignore"):
        R, last_bar = book.daily_returns(panel)
        books = tf2_market.run_books(market, R, last_bar)
    W_mean = np.mean([books.cells[length].W for length in LOOKBACKS], axis=0)
    return pd.DataFrame({f"w_{i}": W_mean[:, i] for i in range(_CAUSAL_COINS)}, index=frame.index)


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """XS2's cases (the scores and the book engine) and one on the mean book of TF2.

    The last case does not see a score read one day early, because the score and the weight then lie in one row. The
    start of the 30-day book in `test_sandbox_tf2_market.py` and lines 1 and 2 of the made-up check see it.
    """
    from sandbox.studies import xs2_flow_activity as xs2

    return [*xs2.causal_cases(), CausalCase("tf2-causal-mean-book", _causal_build, _causal_frame())]


def _place(exc: BaseException) -> str:
    """The type of an error and the file and line of its innermost frame inside `sandbox/` or `r4/`."""
    roots = [Path(package.__file__).resolve().parent for package in (sandbox, r4)]
    ours = [
        frame
        for frame in traceback.extract_tb(exc.__traceback__)
        if any(Path(frame.filename).resolve().is_relative_to(root) for root in roots)
    ]
    where = f" at {Path(ours[-1].filename).name}:{ours[-1].lineno}" if ours else ""
    return f"{type(exc).__name__}{where}"


def _run(context: Context, planned: Sequence[Planned]) -> StudyOutput:
    parse_config(context.config)
    if [item.record_id for item in planned] != list(RECORD_IDS):
        raise ConfigError("the planned records differ from the records of TF2")
    try:
        market = tf2_market.load_market(pulls.open_pull(context.paths[DATASET]))
    except tf2_market.LoaderError as exc:
        raise NotReadable(f"NOT READABLE: {exc}") from None
    last = _day_text(market.panel.days[-1])
    if last != tf2_market.LAST_DAY:
        raise NotReadable(f"NOT READABLE: the panel ends on {last} and not on {tf2_market.LAST_DAY}")
    figures = compute(market, draws=DRAWS)
    document = _summary(figures)
    texts = {
        tf2_compare.JSON_FILE: json.dumps(document, indent=2, allow_nan=False) + "\n",
        tf2_compare.DAILY_FILE: _daily_csv(figures.lines),
        tf2_compare.WEIGHTS_FILE: _weights_csv(figures.lines),
    }
    context.run_dir.mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        with open(context.run_dir / name, "x", encoding="utf-8", newline="") as handle:
            handle.write(text)
    header = [f"## Outcome: {figures.outcome}\n\n{OUTCOME_RULES[figures.outcome]}.", CTR_LIMIT, *HEADER_LINES]
    return StudyOutput(
        results=_results(figures.lines), sections=_sections(document), artifacts=list(texts), header=header
    )


def run(context: Context, planned: Sequence[Planned]) -> StudyOutput:
    """The pull, the figures, the three files. A `NotReadable` or a `ConfigError` leaves as it is, every other error as
    a `StudyError` without its text, so that no figure reaches the run log or the screen."""
    try:
        return _run(context, planned)
    except (NotReadable, ConfigError):
        raise
    except Exception as exc:
        raise StudyError(_place(exc)) from None


# 5. The made-up check


@dataclass(frozen=True, eq=False)
class _Draws:
    """The draws of one made-up panel before the bootstrap (addendum 1, points 1 to 7). `level` is None outside
    `lasting`."""

    start: np.ndarray
    end: np.ndarray
    returns: np.ndarray
    size: np.ndarray
    noise: np.ndarray
    wick: np.ndarray
    log_factor: np.ndarray
    y: np.ndarray
    level: np.ndarray | None

    @property
    def bar(self) -> np.ndarray:
        day = np.arange(SYNTH_DAYS)[:, None]
        return (day >= self.start[None, :]) & (day < self.end[None, :])


def _draw(rng: np.random.Generator, truth: str) -> _Draws:
    t_len, n = SYNTH_DAYS, SYNTH_COINS
    start = np.concatenate(
        [
            rng.integers(0, SYNTH_EARLY_STARTS, SYNTH_EARLY_COINS),
            rng.integers(0, SYNTH_LATE_STARTS, n - SYNTH_EARLY_COINS),
        ]
    )
    ending = rng.choice(n, SYNTH_ENDING, replace=False)
    lives = rng.integers(*SYNTH_LIVES, SYNTH_ENDING)
    end = np.full(n, t_len, dtype=np.int64)
    end[ending] = np.minimum(start[ending] + lives, t_len)
    returns = np.clip(rng.normal(0.0, SYNTH_DAY_SD, (t_len, n)), *SYNTH_RETURN_CLIP)
    size = np.exp(SYNTH_SIZE_SD * rng.standard_normal(n))
    noise = np.exp(SYNTH_NOISE_SD * rng.standard_normal((t_len, n)))
    wick = np.abs(rng.normal(0.0, SYNTH_WICK_SD, (2, t_len, n)))
    log_factor = ar1_matrix(rng, t_len, start, VOLUME_FACTOR)
    y = ar1_matrix(rng, t_len, start, SHARE_PROCESS)
    level = None
    if truth == "lasting":
        level = rng.normal(0.0, SYNTH_LEVEL_SD, n)
        y = y + level[None, :]
    return _Draws(start, end, returns, size, noise, wick, log_factor, y, level)


def _prices(draws: _Draws, added: np.ndarray) -> dict[str, np.ndarray]:
    """Open, high, low and close from a first open of 1 and the returns plus `added`, NaN outside a coin's life."""
    bar = draws.bar
    close = np.cumprod(np.where(bar, 1.0 + draws.returns + added, 1.0), axis=0)
    opens = np.ones_like(close)
    opens[1:] = close[:-1]
    high = np.maximum(opens, close) * (1.0 + draws.wick[0])
    low = np.minimum(opens, close) * (1.0 - np.minimum(draws.wick[1], SYNTH_LOW_CAP))
    return {
        name: np.where(bar, values, np.nan)
        for name, values in (("open", opens), ("high", high), ("low", low), ("close", close))
    }


def _plain(draws: _Draws) -> tf2_market.SpotMarket:
    """The panel without an effect, with its volume, quote volume and taker-buy volume."""
    prices = _prices(draws, np.zeros((SYNTH_DAYS, SYNTH_COINS)))
    quote = prices["close"] * draws.size[None, :] * draws.noise
    days = (tf2_market.day_number(SYNTH_FIRST_DAY) + np.arange(SYNTH_DAYS, dtype=np.int64)) * book.DAY_MS
    base = book.Panel(
        days=days,
        symbols=tuple(f"C{i:03d}BTC" for i in range(SYNTH_COINS)),
        volume=quote / prices["close"],
        quote_volume=quote,
        **prices,
    )
    flow = flow_from_draws(base, draws.start, draws.end, draws.log_factor, draws.y)
    panel = replace(base, volume=flow.volume, quote_volume=flow.quote_volume)
    return tf2_market.SpotMarket(panel, flow.taker_buy, {}, {}, {}, {})


def _added_at_one(market: tf2_market.SpotMarket, draws: _Draws, truth: str) -> np.ndarray:
    """The part that the effect adds to the returns at c = 1: the 7-day score of the day before (`fresh`), or the level
    of the coin (`lasting`). Zero where there is no score and outside a coin's life."""
    if truth == "fresh":
        flow = xs2_features.scores_from_flow(market.panel, market.taker_buy, signals=("tbi",), lookbacks=(7,))
        # CHOICE: "the 7-day score" is the score of the signal, not the one restricted to the candidates of a book.
        score = xs2_features.signal_matrix(flow, "tbi", 7)
        added = np.zeros_like(score)
        added[1:] = np.where(np.isfinite(score[:-1]), score[:-1], 0.0)
    else:
        added = np.broadcast_to(draws.level, (SYNTH_DAYS, SYNTH_COINS))
    return np.where(draws.bar, added, 0.0)


def _effect_size(plain: Lines, added_one: np.ndarray) -> float:
    """c = 2 sd / sqrt(365) / G, from the weights and line 1 of the plain panel."""
    sd = float(np.std(plain.line1, ddof=1))
    gain = float((plain.W_mean * added_one[plain.first :]).sum(axis=1).mean())
    if not gain > 0.0:
        raise SyntheticError("the gain of the weights at c = 1 is zero or below")
    return SYNTH_SHARPE * sd / math.sqrt(YEAR_DAYS) / gain


def synthetic_market(
    seed: int, truth: str, panel: int, *, strength: float = 1.0
) -> tuple[tf2_market.SpotMarket, np.random.Generator]:
    """One made-up panel of a truth, and its generator, which next draws the bootstrap.

    `strength` multiplies c and is 1 in the check. The tests mirror a truth with a negative one.
    """
    if truth not in TRUTHS:
        raise SyntheticError(f"the truth must be one of {TRUTHS}")
    rng = np.random.default_rng([seed, TRUTHS.index(truth), panel])
    draws = _draw(rng, truth)
    plain = _plain(draws)
    if truth == "nothing":
        return plain, rng
    added = _added_at_one(plain, draws, truth)
    part = strength * _effect_size(_lines(plain), added) * added
    # CHOICE: the returns with the added part are not clipped a second time. A price of zero or below, which nothing
    # after this would refuse, stops the check (hunt of audit rule A, suspicious place 4).
    if not float((1.0 + draws.returns + part)[draws.bar].min()) > 0.0:
        raise SyntheticError("the added part takes a price to zero or below")
    # Volume, quote volume and taker-buy volume stay those of the plain panel.
    effect = replace(plain.panel, **_prices(draws, part))
    return replace(plain, panel=effect), rng


def _panel_result(task: tuple[int, str, int, int]) -> dict[str, Any]:
    seed, truth, number, draws = task
    try:
        market, rng = synthetic_market(seed, truth, number)
        figures = compute(market, draws=draws, rng=rng)
    except ValueError as exc:
        raise SyntheticError(f"panel {number} of {truth}: {exc}") from None
    return {
        "truth": truth,
        "outcome": figures.outcome,
        "line3Above": bool(figures.lines.line3.mean() > 0.0),
        "days": len(figures.lines.days),
    }


def _count_table(results: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    out = {}
    for truth in TRUTHS:
        of_truth = [r for r in results if r["truth"] == truth]
        out[truth] = {
            "panels": len(of_truth),
            **{name: sum(r["outcome"] == name for r in of_truth) for name in (PASS, NOT_DECIDED, AGAINST)},
            "line3Above": sum(r["line3Above"] for r in of_truth),
            "minDays": min(r["days"] for r in of_truth),
            "maxDays": max(r["days"] for r in of_truth),
        }
    return out


def verdict_lines(table: Mapping[str, Mapping[str, int]]) -> list[bool]:
    """Whether each of the five lines of build brief 65 holds, on the counts of 400 panels per truth."""
    nothing, fresh, lasting = (table[truth] for truth in TRUTHS)
    low, high = NOTHING_AGAINST_RANGE
    return [
        nothing[PASS] <= NOTHING_PASS_MOST,
        low <= nothing[AGAINST] <= high,
        fresh[PASS] >= FRESH_PASS_LEAST,
        fresh[AGAINST] <= FRESH_AGAINST_MOST,
        lasting["line3Above"] <= LASTING_LINE3_MOST,
    ]


def _synthetic_text(
    table: Mapping[str, Mapping[str, int]], holds: Sequence[bool] | None, panels: int, draws: int, seed: int
) -> str:
    def cell(count: int) -> str:
        share = count / panels
        return f"{count}, {share:.3f} ({math.sqrt(share * (1.0 - share) / panels):.3f})"

    rows = [
        [
            truth,
            *(cell(table[truth][name]) for name in (PASS, NOT_DECIDED, AGAINST, "line3Above")),
            f"{table[truth]['minDays']} to {table[truth]['maxDays']}",
        ]
        for truth in TRUTHS
    ]
    tail = (
        ["no verdict"]
        if holds is None
        else [f"LINE {n} {'holds' if ok else 'broken'}" for n, ok in enumerate(holds, start=1)]
    )
    return "\n".join(
        [
            f"{runlog.MARK}. Made-up panels: {panels} per truth, {draws} draws, seed {seed}. "
            "Count, share (standard error).",
            "",
            _table(["Truth", PASS, NOT_DECIDED, AGAINST, "Line 3 above zero", "Judged days"], rows),
            "",
            *tail,
        ]
    )


def run_synthetic(
    panels: int, seed: int, workers: int, out: Path, *, draws: int = SYNTH_DRAWS
) -> tuple[str, list[bool] | None]:
    """Run the made-up check, write `tf2-synthetic.json` and `tf2-synthetic.md`, return the table and the five lines
    (None for another number of panels than 400)."""
    out = Path(out)
    for name in (SYNTH_JSON, SYNTH_MD):
        if (out / name).exists():
            raise SyntheticError(f"{name} exists already in the output folder")
    out.mkdir(parents=True, exist_ok=True)
    tasks = [(seed, truth, number, draws) for truth in TRUTHS for number in range(panels)]
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
        results = list(pool.map(_panel_result, tasks))
    table = _count_table(results)
    holds = verdict_lines(table) if panels == SYNTH_PANELS else None
    text = _synthetic_text(table, holds, panels, draws, seed)
    payload = {
        "mark": runlog.MARK,
        "panels": panels,
        "draws": draws,
        "seed": seed,
        "truths": table,
        "lines": "no verdict" if holds is None else ["holds" if ok else "broken" for ok in holds],
    }
    with open(out / SYNTH_JSON, "x", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    with open(out / SYNTH_MD, "x", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return text, holds


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.tf2_taker_flow_spot")
    parser.add_argument("--synthetic", action="store_true", required=True)
    parser.add_argument("--panels", type=int, required=True)
    # CHOICE: one worker when --workers is left out.
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--out", required=True)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args(argv)
    try:
        if args.panels < 1 or args.workers < 1:
            raise SyntheticError("--panels and --workers must be at least 1")
        if args.panels == SYNTH_PANELS:
            if args.seed is not None:
                # CHOICE: a --seed beside 400 panels is refused and not ignored.
                raise SyntheticError(f"{SYNTH_PANELS} panels take the fixed seed, --seed is refused")
            seed = SYNTH_SEED
        else:
            low, high = SYNTH_TEST_SEEDS
            if args.seed is None or not low <= args.seed <= high:
                raise SyntheticError(f"another number of panels needs --seed from {low} to {high}")
            seed = args.seed
        text, holds = run_synthetic(args.panels, seed, args.workers, Path(args.out))
    except (OSError, ValueError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # CHOICE: any other error ends with exit 2, because an uncaught one would end with 1, a broken line.
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(text)
    # CHOICE: a table with no verdict ends with exit 0.
    return 0 if holds is None or all(holds) else 1


if __name__ == "__main__":
    # A worker finds `_panel_result` by the module's name, so the imported module runs the command, not `__main__`.
    from sandbox.studies import tf2_taker_flow_spot

    raise SystemExit(tf2_taker_flow_spot.main())
