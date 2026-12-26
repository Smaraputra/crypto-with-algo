"""Monthly Binance USDT-M funding rate zip reader for step A and idea 7.

WHAT IT DOES
Loads expected sha256 digests from a `<sha256>  <path>` list file (matched by file name at the end of the path)
and reads `<folder>/<SYMBOL>/<SYMBOL>-fundingRate-<YYYY-MM>.zip` for months 2023-01 through `last_month` into a
`FundingHistory`. Each zip must hold exactly one CSV with columns
`calc_time,funding_interval_hours,last_funding_rate`, with or without a header line.

GUARDS
- Only the exact month names in 2023-01..`last_month` are ever checked or opened. No directory listing or lookup
  of any other month is performed.
- Each zip file is read once into memory, hashed against `hashes`, and parsed strictly from those same bytes.
- Refuses missing months, symlinks, files missing from or disagreeing with `hashes`, zips with != 1 entry, times
  before their month or more than 1,000 ms after its end, non-rising times over the whole history, and rates in any
  form but two: a plain decimal such as `-0.00025`, and the short form in which the files print small rates, such as
  `1e-05` or `-2.5e-06` (one digit, perhaps a fraction, then an exponent of one or two digits).
"""

import csv
import hashlib
import io
import math
import re
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from horizon.st1.aggtrades import ReduceError, parse_source_name
from horizon.st1.searchsignals import FundingHistory

