"""C1m pairs list: `pairs.csv` and the exchangeInfo copy turned into `c1m_pairs.json`. SANDBOX, exploration, no claim.

A pure, byte-deterministic function of two files, made before the C1m Stage 1 gate and hashed into its declaration.
It reads names, whole-number counts and dates of `pairs.csv`, and from the exchangeInfo copy only `symbol` and
`baseAsset`. It reads no price, return or rate, and it charges no ledger line. Build brief 30g and the C1m study brief
(draft 4, section "Pairs of perp and spot") govern.

    python -m sandbox.checks.c1m_pairs --pairs-csv FILE --exchange-info FILE --out FILE
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

RULE_TEXT = "names and dates only, see C1m brief draft 4, section Pairs of perp and spot"

# CHOICE: the exchangeInfo copy is identified by the first eight hex digits of its sha256, the prefix the C1m brief
# writes for the copy of 2026-10-07 (`d06adf13...2763f`) and the X1 classes file names as `exchangeInfoSha256`. A
# different file could carry other base assets and change the list, so any other hash is refused.
EXCHANGE_INFO_SHA256_PREFIX = "d06adf13"

PAIRS_HEADER = (
    "perp",
    "spotSymbol",
    "mapKind",
    "multiplier",
    "spot1hRows",
    "spot1dRows",
    "overlap1hBars",
    "overlap1dBars",
    "overlapFirstDate",
    "overlapLastDate",
)

REASON_NO_SPOT = "no spot symbol with a file before 2025"
REASON_NO_OVERLAP = "no overlapping daily bars"
REASON_BASE_MISMATCH = "base asset mismatch"
REASONS = (REASON_NO_SPOT, REASON_NO_OVERLAP, REASON_BASE_MISMATCH)

MAP_KINDS = ("same", "stripped", "none")
# The prefixes of `assetKey` in `scripts/research/universe-source.ts`, in its order, each with its multiplier.
_PREFIX_RULES = (("1000000", 1_000_000), ("1000", 1_000), ("1M", 1_000_000))
_SPOT_QUOTE = "USDT"
_HEX64 = re.compile(r"[0-9a-f]{64}")


class BadInput(ValueError):
    """An input the script refuses. The message names a row or a file, never a value read from the data."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_pairs_rows(data: bytes) -> list[dict[str, str]]:
    """The rows of `pairs.csv` as dicts of text. Refuses another header, a row of another width, a duplicate perp."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BadInput("pairs.csv is not UTF-8") from exc
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader)
    except StopIteration:
        raise BadInput("pairs.csv is empty") from None
    if tuple(header) != PAIRS_HEADER:
        raise BadInput("pairs.csv header is not the expected one")
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for line_no, fields in enumerate(reader, start=2):
        if len(fields) != len(PAIRS_HEADER):
            raise BadInput(f"pairs.csv line {line_no} has {len(fields)} fields, not {len(PAIRS_HEADER)}")
        row = dict(zip(PAIRS_HEADER, fields, strict=True))
        perp = row["perp"]
        if not perp:
            raise BadInput(f"pairs.csv line {line_no} has an empty perp")
        if perp in seen:
            raise BadInput(f"pairs.csv has a duplicate perp {perp}")
        seen.add(perp)
        rows.append(row)
    return rows


def read_exchange_entries(data: bytes) -> list[dict[str, Any]]:
    """The `symbols` list of the exchangeInfo copy, after the hash check. Only three keys are read from an entry."""
    digest = _sha256(data)
    if not digest.startswith(EXCHANGE_INFO_SHA256_PREFIX):
        raise BadInput(f"exchangeInfo sha256 does not start with {EXCHANGE_INFO_SHA256_PREFIX}")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BadInput("exchangeInfo is not UTF-8 JSON") from exc
    symbols = document.get("symbols") if isinstance(document, dict) else None
    if not isinstance(symbols, list):
        raise BadInput("exchangeInfo has no `symbols` list")
    entries: list[dict[str, Any]] = []
    for index, entry in enumerate(symbols):
        if not isinstance(entry, dict) or not isinstance(entry.get("symbol"), str) or not entry["symbol"]:
            raise BadInput(f"exchangeInfo symbols[{index}] has no `symbol`")
        entries.append({key: entry.get(key) for key in ("symbol", "baseAsset", "onboardDate") if key in entry})
    return entries


def _base_assets(exchange_entries: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Perp name to `baseAsset`, for entries that hold one. An entry without a base asset is absent from the copy."""
    bases: dict[str, str] = {}
    for index, entry in enumerate(exchange_entries):
        symbol = entry.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            raise BadInput(f"exchange entry {index} has no `symbol`")
        base = entry.get("baseAsset")
        if not isinstance(base, str) or not base:
            continue
        if symbol in bases:
            raise BadInput(f"exchangeInfo has the symbol {symbol} twice")
        bases[symbol] = base
    return bases


