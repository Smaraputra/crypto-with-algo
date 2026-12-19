"""Tests of `horizon/zf1/prices.py` (Part D1b item 1), on fixture Parquet files written under `tmp_path`. No real price
is read. The archive layout is the pull's: `<root>/date=YYYY-MM-DD/trades.parquet`.

The anchor of each test is a `lock.AnchorChecked` built by the helper `anchor_for` with `lock._TOKEN`. The static test
of Part D1a scans `horizon/zf1/*.py` only, so a test file may name the token.
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import re
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import accumulate, data, lock, prices

DAY = dt.date(2025, 3, 3)
START_MS = data.day_bounds_ms(DAY)[0]
TYPES = {0: "perp", 1: "perp", 2: "spot"}
SCHEMA = pa.schema(
    [
        ("id", pa.int64()),
        ("timestamp", pa.int64()),
        ("market_id", pa.int16()),
        ("trade_type", pa.string()),
        ("price", pa.int64()),
        ("usdc_amount", pa.int64()),
        ("size", pa.int64()),
    ]
)
SIX_COLUMNS = ["id", "market_id", "trade_type", "price", "usdc_amount", "timestamp"]


# ---------------------------------------------------------------- helpers


def schema_with(**types: pa.DataType) -> pa.Schema:
    return pa.schema([(field.name, types.get(field.name, field.type)) for field in SCHEMA])


def make_row(index: int, **over: Any) -> dict[str, Any]:
    """One archive row: a trade of perp market 0, its id `index + 1`, at second `index + 1` of the day."""
    row: dict[str, Any] = {
        "id": index + 1,
        "timestamp": START_MS + 1000 * (index + 1),
        "market_id": 0,
        "trade_type": "trade",
        "price": 100 + index,
        "usdc_amount": 1_000_000,
        "size": 7,
    }
    row.update(over)
    return row


def write_day(
    root: Path, rows: list[dict[str, Any]], *, day: dt.date = DAY, group: int = 2, schema: pa.Schema = SCHEMA
) -> Path:
    folder = root / f"date={day.isoformat()}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "trades.parquet"
    kept = [{name: row[name] for name in schema.names} for row in rows]
    pq.write_table(pa.Table.from_pylist(kept, schema=schema), path, row_group_size=group)
    return path


def anchor_for(root: Path, days: tuple[dt.date, ...] = (DAY,), *, size_delta: int = 0) -> lock.AnchorChecked:
    manifest: dict[str, tuple[int, str]] = {}
    for day in days:
        raw = data.archive_day_path(root, day).read_bytes()
        manifest[data.archive_day_name(day)] = (len(raw) + size_delta, hashlib.sha256(raw).hexdigest())
    return lock.AnchorChecked(lock._TOKEN, manifest, "0" * 64)


def make_source(
    tmp_path: Path,
    rows: list[dict[str, Any]],
    *,
    group: int = 2,
    schema: pa.Schema = SCHEMA,
    types: dict[int, str] | None = None,
    size_delta: int = 0,
) -> prices.ArchivePrices:
    root = tmp_path / "archive"
    write_day(root, rows, group=group, schema=schema)
    return prices.ArchivePrices(anchor_for(root, size_delta=size_delta), root, TYPES if types is None else types)


def stop(tmp_path: Path, rows: list[dict[str, Any]], text: str, **kwargs: Any) -> None:
    source = make_source(tmp_path, rows, **kwargs)
    with pytest.raises(data.DataError, match=re.escape(text)):
        source(DAY)


def record_reads(monkeypatch: pytest.MonkeyPatch) -> list[list[str] | None]:
    """A spy on `ParquetFile.read_row_group` that records the `columns` argument of every call."""
    calls: list[list[str] | None] = []
    original = pq.ParquetFile.read_row_group

    def spy(self: pq.ParquetFile, i: int, columns: list[str] | None = None, *args: Any, **kwargs: Any) -> pa.Table:
        calls.append(None if columns is None else list(columns))
        return original(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    return calls


def texts_of(exc: BaseException) -> list[str]:
    out = [str(exc), repr(exc), "".join(traceback.format_exception(exc))]
    for chained in (exc.__cause__, exc.__context__):
        if chained is not None:
            out += [str(chained), repr(chained), "".join(traceback.format_exception(chained))]
    return out


# nine rows, five row groups of two: a trade of perp 0 (kept), a liquidation, a spot market, a market the file does not
# list, a null market id (it would read as market 0, a perp, without its null mask), a null trade type, then three
# kept rows (the third with a null price and a null amount)
MIXED = [
    make_row(0, price=101, usdc_amount=1_234_567),
    make_row(1, trade_type="liquidation"),
    make_row(2, market_id=2),
    make_row(3, market_id=9),
    make_row(4, market_id=None),
    make_row(5, market_id=1, trade_type=None),
    make_row(6, market_id=1, price=303, usdc_amount=2_000_000),
    make_row(7, price=None, usdc_amount=None),
    make_row(8, market_id=1, price=505, usdc_amount=5),
]


# ---------------------------------------------------------------- the rows returned


def test_the_rows_returned_are_the_perp_trades_in_file_order(tmp_path: Path) -> None:
    source = make_source(tmp_path, MIXED)
    assert pq.ParquetFile(data.archive_day_path(tmp_path / "archive", DAY)).num_row_groups >= 2
    result = source(DAY)
    assert isinstance(result, accumulate.FilePrices)
    assert len(result) == 4
    assert result.id.tolist() == [1, 7, 8, 9]
    assert result.market.tolist() == [0, 1, 0, 1]


def test_value_and_amount_are_exact_and_both_null_masks_are_kept(tmp_path: Path) -> None:
    result = make_source(tmp_path, MIXED)(DAY)
    assert result.value.tolist() == [101.0, 303.0, 0.0, 505.0]
    assert result.value_null.tolist() == [False, False, True, False]
    assert result.amount.tolist() == [1.234567, 2.0, 0.0, 5e-06]
    assert result.amount_null.tolist() == [False, False, True, False]


def test_the_arrays_have_the_dtypes_of_file_prices(tmp_path: Path) -> None:
    result = make_source(tmp_path, MIXED)(DAY)
    for name, dtype in accumulate.FILE_PRICE_DTYPES.items():
        assert getattr(result, name).dtype == dtype, name
        assert getattr(result, name).ndim == 1, name


def test_a_day_with_no_row_to_return_gives_empty_arrays_of_the_right_dtypes(tmp_path: Path) -> None:
    rows = [make_row(0, trade_type="liquidation"), make_row(1, market_id=2), make_row(2, market_id=None)]
    result = make_source(tmp_path, rows)(DAY)
    assert len(result) == 0
    for name, dtype in accumulate.FILE_PRICE_DTYPES.items():
        assert getattr(result, name).dtype == dtype, name


def test_a_price_at_or_below_zero_is_not_stopped_here(tmp_path: Path) -> None:
    result = make_source(tmp_path, [make_row(0, price=0), make_row(1, price=-5), make_row(2)])(DAY)
    assert result.value.tolist() == [0.0, -5.0, 102.0]
    assert result.value_null.tolist() == [False, False, False]


def test_a_null_id_on_a_row_that_is_left_out_does_not_stop(tmp_path: Path) -> None:
    rows = [make_row(0), make_row(1, id=None, trade_type="liquidation"), make_row(2, id=None, market_id=2)]
    assert make_source(tmp_path, rows)(DAY).id.tolist() == [1]


def test_types_is_copied_at_construction(tmp_path: Path) -> None:
    types = dict(TYPES)
    source = make_source(tmp_path, MIXED, types=types)
    first = source(DAY)
    types[0] = "spot"
    types[2] = "perp"
    types[9] = "perp"
    again = source(DAY)
    assert first.id.tolist() == again.id.tolist() == [1, 7, 8, 9]
    assert first.market.tolist() == again.market.tolist() == [0, 1, 0, 1]


# ---------------------------------------------------------------- the columns read


def test_each_pass_reads_its_columns_and_size_is_never_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = make_source(tmp_path, MIXED)
    groups = pq.ParquetFile(data.archive_day_path(tmp_path / "archive", DAY)).num_row_groups
    calls = record_reads(monkeypatch)
    source(DAY)
    assert groups >= 2
    assert len(calls) == 2 * groups
    assert calls[:groups] == [["timestamp"]] * groups
    for columns in calls[groups:]:
        assert columns is not None
        assert sorted(columns) == sorted(SIX_COLUMNS)
    assert not any(columns is not None and "size" in columns for columns in calls)


def test_a_bad_block_time_in_the_second_row_group_stops_before_any_price_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [make_row(0), make_row(1), make_row(2, timestamp=START_MS - 1), make_row(3)]
    source = make_source(tmp_path, rows)
    groups = pq.ParquetFile(data.archive_day_path(tmp_path / "archive", DAY)).num_row_groups
    assert groups == 2
    calls = record_reads(monkeypatch)
    with pytest.raises(data.DataError, match=re.escape("1 row(s) with a block time outside the file's own UTC day")):
        source(DAY)
    assert calls == [["timestamp"]] * groups
    assert not any(columns is not None and ("price" in columns or "usdc_amount" in columns) for columns in calls)


# ---------------------------------------------------------------- the stops


def test_a_missing_column_stops_naming_it(tmp_path: Path) -> None:
    schema = pa.schema([field for field in SCHEMA if field.name != "usdc_amount"])
    stop(tmp_path, MIXED, "column(s) ['usdc_amount'] absent", schema=schema)


def test_a_price_of_a_float_type_stops_naming_the_column_and_the_type(tmp_path: Path) -> None:
    rows = [make_row(0, price=100.5), make_row(1, price=101.5)]
    stop(tmp_path, rows, "column price is double, an integer is needed", schema=schema_with(price=pa.float64()))


def test_an_id_of_a_string_type_stops_naming_the_column_and_the_type(tmp_path: Path) -> None:
    rows = [make_row(0, id="a"), make_row(1, id="b")]
    stop(tmp_path, rows, "column id is string, an integer is needed", schema=schema_with(id=pa.string()))


def test_a_null_id_among_the_rows_returned_stops_with_a_count(tmp_path: Path) -> None:
    rows = [make_row(0), make_row(1, id=None), make_row(2), make_row(3, id=None)]
    stop(tmp_path, rows, "2 row(s) with a null id among the rows returned")


def test_a_price_above_two_to_the_53_stops_with_a_count(tmp_path: Path) -> None:
    stop(tmp_path, [make_row(0), make_row(1, price=2**53 + 1)], "1 row(s) with a price outside -2**53 to 2**53")


def test_a_price_below_minus_two_to_the_53_stops_with_a_count(tmp_path: Path) -> None:
    stop(tmp_path, [make_row(0), make_row(1, price=-(2**53) - 1)], "1 row(s) with a price outside -2**53 to 2**53")


def test_a_price_at_two_to_the_53_and_at_minus_two_to_the_53_passes(tmp_path: Path) -> None:
    result = make_source(tmp_path, [make_row(0, price=2**53), make_row(1, price=-(2**53))])(DAY)
    assert result.value.tolist() == [float(2**53), float(-(2**53))]


def test_a_null_block_time_stops_with_a_count(tmp_path: Path) -> None:
    stop(tmp_path, [make_row(0), make_row(1), make_row(2, timestamp=None)], "1 row(s) with a null block time")


def test_a_file_that_is_not_in_the_manifest_stops_naming_it(tmp_path: Path) -> None:
    source = make_source(tmp_path, MIXED)
    other = DAY + dt.timedelta(days=1)
    named = f"date={other.isoformat()}/trades.parquet: the day file is not"
    with pytest.raises(data.DataError, match=re.escape(named)):
        source(other)


def test_a_missing_file_stops_naming_it(tmp_path: Path) -> None:
    source = make_source(tmp_path, MIXED)
    data.archive_day_path(tmp_path / "archive", DAY).unlink()
    with pytest.raises(data.DataError, match=re.escape("archive day file missing: date=2025-03-03/trades.parquet")):
        source(DAY)


def test_a_file_whose_size_differs_from_the_manifest_stops_naming_it(tmp_path: Path) -> None:
    source = make_source(tmp_path, MIXED, size_delta=1)
    with pytest.raises(data.DataError, match=re.escape("date=2025-03-03/trades.parquet: the size of the day file")):
        source(DAY)


def test_a_date_outside_the_guard_is_refused(tmp_path: Path) -> None:
    source = make_source(tmp_path, MIXED)
    with pytest.raises(data.DataError, match="hard last day"):
        source(dt.date(2026, 7, 1))
    with pytest.raises(data.DataError, match="before the first archive day"):
        source(dt.date(2025, 1, 16))


# ---------------------------------------------------------------- the anchor argument


def test_a_first_argument_that_is_not_an_anchor_checked_is_refused(tmp_path: Path) -> None:
    for bad in (None, object(), {"file_manifest": {}}, "anchor"):
        with pytest.raises(TypeError):
            prices.ArchivePrices(bad, tmp_path, TYPES)  # type: ignore[arg-type]


def test_a_subclass_instance_of_anchor_checked_is_refused(tmp_path: Path) -> None:
    class Imitation(lock.AnchorChecked):
        pass

    imitation = Imitation(lock._TOKEN, {}, "0" * 64)
    with pytest.raises(TypeError):
        prices.ArchivePrices(imitation, tmp_path, TYPES)


# ---------------------------------------------------------------- what an error holds


DISTINCTIVE = ("7777771", "8888881", "9999991")


def assert_no_value(exc: BaseException, extra: tuple[str, ...] = ()) -> None:
    for text in texts_of(exc):
        for number in (*DISTINCTIVE, *extra):
            assert number not in text, number


def test_a_stop_of_an_unsigned_id_above_the_signed_range_holds_no_value(tmp_path: Path) -> None:
    big = 2**63 + 9_999_991
    rows = [make_row(0, id=big, price=7_777_771, usdc_amount=8_888_881), make_row(1, id=5, price=7_777_771)]
    source = make_source(tmp_path, rows, schema=schema_with(id=pa.uint64()))
    with pytest.raises(data.DataError, match="above the signed 64-bit range") as caught:
        source(DAY)
    assert_no_value(caught.value, (str(big),))


def test_an_arrow_error_inside_the_guard_holds_no_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [make_row(0, id=8_888_881, price=7_777_771, usdc_amount=9_999_991), make_row(1)]
    source = make_source(tmp_path, rows)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise pa.ArrowInvalid("bad value 7777771 and 8888881 and 9999991")

    monkeypatch.setattr(pc, "equal", boom)
    with pytest.raises(data.ReaderError, match="ArrowInvalid while comparing trade_type") as caught:
        source(DAY)
    assert_no_value(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_the_stops_with_a_count_hold_no_value(tmp_path: Path) -> None:
    rows = [make_row(0, id=None, price=2**53 + 7_777_771, usdc_amount=8_888_881), make_row(1, id=9_999_991)]
    source = make_source(tmp_path, rows)
    with pytest.raises(data.DataError, match="null id") as caught:
        source(DAY)
    assert_no_value(caught.value, (str(2**53 + 7_777_771),))
    rows = [make_row(0, id=9_999_991, price=2**53 + 7_777_771, usdc_amount=8_888_881)]
    source = make_source(tmp_path / "second", rows)
    with pytest.raises(data.DataError, match="price outside") as caught:
        source(DAY)
    assert_no_value(caught.value, (str(2**53 + 7_777_771),))


# ---------------------------------------------------------------- the module itself


def test_prices_py_holds_the_price_columns_and_never_the_size_column() -> None:
    tree = ast.parse(Path(prices.__file__).read_text(encoding="utf-8"))
    literals = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert {"price", "usdc_amount"} <= literals
    assert "size" not in literals


def test_the_arrays_are_numpy_arrays(tmp_path: Path) -> None:
    result = make_source(tmp_path, MIXED)(DAY)
    for name in accumulate.FILE_PRICE_DTYPES:
        assert isinstance(getattr(result, name), np.ndarray), name
