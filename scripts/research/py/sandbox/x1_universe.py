"""The point-in-time universe loader of study X1. SANDBOX, exploration, no claim.

It reads the `um-1d` and `um-funding` pulls through `sandbox.pulls`, which return nothing from 2025-01-01 onward, for
the symbols that a classes file includes. The classes file is produced separately by running the committed
`classifyFolder` of `scripts/research/universe-source.ts` on the folder names of the `um-1d` pull against the pinned
exchangeInfo copy. Nothing here ports that code, and nothing here prints a price.

The words of the study brief (`briefs/X1-cross-section.md`, draft 6, section "Data") and of build briefs 28a and
28a2 govern. The universe follows the spec's closed exclusion list (the `excluded` field of the classes file, set by
its producer from that list), never the classifier's `include`, which also drops coins for what happened to them later.

Per-coin counts of sealed files are never kept: they date a coin's delisting inside the sealed span. `UniverseData`
holds only totals of what the readers dropped, found twice or left out as sealed or past the end.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, book, pulls
from sandbox.bars import funding_settlement_hour

CONSTANTS_SOURCE = "scripts/research/universe-source.ts"
# The two names that the study brief removes by hand, on top of what the committed constants and classifier exclude.
HAND_EXCLUDED = ("BTCDOMUSDT", "DEFIUSDT")
BARS_DATASET = "um-1d"
FUNDING_DATASET = "um-funding"
# Manifest periods from this month on lie in the sealed span (`YYYY-MM` compares as a string).
SEALED_FROM_PERIOD = "2025-01"
# The ten signal coins (and BTC among them): `res` needs BTC and the cost rule prices these ten by name.
REQUIRED_COINS = tuple(sorted(book.COIN_SLIPPAGE_BPS))

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CLASSES_KEYS = ("exchangeInfoSha256", "constantsSource", "constantsSourceSha256", "folders")
_ENTRY_KEYS = ("include", "reason", "excluded")
# Reasons that the spec's closed exclusion list makes an exclusion (the classes of the exchange and the absent index
# tickers), and the reasons that can never be one. Any other reason may carry either value: a stable or gold base asset
# is excluded by `assetKey` and can sit under `unclassified-absent`.
MUST_EXCLUDE_REASONS = frozenset(
    {"exchange:tradfi", "exchange:premarket", "exchange:index", "exchange:stable-or-gold", "absent:index"}
)
MUST_EXCLUDE_PREFIX = "exchange:underlying-"
MUST_KEEP_REASONS = frozenset({"exchange:perpetual-coin-usdt", "absent:crypto"})

__all__ = [
    "BARS_DATASET",
    "CONSTANTS_SOURCE",
    "FUNDING_DATASET",
    "HAND_EXCLUDED",
    "REQUIRED_COINS",
    "ClassEntry",
    "Classes",
    "CoinInfo",
    "ReaderError",
    "UniverseData",
    "UniverseError",
    "included_symbols",
    "iso_day",
    "load_classes",
    "load_universe",
    "universe_from_frames",
]


class UniverseError(ValueError):
    """A refusal of this module. Its message names counts and required coins, never data, so a CLI may print it."""


class ReaderError(UniverseError):
    """A reader of a pull failed. The message holds the exception class and the pull's path and nothing else."""


def iso_day(ms: int) -> str:
    """`YYYY-MM-DD` of a UTC millisecond timestamp."""
    return datetime.fromtimestamp(int(ms) / 1000.0, UTC).strftime("%Y-%m-%d")


# 1. The classes file


@dataclass(frozen=True)
class ClassEntry:
    """The decision for one folder. `include` and `reason` are the classifier's, kept as evidence only.

    `excluded` is the spec's closed exclusion list applied by the producer of the file: the only field that decides.
    """

    include: bool
    reason: str
    excluded: bool


@dataclass(frozen=True, eq=False)
class Classes:
    """A validated classes file. `file_sha256` is the hash of the file's bytes."""

    file_sha256: str
    exchange_info_sha256: str
    constants_source: str
    constants_source_sha256: str
    folders: Mapping[str, ClassEntry]


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"classes file: duplicate key {key!r}")
        out[key] = value
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(f"classes file: {name} is not valid JSON")


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise ValueError(f"classes file: {what} must be 64 lowercase hex characters")
    return value


