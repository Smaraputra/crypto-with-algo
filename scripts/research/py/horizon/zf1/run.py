"""Command line of horizon-zf1, stage A: the return-free checks and the spread record.

Subcommands: `schema` (C1), `fees` (C2 and C3's descriptive figures), `clock` (C4 and C6), `types` (the trigger of C3),
`clocknull` (the population part of C4), `accounts` (C7), `copy` (C9), `spread` (C11).
`spread` requires `--excluded-months`: the text `NONE` for no month, otherwise `YYYY-MM` months separated by commas
(the months of checks C4 and C7). An empty item, a repeated month, `NONE` mixed with months or a malformed month is a
DataError (exit code 2), and a missing option is argparse's usage error (exit code 2).
Each writes its JSON record to `--out` and prints one line, the path and the sha256 of what it wrote, separated by a
tab, and nothing else. Errors go to stderr with exit code 2. `copy` exits 1 after writing its record when the copy
differs from the listing. No subcommand reads a price from the archive, and none of the later stage exists here.

`types`, `clocknull` and `accounts` need the sets file (`--sets`), the first judged Monday (`--span-first`) and the
declared unit of the event clock (`--clock-column` and `--clock-unit`, both read by the lead from the `clock` record).
Their records hold the three in `arguments`, with the sha256 of the sets file.

The fee and clock column names are allow-listed (`maker_fee`, `taker_fee`, `transaction_time` or `timestamp`): any other
name, an account or id column among them, is refused with exit code 2 before a file is opened. A message never holds a
data value: an Arrow, value or overflow error is reported by its class name only, and so is any other error that is not
one of this package's own (a `DataError` text is built to hold no value). Account ids stay in memory.

Run: python -m horizon.zf1.run fees --archive-root ARCHIVE --markets markets.json --days 2025-01-17:2025-01-31 --out OUT
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa

from horizon.zf1 import checks, data, fields, spread
from horizon.zf1.data import DataError

STUDY = "horizon-zf1"
STAGE = "A"
FIELD_COMMANDS = {"types": "C3", "clocknull": "C4", "accounts": "C7"}


def _envelope(check: str, arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    return {"study": STUDY, "stage": STAGE, "check": check, "arguments": arguments, "result": result}


def _emit(out: Path, payload: dict[str, Any]) -> None:
    digest = data.write_json_atomic(out, payload)
    sys.stdout.write(f"{out}\t{digest}\n")


def _columns(args: argparse.Namespace) -> checks.Columns:
    return checks.Columns(maker_fee=args.maker_fee_column, taker_fee=args.taker_fee_column, clock=args.clock_column)


def _common(sub: argparse.ArgumentParser, *, archive: bool = True) -> None:
    if archive:
        sub.add_argument("--archive-root", required=True, type=Path)
    sub.add_argument(
        "--days",
        default=None,
        help=(
            "FIRST:LAST inclusive ISO dates. Default: 2025-01-17:2026-06-30, and for types the day before "
            "--span-first through 2026-06-30"
        ),
    )
    sub.add_argument("--out", required=True, type=Path)


def _column_args(sub: argparse.ArgumentParser, *, clock_required: bool = False) -> None:
    # CHOICE: the commands that judge the event clock (types, clocknull, accounts) have no default clock column, the
    # lead names the column it read from the `clock` record. The older commands keep the stage A default.
    sub.add_argument("--markets", required=True, type=Path)
    sub.add_argument("--maker-fee-column", default=data.DEFAULT_MAKER_FEE)
    sub.add_argument("--taker-fee-column", default=data.DEFAULT_TAKER_FEE)
    if clock_required:
        sub.add_argument("--clock-column", required=True)
    else:
        sub.add_argument("--clock-column", default=data.DEFAULT_CLOCK)


def _field_args(sub: argparse.ArgumentParser) -> None:
    # CHOICE: the sets file, SPAN_FIRST and the clock unit are required arguments with no default, so a record always
    # says which values produced it.
    sub.add_argument("--sets", required=True, type=Path, help="the sets file: fee values of the classes P, PLUS, ADV")
    sub.add_argument("--span-first", required=True, help="the first judged Monday (ISO date)")
    sub.add_argument("--clock-unit", required=True, help="the unit of the event clock column, us or ms")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="horizon.zf1.run", description=__doc__.splitlines()[0])
    subs = parser.add_subparsers(dest="command", required=True)
    _common(subs.add_parser("schema", help="C1: footer schema and null counts"))
    for name, text in (
        ("fees", "C2 and C3: fee values and class stability (descriptive)"),
        ("clock", "C4 and C6: clock and taker orders"),
    ):
        sub = subs.add_parser(name, help=text)
        _common(sub)
        _column_args(sub)
    for name, text in (
        ("types", "C3: the share of account-days that carry more than one account type"),
        ("clocknull", "C4: the null and zero share of the event clock"),
        ("accounts", "C7: account ids"),
    ):
        sub = subs.add_parser(name, help=text)
        _common(sub)
        _column_args(sub, clock_required=True)
        _field_args(sub)
    copy = subs.add_parser("copy", help="C9: day files against the production listing")
    _common(copy)
    copy.add_argument("--listing", required=True, type=Path)
    sp = subs.add_parser("spread", help="C11: the spread record from the fold")
    _common(sp, archive=False)
    sp.add_argument("--fold-root", required=True, type=Path)
    sp.add_argument("--manifest", required=True, type=Path)
    sp.add_argument("--manifest-sha256", required=True)
    sp.add_argument("--markets", required=True, type=Path)
    sp.add_argument("--span-first", required=True, help="the first judged Monday (ISO date)")
    sp.add_argument(
        "--excluded-months",
        required=True,
        help="NONE, or the months of checks C4 and C7 as YYYY-MM separated by commas (rule 2 item 2)",
    )
    return parser


NO_MONTHS = "NONE"


def parse_excluded_months(text: str) -> tuple[str, ...]:
    """The `--excluded-months` text as a tuple of months: exactly `NONE` gives `()`, otherwise the text is split on
    commas and each item is checked by `spread._excluded`. An empty item, a repeated month and `NONE` mixed with months
    are a DataError. No text of an error holds more than the option's name."""
    # CHOICE: the text is not stripped of spaces and NONE is case sensitive, so `none` and ` 2025-02` are refused as a
    # malformed month rather than guessed at.
    if text == NO_MONTHS:
        return ()
    items = text.split(",")
    if NO_MONTHS in items:
        raise DataError(f"--excluded-months: {NO_MONTHS} cannot be mixed with months")
    if any(item == "" for item in items):
        raise DataError("--excluded-months holds an empty item")
    months = spread._excluded(items)
    if len(set(months)) != len(months):
        raise DataError("--excluded-months names a month more than once")
    return months


