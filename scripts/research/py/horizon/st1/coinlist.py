"""Step 1 coin list selector: names ten Binance USDT-M perpetuals from July 2026 quote volume.

WHAT IT DOES
Lists candidate USDT-M perpetual folder names from the public Binance archive, verifies and sums July 2026 daily
quote volume for each candidate, checks that the two anchors and top eight ranked candidates cover all 731 days of
the 2023-2024 design years, and prints a compact JSON selection record containing the ten names and file hashes.

WHAT IT MAY READ
Only the top-level klines directory listing (delimited by `/`), each candidate's July 2026 daily klines zip and its
checksum file, and HEAD checks on daily aggTrades zips across 2023 and 2024. No other month or stream is touched.

GUARDS
- Refuses immediately before any archive call unless `SIGNED_REGISTRATION_SHA256` is set and matches the argument.
- Follows no redirect. Accepts a listing page only when its bucket, prefix, delimiter, marker and truncation are as
  asked and it holds folder names only.
- Verifies every July zip against its `.CHECKSUM`, works on bytes, converts only field 0 (`open_time`) and field 7
  (`quote_volume`) of each row, and rejects duplicate, out-of-range, negative, or non-finite values.
- Never stores, logs, prints, or places in exception messages any price, volume, row, or rejected candidate name
  (only `AnchorAbort` may name the failing anchor).
- Holds every July zip in memory only and writes no file: the record goes to standard output, one line on an abort to
  standard error. The run's written request keeps both and allows one run.
"""

import argparse
import hashlib
import http.client
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol

STEP_VERSION = 1
BUCKET = "data.binance.vision"
# Set by a signed commit, the step refuses to run while None.
SIGNED_REGISTRATION_SHA256: str | None = "1f20ca54772a9b8fd1fd003bf71cf2f3f6dbad65d5fddca8371d418002c2c00f"
KLINES_PREFIX = "data/futures/um/monthly/klines/"
AGG_DAILY_PREFIX = "data/futures/um/daily/aggTrades/"
JULY = "2026-07"
JULY_DAYS = 31
JULY_FIRST_MS = 1782864000000  # 2026-07-01T00:00:00Z
DAY_MS = 86_400_000
ANCHORS = ("BTCUSDT", "ETHUSDT")
EXCLUDED = frozenset({"BTCDOMUSDT", "DEFIUSDT", "USDCUSDT"})
PICK = 8
MAX_BASE_CHARS = 20
RETRY_WAITS_S = (10, 30, 90)
SUM_DIGITS = 60  # above the 38 digits that 31 volumes of 24 whole and 12 decimal digits can need
KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"
)
DESIGN_FIRST_DAY = date(2023, 1, 1)
DESIGN_LAST_DAY = date(2024, 12, 31)  # 731 days

_S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
# Every element of a page of folder names. A file entry ("Contents") is not among them.
_PAGE_TAGS = frozenset(
    {"Name", "Prefix", "Marker", "NextMarker", "MaxKeys", "Delimiter", "IsTruncated", "CommonPrefixes"}
)
_CANDIDATE_RE = re.compile(r"[A-Z0-9]+USDT", re.ASCII)
_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_COMMIT_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
_OPEN_TIME_RE = re.compile(rb"[0-9]{1,16}")
_VOLUME_RE = re.compile(rb"[0-9]{1,24}(\.[0-9]{1,12})?")


class StepError(Exception):
    """Base error for aborted coin list selection."""


class NotSigned(StepError):
    """Registration hash is unset or does not match the signed module constant."""


class IntegrityAbort(StepError):
    """Archive content, checksum, or retry limit failed."""


class AnchorAbort(StepError):
    """An anchor symbol failed the July or design-year check."""


class TooFewSymbols(StepError):
    """Fewer than the required number of symbols passed all checks."""


class LongNameAbort(StepError):
    """A symbol that would be accepted has a base longer than MAX_BASE_CHARS."""


class RetriesExhausted(IntegrityAbort):
    """A request kept failing through every wait of RETRY_WAITS_S."""


class ArchiveError(Exception):
    """Transient or HTTP error from the archive transport."""


class BodyLost(ArchiveError):
    """The archive answered that the object exists, but the whole body did not arrive."""


