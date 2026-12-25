"""Tests for horizon.st1.fillorders: stream checks, posting times, order scoring and distributions."""

import calendar
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.st1.aggtrades import (
    CSV_COLUMNS,
    DESIGN_END_MS,
    DESIGN_FIRST_MS,
    TRADE_COLUMNS,
    FormatError,
    RefusedPeriod,
    parse_source_name,
    read_trades,
    reduce_zip,
)
from horizon.st1.fillorders import (
    POST_SEED,
    CoinOrders,
    CoverageError,
    StreamError,
    coin_files,
    iter_rows,
    posting_times,
    score_coin,
)

HOUR_MS = 3_600_000
MARK_OFFSETS_MS = (60_000, 300_000, 900_000, 3_600_000)
MARK_MINUTES = (1, 5, 15, 60)
REST_WINDOWS_S = (10, 60, 300)
ALL_STATUSES = frozenset(
    {
        "seller_print",
        "buyer_print",
        "crossed",
        "gap",
        "cut_off",
        "coverage_unknown",
        "filled",
        "unfilled",
    }
)
ORDERS_SCHEMA = pa.schema(
    [
        ("coin", pa.int8()),
        ("t", pa.int64()),
        ("side", pa.string()),
        ("window_s", pa.int16()),
        ("status", pa.string()),
        ("price", pa.float64()),
        ("touch_through", pa.bool_()),
        ("touch_at", pa.bool_()),
        ("fill_rt", pa.int64()),
        ("ref_1", pa.float64()),
        ("age_1", pa.int64()),
        ("gap_1", pa.bool_()),
        ("loss_1", pa.float64()),
        ("ref_5", pa.float64()),
        ("age_5", pa.int64()),
        ("gap_5", pa.bool_()),
        ("loss_5", pa.float64()),
        ("ref_15", pa.float64()),
        ("age_15", pa.int64()),
        ("gap_15", pa.bool_()),
        ("loss_15", pa.float64()),
        ("ref_60", pa.float64()),
        ("age_60", pa.int64()),
        ("gap_60", pa.bool_()),
        ("loss_60", pa.float64()),
    ]
)
_TRADE_SCHEMA = pa.schema(
    list(zip(TRADE_COLUMNS, (pa.int64(), pa.int64(), pa.float64(), pa.float64(), pa.bool_()), strict=True))
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _reduce_rows(
    tmp_path: Path,
    out_dir: Path,
    zip_name: str,
    rows: list[tuple[int, int, float, float, bool]],
    tag: str = "src",
) -> Path:
    """Create a real reduced Parquet+manifest pair via aggtrades.reduce_zip."""
    src_dir = tmp_path / tag
    src_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = src_dir / zip_name
    lines = [",".join(CSV_COLUMNS)]
    for idx, (agg_id, t_ms, price, qty, maker) in enumerate(rows):
        tid = 1000 + idx
        lines.append(f"{agg_id},{price:.8f},{qty:.8f},{tid},{tid},{t_ms},{'true' if maker else 'false'}")
    payload = ("\n".join(lines) + "\n").encode("ascii")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{zip_path.stem}.csv", payload)
    zip_path.with_name(f"{zip_name}.CHECKSUM").write_text(f"{_sha256_file(zip_path)}  {zip_name}\n", encoding="ascii")
    manifest = reduce_zip(zip_path, out_dir)
    return out_dir / manifest["output_name"]


def _write_reduced_file(
    out_dir: Path,
    zip_name: str,
    rows: list[tuple[int, int, float, float, bool]],
    *,
    row_group_size: int = 1000,
    write_manifest: bool = True,
) -> Path:
    """Write a Parquet file with configurable row_group_size and a manifest accepted by read_trades."""
    out_dir.mkdir(parents=True, exist_ok=True)
    src = parse_source_name(zip_name)
    parquet_name = f"{src.symbol}-aggTrades-{src.period}.parquet"
    parquet_path = out_dir / parquet_name
    arrays = [
        pa.array([r[0] for r in rows], type=pa.int64()),
        pa.array([r[1] for r in rows], type=pa.int64()),
        pa.array([r[2] for r in rows], type=pa.float64()),
        pa.array([r[3] for r in rows], type=pa.float64()),
        pa.array([r[4] for r in rows], type=pa.bool_()),
    ]
    table = pa.Table.from_arrays(arrays, schema=_TRADE_SCHEMA)
    pq.write_table(table, parquet_path, row_group_size=row_group_size, compression="zstd")
    if write_manifest:
        manifest = {
            "reducer_version": 2,
            "pyarrow_version": pa.__version__,
            "source_name": zip_name,
            "source_sha256": "0" * 64,
            "source_bytes": 1,
            "checksum_verified": True,
            "symbol": src.symbol,
            "cadence": src.cadence,
            "period": src.period,
            "period_start_ms": src.start_ms,
            "period_end_ms": src.end_ms,
            "header_present": True,
            "path_taken": "streamed",
            "rows_in": len(rows),
            "duplicate_rows_dropped": 0,
            "rows": len(rows),
            "rows_out_of_order": 0,
            "first_id": rows[0][0] if rows else 0,
            "last_id": rows[-1][0] if rows else 0,
            "t_min_ms": min(r[1] for r in rows) if rows else 0,
            "t_max_ms": max(r[1] for r in rows) if rows else 0,
            "time_reversals": 0,
            "id_gaps": 0,
            "ids_missing": 0,
            "id_gap_list": [],
            "id_gap_list_truncated": False,
            "rows_outside_period": 0,
            "qty_e8_sum": 0,
            "trade_ids_sum": len(rows),
            "exponent_rows": 0,
            "columns": list(TRADE_COLUMNS),
            "output_name": parquet_name,
            "output_sha256": _sha256_file(parquet_path),
            "output_bytes": parquet_path.stat().st_size,
        }
        parquet_path.with_suffix(".json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="ascii")
    return parquet_path


def _ref_posting_times(seed: int, coin_index: int, hour: int) -> list[int]:
    arr = np.random.default_rng([seed, coin_index, hour]).choice(3600, size=6, replace=False)
    return sorted(int(x) for x in arr)


def _ref_score_coin(
    raw_rows: list[tuple[int, int, float, float, bool]],
    *,
    coin_index: int,
    seed: int,
    first_hour: int,
    last_hour: int,
) -> list[dict[str, Any]]:
    """Slow literal reference from section 3 using plain Python lists and loops only."""
    stream: list[dict[str, Any]] = []
    prev_rt: int | None = None
    prev_id: int | None = None
    for agg_id, t_ms, price, _qty, maker in raw_rows:
        rt = t_ms if prev_rt is None else max(prev_rt, t_ms)
        gap = False if prev_id is None else (agg_id != prev_id + 1)
        stream.append({"id": agg_id, "rt": rt, "price": price, "buyer_maker": maker, "gap": gap})
        prev_rt = rt
        prev_id = agg_id

    out: list[dict[str, Any]] = []
    for hour in range(first_hour, last_hour + 1):
        for sec in _ref_posting_times(seed, coin_index, hour):
            t_post = DESIGN_FIRST_MS + hour * HOUR_MS + sec * 1000
            if t_post + 300_000 + 3_600_000 >= DESIGN_END_MS:
                continue

            b: float | None = None
            a: float | None = None
            has_lookback_gap = False
            has_at_t_gap = False
            for row in stream:
                rt = row["rt"]
                if t_post - 10_000 <= rt < t_post:
                    if row["buyer_maker"]:
                        b = row["price"]
                    else:
                        a = row["price"]
                    if row["gap"]:
                        has_lookback_gap = True
                elif rt == t_post and row["gap"]:
                    has_at_t_gap = True

            if b is None:
                invalid_status: str | None = "seller_print"
            elif a is None:
                invalid_status = "buyer_print"
            elif b >= a:
                invalid_status = "crossed"
            elif has_lookback_gap:
                invalid_status = "gap"
            else:
                invalid_status = None

            for side in ("buy", "sell"):
                order_price = b if side == "buy" else a
                want_maker = side == "buy"
                for window_s in REST_WINDOWS_S:
                    row_dict: dict[str, Any] = {
                        "coin": coin_index,
                        "t": t_post,
                        "side": side,
                        "window_s": window_s,
                        "status": None,
                        "price": order_price,
                        "touch_through": None,
                        "touch_at": None,
                        "fill_rt": None,
                    }
                    for m in MARK_MINUTES:
                        row_dict[f"ref_{m}"] = None
                        row_dict[f"age_{m}"] = None
                        row_dict[f"gap_{m}"] = None
                        row_dict[f"loss_{m}"] = None

                    if invalid_status is not None:
                        row_dict["status"] = invalid_status
                        out.append(row_dict)
                        continue

                    assert order_price is not None
                    if has_at_t_gap:
                        row_dict["status"] = "cut_off"
                        row_dict["touch_through"] = False
                        row_dict["touch_at"] = False
                        out.append(row_dict)
                        continue

                    w_end_ms = t_post + window_s * 1000
                    window_indices: list[int] = []
                    first_after_idx: int | None = None
                    for idx, row in enumerate(stream):
                        rt = row["rt"]
                        if t_post < rt <= w_end_ms:
                            window_indices.append(idx)
                        elif rt > w_end_ms:
                            first_after_idx = idx
                            break

                    status: str | None = None
                    deciding_pos: int | None = None
                    fill_idx: int | None = None
                    for pos, idx in enumerate(window_indices):
                        row = stream[idx]
                        if row["gap"]:
                            status = "cut_off"
                            deciding_pos = pos
                            break
                        if row["buyer_maker"] == want_maker and (
                            (side == "buy" and row["price"] < order_price)
                            or (side == "sell" and row["price"] > order_price)
                        ):
                            status = "filled"
                            deciding_pos = pos
                            fill_idx = idx
                            break

                    if status is None:
                        if first_after_idx is not None and stream[first_after_idx]["gap"]:
                            status = "coverage_unknown"
                        else:
                            status = "unfilled"
                        touch_indices = window_indices
                    else:
                        assert deciding_pos is not None
                        touch_indices = window_indices[: deciding_pos + 1]

                    touch_through = False
                    touch_at = False
                    for idx in touch_indices:
                        row = stream[idx]
                        if row["buyer_maker"] == want_maker:
                            p = row["price"]
                            if p == order_price:
                                touch_at = True
                                touch_through = True
                            elif (side == "buy" and p < order_price) or (side == "sell" and p > order_price):
                                touch_through = True

                    row_dict["status"] = status
                    row_dict["touch_through"] = touch_through
                    row_dict["touch_at"] = touch_at

                    if status == "filled":
                        assert fill_idx is not None
                        fill_rt = stream[fill_idx]["rt"]
                        row_dict["fill_rt"] = fill_rt
                        for m, off_ms in zip(MARK_MINUTES, MARK_OFFSETS_MS, strict=True):
                            mark = fill_rt + off_ms
                            ref_idx = fill_idx
                            for j in range(fill_idx, len(stream)):
                                if stream[j]["rt"] <= mark:
                                    ref_idx = j
                                else:
                                    break
                            ref_price = stream[ref_idx]["price"]
                            age = mark - stream[ref_idx]["rt"]
                            gap_between = any(stream[j]["gap"] for j in range(fill_idx + 1, ref_idx + 1))
                            loss = (
                                (order_price - ref_price) / order_price * 10000
                                if side == "buy"
                                else (ref_price - order_price) / order_price * 10000
                            )
                            row_dict[f"ref_{m}"] = ref_price
                            row_dict[f"age_{m}"] = age
                            row_dict[f"gap_{m}"] = gap_between
                            row_dict[f"loss_{m}"] = loss

                    out.append(row_dict)
    return out


def _assert_tables_equal(actual: pa.Table, expected_rows: list[dict[str, Any]]) -> None:
    assert actual.schema == ORDERS_SCHEMA
    actual_rows = actual.to_pylist()
    assert len(actual_rows) == len(expected_rows)
    for i, (got, want) in enumerate(zip(actual_rows, expected_rows, strict=True)):
        assert got == want, f"Row {i} mismatch:\n  got:  {got}\n  want: {want}"


def _make_nasty_stream(seed: int, coin_index: int, hours: int) -> list[tuple[int, int, float, float, bool]]:
    """Build a dense adversarial stream covering every status, ties, reversals, halts and exact boundaries."""
    rng = np.random.default_rng(seed)
    prices = [100.0, 100.1, 100.2, 100.3]
    rows: list[tuple[int, int, float, float, bool]] = []
    agg_id = 10_000
    t_cur = DESIGN_FIRST_MS

    # Gather scheduled posting times so we can place trades at exact boundaries and marks.
    posts: list[int] = []
    for h in range(hours):
        for s in _ref_posting_times(seed, coin_index, h):
            posts.append(DESIGN_FIRST_MS + h * HOUR_MS + s * 1000)

    # Pick dedicated windows around early posting times for a 2-hour halt (coverage_unknown) and missing prints.
    halt_post = posts[min(10, len(posts) - 1)]
    halt_start = halt_post + 1
    halt_end = halt_start + 2 * HOUR_MS

    buyer_only_post = posts[min(4, len(posts) - 1)]
    seller_only_post = posts[min(5, len(posts) - 1)]
    gap_lb_post = posts[min(3, len(posts) - 1)]

    def _suppressed(ts: int) -> bool:
        if halt_start <= ts < halt_end:
            return True
        if buyer_only_post - 10_000 <= ts < buyer_only_post:
            return True
        if seller_only_post - 10_000 <= ts < seller_only_post:
            return True
        if gap_lb_post - 10_000 <= ts < gap_lb_post:
            return True
        return False

    t_end = DESIGN_FIRST_MS + (hours + 2) * HOUR_MS
    while t_cur < t_end:
        if halt_start <= t_cur < halt_end:
            t_cur = halt_end
            agg_id += 3
            rows.append((agg_id, t_cur, 100.2, 1.0, True))
            continue

        burst = int(rng.integers(1, 5))
        for _ in range(burst):
            agg_id += 2 if rng.random() < 0.03 else 1
            stamp = t_cur - int(rng.integers(1, 400)) if rng.random() < 0.15 else t_cur
            stamp = max(DESIGN_FIRST_MS, stamp)
            if _suppressed(stamp):
                continue
            p = float(prices[int(rng.integers(0, len(prices)))])
            maker = bool(rng.integers(0, 2))
            rows.append((agg_id, stamp, p, 0.25, maker))

        t_cur += int(rng.integers(5_000, 25_000))

    # Inject exact boundary trades (t-10_000, t, t+W, mark), gap at t, crossed prints, and halt pre-prints.
    targets: list[tuple[int, float, bool, int]] = [
        (halt_post - 3_000, 100.0, True, 1),
        (halt_post - 2_000, 100.3, False, 1),
        (buyer_only_post - 2_000, 100.1, False, 1),  # seller_print
        (seller_only_post - 2_000, 100.1, True, 1),  # buyer_print
    ]
    for idx, p_ms in enumerate(posts[:4]):
        if idx == 0:
            targets.append((p_ms - 10_000, 100.1, True, 1))
            targets.append((p_ms - 10_000, 100.2, False, 1))
            targets.append((p_ms, 100.1, True, 1))
            targets.append((p_ms + 10_000, 100.0, True, 1))
            targets.append((p_ms + 10_000 + 60_000, 100.3, False, 1))
        elif idx == 1:
            targets.append((p_ms - 1_000, 100.0, True, 1))
            targets.append((p_ms - 500, 100.3, False, 1))
            targets.append((p_ms, 100.2, True, 2))  # gap right at rt == t
        elif idx == 2:
            targets.append((p_ms - 1_000, 100.3, True, 1))
            targets.append((p_ms - 500, 100.1, False, 1))  # crossed
            targets.append((p_ms + 300_000, 100.2, True, 1))
        elif idx == 3:
            targets.append((p_ms - 2_000, 100.0, True, 1))
            targets.append((p_ms - 1_000, 100.3, False, 2))  # gap in lookback

    merged: list[tuple[int, int, float, float, bool]] = []
    target_pos = 0
    targets.sort(key=lambda x: x[0])
    cur_id = 1000
    prev_raw_id: int | None = None
    row_i = 0
    while row_i < len(rows) or target_pos < len(targets):
        take_target = False
        if target_pos < len(targets):
            if row_i >= len(rows) or targets[target_pos][0] <= rows[row_i][1]:
                take_target = True
        if take_target:
            ts, pr, mk, id_step = targets[target_pos]
            target_pos += 1
            if halt_start <= ts < halt_end:
                continue
            cur_id += id_step
            merged.append((cur_id, max(DESIGN_FIRST_MS, ts), pr, 0.5, mk))
        else:
            raw_id, ts, pr, qty, mk = rows[row_i]
            row_i += 1
            step = 1 if prev_raw_id is None else max(1, raw_id - prev_raw_id)
            prev_raw_id = raw_id
            cur_id += step
            merged.append((cur_id, ts, pr, qty, mk))
    return merged


def test_post_seed_constant() -> None:
    assert POST_SEED == 20270401


@pytest.mark.parametrize("seed", [68000, 68042])
def test_random_nasty_streams_match_slow_reference(tmp_path: Path, seed: int) -> None:
    hours = 16
    raw_rows = _make_nasty_stream(seed, coin_index=3, hours=hours)
    out = tmp_path / f"out_{seed}"
    parquet = _reduce_rows(tmp_path, out, "BTCUSDT-aggTrades-2023-01.zip", raw_rows, tag=f"src_{seed}")
    assert read_trades(parquet).num_rows == len(raw_rows)

    result = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=3, seed=seed, first_hour=0, last_hour=hours - 1, partial=True
    )
    assert isinstance(result, CoinOrders)
    expected = _ref_score_coin(raw_rows, coin_index=3, seed=seed, first_hour=0, last_hour=hours - 1)
    _assert_tables_equal(result.orders, expected)

    statuses = set(result.orders.column("status").to_pylist())
    assert statuses == ALL_STATUSES


def test_border_hours_17542_and_17543(tmp_path: Path) -> None:
    # Find a seed in 68000..68999 where hour 17542 has both seconds < 3300 and seconds >= 3300.
    chosen_seed: int | None = None
    for s in range(68000, 69000):
        secs = posting_times(s, 0, 17542)
        if np.any(secs < 3300) and np.any(secs >= 3300):
            chosen_seed = s
            break
    assert chosen_seed is not None

    secs_42 = posting_times(chosen_seed, 0, 17542)
    assert list(secs_42) == _ref_posting_times(chosen_seed, 0, 17542)
    kept_42 = [int(x) for x in secs_42 if x < 3300]
    assert 0 < len(kept_42) < 6

    t_last_day = DESIGN_FIRST_MS + 17542 * HOUR_MS
    raw_rows = [
        (1, t_last_day + 1000, 100.0, 1.0, True),
        (2, t_last_day + 2000, 101.0, 1.0, False),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2024-12.zip", raw_rows)

    res_42 = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=chosen_seed, first_hour=17542, last_hour=17542, partial=True
    )
    assert res_42.orders.num_rows == len(kept_42) * 2 * 3
    assert sorted(set(res_42.orders.column("t").to_pylist())) == [t_last_day + s * 1000 for s in kept_42]

    res_43 = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=chosen_seed, first_hour=17543, last_hour=17543, partial=True
    )
    assert res_43.orders.schema == ORDERS_SCHEMA
    assert res_43.orders.num_rows == 0