FIRST_YEAR = 2023
FIRST_MONTH = 1
LAST_ALLOWED_YEAR = 2024
LAST_ALLOWED_MONTH = 12
END_GRACE_MS = 1_000
EXPECTED_HEADER = ("calc_time", "funding_interval_hours", "last_funding_rate")

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_MONTH_RE = re.compile(r"(\d{4})-(0[1-9]|1[0-2])", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_HASH_LINE_RE = re.compile(r"([0-9a-f]{64})  (.+)", re.ASCII)
_DIGITS_RE = re.compile(r"[0-9]+", re.ASCII)
_DECIMAL_RATE_RE = re.compile(r"-?[0-9]+(?:\.[0-9]+)?", re.ASCII)
_SHORT_RATE_RE = re.compile(r"-?[0-9](?:\.[0-9]+)?[eE][+-]?[0-9]{1,2}", re.ASCII)


class FundingError(Exception):
    """Raised when a funding hash list or monthly funding zip is missing, corrupt, or refused."""


def _utc_ms(year: int, month: int, day: int = 1) -> int:
    delta = datetime(year, month, day, tzinfo=UTC) - _EPOCH_UTC
    return (delta.days * 86_400 + delta.seconds) * 1000


def _month_bounds_ms(year: int, month: int) -> tuple[int, int]:
    start_ms = _utc_ms(year, month, 1)
    if month == 12:
        end_ms = _utc_ms(year + 1, 1, 1)
    else:
        end_ms = _utc_ms(year, month + 1, 1)
    return start_ms, end_ms


def _parse_month(value: str, label: str) -> tuple[int, int]:
    if not isinstance(value, str):
        raise FundingError(f"{label}: expected YYYY-MM string, got {value!r}")
    match = _MONTH_RE.fullmatch(value)
    if match is None:
        raise FundingError(f"{label}: invalid YYYY-MM month {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if (year, month) < (FIRST_YEAR, FIRST_MONTH) or (year, month) > (LAST_ALLOWED_YEAR, LAST_ALLOWED_MONTH):
        raise FundingError(f"{label}: month {value!r} outside 2023-01..2024-12")
    return year, month


def _month_sequence(last_month: str) -> list[tuple[int, int]]:
    end_y, end_m = _parse_month(last_month, "last_month")
    months: list[tuple[int, int]] = []
    year, month = FIRST_YEAR, FIRST_MONTH
    while (year, month) <= (end_y, end_m):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def _validate_symbol(symbol: str) -> None:
    if not isinstance(symbol, str) or not symbol:
        raise FundingError(f"Invalid funding symbol {symbol!r}")
    try:
        parse_source_name(f"{symbol}-aggTrades-2023-01.zip")
    except ReduceError as exc:
        raise FundingError(f"Invalid funding symbol {symbol!r}") from exc


def load_funding_hashes(list_path: Path) -> dict[str, str]:
    """Read `<sha256>  <path>` lines from `list_path` into `{file_name: sha256}`."""
    path = Path(list_path)
    if path.is_symlink() or not path.is_file():
        raise FundingError(f"{path}: funding hash list is missing or not a regular file")
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FundingError(f"{path}: cannot read funding hash list: {exc}") from exc

    hashes: dict[str, str] = {}
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if raw_line == "":
            continue
        match = _HASH_LINE_RE.fullmatch(raw_line)
        if match is None:
            raise FundingError(f"{path}:{line_no}: malformed hash list line (expected '<sha256>  <path>')")
        sha_hex = match.group(1)
        listed_path = match.group(2)
        file_name = listed_path.rsplit("/", 1)[-1]
        if not file_name or file_name in (".", ".."):
            raise FundingError(f"{path}:{line_no}: invalid file name in path {listed_path!r}")
        if file_name in hashes:
            raise FundingError(f"{path}:{line_no}: duplicate hash entry for {file_name}")
        hashes[file_name] = sha_hex
    return hashes


def _parse_rate(raw_rate: str, file_name: str, row_no: int) -> float:
    if _DECIMAL_RATE_RE.fullmatch(raw_rate) is None and _SHORT_RATE_RE.fullmatch(raw_rate) is None:
        raise FundingError(
            f"{file_name}:{row_no}: funding rate is neither a plain decimal nor a short form such as 1e-05 "
            f"({raw_rate!r})"
        )
    value = float(raw_rate)
    if not math.isfinite(value):
        raise FundingError(f"{file_name}:{row_no}: non-finite funding rate ({raw_rate!r})")
    return value


def _parse_month_csv(
    csv_bytes: bytes,
    file_name: str,
    ym: str,
    month_start_ms: int,
    month_end_ms: int,
    prev_t: int | None,
) -> tuple[list[int], list[float], int]:
    try:
        text = csv_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FundingError(f"{file_name}: CSV entry is not valid UTF-8: {exc}") from exc

    reader = csv.reader(io.StringIO(text, newline=""))
    times: list[int] = []
    rates: list[float] = []
    last_t = prev_t
    saw_any_row = False
    max_t = month_end_ms + END_GRACE_MS

    for row_no, row in enumerate(reader, start=1):
        if not row:
            continue
        if len(row) != 3:
            raise FundingError(f"{file_name}:{row_no}: expected 3 CSV columns, got {len(row)}")
        c0, c1, c2 = (cell.strip() for cell in row)
        if not saw_any_row:
            saw_any_row = True
            if (c0, c1, c2) == EXPECTED_HEADER:
                continue
        if _DIGITS_RE.fullmatch(c0) is None:
            raise FundingError(f"{file_name}:{row_no}: invalid calc_time {c0!r}")
        t_ms = int(c0)
        if t_ms < month_start_ms or t_ms > max_t:
            raise FundingError(f"{file_name}:{row_no}: calc_time {t_ms} outside month {ym} [{month_start_ms}, {max_t}]")
        if last_t is not None and t_ms <= last_t:
            raise FundingError(f"{file_name}:{row_no}: calc_time does not rise ({t_ms} <= {last_t})")
        if _DIGITS_RE.fullmatch(c1) is None or int(c1) <= 0:
            raise FundingError(f"{file_name}:{row_no}: invalid funding_interval_hours {c1!r}")
        rate = _parse_rate(c2, file_name, row_no)
        times.append(t_ms)
        rates.append(rate)
        last_t = t_ms

    if not times or last_t is None:
        raise FundingError(f"{file_name}: month {ym} has no funding rows")
    return times, rates, last_t


def read_funding(
    folder: Path,
    symbol: str,
    last_month: str,
    hashes: Mapping[str, str],
) -> FundingHistory:
    """Read monthly funding rate zips for `symbol` from 2023-01 through `last_month`.

    Only the exact zip files for 2023-01..`last_month` are looked up or opened. Every file is read once,
    checked against `hashes` by file name, and parsed from those same bytes.
    """
    _validate_symbol(symbol)
    if not isinstance(hashes, Mapping):
        raise FundingError("hashes must be a mapping from file name to sha256 hex string")
    root = Path(folder)
    if not root.is_dir():
        raise FundingError(f"{root}: funding folder does not exist")
    months = _month_sequence(last_month)

    all_times: list[int] = []
    all_rates: list[float] = []
    prev_t: int | None = None

    for year, month in months:
        ym = f"{year:04d}-{month:02d}"
        zip_name = f"{symbol}-fundingRate-{ym}.zip"
        expected_sha = hashes.get(zip_name)
        if not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
            raise FundingError(f"{zip_name}: missing or invalid sha256 entry in hash list")

        zip_path = root / symbol / zip_name
        if zip_path.is_symlink() or not zip_path.is_file():
            raise FundingError(f"{zip_path}: missing funding zip for {symbol} {ym}")

        try:
            with zip_path.open("rb") as fh:
                raw_bytes = fh.read()
        except OSError as exc:
            raise FundingError(f"{zip_path}: cannot read funding zip: {exc}") from exc

        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != expected_sha:
            raise FundingError(f"{zip_path}: sha256 mismatch (expected {expected_sha}, got {actual_sha})")

        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
        except zipfile.BadZipFile as exc:
            raise FundingError(f"{zip_path}: invalid zip archive: {exc}") from exc

        with zf:
            infos = zf.infolist()
            if len(infos) != 1:
                raise FundingError(f"{zip_path}: expected exactly 1 zip entry, found {len(infos)}")
            info = infos[0]
            if info.is_dir():
                raise FundingError(f"{zip_path}: zip entry {info.filename!r} is a directory")
            try:
                csv_bytes = zf.read(info)
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise FundingError(f"{zip_path}: cannot extract {info.filename!r}: {exc}") from exc

        month_start_ms, month_end_ms = _month_bounds_ms(year, month)
        m_times, m_rates, prev_t = _parse_month_csv(
            csv_bytes,
            str(zip_path),
            ym,
            month_start_ms,
            month_end_ms,
            prev_t,
        )
        all_times.extend(m_times)
        all_rates.extend(m_rates)

    return FundingHistory(
        times_ms=np.array(all_times, dtype=np.int64),
        rates=np.array(all_rates, dtype=np.float64),
    )