class Archive(Protocol):
    """Minimal read-only archive interface for listing, fetching, and existence checks."""

    def list_page(self, marker: str | None) -> tuple[list[str], str | None]: ...

    def fetch(self, key: str) -> bytes | None: ...

    def exists(self, key: str) -> bool: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Leaves every redirect unread and unfollowed, so urllib raises HTTPError for it."""

    def _refuse(self, *args: Any, **kwargs: Any) -> None:
        return None

    http_error_301 = http_error_302 = http_error_303 = http_error_307 = http_error_308 = _refuse


class HttpArchive:
    """Binance public S3 archive client backed by urllib.request."""

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        listing_base: str = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision",
        object_base: str = "https://data.binance.vision",
        timeout_s: float = 60,
    ) -> None:
        self._opener = opener if opener is not None else urllib.request.build_opener(_NoRedirect).open
        self._listing_base = listing_base.rstrip("/")
        self._object_base = object_base.rstrip("/")
        self._timeout_s = timeout_s

    def _request(self, url: str, *, method: str, allow_not_found: bool) -> bytes | None:
        req = urllib.request.Request(url, headers={"User-Agent": "curl"}, method=method)
        try:
            resp = self._opener(req, timeout=self._timeout_s)
        except urllib.error.HTTPError as exc:
            if allow_not_found and exc.code == 404:
                return None
            raise ArchiveError(f"HTTP {exc.code}") from None
        except (http.client.HTTPException, OSError) as exc:
            raise ArchiveError(type(exc).__name__) from None
        try:
            status = getattr(resp, "status", 200)
            if allow_not_found and status == 404:
                return None
            if status != 200:
                raise (BodyLost if 200 < status < 300 else ArchiveError)(f"HTTP {status}")
            if method == "HEAD":
                return b""
            try:
                data: bytes = resp.read()
            except (http.client.HTTPException, OSError) as exc:
                raise BodyLost(type(exc).__name__) from None
            return data
        finally:
            with suppress(OSError):
                resp.close()

    def list_page(self, marker: str | None) -> tuple[list[str], str | None]:
        """Return one listing page's folder names under KLINES_PREFIX and the marker of the next page, if any.

        A page is accepted only when it answers exactly what was asked: any other shape is an ArchiveError.
        """
        url = f"{self._listing_base}?delimiter=/&prefix={KLINES_PREFIX}"
        if marker is not None:
            url += f"&marker={urllib.parse.quote(marker, safe='/')}"
        body = self._request(url, method="GET", allow_not_found=False)
        assert body is not None
        try:
            root = ET.fromstring(body)
        except (ET.ParseError, LookupError, ValueError) as exc:
            raise ArchiveError(type(exc).__name__) from None

        shape = [el.tag.removeprefix(_S3_NS) for el in root]
        if any(not el.tag.startswith(_S3_NS) for el in root.iter()) or any(
            len(el) != 0 for tag, el in zip(shape, root, strict=True) if tag != "CommonPrefixes"
        ):
            raise ArchiveError("unexpected listing page")

        def only(tag: str) -> str:
            if shape.count(tag) != 1:
                raise ArchiveError("unexpected listing page")
            return root[shape.index(tag)].text or ""

        truncated = only("IsTruncated")
        if (
            root.tag != f"{_S3_NS}ListBucketResult"
            or not set(shape) <= _PAGE_TAGS
            or only("Name") != BUCKET
            or only("Prefix") != KLINES_PREFIX
            or only("Delimiter") != "/"
            or only("Marker") != (marker or "")
            or truncated not in ("true", "false")
            or ("NextMarker" in shape) != (truncated == "true")
        ):
            raise ArchiveError("unexpected listing page")

        names: list[str] = []
        previous = marker or ""
        for group in root.findall(f"{_S3_NS}CommonPrefixes"):
            texts = [el.text or "" for el in group]
            if len(texts) != 1 or group[0].tag != f"{_S3_NS}Prefix" or len(group[0]) != 0:
                raise ArchiveError("unexpected listing page")
            name = texts[0].removeprefix(KLINES_PREFIX).removesuffix("/")
            if texts[0] != f"{KLINES_PREFIX}{name}/" or not name or "/" in name or texts[0] <= previous:
                raise ArchiveError("unexpected listing page")
            previous = texts[0]
            names.append(name)
        if not names:
            raise ArchiveError("unexpected listing page")
        if truncated == "false":
            return (names, None)
        if only("NextMarker") != previous:
            raise ArchiveError("unexpected listing page")
        return (names, previous)

    def fetch(self, key: str) -> bytes | None:
        """Fetch object bytes for key, or None on HTTP 404."""
        url = f"{self._object_base}/{key.lstrip('/')}"
        return self._request(url, method="GET", allow_not_found=True)

    def exists(self, key: str) -> bool:
        """Return True on HTTP 200 HEAD, False on HTTP 404."""
        url = f"{self._object_base}/{key.lstrip('/')}"
        return self._request(url, method="HEAD", allow_not_found=True) is not None


@dataclass(frozen=True)
class JulyResult:
    """Result of parsing a symbol's July 2026 daily klines zip."""

    status: Literal["ok", "partial"]
    quote_volume: Decimal | None


