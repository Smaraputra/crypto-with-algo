"""Marks the tests of the closed Round 4 and Lighter tracks that CI skips by default.

The files named in frozen_heavy.txt get the marker ``frozen_heavy`` on every test, so
``pytest -m "not frozen_heavy"`` leaves them out. A plain ``pytest`` still runs everything.
"""

from pathlib import Path

import pytest

FROZEN_HEAVY_LIST = Path(__file__).with_name("frozen_heavy.txt")


def frozen_heavy_files() -> frozenset[str]:
    lines = FROZEN_HEAVY_LIST.read_text().splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "frozen_heavy: slow tests of the closed Round 4 and Lighter tracks, skipped by CI by default"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    names = frozen_heavy_files()
    for item in items:
        if item.path.name in names:
            item.add_marker(pytest.mark.frozen_heavy)
