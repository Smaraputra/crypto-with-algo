"""The return-free stream measurement of the horizon-f1 lock (rule 1): its self test on synthetic rows and files."""

from horizon import f1_stream_measure as m


def test_selftest_passes(capsys):
    m.selftest()
    assert "selftest ok" in capsys.readouterr().out


def test_read_span_is_the_locks():
    from horizon.f1 import lock

    assert m.READ_FIRST_DATE == lock.READ_FIRST_DATE
    assert m.COINS == lock.COINS
    assert (m.STALE_ROW_MS, m.CARRY_TICKS * m.TICK_MS, m.VENUE_HOLD_MS) == (
        lock.STALE_ROW_MS,
        lock.CARRY_MS,
        lock.VENUE_HOLD_MS,
    )
    assert m.FILL_SEARCH_TICKS * m.TICK_MS == lock.FILL_SEARCH_MS
    assert (m.DAY_MIN_USABLE, m.GAP_WINDOW_S, m.GAP_MIN_POINTS) == (
        lock.DAY_MIN_USABLE,
        lock.GAP_WINDOW_S,
        lock.GAP_MIN_POINTS,
    )
    assert m.GAP_LINE_LOOKBACK_MS == lock.GAP_LINE_LOOKBACK_MS
    assert tuple(k * m.TICK_MS for k in m.RET_LAGS) == lock.RET_WINDOWS_MS
    assert tuple(k * m.TICK_MS for k in m.OFI_LAGS) == lock.OFI_WINDOWS_MS
    assert lock.OFI_MIN_ROWS == 0.9
    for p90 in (0, 40, 100, 128, 150, 180, 200, 201):
        assert m.fill_delay_ms(p90) == lock._expected_fill_delay(p90)
