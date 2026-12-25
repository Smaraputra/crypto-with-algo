"""Tests for horizon.st1.aggtrades: the reducer, its checksum step, its guards, the reader and the command line."""

import hashlib
import json
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest

from horizon.st1 import aggtrades
from horizon.st1.aggtrades import (
    CSV_COLUMNS,
    DEFAULT_BLOCK_BYTES,
    TRADE_COLUMNS,
    ChecksumError,
    FormatError,
    OutputExists,
    RefusedName,
    RefusedPeriod,
    UnorderedInput,
    main,
    parse_source_name,
    read_trades,
    reduce_zip,
    verify_checksum,
)

T = 1672531200000  # 2023-01-01T00:00:00Z
NAME = "BTCUSDT-aggTrades-2023-01.zip"

HAND_ROWS: list[list[str]] = [
    ["100", "16500.10", "0.500", "1000", "1001", str(T + 100), "true"],
    ["101", "16500.10", "0.250", "1002", "1002", str(T + 150), "true"],
    ["102", "16500.10", "0.125", "1003", "1005", str(T + 900), "false"],
    ["103", "16500.20", "1.000", "1006", "1006", str(T + 950), "false"],
    ["104", "16500.20", "2.000", "1007", "1007", str(T + 1000), "false"],
    ["105", "16500.20", "0.300", "1008", "1009", str(T + 1999), "false"],
    ["107", "16500.20", "0.700", "1012", "1012", str(T + 1999), "false"],
    ["108", "16500.20", "0.100", "1013", "1013", str(T + 1998), "false"],
    ["109", "16500.30", "0.050", "1014", "1014", str(T + 2500), "true"],
    ["110", "16500.30", "0.050", "1015", "1015", str(T + 2600), "true"],
]

HAND_TABLE: list[tuple[int, int, float, float, bool]] = [
    (100, T + 100, 16500.10, 0.5, True),
    (101, T + 150, 16500.10, 0.25, True),
    (102, T + 900, 16500.10, 0.125, False),
    (103, T + 950, 16500.20, 1.0, False),
    (104, T + 1000, 16500.20, 2.0, False),
    (105, T + 1999, 16500.20, 0.3, False),
    (107, T + 1999, 16500.20, 0.7, False),
    (108, T + 1998, 16500.20, 0.1, False),
    (109, T + 2500, 16500.30, 0.05, True),
    (110, T + 2600, 16500.30, 0.05, True),
]

HAND_ROWS_2024: list[list[str]] = [[*row[:5], str(int(row[5]) - T + 1733011200000), row[6]] for row in HAND_ROWS]

MANIFEST_KEYS = {
    "reducer_version",
    "pyarrow_version",
    "source_name",
    "source_sha256",
    "source_bytes",
    "checksum_verified",
    "symbol",
    "cadence",
    "period",
    "period_start_ms",
    "period_end_ms",
    "header_present",
    "path_taken",
    "rows_in",
    "duplicate_rows_dropped",
    "rows",
    "rows_out_of_order",
    "first_id",
    "last_id",
    "t_min_ms",
    "t_max_ms",
    "time_reversals",
    "id_gaps",
    "ids_missing",
    "id_gap_list",
    "id_gap_list_truncated",
    "rows_outside_period",
    "qty_e8_sum",
    "trade_ids_sum",
    "exponent_rows",
    "columns",
    "output_name",
    "output_sha256",
    "output_bytes",
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_zip(
    folder: Path,
    name: str,
    rows: list[list[str]],
    *,
    header: bool = True,
    checksum: bool = True,
    entry_name: str | None = None,
) -> Path:
    """Write an archive-style zip with one CSV entry and, unless told not to, its `.CHECKSUM` file."""
    folder.mkdir(parents=True, exist_ok=True)
    zip_path = folder / name
    lines = ([",".join(CSV_COLUMNS)] if header else []) + [",".join(row) for row in rows]
    payload = ("\n".join(lines) + "\n").encode("ascii") if lines else b""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name if entry_name is not None else f"{Path(name).stem}.csv", payload)
    if checksum:
        zip_path.with_name(f"{name}.CHECKSUM").write_text(f"{sha256_file(zip_path)}  {name}\n", encoding="ascii")
    return zip_path


def out_dir(tmp_path: Path, name: str = "out") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return folder


def oracle_table(rows: list[list[str]]) -> list[tuple[int, int, float, float, bool]]:
    """The expected table from the CSV text, by plain Python: unique rows in id order."""
    unique = {tuple(row) for row in rows}
    return sorted((int(r[0]), int(r[5]), float(r[1]), float(r[2]), r[6] == "true") for r in unique)


def oracle_totals(rows: list[list[str]]) -> dict[str, object]:
    unique = sorted({tuple(row) for row in rows}, key=lambda r: int(r[0]))
    ids, times = [int(r[0]) for r in unique], [int(r[5]) for r in unique]
    gaps = [[ids[i], ids[i + 1], times[i], times[i + 1]] for i in range(len(ids) - 1) if ids[i + 1] != ids[i] + 1]
    return {
        "rows": len(unique),
        "first_id": ids[0],
        "last_id": ids[-1],
        "t_min_ms": min(times),
        "t_max_ms": max(times),
        "id_gaps": len(gaps),
        "ids_missing": sum(g[1] - g[0] - 1 for g in gaps),
        "id_gap_list": gaps,
        "time_reversals": sum(1 for i in range(len(times) - 1) if times[i + 1] < times[i]),
        "qty_e8_sum": sum(int(Decimal(r[2]).scaleb(8)) for r in unique),
        "trade_ids_sum": sum(int(r[4]) - int(r[3]) + 1 for r in unique),
    }


def table_rows(path: Path) -> list[tuple[int, int, float, float, bool]]:
    table = read_trades(path)
    assert table.column_names == list(TRADE_COLUMNS)
    return list(zip(*(table.column(name).to_pylist() for name in TRADE_COLUMNS), strict=True))