def load_classes(path: str | Path) -> Classes:
    """Read and validate a classes file.

    `{"exchangeInfoSha256": hex, "constantsSource": "scripts/research/universe-source.ts", "constantsSourceSha256":
    hex, "folders": {"<SYMBOL>": {"include": bool, "reason": str, "excluded": bool}}}`. Unknown keys, a non-hex hash,
    a duplicate or empty symbol and an `include` or `excluded` that is not a bool are refused. `excluded` must be true
    whenever the reason is one of the spec's exclusion classes and false whenever it is a plain crypto perpetual or an
    absent crypto ticker.
    """
    raw = Path(path).read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"classes file is not valid JSON ({type(exc).__name__})") from exc
    if not isinstance(data, dict):
        raise ValueError("classes file must be a JSON object")
    unknown = sorted(set(data) - set(_CLASSES_KEYS))
    missing = [k for k in _CLASSES_KEYS if k not in data]
    if unknown:
        raise ValueError(f"classes file: unknown keys {unknown}")
    if missing:
        raise ValueError(f"classes file: missing keys {missing}")
    exchange_info = _hex64(data["exchangeInfoSha256"], "exchangeInfoSha256")
    source_hash = _hex64(data["constantsSourceSha256"], "constantsSourceSha256")
    # CHOICE: the brief shows the constants source as a literal, so any other value is refused.
    if data["constantsSource"] != CONSTANTS_SOURCE:
        raise ValueError(f"classes file: constantsSource must be {CONSTANTS_SOURCE!r}")
    folders_raw = data["folders"]
    if not isinstance(folders_raw, dict) or len(folders_raw) == 0:
        raise ValueError("classes file: folders must be a non-empty object")
    folders: dict[str, ClassEntry] = {}
    for symbol, entry in folders_raw.items():
        if not isinstance(symbol, str) or symbol == "" or symbol != symbol.strip():
            raise ValueError("classes file: a folder name is empty or has surrounding whitespace")
        if not isinstance(entry, dict):
            raise ValueError(f"classes file: folder {symbol!r} must be an object")
        extra = sorted(set(entry) - set(_ENTRY_KEYS))
        absent = [k for k in _ENTRY_KEYS if k not in entry]
        if extra or absent:
            raise ValueError(f"classes file: folder {symbol!r} has unknown keys {extra} or lacks {absent}")
        include, reason, excluded = entry["include"], entry["reason"], entry["excluded"]
        if not isinstance(include, bool):
            raise ValueError(f"classes file: include of {symbol!r} must be a bool")
        if not isinstance(reason, str):
            raise ValueError(f"classes file: reason of {symbol!r} must be a string")
        if not isinstance(excluded, bool):
            raise ValueError(f"classes file: excluded of {symbol!r} must be a bool")
        if (reason in MUST_EXCLUDE_REASONS or reason.startswith(MUST_EXCLUDE_PREFIX)) and not excluded:
            raise ValueError(f"classes file: {symbol!r} has reason {reason!r} and must be excluded")
        if reason in MUST_KEEP_REASONS and excluded:
            raise ValueError(f"classes file: {symbol!r} has reason {reason!r} and must not be excluded")
        folders[symbol] = ClassEntry(include=include, reason=reason, excluded=excluded)
    return Classes(
        file_sha256=hashlib.sha256(raw).hexdigest(),
        exchange_info_sha256=exchange_info,
        constants_source=CONSTANTS_SOURCE,
        constants_source_sha256=source_hash,
        folders=folders,
    )


def included_symbols(classes: Classes) -> tuple[str, ...]:
    """The folders with `excluded` false, less the two names removed by hand, sorted.

    `include` is not read: it also drops `unclassified-absent` and the exchange contract-type, quote and shape
    classes, which the spec never excludes. Refused when BTCUSDT or any of the ten signal coins is missing.
    """
    kept = sorted(s for s, e in classes.folders.items() if not e.excluded and s not in HAND_EXCLUDED)
    absent = [s for s in REQUIRED_COINS if s not in set(kept)]
    if absent:
        raise UniverseError(f"the included symbols lack required coins {absent}")
    return tuple(kept)


# 2. The universe

BAR_TOTAL_KEYS = ("sealed_rows", "sealed_files", "after_end_rows")
FUNDING_TOTAL_KEYS = ("sealed_rows", "sealed_files", "after_end_rows")