def is_candidate_name(name: str) -> bool:
    """Return True if name is an unexcluded USDT-M perpetual symbol."""
    return bool(_CANDIDATE_RE.fullmatch(name)) and name not in EXCLUDED


def parse_july_file(zip_bytes: bytes, symbol: str) -> JulyResult:
    """Validate a July 2026 daily klines zip and return its exact quote_volume sum when complete."""
    expected_member = f"{symbol}-1d-{JULY}.csv"
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            members = zf.namelist()
            raw = zf.read(expected_member) if members == [expected_member] else None
    except Exception:  # an archive that cannot be read, whatever zipfile raises for it
        raise IntegrityAbort("unexpected archive content") from None
    if raw is None:
        raise IntegrityAbort("unexpected archive content")

    lines = [line.removesuffix(b"\r") for line in raw.split(b"\n")]
    lines = [line for line in lines if line != b""]
    if not lines:
        raise IntegrityAbort("no header and no row")
    if lines[0][:1].isalpha():
        if lines[0] != KLINE_HEADER.encode("ascii"):
            raise IntegrityAbort("unexpected header")
        lines = lines[1:]

    if len(lines) > JULY_DAYS:
        raise IntegrityAbort("too many rows")

    seen_days: set[int] = set()
    volumes: list[Decimal] = []
    for line in lines:
        fields = line.split(b",")
        if len(fields) != 12:
            raise IntegrityAbort("unexpected field count")
        if _OPEN_TIME_RE.fullmatch(fields[0]) is None:
            raise IntegrityAbort("invalid open_time")
        open_time = int(fields[0])
        offset = open_time - JULY_FIRST_MS
        if offset < 0 or offset % DAY_MS != 0 or offset >= JULY_DAYS * DAY_MS:
            raise IntegrityAbort("open_time outside July 2026 midnights")
        day_idx = offset // DAY_MS
        if day_idx in seen_days:
            raise IntegrityAbort("duplicate open_time")
        seen_days.add(day_idx)
        if _VOLUME_RE.fullmatch(fields[7]) is None:
            raise IntegrityAbort("invalid quote_volume")
        volumes.append(Decimal(fields[7].decode("ascii")))

    if len(seen_days) < JULY_DAYS:
        return JulyResult(status="partial", quote_volume=None)
    with localcontext(prec=SUM_DIGITS):
        total = sum(volumes, Decimal(0))
    return JulyResult(status="ok", quote_volume=total)


def design_day_keys(symbol: str) -> list[str]:
    """Return all 731 daily aggTrades archive keys for symbol across 2023-2024."""
    days = (DESIGN_LAST_DAY - DESIGN_FIRST_DAY).days + 1
    return [
        f"{AGG_DAILY_PREFIX}{symbol}/{symbol}-aggTrades-{DESIGN_FIRST_DAY + timedelta(days=i)}.zip" for i in range(days)
    ]


def parse_checksum(text: bytes, file_name: str) -> str:
    """Parse a Binance `.CHECKSUM` file and return its digest as 64 lowercase hex characters."""
    try:
        decoded = text.decode("ascii")
    except UnicodeDecodeError:
        raise IntegrityAbort("bad checksum file") from None
    line = decoded.removesuffix("\n").removesuffix("\r")
    if "\n" in line or "\r" in line:
        raise IntegrityAbort("bad checksum file")
    parts = line.split()
    if len(parts) != 2:
        raise IntegrityAbort("bad checksum file")
    digest, name = parts[0].lower(), parts[1]
    if not _SHA256_RE.fullmatch(digest) or name != file_name:
        raise IntegrityAbort("bad checksum file")
    return digest