def random_rows(n: int, seed: int) -> list[list[str]]:
    """Rows in id order with skipped ids and with times that sometimes step back."""
    rng = np.random.default_rng(seed)
    rows: list[list[str]] = []
    agg_id, trade_id, t_ms, price, maker = 7_000_000, 1, T + 5000, 100.0, True
    for i in range(n):
        if i > 0:
            agg_id += int(rng.integers(2, 6)) if rng.random() < 0.02 else 1
            if rng.random() < 0.3:
                price = 100.0 + 0.5 * int(rng.integers(0, 4))
            if rng.random() < 0.2:
                maker = not maker
            t_ms += int(rng.integers(-300, 700)) if rng.random() < 0.1 else int(rng.integers(0, 300))
            t_ms = max(t_ms, T)
        span = int(rng.integers(1, 5))
        qty = f"{int(rng.integers(1, 9000)) / 1000:.3f}"
        rows.append(
            [
                str(agg_id),
                f"{price:.1f}",
                qty,
                str(trade_id),
                str(trade_id + span - 1),
                str(t_ms),
                "true" if maker else "false",
            ]
        )
        trade_id += span
    return rows


def test_hand_example(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    manifest = reduce_zip(zip_path, out)

    assert set(manifest) == MANIFEST_KEYS
    assert manifest["rows"] == manifest["rows_in"] == 10
    assert (manifest["first_id"], manifest["last_id"]) == (100, 110)
    assert (manifest["t_min_ms"], manifest["t_max_ms"]) == (T + 100, T + 2600)
    assert (manifest["id_gaps"], manifest["ids_missing"]) == (1, 1)
    assert manifest["id_gap_list"] == [[105, 107, T + 1999, T + 1999]]
    assert manifest["id_gap_list_truncated"] is False
    assert manifest["time_reversals"] == 1
    assert manifest["qty_e8_sum"] == 507500000
    assert manifest["trade_ids_sum"] == 14
    assert (manifest["reducer_version"], manifest["exponent_rows"]) == (2, 0)
    assert manifest["path_taken"] == "streamed"
    assert manifest["header_present"] is True
    assert manifest["rows_outside_period"] == 0
    assert (manifest["rows_out_of_order"], manifest["duplicate_rows_dropped"]) == (0, 0)
    assert (manifest["symbol"], manifest["cadence"], manifest["period"]) == ("BTCUSDT", "monthly", "2023-01")
    assert (manifest["period_start_ms"], manifest["period_end_ms"]) == (T, 1675209600000)
    assert manifest["source_name"] == NAME
    assert manifest["source_sha256"] == sha256_file(zip_path)
    assert manifest["source_bytes"] == zip_path.stat().st_size
    assert manifest["checksum_verified"] is True
    assert manifest["columns"] == list(TRADE_COLUMNS)
    assert manifest["output_name"] == "BTCUSDT-aggTrades-2023-01.parquet"

    parquet = out / manifest["output_name"]
    assert manifest["output_sha256"] == sha256_file(parquet)
    assert manifest["output_bytes"] == parquet.stat().st_size
    assert json.loads(parquet.with_suffix(".json").read_text()) == manifest
    assert parquet.with_suffix(".json").read_bytes().endswith(b"}\n")
    assert sorted(p.name for p in out.iterdir()) == [
        "BTCUSDT-aggTrades-2023-01.json",
        "BTCUSDT-aggTrades-2023-01.parquet",
    ]
    assert table_rows(parquet) == HAND_TABLE
    assert table_rows(parquet) == oracle_table(HAND_ROWS)


def test_random_rows_match_oracle_for_every_block_size(tmp_path: Path) -> None:
    rows = random_rows(5000, 68001)
    zip_path = make_zip(tmp_path / "src", "SOLUSDT-aggTrades-2023-01-01.zip", rows)
    want_table, want_totals = oracle_table(rows), oracle_totals(rows)
    assert want_totals["time_reversals"] > 20
    assert want_totals["id_gaps"] > 20

    seen: list[tuple[bytes, dict[str, object]]] = []
    for idx, block in enumerate((1024, 4096, DEFAULT_BLOCK_BYTES)):
        out = out_dir(tmp_path, f"out_{idx}")
        manifest = reduce_zip(zip_path, out, block_bytes=block)
        for key, value in want_totals.items():
            assert manifest[key] == value, key
        assert manifest["rows_in"] == len(rows)
        assert (manifest["cadence"], manifest["period"]) == ("daily", "2023-01-01")
        assert table_rows(out / manifest["output_name"]) == want_table
        seen.append(((out / manifest["output_name"]).read_bytes(), manifest))
    assert seen[0][0] == seen[1][0] == seen[2][0]
    assert seen[0][1] == seen[1][1] == seen[2][1]


def test_no_header_gives_the_same_table(tmp_path: Path) -> None:
    man_a = reduce_zip(make_zip(tmp_path / "a", NAME, HAND_ROWS), out_dir(tmp_path, "out_a"))
    man_b = reduce_zip(make_zip(tmp_path / "b", NAME, HAND_ROWS, header=False), out_dir(tmp_path, "out_b"))
    assert man_b["header_present"] is False
    assert man_a["header_present"] is True
    assert man_a["output_sha256"] == man_b["output_sha256"]
    assert table_rows(tmp_path / "out_b" / man_b["output_name"]) == HAND_TABLE


def test_unordered_file_takes_the_sorted_path(tmp_path: Path) -> None:
    ordered = random_rows(5000, 68002)
    man_ord = reduce_zip(make_zip(tmp_path / "ord", NAME, ordered), out_dir(tmp_path, "out_ord"))

    swapped = list(ordered)
    swapped[100:200], swapped[500:600] = swapped[500:600], swapped[100:200]
    swapped += [list(ordered[0]), list(ordered[2500])]
    want_ooo = sum(1 for i in range(1, len(swapped)) if int(swapped[i][0]) <= int(swapped[i - 1][0]))
    assert want_ooo >= 3

    zip_ooo = make_zip(tmp_path / "ooo", NAME, swapped)
    out = out_dir(tmp_path, "out_ooo")
    man_ooo = reduce_zip(zip_ooo, out)
    assert man_ooo["path_taken"] == "sorted"
    assert man_ooo["rows_out_of_order"] == want_ooo
    assert man_ooo["duplicate_rows_dropped"] == 2
    assert man_ooo["rows_in"] == len(ordered) + 2
    assert man_ooo["rows"] == len(ordered)
    assert man_ooo["output_sha256"] == man_ord["output_sha256"]
    assert table_rows(out / man_ooo["output_name"]) == oracle_table(ordered)
    for key, value in oracle_totals(ordered).items():
        assert man_ooo[key] == value, key

    out_limit = out_dir(tmp_path, "out_limit")
    with pytest.raises(UnorderedInput):
        reduce_zip(zip_ooo, out_limit, sort_limit_rows=1000)
    assert list(out_limit.iterdir()) == []

    conflicting = list(ordered[10])
    conflicting[2] = "9.999"
    out_bad = out_dir(tmp_path, "out_bad")
    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "bad", NAME, [*ordered, conflicting]), out_bad)
    assert list(out_bad.iterdir()) == []