def _single_post_setup(seed: int = 68100, hour: int = 0) -> tuple[int, int]:
    """Return (first_posting_time_ms, hour) for coin_index=0."""
    sec = int(posting_times(seed, 0, hour)[0])
    return DESIGN_FIRST_MS + hour * HOUR_MS + sec * 1000, hour


def test_hand_fill_touch_and_marks_with_self_ref_and_loss_signs(tmp_path: Path) -> None:
    seed = 68100
    t_post, hour = _single_post_setup(seed, 0)
    # Build trades around t_post:
    # b = 100.0 (seller), a = 102.0 (buyer)
    # At t_post + 5_000: buyer crosses at 102.0 (sell touch_at=True, touch_through=True, not filled)
    # At t_post + 8_000: seller crosses at 99.0 (buy filled at fill_rt = t_post + 8_000)
    # For buy fill at t_post + 8_000:
    #   mark_1 = t_post + 68_000 -> trade at t_post + 60_000, price 101.0 (buy gain -> negative loss)
    #   mark_5 = t_post + 308_000 -> trade at t_post + 300_000, price 98.0 (buy loss -> positive loss)
    #   mark_15 = t_post + 908_000 -> gap at t_post + 900_000, price 99.5 (gap_15=True)
    #   mark_60 = t_post + 3_608_000 -> no trade after mark_15, so ref_60 = 99.5, age_60 = 3_608_000 - 900_000
    # Also test a separate sell fill case where reference is the fill itself.
    rows = [
        (1, t_post - 5_000, 100.0, 1.0, True),
        (2, t_post - 4_000, 102.0, 1.0, False),
        (3, t_post + 5_000, 102.0, 1.0, False),
        (4, t_post + 8_000, 99.0, 1.0, True),
        (5, t_post + 60_000, 101.0, 1.0, False),
        (6, t_post + 300_000, 98.0, 1.0, True),
        (8, t_post + 900_000, 99.5, 1.0, False),  # gap row (id 7 missing)
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    table = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    # First posting time corresponds to rows 0..5 (buy 10,60,300; sell 10,60,300).
    buy_10 = table.to_pylist()[0]
    assert buy_10 == {
        "coin": 0,
        "t": t_post,
        "side": "buy",
        "window_s": 10,
        "status": "filled",
        "price": 100.0,
        "touch_through": True,
        "touch_at": False,
        "fill_rt": t_post + 8_000,
        "ref_1": 101.0,
        "age_1": 8_000,
        "gap_1": False,
        "loss_1": (100.0 - 101.0) / 100.0 * 10000,  # -100.0 bp (gain)
        "ref_5": 98.0,
        "age_5": 8_000,
        "gap_5": False,
        "loss_5": (100.0 - 98.0) / 100.0 * 10000,  # +200.0 bp (loss)
        "ref_15": 99.5,
        "age_15": 8_000,
        "gap_15": True,
        "loss_15": (100.0 - 99.5) / 100.0 * 10000,  # +50.0 bp
        "ref_60": 99.5,
        "age_60": (t_post + 8_000 + 3_600_000) - (t_post + 900_000),
        "gap_60": True,
        "loss_60": (100.0 - 99.5) / 100.0 * 10000,
    }
    assert buy_10["loss_1"] < 0
    assert buy_10["loss_5"] > 0

    # Sell 10s touched at 102.0 without filling (and next trade at t_post + 60_000 is non-gap, so unfilled).
    sell_10 = table.to_pylist()[3]
    assert sell_10 == {
        "coin": 0,
        "t": t_post,
        "side": "sell",
        "window_s": 10,
        "status": "unfilled",
        "price": 102.0,
        "touch_through": True,
        "touch_at": True,
        "fill_rt": None,
        "ref_1": None,
        "age_1": None,
        "gap_1": None,
        "loss_1": None,
        "ref_5": None,
        "age_5": None,
        "gap_5": None,
        "loss_5": None,
        "ref_15": None,
        "age_15": None,
        "gap_15": None,
        "loss_15": None,
        "ref_60": None,
        "age_60": None,
        "gap_60": None,
        "loss_60": None,
    }


def test_hand_sell_loss_and_ref_is_fill_itself(tmp_path: Path) -> None:
    seed = 68101
    t_post, hour = _single_post_setup(seed, 0)
    # Sell fills at t_post + 2_000 with price 105.0 (above a=102.0), and stream ends right there!
    # So all 4 marks use the fill itself as reference (ref = 105.0, age = offset, gap_between = False).
    # For sell: loss = (105 - 102) / 102 * 10000 > 0 (positive is a loss).
    rows = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post + 2_000, 105.0, 1.0, False),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    table = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    sell_10 = table.to_pylist()[3]
    expected_loss = (105.0 - 102.0) / 102.0 * 10000
    assert expected_loss > 0
    assert sell_10 == {
        "coin": 0,
        "t": t_post,
        "side": "sell",
        "window_s": 10,
        "status": "filled",
        "price": 102.0,
        "touch_through": True,
        "touch_at": False,
        "fill_rt": t_post + 2_000,
        "ref_1": 105.0,
        "age_1": 60_000,
        "gap_1": False,
        "loss_1": expected_loss,
        "ref_5": 105.0,
        "age_5": 300_000,
        "gap_5": False,
        "loss_5": expected_loss,
        "ref_15": 105.0,
        "age_15": 900_000,
        "gap_15": False,
        "loss_15": expected_loss,
        "ref_60": 105.0,
        "age_60": 3_600_000,
        "gap_60": False,
        "loss_60": expected_loss,
    }