def _field_days(args: argparse.Namespace, span_first: dt.date) -> list[dt.date]:
    """The days of `types`, `clocknull` and `accounts`. `types` defaults to the day before `--span-first` through the
    hard last day and refuses a day before that, the others default to every archive day."""
    if args.command != "types":
        return data.parse_days(args.days)
    first = span_first - dt.timedelta(days=1)
    if args.days is None:
        return data.day_range(first, data.HARD_LAST)
    days = data.parse_days(args.days)
    if days[0] < first:
        raise DataError("--days starts before the day before --span-first, refused")
    return days


def _run_field_command(args: argparse.Namespace) -> int:
    span_first = fields.parse_span_first(args.span_first)
    unit = fields.check_clock_unit(args.clock_unit)
    days = _field_days(args, span_first)
    cols = _columns(args)
    markets, markets_sha = data.read_markets(args.markets)
    given = {"sets_path": args.sets, "span_first": span_first, "clock_unit": unit}
    if args.command == "types":
        result = checks.check_types(args.archive_root, days, markets, cols, **given)
    elif args.command == "clocknull":
        result = checks.check_clocknull(args.archive_root, days, markets, cols, **given)
    else:
        result = checks.check_accounts(args.archive_root, days, markets, cols, **given)
    arguments = {
        "days": f"{days[0].isoformat()}:{days[-1].isoformat()}",
        "markets_sha256": markets_sha,
        "maker_fee_column": cols.maker_fee,
        "taker_fee_column": cols.taker_fee,
        "clock_column": cols.clock,
        "clock_unit": unit,
        "span_first": span_first.isoformat(),
        "sets_sha256": result["sets_sha256"],
    }
    _emit(args.out, _envelope(FIELD_COMMANDS[args.command], arguments, result))
    return 0


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in FIELD_COMMANDS:
        return _run_field_command(args)
    days = data.parse_days(args.days)
    arguments = {"days": f"{days[0].isoformat()}:{days[-1].isoformat()}"}
    if args.command == "schema":
        result = checks.check_schema(args.archive_root, days)
        _emit(args.out, _envelope("C1", arguments, result))
        return 0
    if args.command in ("fees", "clock"):
        cols = _columns(args)
        markets, markets_sha = data.read_markets(args.markets)
        arguments.update(
            {"markets_sha256": markets_sha, "maker_fee_column": cols.maker_fee, "taker_fee_column": cols.taker_fee}
        )
        arguments["clock_column"] = cols.clock
        if args.command == "fees":
            _emit(
                args.out, _envelope("C2 and C3", arguments, checks.check_fees(args.archive_root, days, markets, cols))
            )
        else:
            _emit(
                args.out, _envelope("C4 and C6", arguments, checks.check_clock(args.archive_root, days, markets, cols))
            )
        return 0
    if args.command == "copy":
        result = checks.check_copy(args.archive_root, args.listing, days)
        arguments["listing_file"] = args.listing.name
        _emit(args.out, _envelope("C9", arguments, result))
        return 0 if result["ok"] else 1
    if args.command == "spread":
        span_first = data.parse_day(args.span_first)
        excluded_months = parse_excluded_months(args.excluded_months)
        path, digest = spread.run_spread(
            args.fold_root,
            args.manifest,
            args.markets,
            args.out,
            manifest_sha256=args.manifest_sha256,
            span_first=span_first,
            days=days,
            excluded_months=excluded_months,
        )
        sys.stdout.write(f"{path}\t{digest}\n")
        return 0
    raise DataError(f"unknown command {args.command}")


def main(argv: Sequence[str] | None = None) -> int:
    try:
        return run(argv)
    except DataError as exc:
        sys.stderr.write(f"horizon-zf1: {exc}\n")
        return 2
    except (ValueError, OverflowError, pa.ArrowException) as exc:
        # never `str(exc)`: an Arrow or value error can carry a value of the data
        sys.stderr.write(f"horizon-zf1: {type(exc).__name__}\n")
        return 2
    except Exception as exc:
        # the last net, for every command: an error of any other class (a KeyError holds the key it missed, which in
        # account-keyed code is an account id) is reported by its class name only
        sys.stderr.write(f"horizon-zf1: {type(exc).__name__}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