def test_force_sorted_and_small_row_groups_give_the_same_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aggtrades, "ROW_GROUP_ROWS", 7)
    rows = random_rows(400, 68003)
    zip_path = make_zip(tmp_path / "src", "BTCUSDT-aggTrades-2024-06.zip", rows)
    outputs: list[bytes] = []
    for idx, (block, force) in enumerate(((512, False), (DEFAULT_BLOCK_BYTES, False), (DEFAULT_BLOCK_BYTES, True))):
        out = out_dir(tmp_path, f"out_{idx}")
        manifest = reduce_zip(zip_path, out, block_bytes=block, _force_sorted=force)
        assert manifest["path_taken"] == ("sorted" if force else "streamed")
        meta = pq.ParquetFile(out / manifest["output_name"]).metadata
        sizes = [meta.row_group(i).num_rows for i in range(meta.num_row_groups)]
        assert sizes == [7] * 57 + [1]
        assert table_rows(out / manifest["output_name"]) == oracle_table(rows)
        outputs.append((out / manifest["output_name"]).read_bytes())
    assert outputs[0] == outputs[1] == outputs[2]


@pytest.mark.parametrize(
    ("name", "exc_type"),
    [
        ("BTCUSDT-aggTrades-2025-01.zip", RefusedPeriod),
        ("BTCUSDT-aggTrades-2022-12.zip", RefusedPeriod),
        ("BTCUSDT-aggTrades-2026-08-01.zip", RefusedPeriod),
        ("BTCUSDT-aggTrades-2025-01-01.zip", RefusedPeriod),
        ("BTCUSDT_230331-aggTrades-2023-01.zip", RefusedName),
        ("BTCUSDC-aggTrades-2023-01.zip", RefusedName),
        ("BTCUSDT-trades-2023-01.zip", RefusedName),
        ("BTCUSDT-aggTrades-2023-13.zip", RefusedName),
        ("BTCUSDT-aggTrades-2023-02-30.zip", RefusedName),
        ("xBTCUSDT-aggTrades-2023-01.zip.CHECKSUM", RefusedName),
    ],
)
def test_refusals_by_name_need_no_file(tmp_path: Path, name: str, exc_type: type[Exception]) -> None:
    out = out_dir(tmp_path)
    with pytest.raises(exc_type):
        reduce_zip(tmp_path / name, out)
    assert list(out.iterdir()) == []


def test_parse_source_name_spans() -> None:
    daily = parse_source_name("ETHUSDT-aggTrades-2024-12-31.zip")
    assert (daily.symbol, daily.cadence, daily.period) == ("ETHUSDT", "daily", "2024-12-31")
    assert (daily.start_ms, daily.end_ms) == (1735603200000, 1735689600000)
    monthly = parse_source_name("1000PEPEUSDT-aggTrades-2024-02.zip")
    assert (monthly.symbol, monthly.cadence, monthly.period) == ("1000PEPEUSDT", "monthly", "2024-02")
    assert (monthly.start_ms, monthly.end_ms) == (1706745600000, 1709251200000)


def test_sealed_time_inside_a_design_file_is_refused(tmp_path: Path) -> None:
    cases = [
        ("BTCUSDT-aggTrades-2024-12.zip", ["1735689599999", "1735689600000"]),
        ("BTCUSDT-aggTrades-2023-01.zip", ["1672531199999", "1672531200000"]),
    ]
    for idx, (name, times) in enumerate(cases):
        rows = [[str(i + 1), "16500.0", "1.0", str(i + 1), str(i + 1), t, "true"] for i, t in enumerate(times)]
        out = out_dir(tmp_path, f"out_{idx}")
        with pytest.raises(RefusedPeriod):
            reduce_zip(make_zip(tmp_path / f"src_{idx}", name, rows), out)
        assert list(out.iterdir()) == []

    unordered = [
        ["2", "5.0", "1.0", "2", "2", "1735689599000", "true"],
        ["1", "5.0", "1.0", "1", "1", "1735689598000", "true"],
        ["3", "5.0", "1.0", "3", "3", "1735689600000", "true"],
    ]
    out = out_dir(tmp_path, "out_unordered")
    with pytest.raises(RefusedPeriod):
        reduce_zip(make_zip(tmp_path / "src_unordered", "BTCUSDT-aggTrades-2024-12.zip", unordered), out)
    assert list(out.iterdir()) == []

    inside = [
        ["1", "16500.0", "1.0", "1", "1", "1672531200000", "true"],
        ["2", "16500.0", "1.0", "2", "2", "1675209600000", "true"],
    ]
    manifest = reduce_zip(
        make_zip(tmp_path / "src_in", "BTCUSDT-aggTrades-2023-02.zip", inside), out_dir(tmp_path, "in")
    )
    assert (manifest["rows_outside_period"], manifest["rows"]) == (1, 2)


def test_checksum_errors(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS, checksum=False)
    checksum = zip_path.with_name(f"{NAME}.CHECKSUM")
    digest = sha256_file(zip_path)
    bad_texts = [
        f"{'0' * 64}  {NAME}\n",
        f"{digest}  OTHER-aggTrades-2023-01.zip\n",
        f"{digest}  {NAME}\n{digest}  {NAME}\n",
        f"{digest.upper()}  {NAME}\n",
        f"{digest}\n",
        "",
    ]
    with pytest.raises(ChecksumError):
        reduce_zip(zip_path, out)
    for text in bad_texts:
        checksum.write_text(text)
        with pytest.raises(ChecksumError):
            reduce_zip(zip_path, out)
        assert list(out.iterdir()) == []
    checksum.write_text(f"{digest}  {NAME}\n")
    assert verify_checksum(zip_path) == digest
    assert reduce_zip(zip_path, out)["rows"] == 10