@dataclass(frozen=True)
class CoinInfo:
    """Per symbol: the bar span and the counters of the readers that do not touch the sealed span. No price is kept.

    Per-coin counts of sealed files (and of sealed or after-end rows) are never kept: they date a coin's delisting
    inside the sealed span. Their totals live in `UniverseData.reader_totals`.
    """

    first_open_ms: int | None
    last_open_ms: int | None
    n_bars: int
    dropped_rows: int
    duplicate_rows: int
    conflicts: int
    has_funding_file: bool
    funding_dropped_rows: int
    funding_duplicate_rows: int


@dataclass(frozen=True, eq=False, repr=False)
class UniverseData:
    """The daily panel of the included symbols, their funding frames and the reader counters.

    `missing_bars` lists symbols that the classes file includes and the `um-1d` manifest lacks. `no_rows_count` counts
    symbols whose files hold no row inside exploration: they are left out of the panel and their names are dropped.
    `unclassified_sealed_only` counts manifest folders that the classes file never saw and whose files all lie in the
    sealed span: they are ignored. `reader_totals` holds the sums of the sealed and after-end counters of the readers.
    """

    panel: book.Panel
    funding: Mapping[str, pd.DataFrame]
    coins: Mapping[str, CoinInfo]
    missing_bars: tuple[str, ...]
    no_rows_count: int
    unclassified_sealed_only: int
    reader_totals: Mapping[str, int]
    classes_sha256: str
    exchange_info_sha256: str

    def summary(self) -> dict[str, Any]:
        """Counts, dates and hashes only."""
        with_bars = [s for s, c in self.coins.items() if c.n_bars > 0]
        return {
            "classesSha256": self.classes_sha256,
            "exchangeInfoSha256": self.exchange_info_sha256,
            "symbolsInPanel": len(self.panel.symbols),
            "symbolsWithBars": len(with_bars),
            "symbolsWithFundingFile": sum(1 for c in self.coins.values() if c.has_funding_file),
            "symbolsMissingBars": len(self.missing_bars),
            "symbolsNoRows": self.no_rows_count,
            "unclassifiedSealedOnly": self.unclassified_sealed_only,
            "days": int(len(self.panel.days)),
            "firstDay": iso_day(int(self.panel.days[0])),
            "lastDay": iso_day(int(self.panel.days[-1])),
        }

    def __repr__(self) -> str:
        return f"UniverseData({json.dumps(self.summary(), sort_keys=True)})"


def _count(frame: pd.DataFrame, name: str) -> int:
    return int(frame.attrs.get(name, 0))


def universe_from_frames(
    bars: Mapping[str, pd.DataFrame],
    funding: Mapping[str, pd.DataFrame],
    *,
    classes_sha256: str,
    exchange_info_sha256: str,
    missing_bars: Iterable[str] = (),
    unclassified_sealed_only: int = 0,
) -> UniverseData:
    """Build a `UniverseData` from one daily bar frame and one funding frame per symbol (the core of `load_universe`).

    The counters come from the frames' `attrs` as `sandbox.pulls` sets them (absent means 0). Refused: a bar on or
    after 2025-01-01, a funding settlement that rounds to the hour on or after it, a funding frame of a symbol with
    no bar frame.
    """
    unknown = sorted(set(funding) - set(bars))
    if unknown:
        raise UniverseError(f"{len(unknown)} funding frames belong to symbols with no bar frame")
    # CHOICE: a symbol whose files hold no row inside exploration is left out of the panel and only counted.
    no_rows_count = sum(1 for f in bars.values() if len(f) == 0)
    kept = {s: f for s, f in bars.items() if len(f) > 0}
    if not kept:
        raise UniverseError("no symbol has a bar inside exploration")
    panel = book.panel_from_frames(kept)
    if int(panel.days[-1]) >= EXPLORE_END_MS:
        raise UniverseError("a bar lies on or after the end of exploration (2025-01-01)")
    funding_kept: dict[str, pd.DataFrame] = {}
    for symbol, frame in funding.items():
        if len(frame) and funding_settlement_hour(int(frame["time"].max())) >= EXPLORE_END_MS:
            raise UniverseError("a funding settlement lies on or after the end of exploration (2025-01-01)")
        if symbol in kept:
            funding_kept[symbol] = frame

    # CHOICE: the totals run over every frame the readers returned, a symbol with no row inside exploration included.
    totals: dict[str, int] = {}
    for key in BAR_TOTAL_KEYS:
        totals[f"bars_{key}"] = sum(_count(f, key) for f in bars.values())
    for key in FUNDING_TOTAL_KEYS:
        totals[f"funding_{key}"] = sum(_count(f, key) for f in funding.values())

    bar = book.has_bar(panel)
    coins: dict[str, CoinInfo] = {}
    for j, symbol in enumerate(panel.symbols):
        idx = np.flatnonzero(bar[:, j])
        # CHOICE: first and last bar are read from the panel, where a flat zero-volume bar is missing.
        first = int(panel.days[idx[0]]) if len(idx) else None
        last = int(panel.days[idx[-1]]) if len(idx) else None
        frame = kept[symbol]
        fund = funding_kept.get(symbol)
        coins[symbol] = CoinInfo(
            first_open_ms=first,
            last_open_ms=last,
            n_bars=int(len(idx)),
            dropped_rows=_count(frame, "dropped_rows"),
            duplicate_rows=_count(frame, "duplicate_rows"),
            conflicts=_count(frame, "conflicts"),
            has_funding_file=fund is not None,
            funding_dropped_rows=0 if fund is None else _count(fund, "dropped_rows"),
            funding_duplicate_rows=0 if fund is None else _count(fund, "duplicate_rows"),
        )
    return UniverseData(
        panel=panel,
        funding=funding_kept,
        coins=coins,
        missing_bars=tuple(sorted(missing_bars)),
        no_rows_count=no_rows_count,
        unclassified_sealed_only=int(unclassified_sealed_only),
        reader_totals=MappingProxyType(totals),
        classes_sha256=classes_sha256,
        exchange_info_sha256=exchange_info_sha256,
    )


