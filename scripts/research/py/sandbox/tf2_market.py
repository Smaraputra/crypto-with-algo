"""The market loader and the five books of study TF2: Binance spot Bitcoin pairs of 2018 and 2019.

SANDBOX, exploration, no claim.

The words of the study brief (`tf2/TF2-taker-flow-spot-2018-2019-draft4.md`), of its errata and of build brief 65
(part B) govern. The loader reads the `spot-1d-btc` pull of 188 pairs, drops the rows that the study brief names, and
keeps the daily taker-buy volume beside `book.Panel`. `run_books` runs the unchanged rule of TF1
(`tf1-tbi-h7-u30`) with the unchanged engine of `book.py`, at zero funding. Nothing here computes a return: the caller
passes `R` and the last-bar flag in, so that the return-free step can pass zeros.

Day d is the daily bar that opens at 00:00 UTC of day d. No refusal holds a price or a volume.
"""

from __future__ import annotations

import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from sandbox import book, pulls, xs2_features
from sandbox.series import as_ms

DATASET = "spot-1d-btc"  # build brief 65, part A, point 1
# CHOICE: the name enters the reader's table here and not in `pulls.py` (erratum 4 of the study brief). The
# calibrations of X1, XS2 and C1m certify the bytes of that file, and their tests pin them. Without this line
# `pulls.open_pull` refuses the pull as an unknown dataset.
pulls._DATASET_KINDS[DATASET] = "klines"

# Build brief 65, part B: the 188 names of `tf2/pairs.txt`, ascending.
PAIRS: tuple[str, ...] = tuple(
    """
    ADABTC ADXBTC AEBTC AGIBTC AIONBTC ALGOBTC AMBBTC ANKRBTC APPCBTC ARDRBTC ARKBTC ARNBTC ARPABTC ASTBTC
    ATOMBTC BANDBTC BATBTC BCCBTC BCDBTC BCHABCBTC BCHBTC BCHSVBTC BCNBTC BCPTBTC BEAMBTC BLZBTC BNBBTC BNTBTC
    BQXBTC BRDBTC BTGBTC BTSBTC BTTBTC CDTBTC CELRBTC CHATBTC CHZBTC CLOAKBTC CMTBTC CNDBTC COCOSBTC COSBTC
    CTXCBTC CVCBTC DASHBTC DATABTC DCRBTC DENTBTC DGDBTC DLTBTC DNTBTC DOCKBTC DOGEBTC DUSKBTC EDOBTC ELFBTC
    ENGBTC ENJBTC EOSBTC ERDBTC ETCBTC ETHBTC EVXBTC FETBTC FTMBTC FTTBTC FUELBTC FUNBTC GASBTC GNTBTC GOBTC
    GRSBTC GTOBTC GVTBTC GXSBTC HBARBTC HCBTC HOTBTC HSRBTC ICNBTC ICXBTC INSBTC IOSTBTC IOTABTC IOTXBTC KAVABTC
    KEYBTC KMDBTC KNCBTC LENDBTC LINKBTC LOOMBTC LRCBTC LSKBTC LTCBTC LUNBTC MANABTC MATICBTC MCOBTC MDABTC
    MFTBTC MITHBTC MODBTC MTHBTC MTLBTC NANOBTC NASBTC NAVBTC NCASHBTC NEBLBTC NEOBTC NKNBTC NPXSBTC NULSBTC
    NXSBTC OAXBTC OMGBTC ONEBTC ONGBTC ONTBTC OSTBTC PERLBTC PHBBTC PHXBTC PIVXBTC POABTC POEBTC POLYBTC POWRBTC
    PPTBTC QKCBTC QLCBTC QSPBTC QTUMBTC RCNBTC RDNBTC RENBTC REPBTC REQBTC RLCBTC RPXBTC RVNBTC SALTBTC SCBTC
    SKYBTC SNGLSBTC SNMBTC SNTBTC STEEMBTC STORJBTC STORMBTC STRATBTC STXBTC SUBBTC SYSBTC TFUELBTC THETABTC
    TNBBTC TNTBTC TOMOBTC TRIGBTC TROYBTC TRXBTC VENBTC VETBTC VIABTC VIBBTC VIBEBTC VITEBTC WABIBTC WANBTC
    WAVESBTC WINBTC WINGSBTC WPRBTC WTCBTC XEMBTC XLMBTC XMRBTC XRPBTC XTZBTC XVGBTC XZCBTC YOYOBTC ZECBTC ZENBTC
    ZILBTC ZRXBTC
    """.split()
)