def test_hand_gap_row_that_would_fill_and_gap_at_exact_t(tmp_path: Path) -> None:
    seed = 68102
    secs = posting_times(seed, 0, 0)
    t0 = DESIGN_FIRST_MS + int(secs[0]) * 1000
    t1 = DESIGN_FIRST_MS + int(secs[1]) * 1000

    # At t0: gap row inside window at t0 + 1_000 with seller price 95.0 (< b=100.0) -> cut_off, touch_through=True!
    # At t1: gap row at rt == t1 -> cut_off, touch_through=False, touch_at=False!
    rows = [
        (1, t0 - 2_000, 100.0, 1.0, True),
        (2, t0 - 1_000, 102.0, 1.0, False),
        (4, t0 + 1_000, 95.0, 1.0, True),  # gap (id 3 missing) that would fill buy
        (5, t1 - 2_000, 100.0, 1.0, True),
        (6, t1 - 1_000, 102.0, 1.0, False),
        (8, t1, 95.0, 1.0, True),  # gap (id 7 missing) at rt == t1
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    res = score_coin([parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=0, last_hour=0, partial=True)
    table = res.orders.to_pylist()

    buy_10_t0 = table[0]
    assert buy_10_t0["t"] == t0
    assert buy_10_t0["status"] == "cut_off"
    assert buy_10_t0["touch_through"] is True
    assert buy_10_t0["touch_at"] is False
    assert buy_10_t0["fill_rt"] is None

    buy_10_t1 = table[6]
    assert buy_10_t1["t"] == t1
    assert buy_10_t1["status"] == "cut_off"
    assert buy_10_t1["touch_through"] is False
    assert buy_10_t1["touch_at"] is False
    assert buy_10_t1["fill_rt"] is None


def test_hand_coverage_unknown_and_end_of_stream(tmp_path: Path) -> None:
    seed = 68103
    secs = posting_times(seed, 0, 0)
    t0 = DESIGN_FIRST_MS + int(secs[0]) * 1000
    t1 = DESIGN_FIRST_MS + int(secs[1]) * 1000

    # For t0: trade inside 10s window does not fill, first trade > t0 + 10_000 is a gap row -> coverage_unknown.
    # For t1: trade inside 10s window does not fill, stream ends right after t1 + 5_000 -> unfilled!
    rows = [
        (1, t0 - 2_000, 100.0, 1.0, True),
        (2, t0 - 1_000, 102.0, 1.0, False),
        (3, t0 + 5_000, 101.0, 1.0, True),
        (5, t0 + 20_000, 101.0, 1.0, False),  # gap row after t0 + 10_000
        (6, t1 - 2_000, 100.0, 1.0, True),
        (7, t1 - 1_000, 102.0, 1.0, False),
        (8, t1 + 5_000, 101.0, 1.0, True),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    res = score_coin([parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=0, last_hour=0, partial=True)
    table = res.orders.to_pylist()
    assert table[0]["t"] == t0 and table[0]["window_s"] == 10 and table[0]["status"] == "coverage_unknown"
    assert table[6]["t"] == t1 and table[6]["window_s"] == 10 and table[6]["status"] == "unfilled"


def test_hand_invalid_reasons_and_precedence(tmp_path: Path) -> None:
    seed = 68104
    secs = posting_times(seed, 0, 0)
    t0, t1, t2, t3 = [DESIGN_FIRST_MS + int(secs[i]) * 1000 for i in range(4)]

    # t0: buyer print only, plus a gap -> seller_print wins; buy price is None, sell price is 102.0.
    # t1: seller print 100.0, no buyer print, plus a gap -> buyer_print wins; buy price=100.0, sell price=None.
    # t2: seller print 105.0, buyer print 102.0 (b >= a), plus a gap -> crossed wins; buy price=105.0, sell price=102.0.
    # t3: seller print 100.0, buyer print 102.0, plus a gap in lookback -> gap wins; buy price=100.0, sell price=102.0.
    rows = [
        # t0: buyer print only + gap -> seller_print wins
        (1, t0 - 2_000, 102.0, 1.0, False),
        (3, t0 - 1_000, 102.0, 1.0, False),  # gap
        # t1: seller print + gap, no buyer print -> buyer_print wins
        (4, t1 - 2_000, 100.0, 1.0, True),
        (6, t1 - 1_000, 100.0, 1.0, True),  # gap
        # t2: crossed + gap -> crossed wins
        (7, t2 - 3_000, 105.0, 1.0, True),
        (9, t2 - 1_000, 102.0, 1.0, False),  # gap
        # t3: valid prices + gap -> gap wins
        (10, t3 - 3_000, 100.0, 1.0, True),
        (12, t3 - 1_000, 102.0, 1.0, False),  # gap
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    res = score_coin([parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=0, last_hour=0, partial=True)
    table = res.orders.to_pylist()

    # Check t0 (rows 0..5): buyer print exists (102.0), seller print missing -> seller_print wins
    assert table[0]["status"] == "seller_print"
    assert table[0]["price"] is None and table[3]["price"] == 102.0
    assert table[0]["touch_through"] is None and table[0]["touch_at"] is None
    # Check t1 (rows 6..11)
    assert table[6]["status"] == "buyer_print"
    assert table[6]["price"] == 100.0 and table[9]["price"] is None
    # Check t2 (rows 12..17)
    assert table[12]["status"] == "crossed"
    assert table[12]["price"] == 105.0 and table[15]["price"] == 102.0
    # Check t3 (rows 18..23)
    assert table[18]["status"] == "gap"
    assert table[18]["price"] == 100.0 and table[21]["price"] == 102.0


def test_hand_backward_stamp_moves_trade_into_window(tmp_path: Path) -> None:
    seed = 68105
    t_post, hour = _single_post_setup(seed, 0)
    # Trade 3 has t = t_post + 3_000; trade 4 has t = t_post - 500 AFTER trade 3.
    # Because trade 3 has rt = t_post + 3_000, trade 4 gets rt = max(t_post + 3_000, t_post - 500) = t_post + 3_000,
    # moving trade 4 (seller at 99.0) into (t_post, t_post + 10_000] and filling the buy at fill_rt = t_post + 3_000.
    rows = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post + 3_000, 101.0, 1.0, False),
        (4, t_post - 500, 99.0, 1.0, True),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    res = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    )
    buy_10 = res.orders.to_pylist()[0]
    assert buy_10["status"] == "filled"
    assert buy_10["fill_rt"] == t_post + 3_000
    assert res.stream.rows_rt_above_t == 1


def test_row_group_sizes_and_monthly_vs_daily_equivalence(tmp_path: Path) -> None:
    seed = 68200
    raw_rows = _make_nasty_stream(seed, coin_index=1, hours=26)

    # Split raw_rows by UTC day (2023-01-01 and 2023-01-02) for daily files vs one monthly file (2023-01).
    day2_ms = DESIGN_FIRST_MS + 24 * HOUR_MS
    assert any(r[1] < day2_ms for r in raw_rows) and any(r[1] >= day2_ms for r in raw_rows)

    monthly_results: list[CoinOrders] = []
    for rg_size in (1, 7, 1000):
        m_dir = tmp_path / f"monthly_{rg_size}"
        m_path = _write_reduced_file(m_dir, "BTCUSDT-aggTrades-2023-01.zip", raw_rows, row_group_size=rg_size)
        assert read_trades(m_path).num_rows == len(raw_rows)
        monthly_results.append(
            score_coin([m_path], symbol="BTCUSDT", coin_index=1, seed=seed, first_hour=0, last_hour=25, partial=True)
        )

    for res in monthly_results[1:]:
        assert res.orders.equals(monthly_results[0].orders)
        assert res.stream == monthly_results[0].stream

    # All 31 daily files for 2023-01 (some days after day 2 get placeholder valid rows with rising ids)
    daily_dir = tmp_path / "daily"
    day1_rows = [r for r in raw_rows if r[1] < day2_ms]
    day2_rows = [r for r in raw_rows if r[1] >= day2_ms]
    next_id = raw_rows[-1][0] + 1
    daily_paths: list[Path] = []
    for day in range(1, 32):
        zip_name = f"BTCUSDT-aggTrades-2023-01-{day:02d}.zip"
        if day == 1:
            d_rows = day1_rows
        elif day == 2:
            d_rows = day2_rows
        else:
            t_d = DESIGN_FIRST_MS + (day - 1) * 24 * HOUR_MS + 1000
            d_rows = [(next_id, t_d, 100.0, 1.0, True)]
            next_id += 1
        daily_paths.append(_write_reduced_file(daily_dir, zip_name, d_rows, row_group_size=7))

    daily_res = score_coin(
        daily_paths[:2], symbol="BTCUSDT", coin_index=1, seed=seed, first_hour=0, last_hour=25, partial=True
    )
    assert daily_res.orders.equals(monthly_results[0].orders)
    assert daily_res.stream == monthly_results[0].stream


def _populate_full_24_months(folder: Path, symbol: str, *, monthly_months: set[tuple[int, int]] | None = None) -> None:
    """Write minimal valid files covering all 24 months of 2023-2024."""
    folder.mkdir(parents=True, exist_ok=True)
    monthly = monthly_months if monthly_months is not None else set()
    agg_id = 1
    for year in (2023, 2024):
        for month in range(1, 13):
            if (year, month) in monthly:
                p = folder / f"{symbol}-aggTrades-{year:04d}-{month:02d}.parquet"
                p.write_bytes(b"placeholder")
            else:
                n_days = calendar.monthrange(year, month)[1]
                for day in range(1, n_days + 1):
                    p = folder / f"{symbol}-aggTrades-{year:04d}-{month:02d}-{day:02d}.parquet"
                    p.write_bytes(b"placeholder")
                    agg_id += 1


def test_coin_files_coverage_and_refusals(tmp_path: Path) -> None:
    # Valid mix: 2023-01 monthly, 2024-02 daily (29 days), all others monthly
    all_months = {(y, m) for y in (2023, 2024) for m in range(1, 13)}
    ok_dir = tmp_path / "ok"
    _populate_full_24_months(ok_dir, "ETHUSDT", monthly_months=all_months - {(2024, 2)})
    files = coin_files(ok_dir, "ETHUSDT")
    assert len(files) == 23 + 29
    assert files[0].name == "ETHUSDT-aggTrades-2023-01.parquet"
    assert files[-1].name == "ETHUSDT-aggTrades-2024-12.parquet"

    # Missing month
    miss_m = tmp_path / "miss_m"
    _populate_full_24_months(miss_m, "ETHUSDT", monthly_months=all_months)
    (miss_m / "ETHUSDT-aggTrades-2023-07.parquet").unlink()
    with pytest.raises(CoverageError):
        coin_files(miss_m, "ETHUSDT")

    # Missing day (including leap day 2024-02-29)
    miss_d = tmp_path / "miss_d"
    _populate_full_24_months(miss_d, "ETHUSDT", monthly_months=all_months - {(2024, 2)})
    (miss_d / "ETHUSDT-aggTrades-2024-02-29.parquet").unlink()
    with pytest.raises(CoverageError):
        coin_files(miss_d, "ETHUSDT")

    # Both monthly and daily for one month
    both = tmp_path / "both"
    _populate_full_24_months(both, "ETHUSDT", monthly_months=all_months)
    (both / "ETHUSDT-aggTrades-2023-05-01.parquet").write_bytes(b"placeholder")
    with pytest.raises(CoverageError):
        coin_files(both, "ETHUSDT")


def test_stream_and_file_refusals(tmp_path: Path) -> None:
    rows1 = [(10, DESIGN_FIRST_MS + 1000, 100.0, 1.0, True)]
    rows2 = [(10, DESIGN_FIRST_MS + 86_400_000 + 1000, 100.0, 1.0, False)]  # id does not rise over border!

    p1 = _reduce_rows(tmp_path, tmp_path / "f1", "BTCUSDT-aggTrades-2023-01-01.zip", rows1, tag="s1")
    p2 = _reduce_rows(tmp_path, tmp_path / "f2", "BTCUSDT-aggTrades-2023-01-02.zip", rows2, tag="s2")

    # Ids do not rise over file border
    with pytest.raises(StreamError):
        list(iter_rows([p1, p2], symbol="BTCUSDT"))
    with pytest.raises(StreamError):
        score_coin([p1, p2], symbol="BTCUSDT", coin_index=0, seed=68300, first_hour=0, last_hour=0, partial=True)

    # Wrong symbol
    with pytest.raises(StreamError):
        score_coin([p1], symbol="ETHUSDT", coin_index=0, seed=68300, first_hour=0, last_hour=0, partial=True)

    # Changed Parquet bytes
    bad_bytes = tmp_path / "bad_bytes"
    p_mod = _reduce_rows(tmp_path, bad_bytes, "BTCUSDT-aggTrades-2023-01-01.zip", rows1, tag="s3")
    table = pq.read_table(p_mod)
    pq.write_table(table, p_mod, compression="snappy")
    with pytest.raises(FormatError):
        list(iter_rows([p_mod], symbol="BTCUSDT"))

    # Missing manifest
    no_man = tmp_path / "no_man"
    p_nm = _reduce_rows(tmp_path, no_man, "BTCUSDT-aggTrades-2023-01-01.zip", rows1, tag="s4")
    p_nm.with_suffix(".json").unlink()
    with pytest.raises(FormatError):
        list(iter_rows([p_nm], symbol="BTCUSDT"))

    # Row time outside design years
    bad_time = _write_reduced_file(
        tmp_path / "bad_t",
        "BTCUSDT-aggTrades-2024-12-31.zip",
        [(1, DESIGN_END_MS, 100.0, 1.0, True)],
    )
    with pytest.raises(RefusedPeriod):
        list(iter_rows([bad_time], symbol="BTCUSDT"))

    # Empty paths, non-existent folder, mixed symbols with symbol=None, non-rising id within a file
    with pytest.raises(CoverageError):
        coin_files(tmp_path / "does_not_exist", "BTCUSDT")
    with pytest.raises(StreamError):
        score_coin([], symbol="BTCUSDT", coin_index=0, seed=68300, first_hour=0, last_hour=0, partial=True)

    p_eth = _reduce_rows(
        tmp_path,
        tmp_path / "f_eth",
        "ETHUSDT-aggTrades-2023-01-02.zip",
        [(11, DESIGN_FIRST_MS + 86_400_000 + 1000, 100.0, 1.0, True)],
        tag="s_eth",
    )
    with pytest.raises(StreamError):
        list(iter_rows([p1, p_eth]))

    bad_ids = _write_reduced_file(
        tmp_path / "bad_ids",
        "BTCUSDT-aggTrades-2023-01-01.zip",
        [(5, DESIGN_FIRST_MS + 100, 10.0, 1.0, True), (5, DESIGN_FIRST_MS + 200, 10.0, 1.0, False)],
    )
    with pytest.raises(StreamError):
        list(iter_rows([bad_ids], symbol="BTCUSDT"))

    # Manifest row count mismatch, schema mismatch, null values
    bad_rows_man = _reduce_rows(tmp_path, tmp_path / "bad_rc", "BTCUSDT-aggTrades-2023-01-01.zip", rows1, tag="s5")
    man_data = json.loads(bad_rows_man.with_suffix(".json").read_text())
    man_data["rows"] = 99
    bad_rows_man.with_suffix(".json").write_text(json.dumps(man_data))
    with pytest.raises(FormatError):
        list(iter_rows([bad_rows_man], symbol="BTCUSDT"))

    null_pq = tmp_path / "null_pq" / "BTCUSDT-aggTrades-2023-01-01.parquet"
    null_pq.parent.mkdir(parents=True)
    null_tbl = pa.Table.from_arrays(
        [
            pa.array([1], type=pa.int64()),
            pa.array([DESIGN_FIRST_MS + 100], type=pa.int64()),
            pa.array([None], type=pa.float64()),
            pa.array([1.0], type=pa.float64()),
            pa.array([True], type=pa.bool_()),
        ],
        schema=_TRADE_SCHEMA,
    )
    pq.write_table(null_tbl, null_pq)
    null_man = {
        "source_name": "BTCUSDT-aggTrades-2023-01-01.zip",
        "symbol": "BTCUSDT",
        "output_name": null_pq.name,
        "output_sha256": _sha256_file(null_pq),
        "rows": 1,
    }
    null_pq.with_suffix(".json").write_text(json.dumps(null_man))
    with pytest.raises(FormatError):
        list(iter_rows([null_pq], symbol="BTCUSDT"))


def test_single_row_stream_and_tied_mark_reference(tmp_path: Path) -> None:
    seed = 68401
    t_post, hour = _single_post_setup(seed, 0)
    # Single row stream -> dt_distribution.count == 0
    p_one = _reduce_rows(
        tmp_path,
        tmp_path / "one",
        "BTCUSDT-aggTrades-2023-01-01.zip",
        [(1, t_post - 1000, 100.0, 1.0, True)],
        tag="one_src",
    )
    res_one = score_coin(
        [p_one], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    )
    assert res_one.stream.rows == 1
    assert res_one.stream.dt_distribution.count == 0
    assert res_one.stream.dt_distribution.p50 is None
    assert res_one.stream.dt_distribution.longest == ()

    # Multiple trades at exact mark rt -> reference is the LAST trade in stream order with rt <= mark
    rows = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post + 1_000, 99.0, 1.0, True),  # buy fill at t_post + 1_000
        (4, t_post + 61_000, 101.0, 1.0, False),  # mark_1 = t_post + 61_000
        (5, t_post + 61_000, 103.0, 1.0, True),  # last trade at rt == mark_1 -> ref_1 must be 103.0
    ]
    p_tie = _reduce_rows(tmp_path, tmp_path / "tie", "BTCUSDT-aggTrades-2023-01-01.zip", rows, tag="tie_src")
    res_tie = score_coin(
        [p_tie], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    )
    buy_10 = res_tie.orders.to_pylist()[0]
    assert buy_10["ref_1"] == 103.0
    assert buy_10["age_1"] == 0


def test_rt_diff_distribution_against_sorted_list(tmp_path: Path) -> None:
    # Build two files with backward timestamps, ties in longest diffs, and > 60s halts.
    t0 = DESIGN_FIRST_MS
    rows1 = [
        (1, t0 + 100, 10.0, 1.0, True),
        (2, t0 + 100, 10.0, 1.0, False),  # dt = 0, end_rt = t0 + 100
        (3, t0 + 50, 10.0, 1.0, True),  # backward t -> rt = t0 + 100, dt = 0
        (4, t0 + 250, 10.0, 1.0, True),  # dt = 150
        (5, t0 + 100_250, 10.0, 1.0, True),  # dt = 100_000, end_rt = t0 + 100_250
        (6, t0 + 100_260, 10.0, 1.0, True),  # dt = 10
    ]
    rows2 = [
        (7, t0 + 200_260, 10.0, 1.0, False),  # over file border: dt = 100_000, end_rt = t0 + 200_260 (tie!)
        (8, t0 + 200_265, 10.0, 1.0, False),  # dt = 5
        (9, t0 + 200_285, 10.0, 1.0, False),  # dt = 20
        (10, t0 + 200_300, 10.0, 1.0, False),  # dt = 15
        (11, t0 + 200_350, 10.0, 1.0, False),  # dt = 50
        (12, t0 + 200_450, 10.0, 1.0, False),  # dt = 100
        (13, t0 + 500_450, 10.0, 1.0, False),  # dt = 300_000, end_rt = t0 + 500_450
    ]
    p1 = _write_reduced_file(tmp_path / "d1", "BTCUSDT-aggTrades-2023-01-01.zip", rows1, row_group_size=2)
    p2 = _write_reduced_file(tmp_path / "d2", "BTCUSDT-aggTrades-2023-01-02.zip", rows2, row_group_size=2)

    res = score_coin([p1, p2], symbol="BTCUSDT", coin_index=0, seed=68400, first_hour=0, last_hour=0, partial=True)
    all_rows = rows1 + rows2
    rts: list[int] = []
    for _id, t_ms, *_rest in all_rows:
        rts.append(t_ms if not rts else max(rts[-1], t_ms))

    diffs = [(rts[i] - rts[i - 1], i, rts[i]) for i in range(1, len(rts))]
    sorted_dts = sorted(d[0] for d in diffs)
    m = len(sorted_dts)

    def pct(bps: int) -> int:
        for idx, val in enumerate(sorted_dts):
            if (idx + 1) * 10_000 >= m * bps:
                return val
        raise AssertionError("unreachable")

    dist = res.stream.dt_distribution
    assert res.stream.rows == len(all_rows)
    assert res.stream.gap_rows == 0
    assert res.stream.missing_ids == 0
    assert res.stream.rows_rt_above_t == 1
    assert dist.count == m
    assert dist.p50 == pct(5000)
    assert dist.p90 == pct(9000)
    assert dist.p99 == pct(9900)
    assert dist.p99_9 == pct(9990)
    assert dist.p99_99 == pct(9999)

    top10 = sorted(diffs, key=lambda x: (-x[0], x[1]))[:10]
    assert [(x.dt_ms, x.end_rt) for x in dist.longest] == [(d, end_rt) for d, _pos, end_rt in top10]
    # Check tie-breaking specifically: the two 100_000 gaps keep the earlier one first!
    tie_items = [x for x in dist.longest if x.dt_ms == 100_000]
    assert [x.end_rt for x in tie_items] == [t0 + 100_250, t0 + 200_260]


def _ref_stream_summary(raw_rows: list[tuple[int, int, float, float, bool]]) -> dict[str, Any]:
    """Slow plain-Python reference for StreamSummary from section 1."""
    rows = len(raw_rows)
    if rows == 0:
        return {
            "rows": 0,
            "gap_rows": 0,
            "missing_ids": 0,
            "rows_rt_above_t": 0,
            "count": 0,
            "p50": None,
            "p90": None,
            "p99": None,
            "p99_9": None,
            "p99_99": None,
            "longest": (),
        }
    gap_rows = 0
    rows_rt_above_t = 0
    prev_id: int | None = None
    prev_rt: int | None = None
    diffs: list[tuple[int, int, int]] = []
    for idx, (agg_id, t_ms, _price, _qty, _maker) in enumerate(raw_rows):
        rt = t_ms if prev_rt is None else max(prev_rt, t_ms)
        if prev_id is not None and agg_id != prev_id + 1:
            gap_rows += 1
        if rt > t_ms:
            rows_rt_above_t += 1
        if prev_rt is not None:
            diffs.append((rt - prev_rt, idx, rt))
        prev_id = agg_id
        prev_rt = rt

    missing_ids = (raw_rows[-1][0] - raw_rows[0][0] + 1) - rows
    m = len(diffs)
    sorted_dts = sorted(d[0] for d in diffs)

    def pct(bps: int) -> int | None:
        if m == 0:
            return None
        for idx, val in enumerate(sorted_dts):
            if (idx + 1) * 10_000 >= m * bps:
                return val
        raise AssertionError("unreachable")

    top10 = tuple((dt_val, end_rt) for dt_val, _pos, end_rt in sorted(diffs, key=lambda x: (-x[0], x[1]))[:10])
    return {
        "rows": rows,
        "gap_rows": gap_rows,
        "missing_ids": missing_ids,
        "rows_rt_above_t": rows_rt_above_t,
        "count": m,
        "p50": pct(5000),
        "p90": pct(9000),
        "p99": pct(9900),
        "p99_9": pct(9990),
        "p99_99": pct(9999),
        "longest": top10,
    }


def _expected_row_dict(
    *,
    coin: int,
    t_post: int,
    side: str,
    window_s: int,
    status: str,
    price: float | None,
    touch_through: bool | None,
    touch_at: bool | None,
    fill_rt: int | None = None,
    marks: tuple[tuple[float, int, bool, float], ...] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "coin": coin,
        "t": t_post,
        "side": side,
        "window_s": window_s,
        "status": status,
        "price": price,
        "touch_through": touch_through,
        "touch_at": touch_at,
        "fill_rt": fill_rt,
    }
    for m_idx, m in enumerate(MARK_MINUTES):
        if marks is None:
            row[f"ref_{m}"] = None
            row[f"age_{m}"] = None
            row[f"gap_{m}"] = None
            row[f"loss_{m}"] = None
        else:
            ref_p, age, gap_b, loss = marks[m_idx]
            row[f"ref_{m}"] = ref_p
            row[f"age_{m}"] = age
            row[f"gap_{m}"] = gap_b
            row[f"loss_{m}"] = loss
    return row


def test_hand_two_trades_at_exact_t_second_is_gap(tmp_path: Path) -> None:
    seed = 68500
    t_post, hour = _single_post_setup(seed, 1)
    rows = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post, 99.0, 1.0, True),
        (5, t_post, 103.0, 1.0, False),  # gap row is second trade at rt == t_post
        (6, t_post + 1_000, 98.0, 1.0, True),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    table = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    expected = [
        _expected_row_dict(
            coin=0,
            t_post=t_post,
            side=side,
            window_s=w_s,
            status="cut_off",
            price=100.0 if side == "buy" else 102.0,
            touch_through=False,
            touch_at=False,
        )
        for side in ("buy", "sell")
        for w_s in REST_WINDOWS_S
    ]
    assert table.to_pylist()[:6] == expected


def test_hand_gap_lookback_exact_boundary(tmp_path: Path) -> None:
    seed = 68501
    t_post, hour = _single_post_setup(seed, 1)

    rows_at = [
        (1, t_post - 20_000, 99.0, 1.0, True),
        (3, t_post - 10_000, 100.0, 1.0, True),  # gap exactly at t - 10_000
        (4, t_post - 5_000, 102.0, 1.0, False),
        (5, t_post + 1_000, 101.0, 1.0, True),
    ]
    pq_at = _reduce_rows(tmp_path, tmp_path / "at", "BTCUSDT-aggTrades-2023-01.zip", rows_at, tag="at")
    tbl_at = score_coin(
        [pq_at], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    exp_at = [
        _expected_row_dict(
            coin=0,
            t_post=t_post,
            side=side,
            window_s=w_s,
            status="gap",
            price=100.0 if side == "buy" else 102.0,
            touch_through=None,
            touch_at=None,
        )
        for side in ("buy", "sell")
        for w_s in REST_WINDOWS_S
    ]
    assert tbl_at.to_pylist()[:6] == exp_at

    rows_before = [
        (1, t_post - 20_000, 99.0, 1.0, True),
        (3, t_post - 10_001, 100.0, 1.0, True),  # gap 1ms before lookback start
        (4, t_post - 5_000, 100.0, 1.0, True),
        (5, t_post - 4_000, 102.0, 1.0, False),
        (6, t_post + 1_000, 101.0, 1.0, True),
    ]
    pq_before = _reduce_rows(tmp_path, tmp_path / "before", "BTCUSDT-aggTrades-2023-01.zip", rows_before, tag="before")
    tbl_before = score_coin(
        [pq_before], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    exp_before = [
        _expected_row_dict(
            coin=0,
            t_post=t_post,
            side=side,
            window_s=w_s,
            status="unfilled",
            price=100.0 if side == "buy" else 102.0,
            touch_through=False,
            touch_at=False,
        )
        for side in ("buy", "sell")
        for w_s in REST_WINDOWS_S
    ]
    assert tbl_before.to_pylist()[:6] == exp_before


@pytest.mark.parametrize("window_s", [10, 60, 300])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_hand_window_end_exact_vs_plus_one_ms(tmp_path: Path, window_s: int, side: str) -> None:
    seed = 68502
    t_post, hour = _single_post_setup(seed, 1)
    w_ms = window_s * 1000
    is_buy = side == "buy"
    order_price = 100.0 if is_buy else 102.0
    fill_price = 99.0 if is_buy else 103.0
    row_idx = (0 if is_buy else 3) + {10: 0, 60: 1, 300: 2}[window_s]
    loss = (100.0 - 99.0) / 100.0 * 10000 if is_buy else (103.0 - 102.0) / 102.0 * 10000

    rows_exact = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post + w_ms, fill_price, 1.0, is_buy),
    ]
    pq_exact = _reduce_rows(tmp_path, tmp_path / "exact", "BTCUSDT-aggTrades-2023-01.zip", rows_exact, tag="ex")
    tbl_exact = score_coin(
        [pq_exact], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    expected_exact = _expected_row_dict(
        coin=0,
        t_post=t_post,
        side=side,
        window_s=window_s,
        status="filled",
        price=order_price,
        touch_through=True,
        touch_at=False,
        fill_rt=t_post + w_ms,
        marks=tuple((fill_price, off, False, loss) for off in MARK_OFFSETS_MS),
    )
    assert tbl_exact.to_pylist()[row_idx] == expected_exact

    rows_late = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, t_post + w_ms + 1, fill_price, 1.0, is_buy),
    ]
    pq_late = _reduce_rows(tmp_path, tmp_path / "late", "BTCUSDT-aggTrades-2023-01.zip", rows_late, tag="lt")
    tbl_late = score_coin(
        [pq_late], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders
    expected_late = _expected_row_dict(
        coin=0,
        t_post=t_post,
        side=side,
        window_s=window_s,
        status="unfilled",
        price=order_price,
        touch_through=False,
        touch_at=False,
    )
    assert tbl_late.to_pylist()[row_idx] == expected_late


@pytest.mark.parametrize(("mark_min", "off_ms"), [(1, 60_000), (5, 300_000), (15, 900_000), (60, 3_600_000)])
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_hand_mark_exact_vs_plus_one_ms(tmp_path: Path, mark_min: int, off_ms: int, side: str) -> None:
    seed = 68503
    t_post, hour = _single_post_setup(seed, 1)
    is_buy = side == "buy"
    order_price = 100.0 if is_buy else 102.0
    fill_price = 99.0 if is_buy else 103.0
    fill_rt = t_post + 1_000
    mark_ts = fill_rt + off_ms
    ref_trade_price = 105.0
    row_idx = 0 if is_buy else 3

    rows_at = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, fill_rt, fill_price, 1.0, is_buy),
        (4, mark_ts, ref_trade_price, 1.0, False),
    ]
    pq_at = _reduce_rows(tmp_path, tmp_path / "at", "BTCUSDT-aggTrades-2023-01.zip", rows_at, tag="at")
    row_at = score_coin(
        [pq_at], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders.to_pylist()[row_idx]
    expected_loss_at = (
        (order_price - 105.0) / order_price * 10000 if is_buy else (105.0 - order_price) / order_price * 10000
    )
    assert row_at[f"ref_{mark_min}"] == 105.0
    assert row_at[f"age_{mark_min}"] == 0
    assert row_at[f"gap_{mark_min}"] is False
    assert row_at[f"loss_{mark_min}"] == expected_loss_at

    rows_after = [
        (1, t_post - 2_000, 100.0, 1.0, True),
        (2, t_post - 1_000, 102.0, 1.0, False),
        (3, fill_rt, fill_price, 1.0, is_buy),
        (4, mark_ts + 1, ref_trade_price, 1.0, False),
    ]
    pq_after = _reduce_rows(tmp_path, tmp_path / "after", "BTCUSDT-aggTrades-2023-01.zip", rows_after, tag="after")
    row_after = score_coin(
        [pq_after], symbol="BTCUSDT", coin_index=0, seed=seed, first_hour=hour, last_hour=hour, partial=True
    ).orders.to_pylist()[row_idx]
    expected_loss_self = (
        (order_price - fill_price) / order_price * 10000 if is_buy else (fill_price - order_price) / order_price * 10000
    )
    assert row_after[f"ref_{mark_min}"] == fill_price
    assert row_after[f"age_{mark_min}"] == off_ms
    assert row_after[f"gap_{mark_min}"] is False
    assert row_after[f"loss_{mark_min}"] == expected_loss_self


def test_cross_hour_lookback_second_below_ten(tmp_path: Path) -> None:
    chosen_seed: int | None = None
    for s in range(68_000, 69_000):
        if int(posting_times(s, 0, 1)[0]) < 10:
            chosen_seed = s
            break
    assert chosen_seed is not None

    sec_h1 = int(posting_times(chosen_seed, 0, 1)[0])
    hour1_start = DESIGN_FIRST_MS + HOUR_MS
    t_post = hour1_start + sec_h1 * 1000
    # Only available prints lie strictly in hour 0 (< hour1_start) and within [t_post - 10_000, t_post).
    rows = [
        (1, hour1_start - 1_000, 100.0, 1.0, True),
        (2, hour1_start - 500, 102.0, 1.0, False),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2023-01.zip", rows)
    table = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=0, seed=chosen_seed, first_hour=0, last_hour=1, partial=True
    ).orders
    # Hour 0 has 6 posting times * 2 sides * 3 windows = 36 rows; index 36..41 are t_post in hour 1.
    h1_rows = table.to_pylist()[36:42]
    expected = [
        _expected_row_dict(
            coin=0,
            t_post=t_post,
            side=side,
            window_s=w_s,
            status="unfilled",
            price=100.0 if side == "buy" else 102.0,
            touch_through=False,
            touch_at=False,
        )
        for side in ("buy", "sell")
        for w_s in REST_WINDOWS_S
    ]
    assert h1_rows == expected


def test_border_hour_17542_exact_3299_kept_and_3300_dropped(tmp_path: Path) -> None:
    hit_3299: tuple[int, int] | None = None
    hit_3300: tuple[int, int] | None = None
    for s in range(68_000, 69_000):
        for c in range(10):
            secs = posting_times(s, c, 17542)
            if hit_3299 is None and 3299 in secs:
                hit_3299 = (s, c)
            if hit_3300 is None and 3300 in secs:
                hit_3300 = (s, c)
            if hit_3299 is not None and hit_3300 is not None:
                break
        if hit_3299 is not None and hit_3300 is not None:
            break
    assert hit_3299 is not None
    assert hit_3300 is not None

    t_hour = DESIGN_FIRST_MS + 17542 * HOUR_MS
    rows = [
        (1, t_hour + 1000, 100.0, 1.0, True),
        (2, t_hour + 2000, 101.0, 1.0, False),
    ]
    parquet = _reduce_rows(tmp_path, tmp_path / "out", "BTCUSDT-aggTrades-2024-12.zip", rows)

    s_keep, c_keep = hit_3299
    secs_keep = posting_times(s_keep, c_keep, 17542)
    res_keep = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=c_keep, seed=s_keep, first_hour=17542, last_hour=17542, partial=True
    )
    ts_keep = sorted(set(res_keep.orders.column("t").to_pylist()))
    assert ts_keep == [t_hour + int(sec) * 1000 for sec in secs_keep if sec < 3300]
    assert t_hour + 3299 * 1000 in ts_keep

    s_drop, c_drop = hit_3300
    secs_drop = posting_times(s_drop, c_drop, 17542)
    res_drop = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=c_drop, seed=s_drop, first_hour=17542, last_hour=17542, partial=True
    )
    ts_drop = sorted(set(res_drop.orders.column("t").to_pylist()))
    assert ts_drop == [t_hour + int(sec) * 1000 for sec in secs_drop if sec < 3300]
    assert t_hour + 3300 * 1000 not in ts_drop


