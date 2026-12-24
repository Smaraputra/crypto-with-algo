"""The return-free step of study TF2: five checks of the `spot-1d-btc` pull before any return is computed.

SANDBOX, exploration, no claim.

    python -m sandbox.tf2_checks --pull DIR --files FILE --day-names FILE --out FILE

The words of the study brief (`tf2/TF2-taker-flow-spot-2018-2019-draft4.md`, "Checks before any return is computed"),
of its errata and of build brief 65 (part B) govern. The books run with a return of zero on every day with a bar
and with a last-bar flag that comes from the days with a bar alone, so no return is computed. A price enters only as a
yes or no per bar. The JSON holds counts, dates, names, hashes and, for SYSBTC on one day, the weight set at the
rebuild. The command prints the five answers, the judged span and the hash of the JSON.

Exit 0 when all five checks say yes, 1 when one says no, 2 on bad input.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import book, pulls, tf2_market, xs2_features
from sandbox.checks import xs2_flow_coverage as stage0
from sandbox.checks.c1m_coverage import BadInput, unique_on_grid
from sandbox.tf2_market import day_number, iso_day

SCHEMA = "tf2-return-free-1"
MARKING = "SANDBOX, exploration, no claim"

# Build brief 65: the sha256 of `tf2/evidence/daily-days.json` (study brief, check 2).
DAY_NAMES_SHA256 = "4a1c0a06409852cfbe07ee4832393f8de55a7d54eadbacada0f124d74068c8a2"

# Study brief, "A file or row after the end of trading": the eight pairs and their one late day.
LATE_DAYS: Mapping[str, str] = {
    **tf2_market.LATE_ROWS,
    "VENBTC": "2018-10-19",
    "HSRBTC": "2018-10-19",
    "RPXBTC": "2018-10-19",
}

MONTHS = tuple(f"{year}-{month:02d}" for year in (2018, 2019) for month in range(1, 13))  # study brief, check 3
MAX_PAIRS_DIFFERING_ON_A_DAY = 5  # study brief, check 2
MAX_DIFFERING_DAYS_OF_A_PAIR = 10  # study brief, check 2
MAX_UNUSABLE_ROWS = 10  # erratum 5: more rows of that kind in all stop the plan
LATEST_FIRST_DAY = "2018-04-01"  # study brief, check 4
INVESTED_PERCENT = 95  # study brief, check 4
MAX_LACKING = 3  # study brief, check 5
MAX_OUTSIDE_PER_MILLE = 1  # study brief, check 5
RESTART_DAY = "2018-02-08"  # study brief, check 5: the day of the halt
SYS = "SYSBTC"
SYS_DAY = "2018-07-02"  # study brief, "Irregular trades": whether a book held SYS into 2018-07-03


# 1. Helpers


def _span_days() -> np.ndarray:
    """The day numbers from `FIRST_JUDGED` to `LAST_DAY`."""
    return np.arange(day_number(tf2_market.FIRST_JUDGED), day_number(tf2_market.LAST_DAY) + 1, dtype=np.int64)


def _first_panel_day(panel: book.Panel) -> int:
    return int(panel.days[0]) // book.DAY_MS


def _on_days(values: np.ndarray, panel: book.Panel, days: np.ndarray, fill: Any) -> np.ndarray:
    """The rows of a matrix on the panel's days, taken at the day numbers `days`, `fill` outside the panel."""
    index = days - _first_panel_day(panel)
    inside = (index >= 0) & (index < values.shape[0])
    out = np.full((len(days), *values.shape[1:]), fill, dtype=values.dtype)
    out[inside] = values[index[inside]]
    return out


def _months_of(days: np.ndarray) -> np.ndarray:
    return days.astype("datetime64[D]").astype("datetime64[M]").astype(str)


def _cases(mask: np.ndarray, days: np.ndarray, symbols: Sequence[str]) -> list[dict[str, str]]:
    """Pair and date of every True cell of a (days, pairs) mask, by pair and then date."""
    columns, rows = np.nonzero(mask.T)
    return [{"pair": symbols[j], "date": iso_day(days[t])} for j, t in zip(columns, rows, strict=True)]