def test_format_errors_leave_no_file(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    good = ["100", "16500.10", "0.500", "1000", "1001", str(T + 100), "true"]

    def with_field(index: int, value: str) -> list[list[str]]:
        return [[*good[:index], value, *good[index + 1 :]]]

    cases: list[tuple[str, list[list[str]], bool]] = [
        ("six_fields", [good[:6]], True),
        ("price_text", with_field(1, "abc"), True),
        ("price_zero", with_field(1, "0"), True),
        ("price_inf", with_field(1, "inf"), True),
        ("qty_negative", with_field(2, "-1"), True),
        ("qty_zero", with_field(2, "0"), True),
        ("qty_16_digits", with_field(2, "1234567890.123456"), True),
        ("qty_9_decimals", with_field(2, "0.123456789"), True),
        ("price_exponent", with_field(1, "1e5"), True),
        ("price_signed", with_field(1, "+1"), True),
        ("price_no_digits_before_dot", with_field(1, ".5"), True),
        ("empty_id", with_field(0, ""), True),
        ("negative_id", with_field(0, "-1"), True),
        ("trade_ids_reversed", with_field(3, "1005"), True),
        ("bad_flag", with_field(6, "maybe"), True),
        ("header_only", [], True),
        ("empty_entry", [], False),
    ]
    for label, rows, header in cases:
        with pytest.raises(FormatError):
            reduce_zip(make_zip(tmp_path / label, NAME, rows, header=header), out)
        assert list(out.iterdir()) == [], label

    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "other_entry", NAME, HAND_ROWS, entry_name="other.csv"), out)

    for label, entries in (
        ("two_entries", {"BTCUSDT-aggTrades-2023-01.csv": ",".join(good) + "\n", "extra.csv": "x\n"}),
        (
            "bad_header",
            {"BTCUSDT-aggTrades-2023-01.csv": "id,price,qty,first,last,time,maker\n" + ",".join(good) + "\n"},
        ),
    ):
        folder = tmp_path / label
        folder.mkdir()
        zip_path = folder / NAME
        with zipfile.ZipFile(zip_path, "w") as zf:
            for entry, text in entries.items():
                zf.writestr(entry, text)
        zip_path.with_name(f"{NAME}.CHECKSUM").write_text(f"{sha256_file(zip_path)}  {NAME}\n")
        with pytest.raises(FormatError):
            reduce_zip(zip_path, out)
    assert list(out.iterdir()) == []

    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "ok", NAME, HAND_ROWS), tmp_path / "missing_dir")


# The archive's way of writing a size from ten million up, and the same number without an exponent.
EXPONENT_SIZES = {
    "1.0E7": "10000000",
    "1.2345678E7": "12345678",
    "9.999999E7": "99999990",
    "1.23456789E8": "123456789",
    "1.23456789E7": "12345678.9",
    "1.5E1": "15",
    "1.0E14": "100000000000000",
    "1.23456789012345E14": "123456789012345",
    "9.9999999999999E6": "9999999.9999999",
}


# More than 15 digits with zeros at the end of the decimals, as in the quote files, and the same number without them.
LONG_SIZES = {
    "12345678.00000000": "12345678",
    "10000000.00000000": "10000000",
    "99999999.10000000": "99999999.1",
    "100200300.04050600": "100200300.040506",
    "123456789012345.0": "123456789012345",
    "100000000000000.00000000": "100000000000000",
}


def test_a_size_with_an_exponent_is_the_plain_number(tmp_path: Path) -> None:
    def _rows(sizes: list[str]) -> list[list[str]]:
        return [[str(i), "0.07", size, str(i), str(i), str(T + i), "true"] for i, size in enumerate(sizes, start=5)]

    mixed = [x for size in EXPONENT_SIZES for x in (size, "3.5")]
    plain = [EXPONENT_SIZES.get(x, x) for x in mixed]
    want_e8 = sum(int(Decimal(x).scaleb(8)) for x in plain)
    n = len(EXPONENT_SIZES)
    written, bare = _rows(mixed), _rows(plain)
    for label, order in (
        ("streamed", lambda rows: rows),
        ("sorted", lambda rows: [rows[-1], *rows[:-1]]),
    ):
        for block in (256, DEFAULT_BLOCK_BYTES):
            src = tmp_path / f"{label}_{block}"
            out_a, out_b = out_dir(tmp_path, f"{label}_{block}_a"), out_dir(tmp_path, f"{label}_{block}_b")
            got = reduce_zip(make_zip(src / "a", NAME, order(written)), out_a, block_bytes=block)
            ref = reduce_zip(make_zip(src / "b", NAME, order(bare)), out_b, block_bytes=block)
            assert got["path_taken"] == ref["path_taken"] == label
            assert (got["exponent_rows"], ref["exponent_rows"]) == (n, 0)
            assert got["qty_e8_sum"] == ref["qty_e8_sum"] == want_e8
            assert (out_a / got["output_name"]).read_bytes() == (out_b / ref["output_name"]).read_bytes()
            assert table_rows(out_a / got["output_name"]) == oracle_table(bare)
            differ = {k for k in got if got[k] != ref[k]}
            assert differ - {"source_bytes"} == {"exponent_rows", "source_sha256"}


def test_zeros_at_the_end_of_a_long_size_change_nothing(tmp_path: Path) -> None:
    """Alone and beside sizes with an exponent in the same block, which are the only ones that are counted."""

    def _rows(sizes: list[str]) -> list[list[str]]:
        return [[str(i), "0.07", size, str(i), str(i), str(T + i), "true"] for i, size in enumerate(sizes, start=5)]

    both = {**LONG_SIZES, **EXPONENT_SIZES}
    for label, texts, n in (("long", list(LONG_SIZES), 0), ("mixed", [*both, "3.50000000"], len(EXPONENT_SIZES))):
        for block in (256, DEFAULT_BLOCK_BYTES):
            out_a, out_b = out_dir(tmp_path, f"{label}_{block}_a"), out_dir(tmp_path, f"{label}_{block}_b")
            plain = _rows([both.get(x, "3.5") for x in texts])
            got = reduce_zip(make_zip(tmp_path / f"{label}_{block}", NAME, _rows(texts)), out_a, block_bytes=block)
            ref = reduce_zip(make_zip(tmp_path / f"{label}_{block}_ref", NAME, plain), out_b, block_bytes=block)
            assert (got["exponent_rows"], ref["exponent_rows"]) == (n, 0)
            assert got["qty_e8_sum"] == ref["qty_e8_sum"] == sum(int(Decimal(r[2]).scaleb(8)) for r in plain)
            assert got["output_sha256"] == ref["output_sha256"]
            assert table_rows(out_a / got["output_name"]) == oracle_table(plain)