def _has_exploration_period(periods: Iterable[tuple[str, str]]) -> bool:
    """True when a manifest entry (period, key) names a period before 2025-01. Periods are `YYYY-MM` or `YYYY-MM-DD`."""
    return any(period[:7] < SEALED_FROM_PERIOD for period, _key in periods)


def _read(reader: Any, pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    try:
        return reader(pull, symbol)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ReaderError(f"{type(exc).__name__} {pull.directory}") from exc


def load_universe(bars_pull: pulls.Pull, funding_pull: pulls.Pull, classes: Classes) -> UniverseData:
    """Load the included symbols of the `um-1d` pull and, where the `um-funding` manifest has them, their funding.

    A symbol that the classes file includes and the bars manifest lacks goes into `missing_bars`. A folder of the
    bars manifest that the classes file never saw is refused (the message names the count, not the names) when its
    manifest has a period before 2025-01, and only counted (`unclassified_sealed_only`) and ignored when all its
    periods lie in the sealed span: no file is opened for that decision. The overlap of monthly and daily files is
    resolved by the reader, whose totals are kept. A failing reader raises `ReaderError`.
    """
    if bars_pull.dataset != BARS_DATASET:
        raise UniverseError(f"the bars pull must be {BARS_DATASET!r}, got {bars_pull.dataset!r}")
    if funding_pull.dataset != FUNDING_DATASET:
        raise UniverseError(f"the funding pull must be {FUNDING_DATASET!r}, got {funding_pull.dataset!r}")
    manifest = set(bars_pull.files)
    # CHOICE: a folder the classes file never saw has no decision, so it is refused and not excluded, but only when it
    # has a period before 2025-01 (a coin of the sealed span alone cannot enter exploration). The two names removed by
    # hand are exempt, because their decision is made by hand.
    unseen = [s for s in manifest if s not in classes.folders and s not in HAND_EXCLUDED]
    unclassified = [s for s in unseen if _has_exploration_period(bars_pull.files[s])]
    if unclassified:
        raise UniverseError(f"{len(unclassified)} um-1d folders are not in the classes file")
    sealed_only = len(unseen) - len(unclassified)
    symbols = included_symbols(classes)
    present = [s for s in symbols if s in manifest]
    missing = [s for s in symbols if s not in manifest]
    absent = [s for s in REQUIRED_COINS if s not in set(present)]
    if absent:
        raise UniverseError(f"the um-1d manifest lacks required coins {absent}")
    bars = {s: _read(pulls.load_bars, bars_pull, s) for s in present}
    funding = {s: _read(pulls.load_funding, funding_pull, s) for s in present if s in funding_pull.files}
    return universe_from_frames(
        bars,
        funding,
        classes_sha256=classes.file_sha256,
        exchange_info_sha256=classes.exchange_info_sha256,
        missing_bars=missing,
        unclassified_sealed_only=sealed_only,
    )