# Build brief 65, part B: the sha256 of `tf2/files.txt` (study brief, "What the archive lacks").
FILES_SHA256 = "b4afb2285953849b5a682662f735fc02dc2bef7bd89001d48e58592f16fce221"

# Build brief 65, part B: the last day of trading by the notices.
LAST_TRADE_DAY: Mapping[str, str] = {
    "VENBTC": "2018-07-23",
    "HSRBTC": "2018-08-08",
    "RPXBTC": "2018-08-14",
    "BCNBTC": "2018-10-12",
    "CHATBTC": "2018-10-12",
    "ICNBTC": "2018-10-12",
    "TRIGBTC": "2018-10-12",
    "BCCBTC": "2018-11-15",
    "CLOAKBTC": "2019-02-22",
    "MODBTC": "2019-02-22",
    "SALTBTC": "2019-02-22",
    "SUBBTC": "2019-02-22",
    "WINGSBTC": "2019-02-22",
    "BCHSVBTC": "2019-04-22",
    "PHXBTC": "2019-05-22",
    "BTTBTC": "2019-09-30",
    "DENTBTC": "2019-09-30",
    "NPXSBTC": "2019-09-30",
    "WINBTC": "2019-09-30",
    "BCHABCBTC": "2019-11-28",
}

# Build brief 65, part B: the late days that can stand as a row inside a pulled file.
LATE_ROWS: Mapping[str, str] = {
    "BCNBTC": "2018-10-19",
    "CHATBTC": "2018-10-19",
    "ICNBTC": "2018-10-19",
    "TRIGBTC": "2018-10-19",
    "BCCBTC": "2018-11-20",
}

# Build brief 65, part B, and erratum 1: both days of the irregular trading in SYS count as days without a bar.
REMOVED_DAYS: Mapping[str, tuple[str, ...]] = {"SYSBTC": ("2018-07-03", "2018-07-04")}

FIRST_JUDGED = "2018-01-01"  # build brief 65, part B
LAST_DAY = "2019-12-31"  # build brief 65, part B
LOOKBACKS = (1, 3, 7, 14, 30)  # study brief, "The rule, unchanged"
HOLD = 7  # study brief, "Hold"
UNIVERSE = 30  # study brief, "Universe"

_PRICE_COLUMNS = ("open", "high", "low", "close")
_VOLUME_COLUMNS = ("volume", "quoteVolume")
# What `pulls.load_bars` leaves out and only counts: rows without a finite price, and rows and files after 2024.
_LEFT_OUT_BY_THE_READER = ("dropped_rows", "after_end_rows", "sealed_rows", "sealed_files")


class LoaderError(ValueError):
    """A refusal of the loader. Its message names pairs and dates and holds no value of a row."""


def day_number(iso: str) -> int:
    """The number of a UTC day (days since 1970-01-01) of a `YYYY-MM-DD` string."""
    return int(np.datetime64(iso, "D").astype(np.int64))


def iso_day(number: int) -> str:
    """The `YYYY-MM-DD` string of a day number."""
    return str(np.datetime64(int(number), "D"))


@dataclass(frozen=True, eq=False)
class SpotMarket:
    """The panel, the taker-buy volume on it and what the loader dropped, by pair.

    `taker_buy` is float64 of the panel's shape, NaN where the panel has no bar. `off_midnight`, `late_rows` and
    `removed_days` hold the dates of the dropped rows, only for pairs that have any, and so does `unusable_rows` for the
    rows that are no bar by erratum 5. `differing_rows` counts the rows that differ between a monthly and a daily file.
    """

    panel: book.Panel
    taker_buy: np.ndarray
    off_midnight: Mapping[str, tuple[str, ...]]
    late_rows: Mapping[str, tuple[str, ...]]
    removed_days: Mapping[str, tuple[str, ...]]
    differing_rows: Mapping[str, int]
    unusable_rows: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def _refuse_a_day_twice(pair: str, days: np.ndarray) -> None:
    """Refuse, with pair and date, what `book.panel_from_frames` would refuse with the pair alone."""
    seen, counts = np.unique(days, return_counts=True)
    if (counts > 1).any():
        raise LoaderError(f"{pair} {iso_day(seen[counts > 1][0])}: two rows of one day")