def test_one_row_written_in_both_ways_is_one_row(tmp_path: Path) -> None:
    row = ["7", "0.07", "1.2345678E7", "1", "1", str(T + 7), "true"]
    twin = [*row[:2], "12345678", *row[3:]]
    manifest = reduce_zip(make_zip(tmp_path / "a", NAME, [row, twin, row]), out_dir(tmp_path, "a_out"))
    assert (manifest["rows"], manifest["duplicate_rows_dropped"], manifest["exponent_rows"]) == (1, 2, 2)
    other = [*row[:2], "12345679", *row[3:]]
    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "b", NAME, [row, other]), out_dir(tmp_path, "b_out"))


@pytest.mark.parametrize(
    "size",
    [
        "1E7",
        "1.E7",
        ".1E7",
        "1.0e7",
        "1.0E+7",
        "1.0E-7",
        "1.0E0",
        "1.0E07",
        "1.0E",
        "0.5E7",
        "0.0E7",
        "12.3E7",
        "+1.0E7",
        "-1.0E7",
        "1.0E7 ",
        " 1.0E7",
        "1.0E7L",
        "1.0E7.0",
        "1,0E7",
        "1.0E15",
        "1.0E99",
        "1.0E100",
        "1.234567890123456E15",
        "1.2345678901E1",
        "NaN",
        "Infinity",
        "12345678.12345678",
        "123456789012345.5",
        "1234567890123450",
        "1234567890123456.0",
        "12345678.000000000",
        "12345678.0000000 ",
        "+12345678.00000000",
        "1.2345678E7.00000000",
    ],
)
def test_other_ways_of_writing_a_size_stay_refused(tmp_path: Path, size: str) -> None:
    good = [["5", "0.07", "1.0E7", "1", "1", str(T + 5), "true"], ["7", "0.07", "2.5", "3", "3", str(T + 7), "true"]]
    out = out_dir(tmp_path)
    with pytest.raises(FormatError):
        reduce_zip(
            make_zip(tmp_path / "a", NAME, [good[0], ["6", "0.07", size, "2", "2", str(T + 6), "true"], good[1]]), out
        )
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("price", ["1.6E4", "1.0E7", "1.2345678E7", "12345678.00000000"])
def test_a_price_with_an_exponent_stays_refused(tmp_path: Path, price: str) -> None:
    out = out_dir(tmp_path)
    for size in ("1.0", "1.0E7"):
        with pytest.raises(FormatError):
            reduce_zip(make_zip(tmp_path / size, NAME, [["5", price, size, "1", "1", str(T + 5), "true"]]), out)
    assert list(out.iterdir()) == []


def test_existing_output_is_never_overwritten(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    manifest = reduce_zip(zip_path, out)
    parquet = out / manifest["output_name"]
    before = (parquet.read_bytes(), parquet.with_suffix(".json").read_bytes())
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, out)
    assert (parquet.read_bytes(), parquet.with_suffix(".json").read_bytes()) == before

    only_manifest = out_dir(tmp_path, "only_manifest")
    (only_manifest / "BTCUSDT-aggTrades-2023-01.json").write_text("{}")
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, only_manifest)
    assert [p.name for p in only_manifest.iterdir()] == ["BTCUSDT-aggTrades-2023-01.json"]


def test_gap_list_is_truncated_at_its_limit(tmp_path: Path) -> None:
    rows = [[str(10 + 3 * i), "5.0", "1.0", str(i), str(i), str(T + i), "true"] for i in range(6)]
    zip_path = make_zip(tmp_path / "src", "XRPUSDT-aggTrades-2023-05.zip", rows)
    manifest = reduce_zip(zip_path, out_dir(tmp_path), gap_list_limit=2)
    assert (manifest["id_gaps"], manifest["ids_missing"]) == (5, 10)
    assert manifest["id_gap_list"] == [[10, 13, T, T + 1], [13, 16, T + 1, T + 2]]
    assert manifest["id_gap_list_truncated"] is True
    assert manifest["rows_outside_period"] == 6


