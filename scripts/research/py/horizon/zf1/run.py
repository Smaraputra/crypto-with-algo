"""Command line of horizon-zf1: stage A (checks, spread record) and stage B (density record, share table).

Subcommands of stage A: `schema` (C1), `foldmarkets` (C1, the fold manifest and markets.json), `fees` (C2 and C3's
descriptive figures), `clock` (C4 and C6), `types` (the trigger of C3), `clocknull` (the population part of C4),
`accounts` (C7), `copy` (C9), `spread` (C11).
`foldmarkets` takes `--manifest`, `--manifest-sha256`, `--markets`, `--markets-sha256` and `--out`, all required. It has
no `--days` and no `--archive-root`: it reads no day file, and it exits 0 whatever its `fold_and_markets_clean` reads
(the research lead reads the flag).
`spread` requires `--excluded-months`: the text `NONE` for no month, otherwise `YYYY-MM` months separated by commas
(the months of checks C4 and C7). An empty item, a repeated month, `NONE` mixed with months or a malformed month is a
DataError (exit code 2), and a missing option is argparse's usage error (exit code 2).
Each writes its JSON record to `--out` and prints one line, the path and the sha256 of what it wrote, separated by a
tab, and nothing else. Errors go to stderr with exit code 2. `copy` exits 1 after writing its record when the copy
differs from the listing. No subcommand reads a price from the archive (`spread` reads the fold).

`types`, `clocknull` and `accounts` need the sets file (`--sets`), the first judged Monday (`--span-first`) and the
declared unit of the event clock (`--clock-column` and `--clock-unit`, both read by the lead from the `clock` record).
Their records hold the three in `arguments`, with the sha256 of the sets file.

The fee and clock column names are allow-listed (`maker_fee`, `taker_fee`, `transaction_time` or `timestamp`): any other
name, an account or id column among them, is refused with exit code 2 before a file is opened. A message never holds a
data value: an Arrow, value or overflow error is reported by its class name only, and so is any other error that is not
one of this package's own (a `DataError` text is built to hold no value). Account ids stay in memory.

STAGE B (Part A2), two subcommands whose envelope says `"stage": "B"`.
- `density` (check C5 and rule 2 item 6): the density record of every market-week of the perp markets (the counts of
  the return-free tally, clause (a) coverage, clause (b) a measured spread, per leg the usable cells and the weight
  `W`), with check C5's row counts by market type and clause (a) for the other markets. It makes two passes over the
  study's day files, scope `"perp"` and then scope `"other"`, one after the other, after a separate pass over the 15
  launch days of row C5 that counts the fee keys by day (`checks.FeeDayCheck`, written as `c5.fee_rows_by_day`). There
  is no `--d-p-us`: the premium holds are `lock.D_P_RULE6_US` restricted to the taker `P` keys of `--sets` (rule 6 of
  lock draft 25), a key with no hold stops the command before any archive file is opened, and the record states the
  map (`d_p_by_fee`). There is no `--days`: the day list is
  `skeleton.study_days(--span-first)`, so the `W` of the record and the `W` of the run are bit-equal. Every argument is
  required, the fee columns included (a frozen record never takes a default). A DataError of the second pass is written
  into the record (`"stopped": true`), a DataError of the first stops the command, as every stop does. The envelope
  holds a `run` block beside `result`: the wall seconds of each pass, the two `ru_maxrss` readings with their unit, the
  platform and the files read by each pass.
- `share` (check C8): the share table from a density record (`--density-record` with its sha256) and a JSON file of the
  perp markets that the lead names `NON_CRYPTO` (`--non-crypto`, `{}` allowed).
Both print `path<TAB>sha256` of what they wrote and nothing else.

STAGE C (Part C), one subcommand whose envelope says `"stage": "C"`: `pattern` (rule 11), the dry run on the real print
pattern with synthetic prices (`run_pattern.command`). It reads the real density record, takes every bracket and every
seed from `lock`, writes `horizon_zf1_dryrun.json` (`--amendment 0 --repeat 0`), `horizon_zf1_dryrun_r<n>.json`
(`--repeat n`) or `horizon_zf1_dryrun_a<n>.json` (`--amendment n`) into `--out`, a folder, never over an existing file
and never under a name that exists in the folder `--records`, and prints `path<TAB>sha256` and nothing else. The
envelope holds a `run` block beside `result`.

THE SPREAD RECORD IS READ ONCE AND RELEASED (the text's paragraph after the C11 row: "No step before the run holds
both"). `read_spread_minutes` reads the file's bytes once, hashes those bytes against the given sha256, parses the same
bytes, and keeps from each market-week only its market id, its week, its count of minutes, whether it is a judged week
and whether its spread is null. A judged market-week with a spread becomes `{(market id, week): minutes}`, and nothing
else. The parsed record and the bytes are deleted before the first pass starts, so no value of a spread, no `S_ref`,
no `SHARE` and no count derived from them (`market_weeks_at_floor_*`, `market_weeks_at_cap_*`, `S_ref_market_weeks`)
is in memory while a pass reads the fee class and the print pattern, and none reaches `density.py`.

Run: python -m horizon.zf1.run fees --archive-root ARCHIVE --markets markets.json --days 2025-01-17:2025-01-31 --out OUT
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import resource
import sys
import time
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa

from horizon.zf1 import accumulate, checks, data, density, fields, lock, run_pattern, skeleton, spread
from horizon.zf1.data import DataError

STUDY = "horizon-zf1"
STAGE = "A"
STAGE_B = "B"
STAGE_C = "C"
DRYRUN_CHECK = "rule 11"
FIELD_COMMANDS = {"types": "C3", "clocknull": "C4", "accounts": "C7"}
DENSITY_CHECK = "C5 and rule 2 item 6"
SHARE_CHECK = "C8"


def _envelope(check: str, arguments: dict[str, Any], result: dict[str, Any], *, stage: str = STAGE) -> dict[str, Any]:
    return {"study": STUDY, "stage": stage, "check": check, "arguments": arguments, "result": result}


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
    fm = subs.add_parser("foldmarkets", help="C1: the fold manifest and markets.json")
    fm.add_argument("--manifest", required=True, type=Path)
    fm.add_argument("--manifest-sha256", required=True)
    fm.add_argument("--markets", required=True, type=Path)
    fm.add_argument("--markets-sha256", required=True)
    fm.add_argument("--out", required=True, type=Path)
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
    _add_stage_b(subs)
    _add_stage_c(subs)
    return parser


def _add_stage_b(subs: Any) -> None:
    """The two subcommands of Part A2. Every argument is required and none has a default: a frozen record always says
    which values produced it. `density` has no `--days`, its day list is `skeleton.study_days(--span-first)`."""
    dense = subs.add_parser("density", help="C5 and rule 2 item 6: the density record")
    dense.add_argument("--archive-root", required=True, type=Path)
    dense.add_argument("--markets", required=True, type=Path)
    dense.add_argument("--sets", required=True, type=Path, help="the sets file: fee values of the classes P, PLUS, ADV")
    dense.add_argument("--span-first", required=True, help="the first judged Monday (ISO date)")
    dense.add_argument("--clock-column", required=True)
    dense.add_argument("--clock-unit", required=True, help="the unit of the event clock column, us or ms")
    dense.add_argument("--maker-fee-column", required=True)
    dense.add_argument("--taker-fee-column", required=True)
    dense.add_argument("--event-rule", required=True, choices=lock.EVENT_RULES)
    dense.add_argument("--d-z-us", required=True, type=int, help="the hold of class Z in microseconds")
    dense.add_argument(
        "--excluded-months",
        required=True,
        help="NONE, or the months of checks C4 and C7 as YYYY-MM separated by commas (rule 2 item 2)",
    )
    dense.add_argument("--spread-record", required=True, type=Path)
    dense.add_argument("--spread-record-sha256", required=True)
    dense.add_argument("--out", required=True, type=Path)
    share = subs.add_parser("share", help="C8: the share table from a density record")
    share.add_argument("--density-record", required=True, type=Path)
    share.add_argument("--density-record-sha256", required=True)
    share.add_argument(
        "--non-crypto",
        required=True,
        type=Path,
        help="a JSON file mapping market id strings to symbols, the perps that NON_CRYPTO names ({} for none)",
    )
    share.add_argument("--out", required=True, type=Path)


def _add_stage_c(subs: Any) -> None:
    """The subcommand of Part C, the dry run of rule 11. Every argument is required and none has a default. Its seeds,
    its settings and every bracket come from `lock`, never from the command line."""
    pattern = subs.add_parser("pattern", help="rule 11: the dry run on the real print pattern")
    pattern.add_argument("--archive-root", required=True, type=Path)
    pattern.add_argument("--markets", required=True, type=Path)
    pattern.add_argument("--density-record", required=True, type=Path)
    pattern.add_argument("--density-record-sha256", required=True)
    pattern.add_argument("--out", required=True, type=Path, help="the folder the record is written into")
    pattern.add_argument("--workers", required=True, type=int, choices=range(1, 7), metavar="1-6")
    pattern.add_argument(
        "--amendment",
        required=True,
        type=int,
        help="0 for the first dry run and its repeats before the signature, n for the repeat of the n-th amendment",
    )
    pattern.add_argument(
        "--repeat",
        required=True,
        type=int,
        help="0 for the first dry run, n for the n-th repeat before the signature (rule 11 item 8)",
    )
    pattern.add_argument(
        "--records",
        required=True,
        type=Path,
        help="the folder of the committed records, which must hold no file of the record's name",
    )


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


# ---------------------------------------------------------------- stage B: the density record and the share table


def _load_json(raw: bytes, name: str, what: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DataError(f"{what} is not valid JSON: {name}") from None


def _plain_int(value: object) -> bool:
    """An int that is not a bool (JSON `true` and `500.0` are not counts)."""
    return type(value) is int


def read_spread_minutes(
    path: Path | str,
    sha256: str,
    *,
    markets_sha256: str,
    perp_ids: Collection[int],
    span_first: dt.date,
    excluded_months: Sequence[str],
    last_judged_sunday: dt.date,
) -> dict[tuple[int, int], int]:
    """The measured spreads of a spread record as `{(market id, week): minutes}`, week being the day number of the
    Monday, for the rows that are judged weeks and have a spread. The only reader of the spread record of Part A2.

    The bytes of the file are read once, hashed against `sha256` and parsed. A DataError that names the field refuses:
    a sha256 that differs, a top-level `markets_sha256`, `arguments.span_first`, `arguments.excluded_months` (compared
    as sorted lists), `arguments.last_judged_sunday` or `arguments.spread_min_minutes` that differs from the argument
    (the last, from `lock.SPREAD_MIN_MINUTES`), a `(market_id, week_start)` pair that occurs twice, a `market_id` that
    is not a perp of the markets file, a `minutes` that is not an int (a bool is not) and an `S_kv` that is null with
    `minutes` at least `lock.SPREAD_MIN_MINUTES` or not null with fewer.

    From each row it takes only `market_id`, `week_start`, `minutes`, `judged_week` and whether `S_kv` is null. The
    bytes and the parsed record are deleted before the function returns, so nothing of a spread is alive when the first
    pass starts."""
    resolved = data.resolve_metadata_file(path, "spread record")
    raw = resolved.read_bytes()
    if data.sha256_bytes(raw) != sha256.strip().lower():
        raise DataError("spread record: the sha256 differs from the given sha256")
    record = _load_json(raw, resolved.name, "spread record")
    del raw
    if not (
        isinstance(record, dict)
        and isinstance(record.get("arguments"), dict)
        and isinstance(record.get("market_weeks"), list)
    ):
        raise DataError("spread record: arguments or market_weeks is missing")
    arguments = record["arguments"]
    if record.get("markets_sha256") != markets_sha256:
        raise DataError("spread record: markets_sha256 differs from the markets file")
    if arguments.get("span_first") != span_first.isoformat():
        raise DataError("spread record: arguments.span_first differs from --span-first")
    months = arguments.get("excluded_months")
    if not (isinstance(months, list) and all(isinstance(m, str) for m in months)) or sorted(months) != sorted(
        excluded_months
    ):
        raise DataError("spread record: arguments.excluded_months differs from --excluded-months")
    if arguments.get("last_judged_sunday") != last_judged_sunday.isoformat():
        raise DataError("spread record: arguments.last_judged_sunday differs from the last judged Sunday of the days")
    minimum = arguments.get("spread_min_minutes")
    if not _plain_int(minimum) or minimum != lock.SPREAD_MIN_MINUTES:
        raise DataError("spread record: arguments.spread_min_minutes differs from the lock")
    perp = frozenset(perp_ids)
    seen: set[tuple[int, int]] = set()
    kept: dict[tuple[int, int], int] = {}
    row: Any = None
    for row in record["market_weeks"]:
        if not isinstance(row, dict):
            raise DataError("spread record: a market_weeks row is not an object")
        try:
            market, week_start, minutes, judged = (
                row["market_id"],
                row["week_start"],
                row["minutes"],
                row["judged_week"],
            )
            measured = row["S_kv"] is not None
        except KeyError:
            raise DataError("spread record: a market_weeks row misses a field the reader needs") from None
        if not _plain_int(market) or market not in perp:
            raise DataError("spread record: a market_id is not a perp market of the markets file")
        if not _plain_int(minutes):
            raise DataError("spread record: a minutes value is not an int")
        if not isinstance(judged, bool):
            raise DataError("spread record: a judged_week value is not a bool")
        try:
            week = fields.day_number(dt.date.fromisoformat(week_start))
        except (TypeError, ValueError):
            raise DataError("spread record: a week_start is not an ISO date") from None
        if (market, week) in seen:
            raise DataError("spread record: a (market_id, week_start) pair occurs twice")
        seen.add((market, week))
        if measured != (minutes >= lock.SPREAD_MIN_MINUTES):
            raise DataError("spread record: S_kv is null with enough minutes or not null with too few")
        if judged and measured:
            kept[(market, week)] = minutes
    del record, arguments, row
    return kept


def package_digest() -> str:
    """The sha256 of the `horizon/zf1/*.py` files built as the text's header builds `lock_digest()`: for each file in
    name order, its name in UTF-8, a NUL byte, its bytes and a NUL byte. For information in the density record: filling
    the brackets changes `lock.py` after the record is frozen."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py"), key=lambda p: p.name):
        digest.update(path.name.encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _max_rss() -> int:
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def _rss_unit() -> str:
    # `ru_maxrss` is in bytes on macOS and in KiB on Linux
    return "bytes" if sys.platform == "darwin" else "KiB"


def _pass_block(started: float, files_read: int | None) -> dict[str, Any]:
    """The `run` entry of one pass: wall seconds since `started`, the process-wide `ru_maxrss` now, the files read."""
    return {"wall_seconds": time.perf_counter() - started, "max_rss": _max_rss(), "files_read": files_read}


def hold_map(sets: fields.FeeSets) -> dict[str, int]:
    """Rule 6 of lock draft 25: the premium taker hold of each taker fee key of class `P` in `sets`, from
    `lock.D_P_RULE6_US` and no other source (there is no `--d-p-us`). A taker `P` key that rule 6 gives no hold is a
    DataError whose text names the key, raised before any archive file is opened."""
    holds: dict[str, int] = {}
    for key in sorted(sets.members["taker"].get("P", ())):
        if key not in lock.D_P_RULE6_US:
            raise DataError(f"the taker fee key {key} of class P has no hold in rule 6 of the lock, refused")
        holds[key] = int(lock.D_P_RULE6_US[key])
    return holds


def _run_density(args: argparse.Namespace) -> int:
    span_first = fields.parse_span_first(args.span_first)
    unit = fields.check_clock_unit(args.clock_unit)
    excluded = parse_excluded_months(args.excluded_months)
    columns = _columns(args)
    days = skeleton.study_days(span_first)
    markets, markets_sha = data.read_markets(args.markets)
    types = data.market_types(markets)
    symbols = data.market_symbols(markets)
    perp_ids = sorted(i for i, kind in types.items() if kind == data.PERP)
    setup = checks.field_setup(args.sets, span_first, unit)
    holds = hold_map(setup.sets)
    config = skeleton.SkeletonConfig(
        columns=columns,
        setup=setup,
        excluded_months=excluded,
        event_rule=args.event_rule,
        d_z_us=args.d_z_us,
        d_p_by_fee=skeleton.d_p_pairs(holds),
        extra_m_offsets_us=(),
        extra_t_offsets_us=(),
        account_index=None,
        market_scope="perp",
    )
    spread_sha = args.spread_record_sha256.strip().lower()
    spread_minutes = read_spread_minutes(
        args.spread_record,
        spread_sha,
        markets_sha256=markets_sha,
        perp_ids=perp_ids,
        span_first=span_first,
        excluded_months=excluded,
        last_judged_sunday=spread.last_judged_sunday(days[-1]),
    )
    # The launch counts of row C5 (lock draft 25): a separate pass over the 15 launch days, before the main walk. These
    # days do not enter the walk, the recount of rule 2 item 6 or rule 9 item 3, and the walk's day list is unchanged.
    launch = checks.check_fee_days(args.archive_root, checks.launch_days(), markets, setup.sets, columns)
    # CHOICE: the launch days are read when their files exist, and a range with no file is a record of `days_missing`
    # (`checks.check_fee_days`), never a stop of the command.
    fee_rows_by_day = {
        "days_read": launch["days_read"],
        "days_missing": launch["days_missing"],
        "flat_fee_keys": launch["flat_fee_keys"],
        "days": launch["days"],
    }
    started = time.perf_counter()
    first = accumulate.run_pass(args.archive_root, types, days, config)
    perp_run = _pass_block(started, first.skeleton_counts.files_read)
    if not first.complete:
        raise DataError("the perp pass did not cover the whole study, refused")
    # the second pass: a DataError is the record's business (check C5 reports it), any other error stops the command
    other: accumulate.Tally | DataError
    other_files: int | None = None
    started = time.perf_counter()
    try:
        second = accumulate.run_pass(args.archive_root, types, days, dataclasses.replace(config, market_scope="other"))
    except DataError as exc:
        other = exc
    else:
        if not second.complete:
            raise DataError("the other pass did not cover the whole study, refused")
        other, other_files = second.tally, second.skeleton_counts.files_read
    other_run = _pass_block(started, other_files)
    parameters = density.build_parameters(
        span_first=span_first,
        excluded_months=excluded,
        days=days,
        event_rule=args.event_rule,
        d_z_us=args.d_z_us,
        d_p_by_fee=holds,
        clock_column=columns.clock,
        clock_unit=unit,
        maker_fee_column=columns.maker_fee,
        taker_fee_column=columns.taker_fee,
        sets=setup.sets,
        sets_sha256=setup.sets_sha256,
        markets_sha256=markets_sha,
        spread_record_sha256=spread_sha,
        package_digest=package_digest(),
    )
    record = density.build_density(
        first.tally,
        spread_minutes,
        perp_symbols={i: symbols[i] for i in perp_ids},
        parameters=parameters,
        counts=first.skeleton_counts.as_dict(),
    )
    record["c5"] = density.c5_counts(first.skeleton_counts.as_dict(), other, types, fee_rows_by_day)
    arguments = {
        "archive_root": args.archive_root.name,
        "markets": args.markets.name,
        "sets": args.sets.name,
        "span_first": span_first.isoformat(),
        "clock_column": columns.clock,
        "clock_unit": unit,
        "maker_fee_column": columns.maker_fee,
        "taker_fee_column": columns.taker_fee,
        "event_rule": args.event_rule,
        "d_z_us": args.d_z_us,
        "d_p_by_fee": dict(holds),
        "excluded_months": args.excluded_months,
        "spread_record": args.spread_record.name,
        "spread_record_sha256": spread_sha,
        "out": args.out.name,
    }
    envelope = _envelope(DENSITY_CHECK, arguments, record, stage=STAGE_B)
    # CHOICE: the `run` block (platform, the unit of `max_rss`, and per pass the wall seconds, the process-wide peak
    # `ru_maxrss` read right after the pass, and the files read) sits beside `result`, not in it, so the record that
    # Part D2 compares has no timing or memory figure. `files_read` of the other pass is null when that pass stops.
    envelope["run"] = {
        "platform": sys.platform,
        "max_rss_unit": _rss_unit(),
        "passes": {"perp": perp_run, "other": other_run},
    }
    _emit(args.out, envelope)
    return 0


def _parse_non_crypto(content: Any) -> dict[int, str]:
    """The `--non-crypto` file: an object of decimal market id strings to symbol strings. A key that is not a decimal
    integer, a value that is not a non-empty string and two keys of one id are a DataError (no value in the text)."""
    # CHOICE: the non-crypto markets come from a JSON file whose keys are decimal id strings (JSON has no integer keys)
    # and whose sha256 the share envelope records, so the table says which file named them. `{}` names none.
    if not isinstance(content, dict):
        raise DataError("the non-crypto file must be a JSON object of market ids to symbols")
    out: dict[int, str] = {}
    for key, symbol in content.items():
        if not (isinstance(key, str) and key.isascii() and key.isdecimal()):
            raise DataError("the non-crypto file holds a key that is not a decimal market id")
        if not isinstance(symbol, str) or not symbol:
            raise DataError("the non-crypto file holds a symbol that is not a non-empty string")
        if int(key) in out:
            raise DataError("the non-crypto file names one market id twice")
        out[int(key)] = symbol
    return out


def _run_share(args: argparse.Namespace) -> int:
    density_path = data.resolve_metadata_file(args.density_record, "density record")
    raw = density_path.read_bytes()
    density_sha = data.sha256_bytes(raw)
    if density_sha != args.density_record_sha256.strip().lower():
        raise DataError("the density record's sha256 differs from --density-record-sha256")
    envelope = _load_json(raw, density_path.name, "density record")
    del raw
    if not (
        isinstance(envelope, dict)
        and envelope.get("study") == STUDY
        and envelope.get("stage") == STAGE_B
        and envelope.get("check") == DENSITY_CHECK
        and isinstance(envelope.get("result"), dict)
    ):
        raise DataError("the density record is not a stage B envelope of the check C5")
    non_crypto_path = data.resolve_metadata_file(args.non_crypto, "non-crypto file")
    non_crypto_raw = non_crypto_path.read_bytes()
    non_crypto_sha = data.sha256_bytes(non_crypto_raw)
    non_crypto = _parse_non_crypto(_load_json(non_crypto_raw, non_crypto_path.name, "non-crypto file"))
    # CHOICE: only the ValueError of the `non_crypto` check becomes a DataError whose text is the refusal's own, because
    # its two texts are built to hold no value (no id, no symbol, no count), so the command may print them. The check
    # runs here on the record's `perp_markets`, apart from `build_share_table`, which is called with no try: any other
    # ValueError of it (a bad market id or date of the record, an array cast) reaches `main`, which prints the class
    # name only, as for every error that is not a DataError.
    perp = {int(market): symbol for market, symbol in envelope["result"]["perp_markets"]}
    try:
        density.check_non_crypto(non_crypto, perp)
    except ValueError as exc:
        raise DataError(f"the share table is refused: {exc}") from None
    table = density.build_share_table(envelope["result"], non_crypto=non_crypto)
    arguments = {
        "density_record": density_path.name,
        "density_record_sha256": density_sha,
        "non_crypto": non_crypto_path.name,
        "non_crypto_sha256": non_crypto_sha,
        "out": args.out.name,
    }
    _emit(args.out, _envelope(SHARE_CHECK, arguments, table, stage=STAGE_B))
    return 0


def _run_pattern(args: argparse.Namespace) -> int:
    out_path, arguments, result, run_block = run_pattern.command(
        args,
        study=STUDY,
        package_digest=package_digest(),
        density_stage=STAGE_B,
        density_check=DENSITY_CHECK,
        rss_unit=_rss_unit(),
    )
    envelope = _envelope(DRYRUN_CHECK, arguments, result, stage=STAGE_C)
    envelope["run"] = run_block
    # The name was refused at the start if it existed. Checked again here, because the run takes hours and `_emit`
    # replaces a file (gate 188 finding 7).
    if out_path.exists():
        raise DataError("the dry run record exists already, a record is never overwritten")
    _emit(out_path, envelope)
    return 0


def _run_foldmarkets(args: argparse.Namespace) -> int:
    """C1, the fold manifest and markets.json. It reads no day file and exits 0 whatever the flag
    `fold_and_markets_clean` reads: the research lead reads it."""
    manifest_sha = args.manifest_sha256.strip().lower()
    markets_sha = args.markets_sha256.strip().lower()
    result = checks.check_fold_manifest_and_markets(args.manifest, manifest_sha, args.markets, markets_sha)
    # CHOICE: the two file names are written under `manifest_file` and `markets_file`, the keys that `spread.py` uses in
    # its record's arguments, as base names only. The brief leaves the two keys open.
    arguments = {
        "manifest_file": args.manifest.name,
        "manifest_sha256": manifest_sha,
        "markets_file": args.markets.name,
        "markets_sha256": markets_sha,
    }
    _emit(args.out, _envelope("C1", arguments, result))
    return 0


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in FIELD_COMMANDS:
        return _run_field_command(args)
    if args.command == "density":
        return _run_density(args)
    if args.command == "pattern":
        return _run_pattern(args)
    if args.command == "share":
        return _run_share(args)
    if args.command == "foldmarkets":
        return _run_foldmarkets(args)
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
