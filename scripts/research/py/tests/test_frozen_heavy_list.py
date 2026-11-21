"""The frozen_heavy list names real test files of the closed tracks and never a horizon file."""

from pathlib import Path

from tests.conftest import frozen_heavy_files

TESTS = Path(__file__).parent


def test_the_list_is_not_empty():
    assert len(frozen_heavy_files()) == 34


def test_every_listed_file_exists():
    missing = sorted(name for name in frozen_heavy_files() if not (TESTS / name).is_file())
    assert missing == []


def test_no_horizon_or_scalp_file_is_listed():
    assert sorted(n for n in frozen_heavy_files() if "horizon" in n or "scalp" in n) == []


def test_this_file_is_not_listed():
    assert Path(__file__).name not in frozen_heavy_files()