def test_link_to_a_file_of_another_name_is_refused(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    real = make_zip(tmp_path / "src", "BTCUSDT-aggTrades-2023-03.zip", HAND_ROWS)
    link = real.with_name("BTCUSDT-aggTrades-2023-04.zip")
    link.symlink_to(real)
    link.with_name(f"{link.name}.CHECKSUM").write_text(f"{sha256_file(real)}  {link.name}\n")
    with pytest.raises(RefusedName):
        reduce_zip(link, out)
    folder = tmp_path / "src" / "BTCUSDT-aggTrades-2023-05.zip"
    folder.mkdir()
    with pytest.raises(RefusedName):
        reduce_zip(folder, out)
    assert list(out.iterdir()) == []


def test_read_trades_refuses_a_changed_or_orphan_file(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, HAND_ROWS), out)
    parquet = out / manifest["output_name"]
    manifest_path = parquet.with_suffix(".json")
    assert read_trades(parquet).num_rows == 10

    good = parquet.read_bytes()
    parquet.write_bytes(good + b"x")
    with pytest.raises(FormatError):
        read_trades(parquet)
    parquet.write_bytes(good)

    manifest_path.write_text(json.dumps({**manifest, "source_name": "BTCUSDT-aggTrades-2025-01.zip"}))
    with pytest.raises(RefusedPeriod):
        read_trades(parquet)
    manifest_path.write_text(json.dumps({**manifest, "output_name": "other.parquet"}))
    with pytest.raises(FormatError):
        read_trades(parquet)
    manifest_path.unlink()
    with pytest.raises(FormatError):
        read_trades(parquet)


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    assert main(["reduce", "--zip", str(zip_path), "--out", str(out)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    summary = json.loads(lines[0])
    assert summary == {
        "source_name": NAME,
        "rows": 10,
        "id_gaps": 1,
        "time_reversals": 1,
        "path_taken": "streamed",
        "output_name": "BTCUSDT-aggTrades-2023-01.parquet",
        "output_sha256": sha256_file(out / "BTCUSDT-aggTrades-2023-01.parquet"),
    }

    assert main(["reduce", "--zip", str(tmp_path / "BTCUSDT-aggTrades-2025-01.zip"), "--out", str(out)]) == 2
    assert capsys.readouterr().err.startswith("REFUSED RefusedPeriod:")
    assert main(["reduce", "--zip", str(tmp_path / "BTCUSDT-trades-2023-01.zip"), "--out", str(out)]) == 2
    assert capsys.readouterr().err.startswith("REFUSED RefusedName:")

    bad = make_zip(tmp_path / "bad", NAME, HAND_ROWS, checksum=False)
    bad.with_name(f"{NAME}.CHECKSUM").write_text(f"{'a' * 64}  {NAME}\n")
    bad_out = out_dir(tmp_path, "bad_out")
    assert main(["reduce", "--zip", str(bad), "--out", str(bad_out)]) == 4
    assert capsys.readouterr().err.startswith("REFUSED ChecksumError:")
    assert main(["reduce", "--zip", str(make_zip(tmp_path / "f", NAME, [["x"]])), "--out", str(bad_out)]) == 5
    assert capsys.readouterr().err.startswith("REFUSED FormatError:")
    assert main(["reduce", "--zip", str(zip_path), "--out", str(out)]) == 6
    assert capsys.readouterr().err.startswith("REFUSED OutputExists:")


# Added after the first Codex code review (2026-12-22).


def test_quantities_are_kept_and_summed_exactly(tmp_path: Path) -> None:
    texts = ["0.00000001", "123456789.123456", "99999999999", "4500000000.1", "0.10000000", "7"]
    prices = ["0.00001234", "104999.90", "1", "65000.1", "0.5", "123456789012345"]
    rows = [
        [str(i + 1), p, q, str(i), str(i), str(T + i), "true"]
        for i, (p, q) in enumerate(zip(prices, texts, strict=True))
    ]
    zip_path = make_zip(tmp_path / "src", NAME, rows)
    want_e8 = sum(int(Decimal(q).scaleb(8)) for q in texts)
    assert want_e8 == 1 + 12345678912345600 + 9999999999900000000 + 450000000010000000 + 10000000 + 700000000
    for idx, force in enumerate((False, True)):
        out = out_dir(tmp_path, f"out_{idx}")
        manifest = reduce_zip(zip_path, out, _force_sorted=force)
        assert manifest["qty_e8_sum"] == want_e8
        got = table_rows(out / manifest["output_name"])
        assert [repr(r[3]) for r in got] == [repr(float(q)) for q in texts]
        assert [Decimal(repr(r[3])) for r in got] == [Decimal(q) for q in texts]
        assert [Decimal(repr(r[2])) for r in got] == [Decimal(p) for p in prices]


def test_span_total_does_not_overflow(tmp_path: Path) -> None:
    big = 2**62
    rows = [
        ["1", "5.0", "1", "0", str(big), str(T), "true"],
        ["2", "5.0", "1", str(big + 1), str(2 * big - 1), str(T + 1), "true"],
    ]
    zip_path = make_zip(tmp_path / "src", NAME, rows, header=False)
    for idx, block in enumerate((80, DEFAULT_BLOCK_BYTES)):
        manifest = reduce_zip(zip_path, out_dir(tmp_path, f"out_{idx}"), block_bytes=block)
        assert manifest["trade_ids_sum"] == 2 * big


def test_crlf_and_blank_last_line_give_the_same_table(tmp_path: Path) -> None:
    base = reduce_zip(make_zip(tmp_path / "base", NAME, HAND_ROWS), out_dir(tmp_path, "out_base"))
    text = "\r\n".join([",".join(CSV_COLUMNS)] + [",".join(r) for r in HAND_ROWS]) + "\r\n\r\n"
    folder = tmp_path / "crlf"
    folder.mkdir()
    zip_path = folder / NAME
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(f"{Path(NAME).stem}.csv", text)
    zip_path.with_name(f"{NAME}.CHECKSUM").write_text(f"{sha256_file(zip_path)}  {NAME}\n")
    manifest = reduce_zip(zip_path, out_dir(tmp_path, "out_crlf"))
    assert manifest["output_sha256"] == base["output_sha256"]
    assert manifest["rows"] == 10


def test_encodings_and_schema_of_the_written_file(tmp_path: Path) -> None:
    out = out_dir(tmp_path, "symbol=BTCUSDT")
    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, random_rows(300, 68004)), out)
    parquet = out / manifest["output_name"]
    meta = pq.ParquetFile(parquet).metadata
    group = meta.row_group(0)
    by_name = {group.column(i).path_in_schema: group.column(i) for i in range(group.num_columns)}
    assert list(by_name) == list(TRADE_COLUMNS)
    assert "DELTA_BINARY_PACKED" in by_name["id"].encodings
    assert "DELTA_BINARY_PACKED" in by_name["t"].encodings
    assert any("DICTIONARY" in enc for enc in by_name["price"].encodings)
    assert all(col.compression == "ZSTD" for col in by_name.values())
    table = read_trades(parquet)
    assert table.column_names == list(TRADE_COLUMNS)
    assert [str(f.type) for f in table.schema] == ["int64", "int64", "double", "double", "bool"]


def test_duplicate_id_differing_only_in_side_is_refused(tmp_path: Path) -> None:
    rows = [list(r) for r in HAND_ROWS]
    flipped = list(HAND_ROWS[3])
    flipped[6] = "true"
    out = out_dir(tmp_path)
    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "src", NAME, [*rows, flipped]), out)
    assert list(out.iterdir()) == []


def test_a_parquet_file_alone_blocks_the_output(tmp_path: Path) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    (out / "BTCUSDT-aggTrades-2023-01.parquet").write_bytes(b"old")
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, out)
    assert (out / "BTCUSDT-aggTrades-2023-01.parquet").read_bytes() == b"old"
    assert [p.name for p in out.iterdir()] == ["BTCUSDT-aggTrades-2023-01.parquet"]


@pytest.mark.parametrize("staging", [".BTCUSDT-aggTrades-2023-01.parquet.tmp", ".BTCUSDT-aggTrades-2023-01.json.tmp"])
def test_an_existing_staging_file_is_never_written_or_removed(tmp_path: Path, staging: str) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    (out / staging).write_bytes(b"other run")
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, out)
    assert [p.name for p in out.iterdir()] == [staging]
    assert (out / staging).read_bytes() == b"other run"