def return_free_inputs(panel: book.Panel) -> tuple[np.ndarray, np.ndarray]:
    """`(R, last_bar)` of the return-free step: R is zero where the pair has a bar and NaN elsewhere.

    The last-bar flag comes from `book.has_bar` alone: a bar on d and none on d + 1, the last day of the panel included.
    """
    bar = book.has_bar(panel)
    following = np.zeros_like(bar)
    following[:-1] = bar[1:]
    return np.where(bar, 0.0, np.nan), bar & ~following


# 2. Check 1: the files


def _canonical_key(symbol: str, period: str) -> str:
    cadence = "monthly" if len(period) == 7 else "daily"
    return f"data/spot/{cadence}/klines/{symbol}/1d/{symbol}-1d-{period}.zip"


def _archive_checksum(path: Path) -> str | None:
    """The sha256 that the archive names for a zip, from the `.CHECKSUM` file beside it, or None without one."""
    beside = path.with_name(f"{path.name}.CHECKSUM")
    fields = beside.read_text(encoding="utf-8").split() if beside.is_file() else []
    return fields[0].lower() if fields else None


def check_files(directory: Path, listed: frozenset[str]) -> tuple[bool, dict[str, Any]]:
    """Check 1: the listed monthly files, daily files of their months, nothing else, and every zip as the manifest and
    the archive's checksum say."""
    text = (directory / "manifest.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    keys: set[str] = set()
    repeated: list[str] = []
    not_canonical: list[str] = []
    unlisted_monthly: list[str] = []
    daily: list[tuple[str, str]] = []
    outside_month: list[str] = []
    left_out: list[str] = []
    after_end: list[str] = []
    sha_differs: list[str] = []
    checksum_differs: list[str] = []
    for row in rows:
        key, symbol, period = row["key"], row["symbol"], row["period"]
        if key in keys:
            repeated.append(key)
        keys.add(key)
        # CHOICE: the reader finds a file under the manifest's pair and period, so a key that names others is refused.
        if key != _canonical_key(symbol, period):
            not_canonical.append(key)
        if period > tf2_market.LAST_DAY[: len(period)]:
            after_end.append(key)
        path = directory.joinpath("zips", *key.split("/"))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != row.get("sha256"):
            sha_differs.append(key)
        # The study brief says "Each file equals its checksum". The manifest's hash comes from the file on disk, so the
        # archive's own checksum is compared as well.
        if digest != _archive_checksum(path):
            checksum_differs.append(key)
        if key in listed:
            continue
        if len(period) == 7:
            unlisted_monthly.append(key)
            continue
        daily.append((symbol, period))
        if _canonical_key(symbol, period[:7]) not in listed:
            outside_month.append(key)
        if LATE_DAYS.get(symbol) == period:
            left_out.append(key)
    # CHOICE: the study brief says "and nothing else", so a file under `zips/` fails too when it is neither a key of
    # the manifest nor the `.CHECKSUM` that the pull script keeps beside one.
    zips = directory / "zips"
    on_disk = {p.relative_to(zips).as_posix() for p in zips.rglob("*") if p.is_file()}
    checksums = {f"{key}.CHECKSUM" for key in keys}
    detail: dict[str, Any] = {
        "listedFiles": len(listed),
        "manifestKeys": len(keys),
        "dailyFiles": [{"pair": pair, "date": date} for pair, date in sorted(daily)],
        "listedAbsent": sorted(listed - keys),
        "unlistedMonthly": sorted(unlisted_monthly),
        "dailyOutsideListedMonths": sorted(outside_month),
        "leftOutDays": sorted(left_out),
        "afterLastDay": sorted(after_end),
        "repeatedKeys": sorted(repeated),
        "keysNotOfTheirPair": sorted(not_canonical),
        "shaDiffers": sorted(sha_differs),
        "checksumDiffers": sorted(checksum_differs),
        "filesNotInManifest": sorted(on_disk - keys - checksums),
    }
    faults = [name for name in detail if name not in ("listedFiles", "manifestKeys", "dailyFiles")]
    return not any(detail[name] for name in faults), detail


# 3. Check 2: the days with a bar against the days named in the archive


def check_days(market: tf2_market.SpotMarket, named: Mapping[str, Sequence[str]]) -> tuple[bool, dict[str, Any]]:
    """Check 2: at most five pairs differ on any day, no pair on more than ten days, and at most ten rows in all are no
    bar by erratum 5. Such a row is a difference as well when the archive names its day."""
    panel = market.panel
    days = _span_days()
    bar = _on_days(book.has_bar(panel), panel, days, False)
    listed = np.zeros(bar.shape, dtype=bool)
    left = np.zeros(bar.shape, dtype=bool)
    for j, pair in enumerate(panel.symbols):
        listed[:, j] = np.isin(days, [day_number(d) for d in named[pair]])
        skipped = [*tf2_market.REMOVED_DAYS.get(pair, ())]
        if pair in LATE_DAYS:
            skipped.append(LATE_DAYS[pair])
        left[:, j] = np.isin(days, [day_number(d) for d in skipped])
    differ = (bar != listed) & ~left
    worst_day = int(differ.sum(axis=1).max())
    worst_pair = int(differ.sum(axis=0).max())
    unusable = sum(len(dates) for dates in market.unusable_rows.values())
    detail = {
        "unusableRows": unusable,
        "mostPairsOnADay": worst_day,
        "mostDaysOfAPair": worst_pair,
        "barNotNamed": _cases(differ & bar, days, panel.symbols),
        "namedWithoutBar": _cases(differ & listed, days, panel.symbols),
    }
    within = worst_day <= MAX_PAIRS_DIFFERING_ON_A_DAY and worst_pair <= MAX_DIFFERING_DAYS_OF_A_PAIR
    return within and unusable <= MAX_UNUSABLE_ROWS, detail


# 4. Check 3: usable taker volume


def month_shares(market: tf2_market.SpotMarket, months: Sequence[str]) -> list[dict[str, Any]]:
    """For each month, the pairs with a bar on at least 20 days and those of them that have the input."""
    panel = market.panel
    with np.errstate(invalid="ignore"):
        bar = book.has_bar(panel) & (panel.volume > 0)
    usable = xs2_features.usable_days(panel, market.taker_buy)["tbi"]
    labels = xs2_features.day_month_labels(panel.days)
    out: list[dict[str, Any]] = []
    for month in months:
        rows = labels == month
        bar_days = bar[rows].sum(axis=0)
        usable_days = usable[rows].sum(axis=0)
        counted = bar_days >= stage0.BAR_DAYS_MIN
        with_input = counted & (bar_days - usable_days <= stage0.MAX_UNUSABLE_DAYS)
        out.append({"month": month, "pairsWithBars": int(counted.sum()), "pairsWithInput": int(with_input.sum())})
    return out


def field9_counts(pull: pulls.Pull, market: tf2_market.SpotMarket) -> tuple[int, int]:
    """`(not_confirming, bar_rows)` of XS2's check of the two taker-buy fields, over the rows that the loader kept."""
    panel = market.panel
    has = book.has_bar(panel)
    first = _first_panel_day(panel)
    not_confirming = 0
    bar_rows = 0
    for j, pair in enumerate(panel.symbols):
        times: list[int] = []
        volume: list[float] = []
        quote: list[float] = []
        taker: list[float] = []
        taker_quote: list[float] = []
        absent: list[bool] = []
        for period, key in pull.files.get(pair, ()):
            # CHOICE: a file of a period after the last day is not opened here. In the command the loader has read it
            # and refused its rows before this step.
            if period > tf2_market.LAST_DAY[: len(period)]:
                continue
            part = stage0.read_kline_file_counts(pull.directory.joinpath("zips", *key.split("/")), key)
            times.extend(part.times)
            volume.extend(part.volume)
            quote.extend(part.quote_volume)
            taker.extend(part.taker_buy)
            taker_quote.extend(part.taker_buy_quote)
            absent.extend(part.taker_quote_absent)
        # Monthly files come first in the manifest order, so a monthly row wins, as in `pulls.load_bars`.
        stamps = np.array(times, dtype=np.int64)
        kept_times, kept, _, _ = unique_on_grid(stamps, book.DAY_MS, np.arange(stamps.size))
        # CHOICE: "the rows kept by the loader" are those with a bar in the panel. A dropped row, or one that
        # holds no bar, has no bar on its day there. `barRows` counts the rest.
        index = kept_times // book.DAY_MS - first
        inside = (index >= 0) & (index < has.shape[0])
        inside[inside] = has[index[inside], j]
        rows = kept[inside]
        counts = stage0.classify_rows(
            np.array(volume, dtype=np.float64)[rows],
            np.array(quote, dtype=np.float64)[rows],
            np.array(taker, dtype=np.float64)[rows],
            np.array(taker_quote, dtype=np.float64)[rows],
            np.array(absent, dtype=bool)[rows],
        ).counts
        not_confirming += counts["field10NotConfirming"]
        bar_rows += counts["barRows"]
    return not_confirming, bar_rows


def check_flow(pull: pulls.Pull, market: tf2_market.SpotMarket) -> tuple[bool, dict[str, Any]]:
    """Check 3: the share of pairs with the input in every month of 2018 and 2019, and the two taker-buy fields."""
    months = month_shares(market, MONTHS)
    # CHOICE: a month in which no pair has bars on 20 days fails, although `meets_share(0, 0)` is true.
    failing = [
        row["month"]
        for row in months
        if row["pairsWithBars"] == 0 or not stage0.meets_share(row["pairsWithInput"], row["pairsWithBars"])
    ]
    labels = xs2_features.day_month_labels(market.panel.days)
    early = sorted({str(label) for label in labels if str(label).startswith("2017")})
    not_confirming, bar_rows = field9_counts(pull, market)
    confirmed = stage0.field9_confirmed(not_confirming, bar_rows)
    detail = {
        "months": months,
        "failingMonths": failing,
        "months2017": month_shares(market, early),
        "field9": {"notConfirming": not_confirming, "barRows": bar_rows, "confirmed": confirmed},
    }
    return not failing and confirmed, detail


# 5. Check 4: the judged span


def judged_days(panel: book.Panel, books: tf2_market.Books) -> np.ndarray:
    """The day numbers from the latest start of the five books to `LAST_DAY`, empty when a book never invests."""
    # CHOICE: with no judged day, checks 4 and 5 say no and the command prints "none" for the first and last day.
    start = max(books.start.values())
    if start >= len(panel.days):
        return np.empty(0, dtype=np.int64)
    days = _span_days()
    return days[days >= _first_panel_day(panel) + start]


def check_span(panel: book.Panel, days: np.ndarray, invested: Mapping[int, np.ndarray]) -> tuple[bool, dict[str, Any]]:
    """Check 4: the span starts by 2018-04-01 and every book is invested on at least 95% of its days."""
    ok = len(days) > 0 and int(days[0]) <= day_number(LATEST_FIRST_DAY)
    labels = _months_of(days)
    books: dict[str, Any] = {}
    for length, count in invested.items():
        on_days = _on_days(count, panel, days, 0)
        held = int((on_days >= 1).sum())
        ok = ok and held * 100 >= len(days) * INVESTED_PERCENT
        by_month = {
            str(month): {
                "tranchesInvested": int(on_days[labels == month].sum()),
                "tranches": int((labels == month).sum()) * tf2_market.HOLD,
            }
            for month in np.unique(labels)
        }
        # CHOICE: the share is written as its two counts, so that no ratio is written.
        books[f"L{length}"] = {"daysInvested": held, "byMonth": by_month}
    return ok, {"judgedDays": len(days), "books": books}


# 6. Check 5: the ranked pairs and the bars


def check_ranked(
    market: tf2_market.SpotMarket, books: tf2_market.Books, days: np.ndarray
) -> tuple[bool, dict[str, Any]]:
    """Check 5: on every judged day at most three ranked pairs lack a bar or a usable taker volume, and at most 0.1%
    of the bars, of all and of those on the judged days, have an open or a close outside low and high."""
    panel = market.panel
    has = book.has_bar(panel)
    bar = _on_days(has, panel, days, False)
    usable = _on_days(xs2_features.usable_days(panel, market.taker_buy)["tbi"], panel, days, False)
    # CHOICE: the rank of day d is the one read at the close of d, which the books decide on.
    ranked = _on_days(books.rank, panel, days, np.nan) <= tf2_market.UNIVERSE
    taker = _on_days(market.taker_buy, panel, days, np.nan)
    volume = _on_days(panel.volume, panel, days, np.nan)
    excused = np.zeros(bar.shape, dtype=bool)
    for j, pair in enumerate(panel.symbols):
        # CHOICE: a pair is "after its end" after its last day of trading by the notices.
        if pair in tf2_market.LAST_TRADE_DAY:
            excused[:, j] |= days > day_number(tf2_market.LAST_TRADE_DAY[pair])
        excused[:, j] |= np.isin(days, [day_number(d) for d in tf2_market.REMOVED_DAYS.get(pair, ())])
    # A bar without any volume has neither buys nor sells (hunt of audit rule A, finding 2).
    with np.errstate(invalid="ignore"):
        one_sided = bar & (volume > 0) & ((taker == 0) | (taker == volume))
    excused |= one_sided & (days == day_number(RESTART_DAY))[:, None]
    lacking = ranked & ~usable & ~excused
    per_day = lacking.sum(axis=1)
    over = [
        {"date": iso_day(days[t]), "pairs": [panel.symbols[j] for j in np.nonzero(lacking[t])[0]]}
        for t in np.nonzero(per_day > MAX_LACKING)[0]
    ]
    # "The bars" can mean all bars of the panel or those of the judged days (gate 314). The author of the study brief
    # answered before any file was pulled: the limit holds for both.
    with np.errstate(invalid="ignore"):
        outside = has & (
            (panel.open < panel.low)
            | (panel.open > panel.high)
            | (panel.close < panel.low)
            | (panel.close > panel.high)
        )
    all_days = panel.days // book.DAY_MS
    judged = np.isin(all_days, days)
    n_outside, n_bars = int(outside.sum()), int(has.sum())
    n_outside_judged, n_bars_judged = int(outside[judged].sum()), int(has[judged].sum())
    detail = {
        "mostLackingOnADay": int(per_day.max()) if len(days) else 0,
        "daysAboveTheLimit": over,
        "barsOutsideLowAndHigh": n_outside,
        "bars": n_bars,
        "barsOutsideLowAndHighOnJudgedDays": n_outside_judged,
        "barsOnJudgedDays": n_bars_judged,
        "barsOutsideCases": _cases(outside, all_days, panel.symbols),
    }
    within = all(
        n * 1000 <= of * MAX_OUTSIDE_PER_MILLE for n, of in ((n_outside, n_bars), (n_outside_judged, n_bars_judged))
    )
    return len(days) > 0 and not over and within, detail


# 7. Shown beside


def _candidates_by_month(panel: book.Panel, books: tf2_market.Books) -> dict[str, Any]:
    # CHOICE: candidates are counted on every day of 2018 and 2019, the days before the first judged day included.
    days = _span_days()
    labels = _months_of(days)
    ranked = books.rank <= tf2_market.UNIVERSE
    out: dict[str, Any] = {}
    for length, score in books.scores.items():
        count = _on_days((ranked & np.isfinite(score)).sum(axis=1), panel, days, 0)
        by_month = {}
        for month in np.unique(labels):
            values = count[labels == month]
            by_month[str(month)] = {
                "days": len(values),
                "total": int(values.sum()),
                "fewest": int(values.min()),
                "most": int(values.max()),
            }
        out[f"L{length}"] = by_month
    return out


def _days_without_bar(panel: book.Panel) -> list[dict[str, str]]:
    """Pair and date of every day without a bar from the pair's first bar to its end, the days of 2017 included."""
    days = np.arange(_first_panel_day(panel), day_number(tf2_market.LAST_DAY) + 1, dtype=np.int64)
    has = book.has_bar(panel)
    bar = _on_days(has, panel, days, False)
    missing = np.zeros(bar.shape, dtype=bool)
    for j, pair in enumerate(panel.symbols):
        # CHOICE: the life of a pair ends on its last day by the notices, else on the last day of the test. A pair
        # without any bar is listed on every day of the test.
        end = day_number(tf2_market.LAST_TRADE_DAY.get(pair, tf2_market.LAST_DAY))
        with_bar = np.nonzero(has[:, j])[0]
        first = _first_panel_day(panel) + int(with_bar[0]) if len(with_bar) else day_number(tf2_market.FIRST_JUDGED)
        missing[:, j] = (days >= first) & (days <= end) & ~bar[:, j]
    return _cases(missing, days, panel.symbols)


def _pairs_by_month(panel: book.Panel) -> dict[str, int]:
    labels = xs2_features.day_month_labels(panel.days)
    has = book.has_bar(panel)
    return {str(month): int(has[labels == month].any(axis=0).sum()) for month in np.unique(labels)}


def _sys_position(panel: book.Panel, books: tf2_market.Books) -> dict[str, Any]:
    """The side and the weight of SYSBTC on 2018-07-02 in each of the five books, as set at the last rebuild."""
    t = day_number(SYS_DAY) - _first_panel_day(panel)
    out: dict[str, Any] = {}
    for length, cell in books.cells.items():
        weight = 0.0
        if SYS in panel.symbols and 0 <= t < len(panel.days):
            weight = float(cell.W[t, panel.symbols.index(SYS)])
        side = "long" if weight > 0.0 else "short" if weight < 0.0 else "none"
        out[f"L{length}"] = {"side": side, "weight": weight}
    return out


# 8. The command


@dataclass(frozen=True)
class Answers:
    """The five answers, the judged span and the document that is written."""

    checks: tuple[bool, ...]
    first_day: str
    last_day: str
    days: int
    document: dict[str, Any]


def run_checks(pull: pulls.Pull, listed: frozenset[str], named: Mapping[str, Sequence[str]]) -> Answers:
    """Run the five checks on an opened pull, the listed keys and the named days."""
    files_ok, files_detail = check_files(pull.directory, listed)
    market = tf2_market.load_market(pull)
    panel = market.panel
    days_ok, days_detail = check_days(market, named)
    flow_ok, flow_detail = check_flow(pull, market)
    R, last_bar = return_free_inputs(panel)
    books = tf2_market.run_books(market, R, last_bar)
    days = judged_days(panel, books)
    span_ok, span_detail = check_span(panel, days, tf2_market.invested_tranches(books, panel))
    ranked_ok, ranked_detail = check_ranked(market, books, days)
    checks = (files_ok, days_ok, flow_ok, span_ok, ranked_ok)
    first_day = iso_day(days[0]) if len(days) else "none"
    last_day = iso_day(days[-1]) if len(days) else "none"
    document = {
        "marking": MARKING,
        "schema": SCHEMA,
        "answers": {str(n): "yes" if ok else "no" for n, ok in enumerate(checks, start=1)},
        "firstJudgedDay": first_day,
        "lastJudgedDay": last_day,
        "judgedDays": len(days),
        "loader": {
            "offMidnightRows": {p: list(d) for p, d in market.off_midnight.items()},
            "lateRows": {p: list(d) for p, d in market.late_rows.items()},
            "removedDays": {p: list(d) for p, d in market.removed_days.items()},
            "unusableRows": {p: list(d) for p, d in market.unusable_rows.items()},
            "rowsDifferingMonthlyAndDaily": dict(market.differing_rows),
        },
        "check1": files_detail,
        "check2": days_detail,
        "check3": flow_detail,
        "check4": span_detail,
        "check5": ranked_detail,
        "beside": {
            "candidates": _candidates_by_month(panel, books),
            "daysWithoutBar": _days_without_bar(panel),
            "pairsByMonth": _pairs_by_month(panel),
            "sysOn2018-07-02": _sys_position(panel, books),
        },
    }
    return Answers(checks, first_day, last_day, len(days), document)


def _pinned_bytes(path: str, expected: str, name: str) -> bytes:
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise BadInput(f"the {name} list does not have the pinned sha256")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.tf2_checks")
    parser.add_argument("--pull", required=True, help="the spot-1d-btc pull folder")
    parser.add_argument("--files", required=True, help="tf2/files.txt")
    parser.add_argument("--day-names", required=True, help="tf2/evidence/daily-days.json")
    parser.add_argument("--out", required=True, help="the JSON to write, refused if it exists")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        out = Path(args.out)
        if out.exists():
            raise BadInput("--out already exists")
        files = _pinned_bytes(args.files, tf2_market.FILES_SHA256, "file")
        listed = frozenset(line for line in files.decode("utf-8").splitlines() if line)
        named = json.loads(_pinned_bytes(args.day_names, DAY_NAMES_SHA256, "day-name"))
        lacking = [pair for pair in tf2_market.PAIRS if pair not in named]
        if lacking:
            raise BadInput(f"the day-name list lacks pairs {lacking}")
        answers = run_checks(pulls.open_pull(args.pull), listed, named)
        data = (json.dumps(answers.document, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")
        with out.open("xb") as handle:
            handle.write(data)
    except (BadInput, tf2_market.LoaderError, stage0.DataError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, KeyError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
        # The message of these may name a path or quote a field of a file, so only the class is printed.
        print(f"bad input: {type(exc).__name__}", file=sys.stderr)
        return 2
    for number, ok in enumerate(answers.checks, start=1):
        print(f"CHECK {number} {'yes' if ok else 'no'}")
    print(f"first judged day {answers.first_day}")
    print(f"last judged day {answers.last_day}")
    print(f"judged days {answers.days}")
    print(f"json hash {hashlib.sha256(data).hexdigest()}")
    return 0 if all(answers.checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