def with_retries[T](call: Callable[[], T], sleep: Callable[[float], None]) -> tuple[T, int]:
    """Run call with up to three retries on ArchiveError using RETRY_WAITS_S."""
    for attempt in range(len(RETRY_WAITS_S) + 1):
        try:
            return (call(), attempt)
        except ArchiveError:
            if attempt == len(RETRY_WAITS_S):
                raise RetriesExhausted("archive request failed") from None
            sleep(RETRY_WAITS_S[attempt])
    raise AssertionError("unreachable")


def list_candidates(archive: Archive, sleep: Callable[[float], None]) -> tuple[list[str], int]:
    """List every page once, keep candidate names only, and return them A to Z with the count of retries.

    A page that fails is asked again on its own. A page already accepted is never asked again.
    """
    names: set[str] = set()
    marker: str | None = None
    total_retries = 0
    while True:
        (page, following), retries = with_retries(lambda m=marker: archive.list_page(m), sleep)
        total_retries += retries
        names.update(name for name in page if is_candidate_name(name))
        if following is None:
            return (sorted(names), total_retries)
        marker = following


def fetch_july(
    archive: Archive,
    symbol: str,
    sleep: Callable[[float], None],
) -> tuple[JulyResult | None, str | None, int]:
    """Fetch and check a symbol's July 2026 zip and its checksum file.

    A zip answered "not found" is absent, unless an earlier request of this call found it. The zip and its checksum
    file count as one object with one budget of three retries: a request that fails, a checksum file that is missing or
    malformed, a digest mismatch, a zip that does not open, or an unexpected member, header, field count or row is
    tried again after each wait of RETRY_WAITS_S with a fresh download of both, and aborts the step when it still fails.
    """
    file_name = f"{symbol}-1d-{JULY}.zip"
    key = f"{KLINES_PREFIX}{symbol}/1d/{file_name}"
    seen = False
    for attempt in range(len(RETRY_WAITS_S) + 1):
        try:
            zip_bytes = archive.fetch(key)
            if zip_bytes is None:
                if seen:
                    raise IntegrityAbort("a July file disappeared during the run")
                return (None, None, attempt)
            seen = True
            csum_bytes = archive.fetch(key + ".CHECKSUM")
            if csum_bytes is None:
                raise IntegrityAbort("checksum file missing")
            digest = parse_checksum(csum_bytes, file_name)
            if hashlib.sha256(zip_bytes).hexdigest() != digest:
                raise IntegrityAbort("checksum mismatch")
            return (parse_july_file(zip_bytes, symbol), digest, attempt)
        except ArchiveError as exc:
            seen = seen or isinstance(exc, BodyLost)
            if attempt == len(RETRY_WAITS_S):
                raise RetriesExhausted("archive request failed") from None
        except IntegrityAbort:
            if attempt == len(RETRY_WAITS_S):
                raise
        sleep(RETRY_WAITS_S[attempt])
    raise AssertionError("unreachable")


def covers_design_years(
    archive: Archive,
    symbol: str,
    sleep: Callable[[float], None],
) -> tuple[bool, int]:
    """Check whether all 731 daily aggTrades zips exist for symbol."""
    total_retries = 0
    for key in design_day_keys(symbol):
        ok, retries = with_retries(lambda k=key: archive.exists(k), sleep)
        total_retries += retries
        if not ok:
            return (False, total_retries)
    return (True, total_retries)