def test_a_failure_after_staging_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)

    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("manifest cannot be written")

    monkeypatch.setattr(aggtrades.json, "dumps", boom)
    with pytest.raises(RuntimeError):
        reduce_zip(zip_path, out)
    assert list(out.iterdir()) == []

    monkeypatch.undo()
    calls: list[Path] = []
    real_publish = aggtrades._publish

    def fail_second(staged: Path, final: Path) -> None:
        calls.append(final)
        if len(calls) == 2:
            raise OSError("no space left")
        real_publish(staged, final)

    monkeypatch.setattr(aggtrades, "_publish", fail_second)
    with pytest.raises(OSError, match="no space left"):
        reduce_zip(zip_path, out)
    assert [p.name for p in calls] == ["BTCUSDT-aggTrades-2023-01.parquet", "BTCUSDT-aggTrades-2023-01.json"]
    assert list(out.iterdir()) == []


def test_a_refused_name_touches_no_file_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("file system call before the name was checked")

    for method in ("resolve", "exists", "is_file", "is_dir", "stat", "open", "read_text"):
        monkeypatch.setattr(Path, method, forbidden)
    for name, exc in (("BTCUSDT-aggTrades-2025-01.zip", RefusedPeriod), ("BTCUSDT-trades-2023-01.zip", RefusedName)):
        with pytest.raises(exc):
            reduce_zip(tmp_path / name, tmp_path)
        with pytest.raises(exc):
            verify_checksum(tmp_path / name)
    monkeypatch.undo()


@pytest.mark.parametrize("unordered", [False, True])
def test_a_sealed_row_late_in_the_file_removes_what_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unordered: bool
) -> None:
    monkeypatch.setattr(aggtrades, "ROW_GROUP_ROWS", 7)
    last = 1735689599000
    rows = [[str(i + 1), "5.0", "1.0", str(i), str(i), str(last - 500 + i), "true"] for i in range(400)]
    rows.append(["401", "5.0", "1.0", "400", "400", "1735689600000", "true"])
    if unordered:
        rows[10], rows[11] = rows[11], rows[10]
    out = out_dir(tmp_path)
    with pytest.raises(RefusedPeriod):
        reduce_zip(make_zip(tmp_path / "src", "BTCUSDT-aggTrades-2024-12.zip", rows), out, block_bytes=512)
    assert list(out.iterdir()) == []


def test_manifest_names_the_pyarrow_version(tmp_path: Path) -> None:
    import pyarrow

    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, HAND_ROWS), out_dir(tmp_path))
    assert manifest["pyarrow_version"] == pyarrow.__version__


# Added after the second Codex code review (2026-12-22).


@pytest.mark.parametrize("fail_at", [1, 2])
def test_a_staging_name_that_cannot_be_removed_leaves_a_complete_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_unlink = Path.unlink
    seen: list[str] = []

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".tmp"):
            seen.append(self.name)
            if len(seen) == fail_at:
                raise OSError("cannot remove")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    manifest = reduce_zip(zip_path, out)
    monkeypatch.undo()
    names = sorted(p.name for p in out.iterdir())
    assert "BTCUSDT-aggTrades-2023-01.json" in names
    assert "BTCUSDT-aggTrades-2023-01.parquet" in names
    assert len(names) == 3
    assert table_rows(out / manifest["output_name"]) == HAND_TABLE


def test_read_trades_refuses_a_row_outside_the_design_years(tmp_path: Path) -> None:
    import pyarrow as pa

    out = out_dir(tmp_path)
    manifest = reduce_zip(make_zip(tmp_path / "src", "BTCUSDT-aggTrades-2024-12.zip", HAND_ROWS_2024), out)
    parquet = out / manifest["output_name"]
    table = read_trades(parquet)
    late = table.set_column(1, "t", pa.array([1735689600000] * table.num_rows, pa.int64()))
    pq.write_table(late, parquet)
    stored = json.loads(parquet.with_suffix(".json").read_text())
    parquet.with_suffix(".json").write_text(json.dumps({**stored, "output_sha256": sha256_file(parquet)}))
    with pytest.raises(RefusedPeriod):
        read_trades(parquet)


def test_quantity_column_is_dictionary_encoded(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, random_rows(300, 68005)), out)
    group = pq.ParquetFile(out / manifest["output_name"]).metadata.row_group(0)
    qty = next(group.column(i) for i in range(group.num_columns) if group.column(i).path_in_schema == "qty")
    assert any("DICTIONARY" in enc for enc in qty.encodings)


# Added after the third Codex code review (2026-12-22).


def test_a_link_that_reports_an_error_but_was_made_counts_as_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_link = os.link

    def link_then_fail(src: Path, dst: Path) -> None:
        real_link(src, dst)
        raise OSError("reported late")

    monkeypatch.setattr(aggtrades.os, "link", link_then_fail)
    manifest = reduce_zip(zip_path, out)
    monkeypatch.undo()
    assert sorted(p.name for p in out.iterdir()) == [
        "BTCUSDT-aggTrades-2023-01.json",
        "BTCUSDT-aggTrades-2023-01.parquet",
    ]
    assert table_rows(out / manifest["output_name"]) == HAND_TABLE


def test_a_failed_roll_back_names_the_file_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_publish = aggtrades._publish
    real_unlink = Path.unlink
    calls: list[Path] = []

    def fail_second(staged: Path, final: Path) -> None:
        calls.append(final)
        if len(calls) == 2:
            raise OSError("no space left")
        real_publish(staged, final)

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "BTCUSDT-aggTrades-2023-01.parquet":
            raise PermissionError("read-only")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(aggtrades, "_publish", fail_second)
    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(OSError, match="no space left") as caught:
        reduce_zip(zip_path, out)
    monkeypatch.undo()
    assert [p.name for p in out.iterdir()] == ["BTCUSDT-aggTrades-2023-01.parquet"]
    assert any("remove by hand" in note for note in caught.value.__notes__)
    with pytest.raises(FormatError):
        read_trades(out / "BTCUSDT-aggTrades-2023-01.parquet")
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, out)


# Added after the fourth Codex code review (2026-12-22).


