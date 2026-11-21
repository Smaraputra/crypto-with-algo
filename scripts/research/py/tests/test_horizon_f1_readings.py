"""horizon-f1 readings: the signed lock is untouched and the readings' constants follow from it."""

import datetime as dt
import hashlib
import re
from pathlib import Path

from horizon.f1 import lock, readings

SIGNED_SPEC_DIGEST = "e39bc32f51b4803313c06b529fd6ec254407d82bf335aba740d7b3b63b439be8"


def test_lock_is_the_signed_text():
    assert lock.spec_digest() == SIGNED_SPEC_DIGEST
    assert hashlib.sha256(Path(lock.__file__).read_bytes()).hexdigest() == SIGNED_SPEC_DIGEST


def test_lock_digest_covers_the_readings():
    names = sorted(p.name for p in Path(lock.__file__).resolve().parent.glob("*.py"))
    assert "lock.py" in names and "readings.py" in names
    h = hashlib.sha256()
    for name in names:
        h.update(name.encode() + b"\0")
        h.update((Path(lock.__file__).resolve().parent / name).read_bytes())
        h.update(b"\0")
    assert lock.lock_digest() == h.hexdigest()


def test_feature_names():
    assert len(readings.LIGHTER_FEATURE_NAMES) == lock.LIGHTER_FEATURES == 14
    assert len(readings.BINANCE_FEATURE_NAMES) == lock.BINANCE_FEATURES == 11
    assert readings.FEATURE_NAMES == readings.LIGHTER_FEATURE_NAMES + readings.BINANCE_FEATURE_NAMES
    assert len(set(readings.FEATURE_NAMES)) == lock.FEATURES == 25
    assert readings.FEATURE_NAMES[:7] == (
        "l_imb",
        "l_spread",
        "l_ret_100",
        "l_ret_500",
        "l_ret_1000",
        "l_ret_5000",
        "l_ret_30000",
    )
    assert readings.FEATURE_NAMES[-4:] == ("b_ofi_1000", "b_ofi_5000", "b_ofi_30000", "b_gap")
    assert [n for n in readings.FEATURE_NAMES if n.startswith("l_")] == list(readings.LIGHTER_FEATURE_NAMES)


def test_constants_follow_from_the_lock():
    assert readings.SPAN_DAYS == 35
    assert readings.NULL_HORIZONS_S == (5, 10, 30, 1, 2, 60)
    assert readings.EARLIEST_MATCH_MS == 429
    assert lock.FILL_DELAY_MS - readings.EARLIEST_MATCH_MS == 171
    assert lock.FILL_DELAY_MS not in readings.DESCRIPTIVE_FILL_DELAYS_MS
    assert lock.LATE_FILL_MS not in readings.DESCRIPTIVE_FILL_DELAYS_MS
    assert readings.THRESHOLD_MULTIPLES == (0.5, 1.5, 2.0)
    assert set(readings.PLACEBO_SOURCE) == set(lock.COINS)
    assert all(src != coin and src in lock.COINS for coin, src in readings.PLACEBO_SOURCE.items())
    assert sorted(readings.PLACEBO_SOURCE.values()) == sorted(lock.COINS)


def test_pattern_days_are_the_week_before_the_span():
    assert readings.PATTERN_DAYS[0] == dt.date(2026, 11, 15)
    assert readings.PATTERN_DAYS[-1] == dt.date(2026, 11, 21)
    assert len(readings.PATTERN_DAYS) == lock.TRAIN_DAYS == 7
    assert all(day < lock.READ_FIRST_DATE for day in readings.PATTERN_DAYS)
    assert readings.SPAN_DAYS % len(readings.PATTERN_DAYS) == 0


def test_reading_ids_are_unique_and_ordered():
    ids = re.findall(r"^(R\d+\.\d+) ", readings.__doc__, flags=re.MULTILINE)
    assert len(ids) == len(set(ids)) >= 50
    keys = [tuple(int(x) for x in i[1:].split(".")) for i in ids]
    assert keys == sorted(keys)


def test_dry_run_bounds():
    assert readings.PLANTED_FEATURE == "l_imb"
    assert (readings.PLANTED_R2, readings.PLANTED_HORIZON_S) == (0.01, 10)
    assert (readings.DRY_R2_SLACK_ABS, readings.DRY_R2_SLACK_REL, readings.DRY_R2_ABOVE) == (0.001, 0.1, 0.0005)
    # the jump of second t lies inside every target window of t and after every row a feature of t may read
    jump = lock.FILL_DELAY_MS + 100
    assert lock.FILL_DELAY_MS < jump <= lock.FILL_DELAY_MS + 1_000 * min(readings.NULL_HORIZONS_S)
    assert jump - 1_000 <= -300
