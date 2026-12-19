"""The real price source of horizon-zf1 (Part D1b, lock draft 16: rule 2 items 4 and 5, rule 3 item 4, rule 9 item 3 and
rule 10 (a)). It is the `accumulate.PriceSource` of a run: `ArchivePrices(checked, archive_root, types)` called with a
day returns the `accumulate.FilePrices` of that day file.

This is the ONLY module of `horizon/zf1/` that reads `price` or `usdc_amount`, and it never reads `size`. No module of
the package imports it in Part D1b, and Part D2's `run_study.py` will be the only importer. It reads no file but the
day files of the archive, one per call, through `data.open_day_file`.

IMPORTS: of the package only `data`, `lock` and `accumulate`, and from outside only the standard library, numpy and
pyarrow (`pyarrow`, `pyarrow.compute` and `pyarrow.parquet`).

THE ARGUMENTS. `checked` is the `AnchorChecked` that `lock.check_anchor` returned (the exact class, a subclass is
refused with a `TypeError`): its `file_manifest` names every day file of the span with its size in bytes and its sha256.
`archive_root` is the one archive root that `check_anchor` hashed (the certified object does not carry it, so Part D2
passes it here and to `check_anchor` from one variable). `types` is the market id to market type mapping that Part D2
also gives `run_pass`, copied at construction.

ONE CALL, ONE DAY FILE. The day passes `data.check_date`. Its name must be in the manifest of the anchor and its path
must resolve through `data.resolve_day_file`, else a `DataError` names the file. The size of the file must equal the
manifest's bytes (a cheap guard that the file did not change since `check_anchor` hashed it): the sha256 is not
computed again. Six columns are read: `id`, `market_id`, `trade_type`, `price`, `usdc_amount` and the block time. As in
`data.read_day` the WHOLE day is checked before a price is read, by a first pass over the block time column only, one
row group at a time, and the second pass reads the six columns one row group at a time and checks the block time of
each group again. `data.read_day` itself refuses price columns, so it is not called here.

THE ROWS RETURNED are exactly the rows with `trade_type == data.TRADE_TYPE`, a non-null `market_id` and a market id that
`types` maps to `data.PERP`, in file order: the prints of rule 2 item 5's definition, before its other drops. A null
`id` among them stops the read, and so does a price whose absolute value is above 2**53 (it would not be exact as a
float, and the absolute value of the smallest int64 stays negative, so the range is tested as two comparisons). A price
at or below zero is NOT stopped here: the join of `accumulate.py` stops it, in one place.

THE VALUES. `value` is the raw integer `price` as float64 with `value_null` its null mask. `amount` is
`usdc_amount / lock.USD_AMOUNT_SCALE` as float64 (rule 10 (a): the USD amount of a print is `usdc_amount / 10^6`) with
`amount_null` its null mask: the amount of a null row is 0.0 and `accumulate.py` never reads it. `market` and `id` are
int64. The arrays carry the dtypes of `accumulate.FILE_PRICE_DTYPES`.

WHAT AN ERROR HOLDS. Every pyarrow read, cast, compare and filter runs inside `data.arrow_guard`, so an Arrow, value or
overflow error reaches the caller as a `ReaderError` with the exception class name, the file label and what was being
read, never the exception's message. A stop of this module holds the file name, a column name, a type name or a count.
It never holds a price, an amount, an id, a clock of the data or a market id.

MEMORY. One row group is read at a time and only the kept rows of each are kept, concatenated at the end. Let R be the
rows of the largest row group of the day file and K the kept rows of the day. A planning bound, not a measurement, in
bytes: peak <= 90 x R + 99 x min(R, K) + 68 x K. The first term is the Arrow table of the six columns (at most 56
bytes a row: four integer columns of 8 bytes, the block time, and the `trade_type` text with its 4-byte offset) with
the market id copy and the masks (at most 34 bytes a row, the temporaries of `np.isin` included). The second is the
filtered table and the three integer copies of its kept rows (at most 56 + 27 + 16 bytes a row). The third is the six
kept arrays (34 bytes a row), held once in the parts and once again in the concatenated result. The lead measures the
real peak on the research server.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from horizon.zf1 import accumulate, data, lock

ID_COLUMN = "id"
MARKET_COLUMN = "market_id"
TYPE_COLUMN = "trade_type"
PRICE_COLUMN = "price"
AMOUNT_COLUMN = "usdc_amount"
# the six columns of the second pass, in the order of the brief
COLUMNS = (ID_COLUMN, MARKET_COLUMN, TYPE_COLUMN, PRICE_COLUMN, AMOUNT_COLUMN, data.BLOCK_TIME)
INTEGER_COLUMNS = (ID_COLUMN, MARKET_COLUMN, PRICE_COLUMN, AMOUNT_COLUMN)
# every integer of absolute value up to 2**53 is exact as a float64
MAX_EXACT = 2**53
INT64_LOW = -(2**63)
INT64_HIGH = 2**63


def _check_block_time(pf: pq.ParquetFile, label: str, day: dt.date) -> None:
    """The first pass: the block time column alone, every row group, as `data.read_day` does it."""
    totals: Counter = Counter()
    with data.arrow_guard(label, f"reading column {data.BLOCK_TIME}"):
        for i in range(pf.num_row_groups):
            ts = pf.read_row_group(i, columns=[data.BLOCK_TIME]).column(data.BLOCK_TIME)
            if not pa.types.is_integer(ts.type):
                raise data.DataError(f"{label}: the block time column is {ts.type}, not an integer")
            totals.update(data.block_time_findings(ts, day))
    if any(totals.values()):
        raise data._block_time_error(totals, label)


def _kept_rows(table: pa.Table, perp: np.ndarray, label: str) -> tuple[dict[str, np.ndarray], int, int] | None:
    """The rows of one row group that this source returns, as arrays named like the fields of `FilePrices`, with the
    count of null ids and the count of prices beyond 2**53 among them. None when the group keeps no row."""
    market, market_null = data.int_column(table, MARKET_COLUMN, label)
    with data.arrow_guard(label, f"comparing {TYPE_COLUMN}"):
        is_trade = np.asarray(
            pc.fill_null(pc.equal(table.column(TYPE_COLUMN).combine_chunks(), data.TRADE_TYPE), False).to_numpy(
                zero_copy_only=False
            ),
            dtype=bool,
        )
        keep = is_trade & ~market_null & np.isin(market, perp)
        if not keep.any():
            return None
        kept = table.filter(pa.array(keep))
    row_id, id_null = data.int_column(kept, ID_COLUMN, label)
    price, price_null = data.int_column(kept, PRICE_COLUMN, label)
    micro_usdc, amount_null = data.int_column(kept, AMOUNT_COLUMN, label)
    beyond = int((~price_null & ((price > MAX_EXACT) | (price < -MAX_EXACT))).sum())
    arrays = {
        "market": market[keep],
        "id": row_id,
        "value": price.astype(np.float64),
        "value_null": price_null,
        "amount": micro_usdc.astype(np.float64) / lock.USD_AMOUNT_SCALE,
        "amount_null": amount_null,
    }
    return arrays, int(id_null.sum()), beyond


class ArchivePrices:
    """The price source of a run: `source(day)` returns the `FilePrices` of one archive day file (see the module
    docstring). `checked` must be exactly the object that `lock.check_anchor` returned. Part D2 passes the one archive
    root that `check_anchor` hashed (the certified object does not carry it) and the same `types` mapping it gives
    `run_pass`."""

    __slots__ = ("_manifest", "_perp", "_root", "_types")

    def __init__(self, checked: lock.AnchorChecked, archive_root: Path | str, types: Mapping[int, str]) -> None:
        if type(checked) is not lock.AnchorChecked:
            raise TypeError("the first argument must be the object that check_anchor returned")
        self._manifest = checked.file_manifest
        self._root = archive_root
        # CHOICE: the mapping is copied here, as lock.py copies its manifest, so that a later change of the caller's
        # mapping cannot change which rows this source returns after the anchor was checked.
        self._types = MappingProxyType(dict(types))
        # CHOICE: only an integer inside the int64 range can match a market id that `data.int_column` returns, so any
        # other key is left out here (`np.array` of a larger one would raise an OverflowError holding that number).
        ids = sorted(
            i
            for i, kind in self._types.items()
            if kind == data.PERP and isinstance(i, int) and INT64_LOW <= i < INT64_HIGH
        )
        self._perp = np.array(ids, dtype=np.int64)

    def __call__(self, day: dt.date) -> accumulate.FilePrices:
        # CHOICE: `data.arrow_guard` raises its ReaderError while the with statement still handles the Arrow error, so
        # Python sets `__context__` to that error (`from None` only hides it). The text is raised again here, as a new
        # ReaderError, after the handler has ended, so no chain of the error holds the Arrow message (gate 228).
        failure: str | None = None
        try:
            return self._call(day)
        except data.ReaderError as exc:
            failure = str(exc)
        raise data.ReaderError(failure) from None

    def _call(self, day: dt.date) -> accumulate.FilePrices:
        data.check_date(day)
        name = data.archive_day_name(day)
        entry = self._manifest.get(name)
        if entry is None:
            raise data.DataError(f"{name}: the day file is not in the file manifest of the anchor")
        path = data.resolve_day_file(self._root, day)
        if path is None:
            raise data.DataError(f"archive day file missing: {name}")
        try:
            size = path.stat().st_size
        except OSError:
            raise data.DataError(f"{name}: the day file cannot be sized") from None
        if size != entry[0]:
            raise data.DataError(f"{name}: the size of the day file differs from the file manifest of the anchor")
        pf, label = data.open_day_file(self._root, day)
        with data.arrow_guard(label, "reading the schema"):
            schema = pf.schema_arrow
        data.require_columns(schema.names, COLUMNS, label)
        # CHOICE: the four integer columns are typed from the footer before any row is read, so a price of a float type
        # stops a day that keeps no row too. `data.int_column` repeats the check on the rows it reads.
        for column in INTEGER_COLUMNS:
            kind = schema.field(column).type
            if not pa.types.is_integer(kind):
                raise data.DataError(f"{label}: column {column} is {kind}, an integer is needed")
        _check_block_time(pf, label, day)
        return self._read(pf, label, day)

    def _read(self, pf: pq.ParquetFile, label: str, day: dt.date) -> accumulate.FilePrices:
        """The second pass: the six columns, one row group at a time, the kept rows of each concatenated at the end."""
        parts: dict[str, list[np.ndarray]] = {name: [] for name in accumulate.FILE_PRICE_DTYPES}
        null_ids = 0
        beyond = 0
        for i in range(pf.num_row_groups):
            with data.arrow_guard(label, f"reading column(s) {', '.join(COLUMNS)}"):
                table = pf.read_row_group(i, columns=list(COLUMNS))
                again = data.block_time_findings(table.column(data.BLOCK_TIME), day)
            if any(again.values()):
                raise data._block_time_error(again, label)
            found = _kept_rows(table, self._perp, label)
            if found is None:
                continue
            arrays, group_null_ids, group_beyond = found
            null_ids += group_null_ids
            beyond += group_beyond
            for name, array in arrays.items():
                parts[name].append(array)
        # CHOICE: both counts are summed over the whole file and raised after the last row group, so the count in a
        # stop is the file's and not that of the first row group that holds one. The day is not returned either way.
        if null_ids:
            raise data.DataError(f"{label}: {null_ids} row(s) with a null id among the rows returned, the read stops")
        if beyond:
            raise data.DataError(
                f"{label}: {beyond} row(s) with a price outside -2**53 to 2**53 among the rows returned, the read stops"
            )
        joined: dict[str, np.ndarray] = {}
        for name, dtype in accumulate.FILE_PRICE_DTYPES.items():
            pieces = parts[name]
            joined[name] = np.concatenate(pieces).astype(dtype, copy=False) if pieces else np.empty(0, dtype=dtype)
        return accumulate.FilePrices(**joined)