@pytest.mark.parametrize("seed", [68000, 68042])
def test_random_nasty_streams_summary_matches_slow_reference(tmp_path: Path, seed: int) -> None:
    hours = 16
    raw_rows = _make_nasty_stream(seed, coin_index=3, hours=hours)
    parquet = _reduce_rows(
        tmp_path, tmp_path / f"out_{seed}", "BTCUSDT-aggTrades-2023-01.zip", raw_rows, tag=f"s_{seed}"
    )
    result = score_coin(
        [parquet], symbol="BTCUSDT", coin_index=3, seed=seed, first_hour=0, last_hour=hours - 1, partial=True
    )
    ref = _ref_stream_summary(raw_rows)

    assert result.stream.gap_rows > 0
    assert result.stream.missing_ids > 0
    assert result.stream.rows == ref["rows"]
    assert result.stream.gap_rows == ref["gap_rows"]
    assert result.stream.missing_ids == ref["missing_ids"]
    assert result.stream.rows_rt_above_t == ref["rows_rt_above_t"]

    dist = result.stream.dt_distribution
    assert dist.count == ref["count"]
    assert dist.p50 == ref["p50"]
    assert dist.p90 == ref["p90"]
    assert dist.p99 == ref["p99"]
    assert dist.p99_9 == ref["p99_9"]
    assert dist.p99_99 == ref["p99_99"]
    assert [(x.dt_ms, x.end_rt) for x in dist.longest] == list(ref["longest"])