def _unusable(frame: pd.DataFrame) -> np.ndarray:
    """True for a row that is no bar by erratum 5 of the study brief: it is not empty, and one of its four prices is
    zero, below zero or no number, or its volume or quote volume is below zero or no number.

    These are the rows that `book.panel_from_frames` refuses. It treats an empty row as no bar by itself.
    """
    prices = np.column_stack([frame[c].to_numpy(dtype=np.float64) for c in _PRICE_COLUMNS])
    volumes = np.column_stack([frame[c].to_numpy(dtype=np.float64) for c in _VOLUME_COLUMNS])
    empty = (volumes[:, 0] == 0.0) & (prices == prices[:, :1]).all(axis=1)
    bad_price = ~(np.isfinite(prices) & (prices > 0.0)).all(axis=1)
    bad_volume = ~(np.isfinite(volumes) & (volumes >= 0.0)).all(axis=1)
    return ~empty & (bad_price | bad_volume)


def market_from_frames(frames: Mapping[str, pd.DataFrame]) -> SpotMarket:
    """Build a `SpotMarket` from one daily frame per pair (the columns of `pulls.load_bars`).

    For each pair, in this order: drop a row that does not open at 00:00 UTC, drop the row of `LATE_ROWS`, drop the
    rows of `REMOVED_DAYS`. Any other row after `LAST_TRADE_DAY` of an ended pair is refused, and so are two rows of
    one day, also when such a row is no bar by erratum 5. Then drop the rows that are no bar by erratum 5. A pair of
    which the reader left out a row or a file is refused before all of this.
    """
    last_allowed = day_number(LAST_DAY)
    off_midnight: dict[str, tuple[str, ...]] = {}
    late_rows: dict[str, tuple[str, ...]] = {}
    removed_days: dict[str, tuple[str, ...]] = {}
    differing: dict[str, int] = {}
    unusable: dict[str, tuple[str, ...]] = {}
    kept: dict[str, pd.DataFrame] = {}
    for pair in sorted(frames):
        frame = frames[pair]
        # CHOICE: a row that the reader leaves out stops the loader, also one whose price is no number, which erratum 5
        # calls no bar. The reader gives only their number and not their dates, so such a row could not be listed.
        left_out = sum(int(frame.attrs.get(name, 0)) for name in _LEFT_OUT_BY_THE_READER)
        if left_out:
            raise LoaderError(f"{pair}: the reader left out {left_out} rows or files")
        times = as_ms(frame["openTime"], f"{pair} openTime")
        days = times // book.DAY_MS
        # CHOICE: refused before the drops, so that no drop can hide a row after the last day.
        if (days > last_allowed).any():
            late_day = iso_day(days[days > last_allowed].min())
            raise LoaderError(f"{pair} {late_day}: a row after the last day of the test")
        off = times % book.DAY_MS != 0
        late = ~off & (days == day_number(LATE_ROWS[pair])) if pair in LATE_ROWS else np.zeros(len(days), dtype=bool)
        removed = ~off & ~late & np.isin(days, [day_number(d) for d in REMOVED_DAYS.get(pair, ())])
        for mask, out in ((off, off_midnight), (late, late_rows), (removed, removed_days)):
            if mask.any():
                out[pair] = tuple(iso_day(d) for d in np.sort(days[mask]))
        keep = ~(off | late | removed)
        if pair in LAST_TRADE_DAY:
            beyond = keep & (days > day_number(LAST_TRADE_DAY[pair]))
            if beyond.any():
                raise LoaderError(f"{pair} {iso_day(days[beyond].min())}: a row after the end of trading")
        differs = int(frame.attrs.get("conflicts", 0))
        if differs:
            differing[pair] = differs
        _refuse_a_day_twice(pair, days[keep])
        no_bar = keep.copy()
        no_bar[keep] = _unusable(frame.loc[keep])
        if no_bar.any():
            unusable[pair] = tuple(iso_day(d) for d in np.sort(days[no_bar]))
        kept[pair] = frame.loc[keep & ~no_bar].reset_index(drop=True)
    panel = book.panel_from_frames(kept)
    taker = np.full(panel.open.shape, np.nan, dtype=np.float64)
    first = int(panel.days[0])
    for j, pair in enumerate(panel.symbols):
        frame = kept[pair]
        rows = (as_ms(frame["openTime"], f"{pair} openTime") - first) // book.DAY_MS
        taker[rows, j] = frame[xs2_features.TAKER_COLUMN].to_numpy(dtype=np.float64)
    taker[~book.has_bar(panel)] = np.nan
    return SpotMarket(panel, taker, off_midnight, late_rows, removed_days, differing, unusable)