def run_step(
    archive: Archive,
    *,
    registration_sha256: str,
    code_commit: str,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    """Execute the coin list selection step and return the selection record dict."""
    if SIGNED_REGISTRATION_SHA256 is None or SIGNED_REGISTRATION_SHA256 != registration_sha256:
        raise NotSigned("step registration is not signed")
    if _COMMIT_RE.fullmatch(code_commit) is None:
        raise NotSigned("the code commit is not a full commit id")

    module_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    started = clock()
    names, total_retries = list_candidates(archive, sleep)

    left_out_rule_3 = 0
    digests: dict[str, str] = {}
    ok_entries: dict[str, Decimal] = {}

    def read_july(name: str) -> None:
        nonlocal total_retries, left_out_rule_3
        result, digest, retries = fetch_july(archive, name, sleep)
        total_retries += retries
        if result is None:
            return
        assert digest is not None
        digests[name] = digest
        if result.status == "partial":
            left_out_rule_3 += 1
        else:
            assert result.quote_volume is not None
            ok_entries[name] = result.quote_volume

    # The anchors come first: a failing anchor ends the step before any other July file is asked for.
    for anchor in ANCHORS:
        if anchor not in names:
            raise AnchorAbort(f"anchor fails the July test: {anchor}")
    for anchor in ANCHORS:
        read_july(anchor)
        if anchor not in ok_entries:
            raise AnchorAbort(f"anchor fails the July test: {anchor}")
        covers, retries = covers_design_years(archive, anchor, sleep)
        total_retries += retries
        if not covers:
            raise AnchorAbort(f"anchor fails the design-year test: {anchor}")
    for name in names:
        if name not in ANCHORS:
            read_july(name)

    others = [(vol, name) for name, vol in ok_entries.items() if name not in ANCHORS]
    others.sort(key=lambda item: (item[0].copy_negate(), item[1]))

    accepted: list[str] = []
    skipped: list[str] = []
    for _vol, name in others:
        covers, retries = covers_design_years(archive, name, sleep)
        total_retries += retries
        if covers:
            if len(name.removesuffix("USDT")) > MAX_BASE_CHARS:
                raise LongNameAbort("a symbol that would be accepted has a base longer than the reducer allows")
            accepted.append(name)
            if len(accepted) == PICK:
                break
        else:
            skipped.append(name)

    if len(accepted) < PICK:
        raise TooFewSymbols("fewer than required symbols passed")

    ended = clock()
    symbols_sorted = sorted([*ANCHORS, *accepted])
    skipped_sorted = sorted(skipped)
    record_syms = sorted([*symbols_sorted, *skipped_sorted])

    return {
        "step_version": STEP_VERSION,
        "symbols": symbols_sorted,
        "skipped": skipped_sorted,
        "candidates": len(digests),
        "left_out_rule_3": left_out_rule_3,
        "universe_digest": hashlib.sha256(
            "".join(f"{name},{digests[name]}\n" for name in sorted(digests)).encode("ascii")
        ).hexdigest(),
        "files": [{"name": f"{sym}-1d-{JULY}.zip", "sha256": digests[sym]} for sym in record_syms],
        "requests": {
            "started": started.astimezone(UTC).isoformat(),
            "ended": ended.astimezone(UTC).isoformat(),
            "retries": total_retries,
        },
        "code": {
            "commit": code_commit,
            "module_sha256": module_sha256,
            "registration_sha256": registration_sha256,
        },
    }


def record_bytes(record: dict[str, Any]) -> bytes:
    """Serialize a selection record to canonical sorted ASCII JSON bytes."""
    return (json.dumps(record, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("ascii")


class _Parser(argparse.ArgumentParser):
    """Reports a bad command line without repeating what was typed."""

    def error(self, message: str) -> NoReturn:
        self.exit(64, "ABORTED: bad command line\n")


def main(argv: list[str] | None = None) -> int:
    """Run the step and print the record.

    Exit codes: 0 done, 1 the record could not be printed, 2 aborted, 3 not signed, 64 bad command line.
    """
    parser = _Parser(prog="coinlist")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_cmd = subparsers.add_parser("run")
    run_cmd.add_argument("--registration-sha256", required=True)
    run_cmd.add_argument("--code-commit", required=True)
    args = parser.parse_args(argv)

    try:
        record = run_step(
            HttpArchive(),
            registration_sha256=args.registration_sha256,
            code_commit=args.code_commit,
            clock=lambda: datetime.now(UTC),
            sleep=time.sleep,
        )
    except StepError as exc:
        print(f"ABORTED {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3 if isinstance(exc, NotSigned) else 2
    except Exception as exc:  # the type only: a traceback or message could quote archive content
        print(f"ABORTED unexpected {type(exc).__name__}", file=sys.stderr)
        return 2

    try:
        sys.stdout.write(record_bytes(record).decode("ascii"))
        sys.stdout.flush()
    except OSError as exc:
        print(f"ABORTED {type(exc).__name__}: the record could not be printed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