def test_percentile_boundary_and_ceil_vs_round(tmp_path: Path) -> None:
    t0 = DESIGN_FIRST_MS
    # Case 1: 10 differences, 5 of <= 60_000 ms (largest is 60_000) and 5 > 60_000 ms.
    # For p50 (5000 bps), rank = ceil(10 * 0.5) = 5 == count(dt <= 60_000), so p50 must be 60_000.
    ts_boundary = [
        t0,
        t0 + 100,
        t0 + 300,
        t0 + 600,
        t0 + 1_000,
        t0 + 61_000,
        t0 + 121_001,
        t0 + 191_001,
        t0 + 271_001,
        t0 + 361_001,
        t0 + 461_001,
    ]
    rows_b = [(idx + 1, ts, 100.0, 1.0, True) for idx, ts in enumerate(ts_boundary)]
    pq_b = _reduce_rows(tmp_path, tmp_path / "b", "BTCUSDT-aggTrades-2023-01-01.zip", rows_b, tag="b")
    dist_b = score_coin(
        [pq_b], symbol="BTCUSDT", coin_index=0, seed=68504, first_hour=0, last_hour=0, partial=True
    ).stream.dt_distribution
    assert dist_b.count == 10
    assert dist_b.p50 == 60_000
    assert dist_b.p90 == 90_000
    assert dist_b.p99 == 100_000
    assert dist_b.p99_9 == 100_000
    assert dist_b.p99_99 == 100_000

    # Case 2: 6 differences [10, 20, 30, 40, 50, 60].
    # For p90 (9000 bps): 6 * 0.9 = 5.4, so ceil(5.4) = 6 gives 60, whereas round(5.4) = 5 gives 50.
    ts_ceil = [t0, t0 + 10, t0 + 30, t0 + 60, t0 + 100, t0 + 150, t0 + 210]
    rows_c = [(idx + 1, ts, 100.0, 1.0, True) for idx, ts in enumerate(ts_ceil)]
    pq_c = _reduce_rows(tmp_path, tmp_path / "c", "BTCUSDT-aggTrades-2023-01-01.zip", rows_c, tag="c")
    dist_c = score_coin(
        [pq_c], symbol="BTCUSDT", coin_index=0, seed=68505, first_hour=0, last_hour=0, partial=True
    ).stream.dt_distribution
    assert dist_c.count == 6
    assert dist_c.p50 == 30
    assert dist_c.p90 == 60
    assert dist_c.p99 == 60
    assert dist_c.p99_9 == 60
    assert dist_c.p99_99 == 60