def load_market(pull: pulls.Pull) -> SpotMarket:
    """Load the `spot-1d-btc` pull, which must hold exactly `PAIRS`."""
    if pull.dataset != DATASET:
        raise LoaderError(f"the pull must be {DATASET}")
    absent = [p for p in PAIRS if p not in pull.files]
    extra = sorted(p for p in pull.files if p not in set(PAIRS))
    if absent or extra:
        raise LoaderError(f"the pull does not hold the pairs of the test: absent {absent}, not of the test {extra}")
    frames: dict[str, pd.DataFrame] = {}
    for pair in PAIRS:
        try:
            frames[pair] = pulls.load_bars(pull, pair)
        except (zipfile.BadZipFile, ValueError) as exc:
            # CHOICE: the reader's message may quote a field of the file, so only its class is kept.
            raise LoaderError(f"{pair}: a file could not be read ({type(exc).__name__})") from None
    return market_from_frames(frames)


@dataclass(frozen=True, eq=False)
class Books:
    """The five books by lookback, and what they were built from.

    `scores[L]` is the score restricted to the candidates (fresh and three stale scores), `cells[L]` the book on it,
    `stale[L]` its three stale books and `start[L]` the first day index of its series (the number of days when a book
    never invests).
    """

    rank: np.ndarray
    cost: np.ndarray
    scores: Mapping[int, np.ndarray]
    cells: Mapping[int, book.Book]
    stale: Mapping[int, tuple[book.Book, ...]]
    start: Mapping[int, int]


def carrier(length: int) -> book.Cell:
    """The book cell of a lookback (build brief 65, part B)."""
    return book.Cell("placebo", length, 0, "mom", HOLD, UNIVERSE, "q5", 0)


def run_books(market: SpotMarket, R: np.ndarray, last_bar: np.ndarray) -> Books:
    """Run the five books and their stale books on `R` and `last_bar`, at zero funding."""
    panel = market.panel
    rank = book.decision_ranks(panel)
    # No Bitcoin pair is in `r4.costs.COIN_SLIPPAGE_BPS`, so the tier of the rank alone decides the slippage.
    cost = book.cost_of_side(panel, rank)
    rate_open, rate_intraday = book.zero_funding(panel)
    flow = xs2_features.scores_from_flow(panel, market.taker_buy, signals=("tbi",), lookbacks=LOOKBACKS)
    judge_from = max(day_number(FIRST_JUDGED) - int(panel.days[0]) // book.DAY_MS, 0)
    scores: dict[int, np.ndarray] = {}
    cells: dict[int, book.Book] = {}
    stale: dict[int, tuple[book.Book, ...]] = {}
    start: dict[int, int] = {}
    for length in LOOKBACKS:
        cell = carrier(length)
        score = xs2_features.signal_matrix(flow, "tbi", length)
        cells[length], stale[length] = book.twin_books(
            panel, R, last_bar, score, rank, cost, rate_open, rate_intraday, cell=cell
        )
        scores[length] = book.restrict(score, book.stale_lags(cell))
        start[length] = book.build_series(cells[length], stale[length], judge_from=judge_from).start
    return Books(rank=rank, cost=cost, scores=scores, cells=cells, stale=stale, start=start)


def cost_per_coin(book_: book.Book, cost: np.ndarray) -> np.ndarray:
    """The cost by day and coin: `traded[d] * cost[d - 1]`, zero on the first day.

    `run_book` charges the trade at the open of d, and the sale at a last bar of d, at the rate read at the close of
    d - 1, and returns the cost as a daily total only.
    """
    out = np.zeros_like(book_.traded)
    out[1:] = book_.traded[1:] * cost[:-1]
    return out


def invested_tranches(books: Books, panel: book.Panel) -> dict[int, np.ndarray]:
    """For each lookback, how many of the seven tranches hold anything on each day (int64, shape (T,)).

    A tranche decides at the close of day t, buys at the open of t + 1 the coins that have a bar then, and holds them
    until its next rebuild. A coin leaves at the close of its last bar, so it is held on day d only if it has a bar on
    every day from the fill to d.
    """
    bar = book.has_bar(panel)
    t_len = bar.shape[0]
    out: dict[int, np.ndarray] = {}
    for length, score in books.scores.items():
        target = book.target_weights(score, books.rank, bar, U=UNIVERSE, weights="q5")
        count = np.zeros(t_len, dtype=np.int64)
        for t in range(t_len - 1):
            f = t + 1
            bought = (target[t] != 0.0) & bar[f]
            if not bought.any():
                continue
            stretch = np.logical_and.accumulate(bar[f : f + HOLD][:, bought], axis=0)
            count[f : f + HOLD] += stretch.any(axis=1)
        out[length] = count
    return out
