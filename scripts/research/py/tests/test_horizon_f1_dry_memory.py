"""dry_run releases a run's fits before the next run's execute (smoke2 was killed in unplanted:fits, 2026-11-22)."""

from __future__ import annotations

import gc
import weakref
from pathlib import Path

import pytest

from horizon.f1 import dry, readings


class _Fits(dict):
    """A dict that can be weakly referenced, standing in for the fits that runner.execute returns."""


class _HorizonFit:
    real = None


def test_the_planted_fits_are_released_before_the_unplanted_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pattern_dir = tmp_path / "pattern"
    pattern_dir.mkdir()
    for name in dry.PATTERN_FILES:
        (pattern_dir / name).write_bytes(name.encode())

    refs: list[weakref.ref] = []
    alive_when_called: list[bool] = []

    def fake_write_tape(pattern_path: Path, root: Path, planted: bool, seed: int) -> tuple[dict, dict]:
        return {"planted": planted}, {"planted": planted}

    def fake_execute(tape, expect, gaps, work, *, draws, progress):  # noqa: ANN001, ANN202
        gc.collect()
        alive_when_called.extend(ref() is not None for ref in refs)
        fits = _Fits({h: _HorizonFit() for h in readings.NULL_HORIZONS_S})
        refs.append(weakref.ref(fits))
        return {"run": len(refs)}, fits

    monkeypatch.setattr(dry, "write_tape", fake_write_tape)
    monkeypatch.setattr(dry.runner, "execute", fake_execute)
    monkeypatch.setattr(dry, "oracle_r2", lambda real, work, oracle_dir: 0.0)
    monkeypatch.setattr(dry, "verdict_of", lambda planted, oracle, unplanted: {"pass": False})

    out = dry.dry_run(pattern_dir, tmp_path / "out", draws=0)

    assert len(refs) == 2
    # the planted run's fits were gone when the unplanted run's execute started
    assert alive_when_called == [False]
    assert out["planted"] == {"run": 1}
    assert out["unplanted"] == {"run": 2}
    assert set(out["oracle"]) == {str(h) for h in readings.NULL_HORIZONS_S}