def test_wrong_parquet_schema_with_matching_manifest_raises_format_error(tmp_path: Path) -> None:
    bad_pq = tmp_path / "bad_schema" / "BTCUSDT-aggTrades-2023-01-01.parquet"
    bad_pq.parent.mkdir(parents=True)
    wrong_schema = pa.schema(
        [
            ("id", pa.int32()),
            ("t", pa.int64()),
            ("price", pa.float64()),
            ("qty", pa.float64()),
            ("buyer_maker", pa.bool_()),
        ]
    )
    tbl = pa.Table.from_arrays(
        [
            pa.array([1], type=pa.int32()),
            pa.array([DESIGN_FIRST_MS + 100], type=pa.int64()),
            pa.array([100.0], type=pa.float64()),
            pa.array([1.0], type=pa.float64()),
            pa.array([True], type=pa.bool_()),
        ],
        schema=wrong_schema,
    )
    pq.write_table(tbl, bad_pq)
    manifest = {
        "source_name": "BTCUSDT-aggTrades-2023-01-01.zip",
        "symbol": "BTCUSDT",
        "output_name": bad_pq.name,
        "output_sha256": _sha256_file(bad_pq),
        "rows": 1,
    }
    bad_pq.with_suffix(".json").write_text(json.dumps(manifest), encoding="ascii")
    with pytest.raises(FormatError):
        list(iter_rows([bad_pq], symbol="BTCUSDT"))