def _whole_number(text: str, perp: str, field: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise BadInput(f"row {perp}: {field} is not a whole number") from None


def _strip_prefix(perp: str, spot: str) -> tuple[str, int]:
    """The prefix and multiplier by which the perp name becomes the spot name, as `map_spot_symbol` finds them."""
    for prefix, multiplier in _PREFIX_RULES:
        if perp.startswith(prefix) and len(perp) > len(prefix) and perp[len(prefix) :] == spot:
            return prefix, multiplier
    raise BadInput(f"row {perp}: mapKind stripped but the perp name is no prefix plus {spot}")


def build_pairs(
    rows: Sequence[Mapping[str, str]],
    exchange_entries: Sequence[Mapping[str, Any]],
    *,
    exchange_info_sha256: str | None = None,
    pairs_csv_sha256: str | None = None,
) -> dict[str, Any]:
    """The document of `c1m_pairs.json`. A mechanical function of the rows and the entries, no judgment.

    `rows` hold the ten text fields of `pairs.csv` by header name. `exchange_entries` is the `symbols` list of the
    exchangeInfo copy. The two hashes are written as given.
    """
    # CHOICE: the two file hashes are keyword arguments with a default of None (written as null) so that the call
    # `build_pairs(rows, exchange_entries)` of the brief works. The command always passes both.
    for name, value in (("exchange_info_sha256", exchange_info_sha256), ("pairs_csv_sha256", pairs_csv_sha256)):
        if value is not None and not _HEX64.fullmatch(value):
            raise BadInput(f"{name} is not a lowercase sha256")
    bases = _base_assets(exchange_entries)
    pairs: list[dict[str, Any]] = []
    unpaired: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        perp = row["perp"]
        if not perp:
            raise BadInput("a row has an empty perp")
        if perp in seen:
            raise BadInput(f"duplicate perp {perp}")
        seen.add(perp)
        spot = row["spotSymbol"]
        kind = row["mapKind"]
        if kind not in MAP_KINDS:
            raise BadInput(f"row {perp}: mapKind is not one of same, stripped, none")
        if not spot or kind == "none":
            unpaired.append({"perp": perp, "reason": REASON_NO_SPOT})
            continue
        # CHOICE: the name and the multiplier of a row with a spot symbol are checked before the overlap rule, so a
        # file whose mapping columns disagree with its names is refused even when the row would end up unpaired.
        multiplier = _whole_number(row["multiplier"], perp, "multiplier")
        overlap_1d = _whole_number(row["overlap1dBars"], perp, "overlap1dBars")
        prefix = ""
        if kind == "same":
            if perp != spot:
                raise BadInput(f"row {perp}: mapKind same but the spot symbol is another name")
            if multiplier != 1:
                raise BadInput(f"row {perp}: mapKind same needs multiplier 1")
            expected = 1
        else:
            prefix, expected = _strip_prefix(perp, spot)
            if multiplier != expected:
                raise BadInput(f"row {perp}: multiplier does not equal the one of the prefix {prefix}")
        if overlap_1d == 0:
            unpaired.append({"perp": perp, "reason": REASON_NO_OVERLAP})
            continue
        base = bases.get(perp)
        if kind == "same":
            pairs.append({"perp": perp, "spot": spot, "multiplier": 1, "kind": "same", "nameOnly": base is None})
            continue
        if base is not None:
            if not spot.endswith(_SPOT_QUOTE) or len(spot) == len(_SPOT_QUOTE):
                raise BadInput(f"row {perp}: the spot symbol does not end in {_SPOT_QUOTE}")
            if base != prefix + spot[: -len(_SPOT_QUOTE)]:
                unpaired.append({"perp": perp, "reason": REASON_BASE_MISMATCH})
                continue
        pairs.append({"perp": perp, "spot": spot, "multiplier": expected, "kind": "prefix", "nameOnly": base is None})
    pairs.sort(key=lambda entry: entry["perp"])
    unpaired.sort(key=lambda entry: entry["perp"])
    by_reason = Counter(entry["reason"] for entry in unpaired)
    return {
        "rule": RULE_TEXT,
        "perpExchangeInfoSha256": exchange_info_sha256,
        "pairsCsvSha256": pairs_csv_sha256,
        "pairs": pairs,
        "unpaired": unpaired,
        "counts": {
            "pairs": len(pairs),
            "same": sum(1 for entry in pairs if entry["kind"] == "same"),
            "prefix": sum(1 for entry in pairs if entry["kind"] == "prefix"),
            "nameOnly": sum(1 for entry in pairs if entry["nameOnly"]),
            "unpaired": len(unpaired),
            # CHOICE: every fixed reason is listed, with 0 when none occurs, so the shape does not depend on the data.
            "unpairedByReason": {reason: by_reason.get(reason, 0) for reason in REASONS},
        },
    }


def document_bytes(document: Mapping[str, Any]) -> bytes:
    return (json.dumps(document, sort_keys=True, indent=1) + "\n").encode("utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.c1m_pairs")
    parser.add_argument("--pairs-csv", required=True, help="pairs.csv written by the Stage 0 data check")
    parser.add_argument("--exchange-info", required=True, help="the exchangeInfo copy of 2026-10-07")
    parser.add_argument("--out", required=True, help="the c1m_pairs.json to write, which must not exist")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = Path(args.out)
    try:
        if out.exists() or out.is_symlink():
            raise BadInput("the output file already exists")
        pairs_bytes = Path(args.pairs_csv).read_bytes()
        info_bytes = Path(args.exchange_info).read_bytes()
        rows = read_pairs_rows(pairs_bytes)
        entries = read_exchange_entries(info_bytes)
        document = build_pairs(
            rows, entries, exchange_info_sha256=_sha256(info_bytes), pairs_csv_sha256=_sha256(pairs_bytes)
        )
        data = document_bytes(document)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(out, 0o444)
    except BadInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    counts = document["counts"]
    lines = [f"{name} {counts[name]}" for name in ("pairs", "same", "prefix", "nameOnly", "unpaired")]
    lines += [f"unpaired, {reason}: {counts['unpairedByReason'][reason]}" for reason in REASONS]
    lines.append(f"{out} sha256 {_sha256(data)}")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