def test_an_interrupt_after_the_second_link_keeps_the_complete_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_publish = aggtrades._publish
    calls: list[Path] = []

    def publish_then_interrupt(staged: Path, final: Path) -> None:
        real_publish(staged, final)
        calls.append(final)
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(aggtrades, "_publish", publish_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        reduce_zip(zip_path, out)
    monkeypatch.undo()
    assert sorted(p.name for p in out.iterdir()) == [
        "BTCUSDT-aggTrades-2023-01.json",
        "BTCUSDT-aggTrades-2023-01.parquet",
    ]
    assert table_rows(out / "BTCUSDT-aggTrades-2023-01.parquet") == HAND_TABLE


def test_an_interrupt_after_the_first_link_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_publish = aggtrades._publish

    def publish_then_interrupt(staged: Path, final: Path) -> None:
        real_publish(staged, final)
        raise KeyboardInterrupt

    monkeypatch.setattr(aggtrades, "_publish", publish_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        reduce_zip(zip_path, out)
    monkeypatch.undo()
    assert list(out.iterdir()) == []


def test_an_existing_final_name_at_link_time_is_not_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path = make_zip(tmp_path / "src", NAME, HAND_ROWS)
    out = out_dir(tmp_path)
    real_publish = aggtrades._publish

    def other_run_first(staged: Path, final: Path) -> None:
        if final.suffix == ".json":
            final.write_bytes(b"other run")
        real_publish(staged, final)

    monkeypatch.setattr(aggtrades, "_publish", other_run_first)
    with pytest.raises(OutputExists):
        reduce_zip(zip_path, out)
    monkeypatch.undo()
    assert [p.name for p in out.iterdir()] == ["BTCUSDT-aggTrades-2023-01.json"]
    assert (out / "BTCUSDT-aggTrades-2023-01.json").read_bytes() == b"other run"


# Added after the source mutant run of 2026-12-23 (five mutants had survived).


def test_an_adjacent_repeated_row_is_dropped_on_the_sorted_path(tmp_path: Path) -> None:
    rows = [list(r) for r in HAND_ROWS]
    repeated = [*rows[:4], list(rows[3]), *rows[4:]]
    base = reduce_zip(make_zip(tmp_path / "base", NAME, rows), out_dir(tmp_path, "out_base"))
    out = out_dir(tmp_path)
    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, repeated), out)
    assert manifest["path_taken"] == "sorted"
    assert manifest["rows_out_of_order"] == 1
    assert manifest["duplicate_rows_dropped"] == 1
    assert (manifest["rows_in"], manifest["rows"]) == (11, 10)
    assert manifest["output_sha256"] == base["output_sha256"]
    assert table_rows(out / manifest["output_name"]) == HAND_TABLE


def test_duplicate_id_differing_only_in_time_is_refused(tmp_path: Path) -> None:
    other_time = list(HAND_ROWS[3])
    other_time[5] = str(int(other_time[5]) + 1)
    out = out_dir(tmp_path)
    with pytest.raises(FormatError):
        reduce_zip(make_zip(tmp_path / "src", NAME, [*HAND_ROWS, other_time]), out)
    assert list(out.iterdir()) == []


def test_earliest_and_latest_time_are_found_in_any_batch(tmp_path: Path) -> None:
    rows = [[str(i + 1), "5.0", "1.0", str(i), str(i), str(T + 50_000 + i), "true"] for i in range(200)]
    rows[150][5] = str(T + 7)
    rows[20][5] = str(T + 90_000)
    zip_path = make_zip(tmp_path / "src", NAME, rows)
    for idx, block in enumerate((256, DEFAULT_BLOCK_BYTES)):
        manifest = reduce_zip(zip_path, out_dir(tmp_path, f"out_{idx}"), block_bytes=block)
        assert (manifest["t_min_ms"], manifest["t_max_ms"]) == (T + 7, T + 90_000)
        assert manifest["time_reversals"] == 2


def test_ids_out_of_order_only_at_the_border_of_two_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _rows(ids: list[int]) -> list[list[str]]:  # every line has the same length, so the blocks do not move
        return [[str(i), "5.0", "1.0", "1", "1", str(T + 50_000 + i), "true"] for i in ids]

    real, blocks = aggtrades._iter_csv_batches, []

    def _watched(*args: object, **kwargs: object) -> Iterator[Any]:
        for arrays, qty_e8, n_exponent in real(*args, **kwargs):
            blocks.append([int(i) for i in arrays[0]])
            yield arrays, qty_e8, n_exponent

    monkeypatch.setattr(aggtrades, "_iter_csv_batches", _watched)
    ids = list(range(1_000_000, 1_000_400))
    ordered = reduce_zip(make_zip(tmp_path / "a", NAME, _rows(ids)), out_dir(tmp_path, "out_a"), block_bytes=1024)
    assert ordered["path_taken"] == "streamed"
    border = len(blocks[0])
    assert 1 < border < len(ids)

    blocks.clear()
    turned = _rows(ids[-border:] + ids[:-border])
    out = out_dir(tmp_path, "out_b")
    manifest = reduce_zip(make_zip(tmp_path / "b", NAME, turned), out, block_bytes=1024)
    assert blocks[0] == ids[-border:]
    assert blocks[1][0] == ids[0]
    assert (manifest["path_taken"], manifest["rows_out_of_order"]) == ("sorted", 1)
    assert manifest["output_sha256"] == ordered["output_sha256"]


def test_rows_outside_their_month_are_counted(tmp_path: Path) -> None:
    start, end = 1675209600000, 1677628800000  # 2023-02-01 and 2023-03-01, 00:00 UTC
    times = [start - 1, start, end - 1, end, end + 5]
    rows = [[str(i + 1), "5.0", "1.0", str(i), str(i), str(t), "true"] for i, t in enumerate(times)]
    manifest = reduce_zip(make_zip(tmp_path / "src", "BTCUSDT-aggTrades-2023-02.zip", rows), out_dir(tmp_path))
    assert (manifest["period_start_ms"], manifest["period_end_ms"]) == (start, end)
    assert (manifest["rows"], manifest["rows_outside_period"]) == (5, 3)


def test_read_trades_refuses_a_valid_file_with_other_bytes(tmp_path: Path) -> None:
    out = out_dir(tmp_path)
    manifest = reduce_zip(make_zip(tmp_path / "src", NAME, HAND_ROWS), out)
    parquet = out / manifest["output_name"]
    table = read_trades(parquet)
    pq.write_table(table, parquet, compression="snappy")
    assert sha256_file(parquet) != manifest["output_sha256"]
    assert pq.read_table(parquet).num_rows == 10
    with pytest.raises(FormatError):
        read_trades(parquet)