def test_default_score_coin_refuses_partial_coverage_and_hours_before_opening(tmp_path: Path) -> None:
    all_months = {(y, m) for y in (2023, 2024) for m in range(1, 13)}
    folder = tmp_path / "full"
    _populate_full_24_months(folder, "BTCUSDT", monthly_months=all_months - {(2023, 3)})
    full = coin_files(folder, "BTCUSDT")

    # Sanity check: with full valid coverage and hours, placeholder files reach the manifest check -> FormatError.
    with pytest.raises(FormatError, match="Missing manifest"):
        score_coin(full, symbol="BTCUSDT", coin_index=0, seed=68510)

    # Missing day in the middle of the list (index 15 is 2023-03-14): refused before any file is opened.
    with pytest.raises(CoverageError):
        score_coin(full[:15] + full[16:], symbol="BTCUSDT", coin_index=0, seed=68510)

    # Last file missing: refused before any file is opened.
    with pytest.raises(CoverageError):
        score_coin(full[:-1], symbol="BTCUSDT", coin_index=0, seed=68510)

    # Two files swapped: refused before any file is opened.
    swapped = list(full)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    with pytest.raises(CoverageError):
        score_coin(swapped, symbol="BTCUSDT", coin_index=0, seed=68510)

    # Files from two folders: refused before any file is opened.
    other = tmp_path / "other"
    other.mkdir()
    alt_last = other / full[-1].name
    alt_last.write_bytes(b"placeholder")
    with pytest.raises(CoverageError):
        score_coin(full[:-1] + [alt_last], symbol="BTCUSDT", coin_index=0, seed=68510)

    # first_hour=1 (and last_hour=17542): refused with ValueError before any file is opened.
    with pytest.raises(ValueError):
        score_coin(full, symbol="BTCUSDT", coin_index=0, seed=68510, first_hour=1)
    with pytest.raises(ValueError):
        score_coin(full, symbol="BTCUSDT", coin_index=0, seed=68510, last_hour=17542)

    # Missing day on disk as well: refused with CoverageError before any file is opened.
    full[15].unlink()
    with pytest.raises(CoverageError):
        score_coin(full[:15] + full[16:], symbol="BTCUSDT", coin_index=0, seed=68510)


def test_manifest_source_name_month_mismatch_raises_format_error(tmp_path: Path) -> None:
    p = _reduce_rows(
        tmp_path,
        tmp_path / "mm",
        "BTCUSDT-aggTrades-2023-01.zip",
        [(1, DESIGN_FIRST_MS + 1000, 100.0, 1.0, True)],
    )
    man_path = p.with_suffix(".json")
    manifest = json.loads(man_path.read_text(encoding="ascii"))
    manifest["source_name"] = "BTCUSDT-aggTrades-2023-02.zip"
    manifest["period"] = "2023-02"
    man_path.write_text(json.dumps(manifest), encoding="ascii")

    with pytest.raises(FormatError):
        list(iter_rows([p], symbol="BTCUSDT"))
    with pytest.raises(FormatError):
        score_coin([p], symbol="BTCUSDT", coin_index=0, seed=68511, first_hour=0, last_hour=0, partial=True)
