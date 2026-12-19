"""Tests for horizon/v1/trust.py: the trust checks T1 to T10 and T6b, on hand-made exports only.

The world is four small exports in the exporter's format (gzip JSON lines and a manifest.json by the exporter's hash
rule): E2Xr2 (ten coins, 40 files, a manifest with a repair object and a repair2 object; the folder is named e2x), H
(5m and settlements), D (5m, 1h, 1d and settlements) and research-p3c (1h and 1d). Every coin holds 5 days of 288
five-minute bars from a seeded random walk,
starting 2021-12-30 00:00 UTC. E2Xr2 ends after 2022-01-02, H holds the days before 2022-01-01, D the days from
2022-01-01 to 2022-01-03 (one day past E2Xr2), research-p3c holds the 1h and 1d bars. The text's dates and counts are
module constants of trust.py and lock.py: the tests move them onto this world with monkeypatch (every constant stays
at the text's value in the module itself, and a test holds the text's values). Built once per module (about a
second), copied for every test.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import gzip
import hashlib
import io
import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from horizon.v1 import data, lock, run, trust

COINS = lock.SIGNAL_COINS
MS_5M, MS_1H, MS_1D = 300_000, 3_600_000, 86_400_000
T_FIRST = int(dt.datetime(2021, 12, 30, tzinfo=dt.UTC).timestamp() * 1000)
DAYS = 5
BARS = DAYS * 288
H_END = trust.H_END_MS  # 2022-01-01


def ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC).timestamp() * 1000)


T1_VALUES = (lock.EXPORTER_SHA256, lock.DATASET_FORMAT_SHA256)
REPAIR_COMMIT = "89abcdef0123456789abcdef0123456789abcdef"
# The repair object that repair.py writes into E2Xr's manifest.json (T1 reads "of" and "script", records "commit").
REPAIR_OBJECT = {"of": lock.E2X_DATASET_HASH, "script": lock.REPAIR_SCRIPT, "commit": REPAIR_COMMIT}
# The repair2 object that repair2.py writes into E2Xr2's manifest.json (brief 08: T1 reads "of" and "script", records
# "commit"). The manifest of every world holds both objects.
REPAIR2_COMMIT = "fedcba9876543210fedcba9876543210fedcba98"
REPAIR2_OBJECT = {"of": lock.E2XR_DATASET_HASH, "script": lock.REPAIR2_SCRIPT, "commit": REPAIR2_COMMIT}
# The repaired rows moved onto the small world: a 5m row, a 1h row and the 1d row, all inside D's overlap with E2Xr.
REPAIRED_5M = T_FIRST + 600 * MS_5M
REPAIRED_1H = T_FIRST + 60 * MS_1H
REPAIRED_1D = T_FIRST + 3 * MS_1D
# The rows of the second repair moved onto the small world, for one coin (ETHUSDT): a 5m row, a 1h row and a 1d row,
# inside D's overlap with E2Xr2 and apart from the rows of the first repair.
REPAIRED2_5M = T_FIRST + 700 * MS_5M
REPAIRED2_1H = T_FIRST + 80 * MS_1H
REPAIRED2_1D = T_FIRST + 2 * MS_1D
FIXED_GIT = {"head": "0123456789abcdef0123456789abcdef01234567", "clean": True, "how": "git"}


@pytest.fixture(autouse=True)
def fixed_git_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every output record carries the git commit (K1): a fixed value, so no test runs git."""
    monkeypatch.setattr(run, "git_state", lambda *args, **kwargs: dict(FIXED_GIT))


def write_t1_record(folder: Path) -> Path:
    """The printed record of the production step: sha256sum lines of the two files."""
    path = folder / "t1-record.txt"
    path.write_text(f"{lock.EXPORTER_SHA256}  export-dataset.ts\n{lock.DATASET_FORMAT_SHA256}  dataset-format.ts\n")
    return path


# ---------------------------------------------------------------------------
# The exports
# ---------------------------------------------------------------------------


def kline_rows(index: int) -> list[dict[str, Any]]:
    rng = np.random.default_rng([4242, index])
    t = T_FIRST + np.arange(BARS, dtype=np.int64) * MS_5M
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.002, BARS)))
    open_ = np.concatenate(([100.0], close[:-1]))
    wick = np.abs(rng.normal(0.0, 0.001, BARS))
    high = np.maximum(open_, close) * (1.0 + wick)
    low = np.minimum(open_, close) * (1.0 - wick)
    volume = rng.uniform(10.0, 1000.0, BARS)
    zero = {2 * 288 + 10, 2 * 288 + 11}  # two zero-volume bars on 2022-01-01
    if COINS[index] == "BTCUSDT":
        zero.add(3 * 288 + 5)  # BTCUSDT: a third one, on 2022-01-02
    rows = []
    for i in range(BARS):
        v = 0.0 if i in zero else float(volume[i])
        rows.append(
            {
                "t": int(t[i]),
                "o": float(open_[i]),
                "h": float(high[i]),
                "l": float(low[i]),
                "c": float(close[i]),
                "v": v,
                "qv": v * float(close[i]),
                "n": int(rng.integers(1, 500)),
                "tbv": v / 2.0,
            }
        )
    return rows


def aggregate(rows: list[dict[str, Any]], size: int) -> list[dict[str, Any]]:
    out = []
    for start in range(0, len(rows), size):
        group = rows[start : start + size]
        out.append(
            {
                "t": group[0]["t"],
                "o": group[0]["o"],
                "h": max(r["h"] for r in group),
                "l": min(r["l"] for r in group),
                "c": group[-1]["c"],
                "v": sum(r["v"] for r in group),
                "qv": sum(r["qv"] for r in group),
                "n": sum(r["n"] for r in group),
                "tbv": sum(r["tbv"] for r in group),
            }
        )
    return out


def funding_rows() -> list[dict[str, Any]]:
    return [{"t": T_FIRST + k * 8 * MS_1H, "rate": 0.0001 * (k + 1), "intervalHours": 8} for k in range(DAYS * 3)]


def gz_bytes(rows: list[dict[str, Any]]) -> bytes:
    payload = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows).encode()
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, compresslevel=1, mtime=0) as handle:
        handle.write(payload)
    return buffer.getvalue()


def read_rows(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def exporter_dataset_hash(shas: list[str]) -> str:
    """The exporter's rule, written out again here: sorted, joined by a newline, no trailing newline."""
    return hashlib.sha256("\n".join(sorted(shas)).encode()).hexdigest()


def entry_of(relative: str, rows: list[dict[str, Any]], payload: bytes) -> dict[str, Any]:
    kind, symbol, name = relative.split("/")
    return {
        "path": relative,
        "kind": kind,
        "symbol": symbol,
        "interval": name.split(".")[0],
        "rowCount": len(rows),
        "startMs": rows[0]["t"] if rows else None,
        "endMs": rows[-1]["t"] if rows else None,
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def write_manifest(folder: Path, entries: list[dict[str, Any]], repair: object = None, repair2: object = None) -> None:
    manifest = {
        "version": 1,
        "generatedAt": "2026-12-05T00:00:00.000Z",
        "commit": "test",
        "lockboxStart": "2026-07-01T00:00:00.000Z",
        "files": entries,
        "datasetHash": exporter_dataset_hash([entry["sha256"] for entry in entries]),
    }
    if repair is not None:
        manifest["repair"] = repair
    if repair2 is not None:
        manifest["repair2"] = repair2
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def write_export(
    folder: Path, files: dict[str, list[dict[str, Any]]], repair: object = None, repair2: object = None
) -> None:
    entries = []
    for relative, rows in files.items():
        payload = gz_bytes(rows)
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        entries.append(entry_of(relative, rows, payload))
    write_manifest(folder, entries, repair, repair2)


def build_base(root: Path) -> None:
    e2x: dict[str, list[dict[str, Any]]] = {}
    h: dict[str, list[dict[str, Any]]] = {}
    d: dict[str, list[dict[str, Any]]] = {}
    p3c: dict[str, list[dict[str, Any]]] = {}
    funding = funding_rows()
    for index, coin in enumerate(COINS):
        five = kline_rows(index)
        hour, day = aggregate(five, 12), aggregate(five, 288)
        e2x[lock.perp_path(coin, "5m")] = five[:1152]
        e2x[lock.perp_path(coin, "1h")] = hour[:96]
        e2x[lock.perp_path(coin, "1d")] = day[:4]
        e2x[lock.funding_path(coin)] = funding[:12]
        h[lock.perp_path(coin, "5m")] = five[:576]
        h[lock.funding_path(coin)] = funding[:6]
        d[lock.perp_path(coin, "5m")] = five[576:]
        d[lock.perp_path(coin, "1h")] = hour[48:]
        d[lock.perp_path(coin, "1d")] = day[2:]
        d[lock.funding_path(coin)] = funding[6:]
        p3c[lock.perp_path(coin, "1h")] = hour
        p3c[lock.perp_path(coin, "1d")] = day
    for name, files in (("e2x", e2x), ("h", h), ("d", d), ("p3c", p3c)):
        # only E2Xr2's manifest.json holds the two repair objects (the folder keeps the name e2x)
        write_export(
            root / name,
            files,
            dict(REPAIR_OBJECT) if name == "e2x" else None,
            dict(REPAIR2_OBJECT) if name == "e2x" else None,
        )


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("horizon_v1_trust_base")
    build_base(root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


class World:
    """A copy of the base exports for one test, with the text's constants moved onto it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.mp = monkeypatch
        self.e2x, self.h, self.d, self.p3c = (root / name for name in ("e2x", "h", "d", "p3c"))
        monkeypatch.setattr(lock, "H_FUNDING_COUNTS", {coin: 6 for coin in COINS})
        monkeypatch.setattr(
            trust, "LAST_BAR_MS", {"5m": ms(2022, 1, 2, 23, 55), "1h": ms(2022, 1, 2, 23), "1d": ms(2022, 1, 2)}
        )
        monkeypatch.setattr(trust, "CUTOFF_MS", ms(2022, 1, 3))
        monkeypatch.setattr(trust, "ROWS_5M_AFTER_H", 576)
        monkeypatch.setattr(trust, "T9_FULL_DAYS", (dt.date(2022, 1, 1), dt.date(2022, 1, 2)))
        monkeypatch.setattr(trust, "T9_HOUR_STARTS_MS", (ms(2021, 12, 31, 20), ms(2021, 12, 31, 21)))
        monkeypatch.setattr(trust, "ZERO_VOLUME_PER_COIN", 2)
        monkeypatch.setattr(trust, "ZERO_VOLUME_BTC", 3)
        monkeypatch.setattr(trust, "VOID_DAYS_PER_COIN", 1)
        monkeypatch.setattr(trust, "VOID_DAYS_BTC", 2)
        # brief 08: no row of the second repair lies in this world until a test moves some onto it (`move_repair2`)
        monkeypatch.setattr(lock, "REPAIR2_MS", {})
        self.refresh()

    def folder(self, which: str) -> Path:
        return {"e2x": self.e2x, "h": self.h, "d": self.d, "p3c": self.p3c}[which]

    def refresh(self) -> None:
        """Put the references' hashes on record again after an edit (a test of a refusal edits around this)."""
        h = json.loads((self.h / "manifest.json").read_text())["datasetHash"]
        d = json.loads((self.d / "manifest.json").read_text())["datasetHash"]
        p = json.loads((self.p3c / "manifest.json").read_text())["datasetHash"]
        self.mp.setattr(lock, "H_DATASET_SHA256", h)
        self.mp.setattr(lock, "H_MANIFEST_SHA256", hashlib.sha256((self.h / "manifest.json").read_bytes()).hexdigest())
        self.mp.setattr(lock, "D_DATASET_SHA256", d)
        self.mp.setattr(lock, "P3C_SHA256", p)
        self.mp.setattr(lock, "P3C_PREFIX", p[:12])

    def inputs(self) -> trust.Inputs:
        return trust.Inputs(self.e2x, self.h, self.d, self.p3c)

    def edit(self, which: str, relative: str, change: Callable[[list[dict[str, Any]]], object]) -> None:
        """Change the rows of one file and bring its manifest entry and datasetHash along."""
        folder = self.folder(which)
        rows = read_rows(folder / relative)
        result = change(rows)
        if result is not None:
            rows = result  # type: ignore[assignment]
        payload = gz_bytes(rows)
        (folder / relative).write_bytes(payload)
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["files"] = [
            entry_of(relative, rows, payload) if e["path"] == relative else e for e in manifest["files"]
        ]
        write_manifest(folder, manifest["files"], manifest.get("repair"), manifest.get("repair2"))
        self.refresh()

    def edit_manifest(self, which: str, change: Callable[[list[dict[str, Any]]], object]) -> None:
        """Change the manifest's entries only (the files stay), keeping datasetHash and the repair object true."""
        folder = self.folder(which)
        manifest = json.loads((folder / "manifest.json").read_text())
        entries = manifest["files"]
        result = change(entries)
        write_manifest(
            folder,
            entries if result is None else result,  # type: ignore[arg-type]
            manifest.get("repair"),
            manifest.get("repair2"),
        )
        self.refresh()

    def edit_manifest_object(self, change: Callable[[dict[str, Any]], object]) -> None:
        """Change E2Xr2's manifest.json as a whole object (a repair object, say). The files and hashes stay."""
        path = self.e2x / "manifest.json"
        manifest = json.loads(path.read_text())
        change(manifest)
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def move_repair(self) -> None:
        """Move the repaired rows of rule 1 onto the world: one 5m row, one 1h row and the 1d row, for every coin."""
        self.mp.setattr(lock, "REPAIR_5M_MS", (REPAIRED_5M,))
        self.mp.setattr(lock, "REPAIR_1H_MS", (REPAIRED_1H,))
        self.mp.setattr(lock, "REPAIR_1D_MS", (REPAIRED_1D,))

    def move_repair2(self) -> None:
        """Move the rows of the second repair onto the world: a 5m row, a 1h row and a 1d row of ETHUSDT only."""
        self.mp.setattr(
            lock,
            "REPAIR2_MS",
            {"ETHUSDT": {"5m": (REPAIRED2_5M,), "1h": (REPAIRED2_1H,), "1d": (REPAIRED2_1D,)}},
        )

    def check(self, name: str) -> dict[str, Any]:
        return trust.run_check(name, self.inputs(), T1_VALUES)


@pytest.fixture
def world(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    shutil.copytree(base, tmp_path / "w")
    # Draft 17 fills lock.DATA_SHA256 with E2Xr2's datasetHash. The small world is not E2Xr2 and `World.edit` rewrites
    # its datasetHash, so every test runs under the condition it was written for (no value on record). The tests of a
    # filled value set it themselves.
    monkeypatch.setattr(lock, "DATA_SHA256", None)
    return World(tmp_path / "w", monkeypatch)


def file_index(rows: list[dict[str, Any]], t: int) -> int:
    return next(i for i, row in enumerate(rows) if row["t"] == t)


def remove_at(index: int) -> Callable[[list[dict[str, Any]]], None]:
    def change(rows: list[dict[str, Any]]) -> None:
        del rows[index]

    return change


def set_field(index: int, field: str, value: Any) -> Callable[[list[dict[str, Any]]], None]:
    def change(rows: list[dict[str, Any]]) -> None:
        rows[index][field] = value

    return change


def scale_field(index: int, field: str, factor: float) -> Callable[[list[dict[str, Any]]], None]:
    def change(rows: list[dict[str, Any]]) -> None:
        rows[index][field] *= factor

    return change


E5 = lock.perp_path("ETHUSDT", "5m")
E1H = lock.perp_path("ETHUSDT", "1h")
E1D = lock.perp_path("ETHUSDT", "1d")
EF = lock.funding_path("ETHUSDT")
STEP = {E5: MS_5M, E1H: MS_1H, E1D: MS_1D}


# ---------------------------------------------------------------------------
# The world passes, the outputs have the shape the rest of the lock reads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["T1", "T2", "T3", "T4", "T5", "T6", "T6b", "T7", "T8", "T9", "T10"])
def test_every_check_passes_on_the_world(world: World, name: str) -> None:
    record = world.check(name)
    assert record["passed"] is True, record["problems"]
    assert record["check"] == name
    assert record["lock_digest"] == lock.lock_digest()
    assert record["problems"] == []


def test_the_world_is_what_the_tests_say_it_is(world: World) -> None:
    for folder in (world.e2x, world.h, world.d, world.p3c):
        manifest = json.loads((folder / "manifest.json").read_text())
        assert manifest["datasetHash"] == exporter_dataset_hash([e["sha256"] for e in manifest["files"]])
    assert len(json.loads((world.e2x / "manifest.json").read_text())["files"]) == 40
    assert len(json.loads((world.h / "manifest.json").read_text())["files"]) == 20


def test_the_text_values_are_the_modules_values() -> None:
    assert trust.START_MS == ms(2020, 1, 1)
    assert trust.CUTOFF_MS == ms(2026, 7, 1)
    assert trust.LAST_BAR_MS == {"5m": ms(2026, 6, 30, 23, 55), "1h": ms(2026, 6, 30, 23), "1d": ms(2026, 6, 30)}
    assert trust.ROWS_5M_AFTER_H == 472_896 == 1642 * 288
    assert trust.H_END_MS == ms(2022, 1, 1)
    assert trust.FUNDING_GAP_MS == 8 * 3_600_000 + 60_000
    assert trust.T9_FULL_DAY_COINS == ("SOLUSDT", "XRPUSDT")
    assert trust.T9_FULL_DAYS == (
        dt.date(2022, 2, 26),
        dt.date(2022, 2, 27),
        dt.date(2022, 2, 28),
        dt.date(2022, 4, 1),
        dt.date(2022, 4, 2),
    )
    assert trust.T9_HOUR_STARTS_MS == (ms(2024, 10, 28, 20), ms(2024, 10, 28, 21))
    # draft 17: the family C record (36 per coin, BTCUSDT 55) less the 14 bars of 2024-10-28 that the first repair
    # fills and, for BTCUSDT, the 19 bars of 2023-11-10 15:10 to 16:40 that repair 2 fills, which voids one day less
    # (22 per coin, BTCUSDT included, and 6 void days per coin, BTCUSDT included; from 41 and 7 after the first repair).
    assert (trust.ZERO_VOLUME_PER_COIN, trust.ZERO_VOLUME_BTC) == (22, 22) == (36 - 14, 55 - 14 - 19)
    assert (trust.VOID_DAYS_PER_COIN, trust.VOID_DAYS_BTC) == (6, 6) == (6, 7 - 1)
    assert trust.CHECK_ORDER == ("T1", "T2", "T3", "T4", "T5", "T6", "T6b", "T7", "T8", "T9", "T10")
    assert lock.H_FUNDING_COUNTS == {
        "BTCUSDT": 2193,
        "ETHUSDT": 2193,
        "BNBUSDT": 2072,
        "SOLUSDT": 1423,
        "XRPUSDT": 2177,
        "ADAUSDT": 2137,
        "DOGEUSDT": 1619,
        "AVAXUSDT": 1396,
        "DOTUSDT": 1496,
        "LINKUSDT": 2144,
    }


def test_the_outputs_carry_the_manifest_shape_that_run_reads(world: World, tmp_path: Path) -> None:
    out = tmp_path / "trust"
    assert run_all(world, out) == 0
    e2x_sha = hashlib.sha256((world.e2x / "manifest.json").read_bytes()).hexdigest()
    assert sorted(path.name for path in out.glob("*.json")) == sorted(f"{name}.json" for name in trust.CHECK_ORDER)
    for path in out.glob("*.json"):
        record = json.loads(path.read_text())
        assert set(record) >= {"check", "lock_digest", lock.TRUST_MANIFEST_KEY, "passed", "counts", "times", "problems"}
        if record["check"] != "T1":
            assert record[lock.TRUST_MANIFEST_KEY][lock.TRUST_EXPORT_NAME] == e2x_sha
    # T1 was given the export, so it carries the shape too.
    assert json.loads((out / "T1.json").read_text())[lock.TRUST_MANIFEST_KEY] == {lock.TRUST_EXPORT_NAME: e2x_sha}
    # run.py's own reader accepts the folder and its data-check compares the manifest with it
    assert run.trust_manifest_sha(out) == e2x_sha
    checked = run.data_check(world.e2x, anchor=None, trust_dir=out)
    assert checked["manifest_compared_with"] == ["trust outputs"]
    assert checked["manifest_sha256"] == e2x_sha
    # the other exports' manifests are recorded too, by name
    t6 = json.loads((out / "T6.json").read_text())[lock.TRUST_MANIFEST_KEY]
    assert set(t6) == {lock.TRUST_EXPORT_NAME, "H", "D"}
    assert t6["H"] == hashlib.sha256((world.h / "manifest.json").read_bytes()).hexdigest()
    assert set(json.loads((out / "T6b.json").read_text())[lock.TRUST_MANIFEST_KEY]) == {
        lock.TRUST_EXPORT_NAME,
        "research-p3c",
    }


def test_every_output_carries_the_git_commit_and_the_library_versions(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """K1, the text's "Every output records the digest, the git commit and the numpy and pandas versions"."""
    fixed = {"head": "ab" * 20, "clean": False, "how": "attested by environment"}
    world.mp.setattr(run, "git_state", lambda *args, **kwargs: dict(fixed))

    def has_banner(record: dict[str, Any], command: str) -> None:
        assert record["command"] == command
        assert record["lock_digest"] == lock.lock_digest()
        assert record["git_commit"] == fixed["head"]
        assert record["git_how"] == "attested by environment"
        assert record["tree_clean"] is False
        assert record["numpy"] == np.__version__
        assert record["pandas"] == pd.__version__

    for name in trust.CHECK_ORDER:
        has_banner(world.check(name), f"trust {name}")
    out = tmp_path / "trust"
    assert run_all(world, out) == 0
    shown = capsys.readouterr().out
    assert f"git commit {fixed['head']} (attested by environment)" in shown
    assert f"numpy {np.__version__}, pandas {pd.__version__}" in shown
    assert shown.startswith("horizon-v1, trust all\nlock digest ")
    for name in trust.CHECK_ORDER:
        has_banner(json.loads((out / f"{name}.json").read_text()), f"trust {name}")
    single = tmp_path / "T4.json"
    assert trust.main(["t4", "--export", str(world.e2x), "--out", str(single)]) == 0
    shown = capsys.readouterr().out
    has_banner(json.loads(single.read_text()), "trust T4")
    assert shown.startswith("horizon-v1, trust T4\nlock digest ")
    assert f"git commit {fixed['head']} (attested by environment)" in shown
    assert f"numpy {np.__version__}, pandas {pd.__version__}" in shown


def test_a_git_state_that_cannot_be_read_is_a_refusal(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object, **kwargs: object) -> dict[str, Any]:
        raise run.Refusal("the git commit is unknown: there is no .git and HORIZON_GIT_HEAD is not set")

    world.mp.setattr(run, "git_state", refuse)
    out = tmp_path / "T2.json"
    assert trust.main(["t2", "--export", str(world.e2x), "--out", str(out)]) == trust.EXIT_REFUSED
    assert "refused: the git commit is unknown" in capsys.readouterr().err
    assert not out.exists()


def test_a_t1_output_without_the_export_is_skipped_by_run_not_refused(world: World, tmp_path: Path) -> None:
    out = tmp_path / "trust"
    out.mkdir()
    # draft 17: the command line needs --export for t1, so an output without one comes from check_t1 itself
    run.write_json_atomic(out / "T1.json", trust.check_t1(*T1_VALUES))
    assert json.loads((out / "T1.json").read_text())[lock.TRUST_MANIFEST_KEY] == {}
    assert trust.main(["t2", "--export", str(world.e2x), "--out", str(out / "T2.json")]) == 0
    assert run.trust_manifest_sha(out) == hashlib.sha256((world.e2x / "manifest.json").read_bytes()).hexdigest()


def _no_float(text: str) -> object:
    def refuse(token: str) -> float:
        raise AssertionError(f"a float in an output: {token}")

    return json.loads(text, parse_float=refuse)


def test_no_output_holds_a_float(world: World, tmp_path: Path) -> None:
    """Counts, times, hashes and names only: no price, volume or rate (the allow-list of count ratios is empty)."""
    world.edit("e2x", E1H, scale_field(5, "h", 1.01))
    world.edit("e2x", EF, set_field(9, "intervalHours", None))
    world.edit("e2x", E5, remove_at(100))
    world.edit("h", E5, scale_field(10, "v", 2.0))
    for name in trust.CHECK_ORDER:
        record = world.check(name)
        _no_float(json.dumps(record))
        _no_float(run.dumps(record))
    out = tmp_path / "t.json"
    assert trust.main(["t8", "--export", str(world.e2x), "--out", str(out)]) == 3
    _no_float(out.read_text())


def test_a_value_of_the_data_never_reaches_an_output(world: World) -> None:
    """The only figures an output may hold are counts and times: no volume of the world appears in any record."""
    volumes = {repr(row["v"]) for row in read_rows(world.e2x / E5)[:200]}
    text = "".join(run.dumps(world.check(name)) for name in trust.CHECK_ORDER)
    assert not any(volume in text for volume in volumes if volume != "0.0")


# ---------------------------------------------------------------------------
# Refusals (a failed precondition is not a check result)
# ---------------------------------------------------------------------------


def test_every_check_refuses_while_p3c_is_unfilled_or_has_the_wrong_prefix(world: World) -> None:
    world.mp.setattr(lock, "P3C_SHA256", None)
    for name in trust.CHECK_ORDER:
        with pytest.raises(trust.TrustRefusal, match="P3C_SHA256 is not filled"):
            world.check(name)
    world.mp.setattr(lock, "P3C_PREFIX", "b4c1a0461ca5")
    world.mp.setattr(lock, "P3C_SHA256", "a" * 64)
    with pytest.raises(trust.TrustRefusal, match="P3C_SHA256 is not filled"):
        world.check("T6b")


def test_a_check_that_needs_a_reference_refuses_without_it(world: World) -> None:
    for name, missing in (("T3", "h"), ("T5", "h"), ("T7", "h"), ("T6", "d"), ("T6b", "p3c")):
        inputs = trust.Inputs(
            world.e2x,
            None if missing == "h" else world.h,
            None if missing == "d" else world.d,
            None if missing == "p3c" else world.p3c,
        )
        with pytest.raises(trust.TrustRefusal, match=f"--{missing}"):
            trust.run_check(name, inputs, T1_VALUES)


def test_the_export_is_refused_when_its_manifest_is_missing_or_its_datasetHash_is_not_its_values(world: World) -> None:
    manifest = json.loads((world.e2x / "manifest.json").read_text())
    manifest["datasetHash"] = "0" * 64
    (world.e2x / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(trust.TrustRefusal, match="datasetHash is not the hash of its file sha256 values"):
        world.check("T2")
    (world.e2x / "manifest.json").unlink()
    with pytest.raises(trust.TrustRefusal, match="manifest.json is missing"):
        world.check("T2")


def test_the_export_is_refused_when_a_file_is_not_the_one_its_manifest_hashes(world: World) -> None:
    (world.e2x / E5).write_bytes(gz_bytes(read_rows(world.e2x / E5)[:-1]))
    with pytest.raises(trust.TrustRefusal, match=r"ETHUSDT/5m.jsonl.gz does not have the sha256"):
        world.check("T4")


def test_the_export_is_refused_when_data_sha256_is_filled_and_differs(world: World) -> None:
    world.mp.setattr(lock, "DATA_SHA256", "f" * 64)
    with pytest.raises(trust.TrustRefusal, match="datasetHash is not the one on record"):
        world.check("T2")
    world.mp.setattr(lock, "DATA_SHA256", json.loads((world.e2x / "manifest.json").read_text())["datasetHash"])
    assert world.check("T2")["passed"] is True


def test_a_manifest_that_disagrees_with_its_file_is_refused(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == E5)["rowCount"] += 1

    world.edit_manifest("e2x", change)
    with pytest.raises(trust.TrustRefusal, match="rowCount, startMs or endMs unlike its manifest"):
        world.check("T4")


def test_a_row_without_an_integer_t_and_a_line_that_is_not_json_are_refused(world: World) -> None:
    world.edit("e2x", E5, set_field(3, "t", 1.5))
    with pytest.raises(trust.TrustRefusal, match="line 4 has no integer t"):
        world.check("T4")
    world.edit("e2x", E5, set_field(3, "t", T_FIRST + 3 * MS_5M))
    bad = gzip.compress(b'{"t": 1}\nnot json\n')
    (world.e2x / E1H).write_bytes(bad)

    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == E1H).update(sha256=hashlib.sha256(bad).hexdigest())

    world.edit_manifest("e2x", change)
    with pytest.raises(trust.TrustRefusal, match="line 2 is not valid JSON"):
        world.check("T4")


def test_the_h_manifest_must_be_the_one_on_record_and_the_references_hashes_too(world: World) -> None:
    world.mp.setattr(lock, "H_MANIFEST_SHA256", "1" * 64)
    with pytest.raises(trust.TrustRefusal, match=r"H: the sha256 of manifest.json is not the one on record"):
        world.check("T3")
    world.refresh()
    world.mp.setattr(lock, "H_DATASET_SHA256", "2" * 64)
    with pytest.raises(trust.TrustRefusal, match=r"H: the datasetHash is not the one on record"):
        world.check("T5")
    world.refresh()
    world.mp.setattr(lock, "D_DATASET_SHA256", "3" * 64)
    with pytest.raises(trust.TrustRefusal, match=r"D: the datasetHash is not the one on record"):
        world.check("T6")
    world.refresh()
    world.mp.setattr(lock, "P3C_PREFIX", "b4c1a0461ca5")
    world.mp.setattr(lock, "P3C_SHA256", "b4c1a0461ca5" + "4" * 52)
    with pytest.raises(trust.TrustRefusal, match=r"research-p3c: the datasetHash is not the one on record"):
        world.check("T6b")


def test_t5_and_t7_refuse_an_h_manifest_that_is_not_the_one_on_record(world: World) -> None:
    """K9: T5 and T7 share `_h` with T3 and refuse on the same grounds."""
    world.mp.setattr(lock, "H_MANIFEST_SHA256", "1" * 64)
    for name in ("T5", "T7"):
        with pytest.raises(trust.TrustRefusal, match=r"H: the sha256 of manifest.json is not the one on record"):
            world.check(name)
    world.refresh()
    assert world.check("T5")["passed"] is True and world.check("T7")["passed"] is True


def test_t6b_refuses_by_itself_while_p3c_sha256_is_unfilled(world: World) -> None:
    """K8: `_p3c` asks lock.p3c_problems() itself, so a caller that skips run_check still gets the refusal."""
    world.mp.setattr(lock, "P3C_SHA256", None)
    with pytest.raises(trust.TrustRefusal, match="P3C_SHA256 is not filled"):
        trust.check_t6b(world.inputs())
    with pytest.raises(trust.TrustRefusal, match="P3C_SHA256 is not filled"):
        trust._p3c(world.inputs())
    world.mp.setattr(lock, "P3C_PREFIX", "b4c1a0461ca5")
    world.mp.setattr(lock, "P3C_SHA256", "a" * 64)
    with pytest.raises(trust.TrustRefusal, match="P3C_SHA256 is not filled"):
        trust.check_t6b(world.inputs())
    world.refresh()
    assert trust.check_t6b(world.inputs())["passed"] is True


def test_a_reference_that_lacks_a_file_the_check_reads_is_refused(world: World) -> None:
    world.edit_manifest("h", lambda entries: [e for e in entries if e["path"] != E5])
    with pytest.raises(trust.TrustRefusal, match="ETHUSDT: the H manifest does not list its 5m file"):
        world.check("T5")
    with pytest.raises(trust.TrustRefusal, match="ETHUSDT: a manifest does not list the 5m, 1h and 1d files"):
        world.check("T3")
    world.edit_manifest("e2x", lambda entries: [e for e in entries if e["path"] != EF])
    with pytest.raises(
        trust.TrustRefusal, match=f"{lock.TRUST_EXPORT_NAME}: the manifest does not list funding/ETHUSDT/settlements"
    ):
        world.check("T7")


def test_the_command_line_refuses_with_a_reason_on_stderr_and_writes_nothing(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "o.json"
    world.mp.setattr(lock, "P3C_SHA256", None)
    assert trust.main(["t2", "--export", str(world.e2x), "--out", str(out)]) == trust.EXIT_REFUSED
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("refused: P3C_SHA256 is not filled")
    assert not out.exists()
    assert trust.main([]) == 2
    assert "refused" in capsys.readouterr().err
    world.refresh()
    assert trust.main(["t3", "--export", str(world.e2x), "--out", str(out)]) == 2
    assert "--h" in capsys.readouterr().err
    assert not out.exists()


# ---------------------------------------------------------------------------
# T1
# ---------------------------------------------------------------------------


def test_t1_compares_the_two_values_with_the_text() -> None:
    ok = trust.check_t1(lock.EXPORTER_SHA256, lock.DATASET_FORMAT_SHA256)
    assert ok["passed"] is True and ok["counts"]["exporter_matches"] and ok["counts"]["format_matches"]
    assert ok["counts"]["repair_object_read"] is False
    assert lock.EXPORTER_SHA256 == "7876eb368741c6a5417e36c3a70ac003c51079204dc044b5d3f8a2d3b76f91f7"
    assert lock.DATASET_FORMAT_SHA256 == "744a48003a02967e5b81adb85b7e2d3b133b4871fecdb919600a7829a15c6e39"
    bad_exporter = trust.check_t1("0" * 64, lock.DATASET_FORMAT_SHA256)
    assert bad_exporter["passed"] is False and bad_exporter["counts"]["exporter_matches"] is False
    assert bad_exporter["counts"]["format_matches"] is True
    bad_format = trust.check_t1(lock.EXPORTER_SHA256, "0" * 64)
    assert bad_format["passed"] is False and bad_format["counts"]["format_matches"] is False


def test_t1_reads_the_printed_record() -> None:
    text = (
        "some banner line\n"
        f"{lock.DATASET_FORMAT_SHA256}  /app/scripts/research/dataset-format.ts\n"
        f"{lock.EXPORTER_SHA256} *scripts/research/export-dataset.ts\n"
        "trailing words\n"
    )
    assert trust.parse_t1_record(text) == (lock.EXPORTER_SHA256, lock.DATASET_FORMAT_SHA256)
    with pytest.raises(trust.TrustRefusal, match="does not name dataset-format.ts"):
        trust.parse_t1_record(f"{lock.EXPORTER_SHA256}  export-dataset.ts\n")
    with pytest.raises(trust.TrustRefusal, match="does not name export-dataset.ts"):
        trust.parse_t1_record("")
    with pytest.raises(trust.TrustRefusal, match="two different sha256 for export-dataset.ts"):
        trust.parse_t1_record(
            f"{'1' * 64}  export-dataset.ts\n{'2' * 64}  other/export-dataset.ts\n"
            f"{lock.DATASET_FORMAT_SHA256}  dataset-format.ts\n"
        )


def test_t1_on_the_command_line(world: World, tmp_path: Path) -> None:
    record = tmp_path / "t1.txt"
    record.write_text(f"{lock.EXPORTER_SHA256}  export-dataset.ts\n{lock.DATASET_FORMAT_SHA256}  dataset-format.ts\n")
    out = tmp_path / "T1.json"
    export = ["--export", str(world.e2x)]
    assert trust.main(["t1", "--record", str(record), *export, "--out", str(out)]) == 0
    assert json.loads(out.read_text())["passed"] is True
    assert trust.main(["t1", "--values", "0" * 64, lock.DATASET_FORMAT_SHA256, *export, "--out", str(out)]) == 1
    assert json.loads(out.read_text())["passed"] is False
    assert trust.main(["t1", *export, "--out", str(out)]) == 2
    # gate 151 N6: both sources at once are refused, and nothing is written
    out.unlink()
    assert trust.main(["t1", "--values", "0" * 64, "1" * 64, "--record", str(record), *export, "--out", str(out)]) == 2
    assert not out.exists()


def test_t1_on_the_command_line_needs_the_export(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Draft 17: T1 reads E2Xr2's repair objects, so --export is required (argparse refuses, nothing is written)."""
    record = write_t1_record(tmp_path)
    out = tmp_path / "T1.json"
    assert trust.main(["t1", "--record", str(record), "--out", str(out)]) == trust.EXIT_REFUSED
    assert "--export" in capsys.readouterr().err
    assert trust.main(["t1", "--values", *T1_VALUES, "--out", str(out)]) == trust.EXIT_REFUSED
    assert not out.exists()


def test_t1_through_the_runner_refuses_without_an_export() -> None:
    """Gate 197: run_check("T1") never returns a pass without reading E2Xr2's repair objects."""
    with pytest.raises(trust.TrustRefusal, match="--export is needed"):
        trust.run_check("T1", trust.Inputs(None), T1_VALUES)


def test_t1_reads_the_repair_object_of_the_manifest_and_records_it(world: World) -> None:
    record = world.check("T1")
    assert record["passed"] is True and record["problems"] == []
    counts = record["counts"]
    assert counts["repair_object_read"] is True
    assert counts["repair_present"] is True
    assert (counts["repair_of"], counts["repair_script"], counts["repair_commit"]) == (
        lock.E2X_DATASET_HASH,
        lock.REPAIR_SCRIPT,
        REPAIR_COMMIT,
    )
    assert counts["repair_of_matches"] is True and counts["repair_script_matches"] is True
    assert counts["exporter_matches"] is True and counts["format_matches"] is True
    # the commit is recorded and not judged: any text, or none, passes
    world.edit_manifest_object(lambda m: m["repair"].update(commit="anything"))
    assert world.check("T1")["counts"]["repair_commit"] == "anything"
    world.edit_manifest_object(lambda m: m["repair"].pop("commit"))
    record = world.check("T1")
    assert record["passed"] is True and record["counts"]["repair_commit"] is None


@pytest.mark.parametrize("bad", [None, "a repair", ["of", "script"], 7])
def test_t1_fails_without_a_repair_object(world: World, bad: object) -> None:
    def change(manifest: dict[str, Any]) -> None:
        if bad is None:
            del manifest["repair"]
        else:
            manifest["repair"] = bad

    world.edit_manifest_object(change)
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: manifest.json holds no repair object"]
    counts = record["counts"]
    assert counts["repair_present"] is False
    assert (counts["repair_of"], counts["repair_script"], counts["repair_commit"]) == (None, None, None)
    assert counts["repair_of_matches"] is False and counts["repair_script_matches"] is False


@pytest.mark.parametrize("value", ["0" * 64, "", None, 5])
def test_t1_fails_when_the_repair_object_is_not_of_e2x(world: World, value: object) -> None:
    world.edit_manifest_object(lambda m: m["repair"].update(of=value))
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: the repair object's of is not E2X's datasetHash (rule 1)"]
    assert record["counts"]["repair_of_matches"] is False and record["counts"]["repair_script_matches"] is True
    assert record["counts"]["repair_of"] == (value if isinstance(value, str) else None)
    world.edit_manifest_object(lambda m: m["repair"].pop("of"))
    assert world.check("T1")["passed"] is False


@pytest.mark.parametrize("value", ["horizon/v1/run.py", "", None, ["horizon/v1/repair.py"]])
def test_t1_fails_when_the_repair_object_names_another_script(world: World, value: object) -> None:
    world.edit_manifest_object(lambda m: m["repair"].update(script=value))
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: the repair object's script is not horizon/v1/repair.py"]
    assert record["counts"]["repair_script_matches"] is False and record["counts"]["repair_of_matches"] is True


def test_t1_reads_the_repair2_object_of_the_manifest_and_records_it(world: World) -> None:
    """Brief 08: E2Xr2's manifest.json holds the first repair object unchanged and a second one, `repair2`."""
    record = world.check("T1")
    assert record["passed"] is True and record["problems"] == []
    counts = record["counts"]
    assert counts["repair2_present"] is True
    assert (counts["repair2_of"], counts["repair2_script"], counts["repair2_commit"]) == (
        lock.E2XR_DATASET_HASH,
        lock.REPAIR2_SCRIPT,
        REPAIR2_COMMIT,
    )
    assert counts["repair2_of_expected"] == lock.E2XR_DATASET_HASH
    assert counts["repair2_script_expected"] == lock.REPAIR2_SCRIPT == "horizon/v1/repair2.py"
    assert counts["repair2_of_matches"] is True and counts["repair2_script_matches"] is True
    # the first repair is read as before, beside it
    assert counts["repair_present"] is True and counts["repair_of_matches"] is True
    assert counts["repair_script_matches"] is True and counts["repair_commit"] == REPAIR_COMMIT
    # the commit is recorded and not judged: any text, or none, passes
    world.edit_manifest_object(lambda m: m["repair2"].update(commit="anything"))
    assert world.check("T1")["counts"]["repair2_commit"] == "anything"
    world.edit_manifest_object(lambda m: m["repair2"].pop("commit"))
    record = world.check("T1")
    assert record["passed"] is True and record["counts"]["repair2_commit"] is None
    # the T1 record of the export without the object read says nothing about it
    assert "repair2_present" not in trust.check_t1(*T1_VALUES)["counts"]


@pytest.mark.parametrize("bad", [None, "a repair", ["of", "script"], 7])
def test_t1_fails_without_a_repair2_object(world: World, bad: object) -> None:
    def change(manifest: dict[str, Any]) -> None:
        if bad is None:
            del manifest["repair2"]
        else:
            manifest["repair2"] = bad

    world.edit_manifest_object(change)
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: manifest.json holds no repair2 object"]
    counts = record["counts"]
    assert counts["repair2_present"] is False
    assert (counts["repair2_of"], counts["repair2_script"], counts["repair2_commit"]) == (None, None, None)
    assert counts["repair2_of_matches"] is False and counts["repair2_script_matches"] is False
    # the first repair object is still read and still good
    assert counts["repair_present"] is True and counts["repair_of_matches"] is True


@pytest.mark.parametrize("value", ["0" * 64, "", None, 5, lock.E2X_DATASET_HASH])
def test_t1_fails_when_the_repair2_object_is_not_of_e2xr(world: World, value: object) -> None:
    world.edit_manifest_object(lambda m: m["repair2"].update(of=value))
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [
        f"{lock.TRUST_EXPORT_NAME}: the repair2 object's of is not E2Xr's datasetHash (brief 08)"
    ]
    assert record["counts"]["repair2_of_matches"] is False and record["counts"]["repair2_script_matches"] is True
    assert record["counts"]["repair2_of"] == (value if isinstance(value, str) else None)
    assert record["counts"]["repair_of_matches"] is True
    world.edit_manifest_object(lambda m: m["repair2"].pop("of"))
    assert world.check("T1")["passed"] is False


@pytest.mark.parametrize("value", ["horizon/v1/repair.py", "", None, ["horizon/v1/repair2.py"]])
def test_t1_fails_when_the_repair2_object_names_another_script(world: World, value: object) -> None:
    world.edit_manifest_object(lambda m: m["repair2"].update(script=value))
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: the repair2 object's script is not horizon/v1/repair2.py"]
    assert record["counts"]["repair2_script_matches"] is False and record["counts"]["repair2_of_matches"] is True


def test_t1_fails_on_a_wrong_first_repair_object_beside_a_good_repair2_object(world: World) -> None:
    world.edit_manifest_object(lambda m: m["repair"].update(of="0" * 64))
    record = world.check("T1")
    assert record["passed"] is False
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: the repair object's of is not E2X's datasetHash (rule 1)"]
    assert record["counts"]["repair_of_matches"] is False
    assert record["counts"]["repair2_present"] is True
    assert record["counts"]["repair2_of_matches"] is True and record["counts"]["repair2_script_matches"] is True
    world.edit_manifest_object(lambda m: m["repair"].update(of=lock.E2X_DATASET_HASH, script="horizon/v1/run.py"))
    record = world.check("T1")
    assert record["problems"] == [f"{lock.TRUST_EXPORT_NAME}: the repair object's script is not horizon/v1/repair.py"]
    assert record["counts"]["repair2_of_matches"] is True


def test_t1_refuses_a_manifest_that_is_not_the_one_the_export_was_loaded_from(world: World) -> None:
    export = trust.load_export(world.e2x, lock.TRUST_EXPORT_NAME)
    read = trust.check_t1(*T1_VALUES, export)
    assert read["passed"] is True and read["counts"]["repair_object_read"] is True
    # a recorded sha256 that is not the file's
    stale = dataclasses.replace(export, manifest_sha256="0" * 64)
    with pytest.raises(trust.TrustRefusal, match="manifest.json is not the file that was loaded"):
        trust.check_t1(*T1_VALUES, stale)
    # the file changes after the export was loaded (the bytes differ, the JSON is still valid)
    path = world.e2x / "manifest.json"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(trust.TrustRefusal, match="manifest.json is not the file that was loaded"):
        trust.check_t1(*T1_VALUES, export)
    # and the same refusal reaches the command line, with nothing written
    out = world.root / "T1.json"
    record = write_t1_record(world.root)
    stale_export = dataclasses.replace(export, manifest_sha256="1" * 64)
    world.mp.setattr(trust, "load_export", lambda *args, **kwargs: stale_export)
    assert trust.main(["t1", "--record", str(record), "--export", str(world.e2x), "--out", str(out)]) == 2
    assert not out.exists()


# ---------------------------------------------------------------------------
# T2
# ---------------------------------------------------------------------------


def test_t2_counts_the_manifest(world: World) -> None:
    counts = world.check("T2")["counts"]
    assert counts["files_listed"] == 40 and counts["files_missing"] == 0 and counts["files_unexpected"] == 0


def test_t2_fails_when_a_file_is_missing_from_the_manifest(world: World) -> None:
    world.edit_manifest("e2x", lambda entries: [e for e in entries if e["path"] != EF])
    record = world.check("T2")
    assert record["passed"] is False
    assert record["counts"]["files_listed"] == 39 and record["counts"]["files_missing"] == 1
    assert record["times"]["files_missing"] == [EF]


def test_t2_fails_with_an_unexpected_file(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        entries.append({**entries[0], "path": "perp/ETHUSDT/15m.jsonl.gz"})

    world.edit_manifest("e2x", change)
    record = world.check("T2")
    assert record["passed"] is False and record["counts"]["files_unexpected"] == 1


def test_t2_fails_with_a_zero_row_file(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        entry = next(e for e in entries if e["path"] == EF)
        entry.update(rowCount=0, startMs=None, endMs=None)

    world.edit_manifest("e2x", change)
    record = world.check("T2")
    assert record["passed"] is False and record["counts"]["files_with_zero_rows"] == 1


def test_t2_fails_when_a_start_is_before_2020(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == E5)["startMs"] = ms(2019, 12, 31, 23, 55)

    world.edit_manifest("e2x", change)
    record = world.check("T2")
    assert record["passed"] is False and record["counts"]["files_starting_before_2020"] == 1
    assert record["times"]["issues"][0]["t"] == ms(2019, 12, 31, 23, 55)


@pytest.mark.parametrize("path", [E5, E1H, E1D])
def test_t2_fails_when_a_kline_does_not_end_at_the_last_bar(world: World, path: str) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        entry = next(e for e in entries if e["path"] == path)
        entry["endMs"] -= STEP[path]

    world.edit_manifest("e2x", change)
    record = world.check("T2")
    assert record["passed"] is False and record["counts"]["klines_not_ending_at_the_last_bar"] == 1


def test_t2_fails_with_a_time_at_or_after_the_cutoff(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == EF)["endMs"] = ms(2022, 1, 3)

    world.edit_manifest("e2x", change)
    record = world.check("T2")
    assert record["passed"] is False and record["counts"]["files_with_a_time_at_or_after_2026_07_01"] == 1


# ---------------------------------------------------------------------------
# T3
# ---------------------------------------------------------------------------


def test_t3_fails_when_the_first_5m_bar_is_not_the_h_manifests(world: World) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == E5)["startMs"] += MS_5M

    world.edit_manifest("e2x", change)
    record = world.check("T3")
    assert record["passed"] is False
    assert record["counts"]["ETHUSDT"]["first_5m_equals_h"] is False
    assert record["counts"]["BTCUSDT"]["first_5m_equals_h"] is True


@pytest.mark.parametrize(
    ("path", "span", "key"), [(E1H, MS_1H, "first_1h_within_one_bar"), (E1D, MS_1D, "first_1d_within_one_bar")]
)
def test_t3_one_bar_of_slack_for_the_1h_and_1d_files_and_no_more(world: World, path: str, span: int, key: str) -> None:
    def later(extra: int) -> Callable[[list[dict[str, Any]]], None]:
        def change(entries: list[dict[str, Any]]) -> None:
            next(e for e in entries if e["path"] == path)["startMs"] = T_FIRST + extra

        return change

    world.edit_manifest("e2x", later(span))
    assert world.check("T3")["passed"] is True
    world.edit_manifest("e2x", later(span + MS_5M))
    record = world.check("T3")
    assert record["passed"] is False and record["counts"]["ETHUSDT"][key] is False
    world.edit_manifest("e2x", later(-span - MS_5M))
    assert world.check("T3")["passed"] is False


# ---------------------------------------------------------------------------
# T4
# ---------------------------------------------------------------------------


def test_t4_lists_a_missing_slot_and_asks_for_an_explanation(world: World) -> None:
    world.edit("e2x", E5, remove_at(100))
    record = world.check("T4")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    assert record["counts"][E5]["missing_slots"] == 1 and record["counts"][E5]["missing_runs"] == 1
    assert record["times"][E5]["missing_slot_runs"] == [
        {"from_t": T_FIRST + 100 * MS_5M, "to_t": T_FIRST + 100 * MS_5M, "slots": 1}
    ]
    assert record["counts"][E5]["duplicates"] == 0 and record["counts"][E5]["off_grid"] == 0


def test_t4_writes_every_missing_slot_run_with_no_cap(world: World) -> None:
    """K2: 300 separate missing slots (more than the 200 that the output once cut at) are all listed."""

    def change(rows: list[dict[str, Any]]) -> None:
        del rows[101:700:2]

    world.edit("e2x", E5, change)
    record = world.check("T4")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    assert record["counts"][E5]["missing_slots"] == 300 and record["counts"][E5]["missing_runs"] == 300
    runs = record["times"][E5]["missing_slot_runs"]
    assert len(runs) == 300
    assert [item["from_t"] for item in runs] == [T_FIRST + k * MS_5M for k in range(101, 700, 2)]
    assert all(item["slots"] == 1 and item["from_t"] == item["to_t"] for item in runs)


def test_t4_fails_with_a_duplicate_time(world: World) -> None:
    def change(rows: list[dict[str, Any]]) -> None:
        rows.insert(51, dict(rows[50]))

    world.edit("e2x", E5, change)
    record = world.check("T4")
    assert record["passed"] is False
    assert record["counts"][E5]["duplicates"] == 1
    assert record["times"][E5]["duplicate_times"] == [T_FIRST + 50 * MS_5M]
    assert record["counts"][E5]["non_increasing"] == 1


def test_t4_fails_with_a_time_that_does_not_increase(world: World) -> None:
    def change(rows: list[dict[str, Any]]) -> None:
        rows[60], rows[61] = rows[61], rows[60]

    world.edit("e2x", E5, change)
    record = world.check("T4")
    assert record["passed"] is False
    assert record["counts"][E5]["non_increasing"] == 1 and record["counts"][E5]["duplicates"] == 0


def test_t4_fails_with_a_time_off_the_grid(world: World) -> None:
    world.edit("e2x", E1H, set_field(7, "t", T_FIRST + 7 * MS_1H + 1))
    record = world.check("T4")
    assert record["passed"] is False
    assert record["counts"][E1H]["off_grid"] == 1
    assert record["times"][E1H]["off_grid_times"] == [T_FIRST + 7 * MS_1H + 1]


def test_t4_fails_with_an_unreadable_field(world: World) -> None:
    world.edit("e2x", E1D, set_field(1, "h", "x"))
    record = world.check("T4")
    assert record["passed"] is False and record["counts"][E1D]["unreadable_fields"] == 1
    world.edit("e2x", E1D, set_field(1, "h", None))
    assert world.check("T4")["counts"][E1D]["unreadable_fields"] == 0


def test_t4_fails_with_a_missing_key(world: World) -> None:
    """Gate 151 N3: a key that is absent (not an explicit null) is unreadable, as the frozen loader refuses it."""

    def drop_key(rows: list[dict[str, Any]]) -> None:
        del rows[1]["h"]

    world.edit("e2x", E1D, drop_key)
    record = world.check("T4")
    assert record["passed"] is False and record["counts"][E1D]["unreadable_fields"] == 1


# ---------------------------------------------------------------------------
# T5
# ---------------------------------------------------------------------------


def test_t5_counts_for_the_world(world: World) -> None:
    counts = world.check("T5")["counts"]["ETHUSDT"]
    assert (counts["rows_5m"], counts["expected_5m"]) == (1152, 1152)
    assert (counts["rows_1h"], counts["expected_1h"]) == (96, 96)
    assert (counts["rows_1d"], counts["expected_1d"]) == (4, 4)


def test_t5_fails_when_the_5m_count_is_off_by_one(world: World) -> None:
    world.mp.setattr(trust, "ROWS_5M_AFTER_H", 577)
    record = world.check("T5")
    assert record["passed"] is False
    assert any("ETHUSDT: 5m rows 1152, expected 1153" in problem for problem in record["problems"])
    world.mp.setattr(trust, "ROWS_5M_AFTER_H", 575)
    assert world.check("T5")["passed"] is False


def test_t5_a_difference_that_equals_the_missing_slots_passes_and_an_extra_row_does_not(world: World) -> None:
    # a missing 5m slot after 2021 (K4: the slot is at 2022-01-01 08:20, inside D's span)
    world.edit("e2x", E5, remove_at(576 + 100))
    record = world.check("T5")
    assert record["counts"]["ETHUSDT"]["missing_slots_5m"] == 1
    assert record["counts"]["ETHUSDT"]["missing_slots_5m_from_2022"] == 1
    assert record["counts"]["ETHUSDT"]["expected_5m"] == 1151
    assert record["counts"]["ETHUSDT"]["expected_1h"] == 96  # a missing 5m slot does not remove a 1h bar
    assert record["passed"] is True

    def extra(rows: list[dict[str, Any]]) -> None:
        rows.insert(51, dict(rows[50]))

    world.edit("e2x", E5, extra)
    assert world.check("T5")["passed"] is False


def test_t5_takes_off_only_the_missing_5m_slots_at_or_after_2022(world: World) -> None:
    """K4: the H span is already in the H manifest's count, so a slot missing before 2022 is not taken off again."""

    def remove_both(rows: list[dict[str, Any]]) -> None:
        del rows[576 + 100]
        del rows[100]

    world.edit("e2x", E5, remove_both)
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert (counts["missing_slots_5m"], counts["missing_slots_5m_from_2022"]) == (2, 1)
    assert (counts["rows_5m"], counts["expected_5m"]) == (1150, 1151)
    assert record["passed"] is False
    assert "ETHUSDT: 5m rows 1150, expected 1151" in record["problems"]
    # the slot after 2021 put back, the one before 2022 alone is no excuse either
    world.edit("e2x", E5, lambda rows: rows.insert(575 + 100, dict(read_rows(world.d / E5)[100])))
    only_before = world.check("T5")
    assert only_before["counts"]["ETHUSDT"]["missing_slots_5m"] == 1
    assert only_before["counts"]["ETHUSDT"]["missing_slots_5m_from_2022"] == 0
    assert only_before["passed"] is False
    assert "ETHUSDT: 5m rows 1151, expected 1152" in only_before["problems"]


def test_t5_a_slot_missing_from_both_h_and_e2x_before_2022_passes(world: World) -> None:
    """Gate 151 N1, the case K4 exists for: the H manifest's count already lacks the slot, so nothing is taken off
    twice and the file passes."""
    for which in ("h", "e2x"):
        world.edit(which, E5, remove_at(100))
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert counts["rows_5m_h_manifest"] == 575
    assert (counts["missing_slots_5m"], counts["missing_slots_5m_from_2022"]) == (1, 0)
    assert (counts["rows_5m"], counts["expected_5m"]) == (1151, 1151)
    assert record["passed"] is True, record["problems"]


def test_t5_a_run_across_2022_01_01_counts_only_its_slots_from_2022() -> None:
    runs = [
        {"from_t": H_END - 2 * MS_5M, "to_t": H_END + MS_5M, "slots": 4},
        {"from_t": H_END + 10 * MS_5M, "to_t": H_END + 10 * MS_5M, "slots": 1},
    ]
    assert trust._missing_slots_from(runs, MS_5M, H_END) == 2 + 1
    assert trust._missing_slots_from(runs[:1], MS_5M, H_END + 5 * MS_5M) == 0
    assert trust._missing_slots_from([{"from_t": 0, "to_t": 2 * MS_5M, "slots": 3}], MS_5M, H_END) == 0


def test_t5_fails_when_the_1h_or_1d_count_is_off_by_one(world: World) -> None:
    """R-T5: a row short at the end leaves no missing slot between the first and the last bar, so it fails."""
    last_hour = read_rows(world.e2x / E1H)[-1]
    world.edit("e2x", E1H, remove_at(-1))
    record = world.check("T5")
    assert record["passed"] is False and any("ETHUSDT: 1h rows 95, expected 96" in p for p in record["problems"])
    assert record["counts"]["ETHUSDT"]["missing_slots_1h"] == 0
    world.edit("e2x", E1H, lambda rows: rows.append(dict(last_hour)))  # the original last row, no duplicate
    assert [p for p in world.check("T5")["problems"] if p.startswith("ETHUSDT")] == []
    world.edit("e2x", E1D, remove_at(-1))
    record = world.check("T5")
    assert record["passed"] is False
    assert any("ETHUSDT: 1d rows 3, expected 4" in p for p in record["problems"])
    assert record["counts"]["ETHUSDT"]["missing_slots_1d"] == 0
    assert not [p for p in record["problems"] if "1h rows" in p]


def test_t5_a_missing_hour_that_t4_lists_is_taken_off_and_passes(world: World) -> None:
    """R-T5 and section 8.1 ("Equal, or the difference equals the missing slots of T4"), for the 1h and 1d files."""
    world.edit("e2x", E1H, remove_at(40))
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert (counts["rows_1h"], counts["missing_slots_1h"], counts["expected_1h"]) == (95, 1, 95)
    assert record["passed"] is True, record["problems"]
    t4 = world.check("T4")
    assert t4["passed"] == trust.NEEDS_EXPLANATION
    assert t4["times"][E1H]["missing_slot_runs"] == [
        {"from_t": T_FIRST + 40 * MS_1H, "to_t": T_FIRST + 40 * MS_1H, "slots": 1}
    ]
    world.edit("e2x", E1D, remove_at(2))
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert (counts["rows_1d"], counts["missing_slots_1d"], counts["expected_1d"]) == (3, 1, 3)
    assert record["passed"] is True, record["problems"]


def test_t5_a_coin_listed_mid_day_passes_with_a_listing_day_1d_bar_and_a_partial_first_hour(world: World) -> None:
    """R-T5 and T3: the first 5m bar is 00:15, the 1d file keeps its bar that opens at 00:00 of that day and the 1h
    file keeps the bar of the partial first hour (00:00, built from 9 five-minute bars). Both are within one bar of
    the first 5m bar (T3 passes) and T5 counts from each file's own first bar."""
    for which in ("h", "e2x"):
        world.edit(which, E5, lambda rows: rows[3:])
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert (counts["rows_5m"], counts["expected_5m"]) == (1149, 1149)
    assert (counts["rows_1h"], counts["expected_1h"]) == (96, 96)
    assert (counts["rows_1d"], counts["expected_1d"]) == (4, 4)
    assert [p for p in record["problems"] if p.startswith("ETHUSDT")] == []
    assert record["passed"] is True, record["problems"]
    assert record["times"]["ETHUSDT"] == {
        "first_5m": T_FIRST + 3 * MS_5M,
        "first_1h": T_FIRST,
        "first_1d": T_FIRST,
        "first_full_hour": T_FIRST + MS_1H,
        "first_full_day": T_FIRST + MS_1D,
    }
    assert world.check("T3")["passed"] is True
    # a 1h file that starts at the first full hour (without the partial hour) is also accepted
    world.edit("e2x", E1H, remove_at(0))
    record = world.check("T5")
    assert record["counts"]["ETHUSDT"]["first_1h_by_first_full_hour"] is True
    assert (record["counts"]["ETHUSDT"]["rows_1h"], record["counts"]["ETHUSDT"]["expected_1h"]) == (95, 95)
    assert record["passed"] is True, record["problems"]


def test_t5_fails_a_1h_or_1d_file_without_its_first_full_bar(world: World) -> None:
    """Gate 151 B1: the first 5m bar opens on a whole hour and day (T_FIRST, like BTCUSDT at 2020-01-01 00:00). A 1h
    file from one hour later, or a 1d file from one day later, passes T3 (one bar) and has rows equal to its own slots,
    yet lacks its first full bar, so T5 fails it."""
    first_hour = read_rows(world.e2x / E1H)[0]
    world.edit("e2x", E1H, remove_at(0))
    assert world.check("T3")["passed"] is True
    record = world.check("T5")
    counts = record["counts"]["ETHUSDT"]
    assert (counts["rows_1h"], counts["expected_1h"]) == (95, 95)
    assert counts["first_1h_by_first_full_hour"] is False and counts["first_1d_by_first_full_day"] is True
    assert record["times"]["ETHUSDT"]["first_full_hour"] == T_FIRST
    assert record["passed"] is False
    assert record["problems"] == ["ETHUSDT: the 1h file starts after the first full hour of the first 5m bar"]
    world.edit("e2x", E1H, lambda rows: rows.insert(0, dict(first_hour)))  # the original first row back
    assert world.check("T5")["passed"] is True
    world.edit("e2x", E1D, remove_at(0))
    assert world.check("T3")["passed"] is True
    record = world.check("T5")
    assert record["counts"]["ETHUSDT"]["first_1d_by_first_full_day"] is False
    assert record["passed"] is False
    assert record["problems"] == ["ETHUSDT: the 1d file starts after the first full day of the first 5m bar"]


# ---------------------------------------------------------------------------
# T6 and T6b
# ---------------------------------------------------------------------------


def test_t6_counts_what_it_compared(world: World) -> None:
    counts = world.check("T6")["counts"]
    assert counts["ETHUSDT/5m vs H"]["rows_compared"] == 576
    assert counts["ETHUSDT/5m vs D"]["rows_compared"] == 576  # D holds a day more, outside the overlap
    assert counts["ETHUSDT/1h vs D"]["rows_compared"] == 48
    assert counts["ETHUSDT/1d vs D"]["rows_compared"] == 2
    assert counts["ETHUSDT/funding vs H"]["rows_compared"] == 6
    assert counts["ETHUSDT/funding vs D"]["rows_compared"] == 6
    assert counts["total_differences"] == 0
    # the real repaired rows (2024-10-28) lie outside this world, so nothing is split off and nothing is listed
    assert counts["differences_in_repaired_rows"] == counts["differences_outside_repaired_rows"] == 0
    assert counts["repaired_rows_without_difference"] == 0


@pytest.mark.parametrize("field", ["o", "h", "l", "c", "v", "qv", "n", "tbv"])
def test_t6_one_differing_field_of_one_row_is_a_difference_on_every_field(world: World, field: str) -> None:
    index = 10
    world.edit("h", E5, lambda rows: rows[index].__setitem__(field, rows[index][field] + 1))
    record = world.check("T6")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    report = record["counts"]["ETHUSDT/5m vs H"]
    assert report["rows_differing"] == 1 and report["rows_compared"] == 576
    assert report["first_differing_t"] == report["last_differing_t"] == T_FIRST + index * MS_5M
    assert record["counts"]["total_differences"] == 1


def test_t6_first_and_last_differing_t(world: World) -> None:
    def change(rows: list[dict[str, Any]]) -> None:
        for index in (700, 800, 850):
            rows[index - 576]["c"] += 1

    world.edit("d", E5, change)
    report = world.check("T6")["counts"]["ETHUSDT/5m vs D"]
    assert report["rows_differing"] == 3
    assert (report["first_differing_t"], report["last_differing_t"]) == (T_FIRST + 700 * MS_5M, T_FIRST + 850 * MS_5M)


def test_t6_a_null_equals_a_null_and_differs_from_a_number(world: World) -> None:
    world.edit("h", E5, set_field(5, "tbv", None))
    world.edit("e2x", E5, set_field(5, "tbv", None))
    assert world.check("T6")["passed"] is True
    world.edit("e2x", E5, set_field(5, "tbv", 3.0))
    assert world.check("T6")["counts"]["ETHUSDT/5m vs H"]["rows_differing"] == 1


def test_t6_a_row_on_one_side_only(world: World) -> None:
    world.edit("d", E5, remove_at(20))  # E2Xr2 has a row that D lacks
    record = world.check("T6")
    report = record["counts"]["ETHUSDT/5m vs D"]
    assert report["rows_only_export"] == 1 and report["rows_only_reference"] == 0
    assert record["times"]["ETHUSDT/5m vs D"]["only_export_times"] == [H_END + 20 * MS_5M]
    world.edit("d", E5, lambda rows: rows.insert(20, dict(read_rows(world.e2x / E5)[576 + 20])))
    world.edit("h", E5, remove_at(30))
    report = world.check("T6")["counts"]["ETHUSDT/5m vs H"]
    assert report["rows_only_export"] == 1 and report["rows_compared"] == 575


def test_t6_reports_the_fields_each_side_could_not_read(world: World) -> None:
    """K6: a reference that lacks a field key shows its cause, not only a row that differs."""

    def drop_key(rows: list[dict[str, Any]]) -> None:
        del rows[5]["tbv"]

    world.edit("h", E5, drop_key)
    world.edit("e2x", E1H, set_field(7, "n", "x"))
    record = world.check("T6")
    counts = record["counts"]
    assert counts["ETHUSDT/5m vs H"]["bad_fields_reference"] == 1
    assert counts["ETHUSDT/5m vs H"]["bad_fields_export"] == 0
    assert counts["ETHUSDT/5m vs H"]["rows_differing"] == 1
    assert counts["ETHUSDT/1h vs D"]["bad_fields_export"] == 1
    assert counts["ETHUSDT/1h vs D"]["bad_fields_reference"] == 0
    assert counts["BTCUSDT/5m vs H"]["bad_fields_reference"] == 0
    # an explicit null is the exporter's way to write a missing value, and is not a bad field
    world.edit("h", E5, set_field(5, "tbv", None))
    assert world.check("T6")["counts"]["ETHUSDT/5m vs H"]["bad_fields_reference"] == 0


def test_t6b_reports_the_fields_each_side_could_not_read(world: World) -> None:
    def drop_key(rows: list[dict[str, Any]]) -> None:
        del rows[9]["qv"]

    world.edit("p3c", E1H, drop_key)
    record = world.check("T6b")
    report = record["counts"]["ETHUSDT/1h vs research-p3c"]
    assert (report["bad_fields_reference"], report["bad_fields_export"], report["rows_differing"]) == (1, 0, 1)
    assert record["counts"]["ETHUSDT/1d vs research-p3c"]["bad_fields_reference"] == 0


def test_t6_funding_and_the_1h_and_1d_files_are_compared_too(world: World) -> None:
    world.edit("h", EF, set_field(2, "rate", 0.5))
    world.edit("d", EF, set_field(1, "intervalHours", 4))
    world.edit("d", E1H, scale_field(3, "qv", 1.5))
    world.edit("d", E1D, scale_field(1, "n", 2))
    counts = world.check("T6")["counts"]
    assert counts["ETHUSDT/funding vs H"]["rows_differing"] == 1
    assert counts["ETHUSDT/funding vs D"]["rows_differing"] == 1
    assert counts["ETHUSDT/1h vs D"]["rows_differing"] == 1
    assert counts["ETHUSDT/1d vs D"]["rows_differing"] == 1
    assert counts["total_differences"] == 4


def test_t6_a_duplicate_time_in_the_overlap_is_a_difference(world: World) -> None:
    world.edit("e2x", E5, lambda rows: rows.insert(51, dict(rows[50])))
    record = world.check("T6")
    assert record["counts"]["ETHUSDT/5m vs H"]["duplicate_t_export"] == 1
    assert record["passed"] == trust.NEEDS_EXPLANATION


def test_t6b_compares_the_1h_and_1d_files_with_research_p3c(world: World) -> None:
    counts = world.check("T6b")["counts"]
    assert counts["ETHUSDT/1h vs research-p3c"]["rows_compared"] == 96
    assert counts["ETHUSDT/1d vs research-p3c"]["rows_compared"] == 4
    assert set(counts) >= {f"{coin}/1h vs research-p3c" for coin in COINS}


def test_t6b_a_difference_and_a_one_sided_row_need_an_explanation(world: World) -> None:
    world.edit("p3c", E1H, scale_field(9, "h", 1.001))
    world.edit("p3c", E1D, remove_at(1))
    record = world.check("T6b")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    assert record["counts"]["ETHUSDT/1h vs research-p3c"]["rows_differing"] == 1
    assert record["counts"]["ETHUSDT/1d vs research-p3c"]["rows_only_export"] == 1
    assert record["counts"]["total_differences"] == 2
    # no repaired row lies in this world: both differences are outside the repaired rows
    assert record["counts"]["differences_in_repaired_rows"] == 0
    assert record["counts"]["differences_outside_repaired_rows"] == 2


def _differing_rows(record: dict[str, Any], key: str) -> set[tuple[str, str, int]]:
    return {(row["coin"], row["file"], row["t"]) for row in record["times"][key]}


def test_t6_a_difference_only_in_the_repaired_rows_is_listed_and_all_goes_on(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Draft 17: the repaired rows go into the list of expected differences without a stop."""
    world.move_repair()
    world.edit("e2x", E5, scale_field(600, "qv", 2.0))
    world.edit("e2x", E1H, scale_field(60, "n", 2))
    world.edit("e2x", E1D, scale_field(3, "n", 2))
    record = world.check("T6")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["total_differences"] == 3
    assert counts["differences_in_repaired_rows"] == 3 and counts["differences_outside_repaired_rows"] == 0
    for key in ("ETHUSDT/5m vs D", "ETHUSDT/1h vs D", "ETHUSDT/1d vs D"):
        assert counts[key]["differences_in_repaired_rows"] == 1
        assert counts[key]["differences_outside_repaired_rows"] == 0
        assert counts[key]["repaired_rows_without_difference"] == 0
    assert counts["ETHUSDT/5m vs H"]["differences_in_repaired_rows"] == 0
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_in_repaired_rows"] == [REPAIRED_5M]
    assert record["times"]["ETHUSDT/1h vs D"]["differing_times_in_repaired_rows"] == [REPAIRED_1H]
    assert record["times"]["ETHUSDT/1d vs D"]["differing_times_in_repaired_rows"] == [REPAIRED_1D]
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_outside_repaired_rows"] == []
    assert _differing_rows(record, "differing_rows_in_repaired_rows") == {
        ("ETHUSDT", E5, REPAIRED_5M),
        ("ETHUSDT", E1H, REPAIRED_1H),
        ("ETHUSDT", E1D, REPAIRED_1D),
    }
    assert record["times"]["differing_rows_outside_repaired_rows"] == []
    # the nine other coins have the three repaired rows too, and none of them differs: they are listed
    listed = _differing_rows(record, "repaired_rows_without_difference")
    assert counts["repaired_rows_without_difference"] == len(listed) == 27
    assert {coin for coin, _file, _t in listed} == set(COINS) - {"ETHUSDT"}
    assert {t for _coin, _file, t in listed} == {REPAIRED_5M, REPAIRED_1H, REPAIRED_1D}
    # `all` goes on past T6, and past T6b (the same three rows differ from research-p3c): it ends at T10
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == sorted(trust.CHECK_ORDER)
    shown = capsys.readouterr().out
    assert "stopped" not in shown and "T6: needs explanation" in shown and "T10: True" in shown


def test_t6_a_5m_row_at_the_1d_repaired_t_is_outside_the_repaired_rows_and_all_stops(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A repaired row is (coin, file and t): the 1d repaired t is not a repaired t of the 5m file."""
    world.move_repair()
    index = 3 * 288
    assert T_FIRST + index * MS_5M == REPAIRED_1D and REPAIRED_1D not in lock.REPAIR_5M_MS
    world.edit("e2x", E5, scale_field(index, "qv", 2.0))
    record = world.check("T6")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["differences_in_repaired_rows"] == 0 and counts["differences_outside_repaired_rows"] == 1
    assert counts["ETHUSDT/5m vs D"]["differences_outside_repaired_rows"] == 1
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_outside_repaired_rows"] == [REPAIRED_1D]
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_in_repaired_rows"] == []
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("ETHUSDT", E5, REPAIRED_1D)}
    # no repaired row of any coin differs: all 30 are listed as rows that do not differ
    assert counts["repaired_rows_without_difference"] == 30
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == ["T1", "T2", "T3", "T4", "T5", "T6"]
    assert "stopped at T6" in capsys.readouterr().out


def test_t6_a_funding_row_at_a_repaired_t_is_outside_the_repaired_rows_and_all_stops(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The funding files have no repaired row, even at the t of the repaired 1d bar."""
    world.move_repair()
    assert T_FIRST + 9 * 8 * MS_1H == REPAIRED_1D
    world.edit("e2x", EF, set_field(9, "rate", 0.5))
    record = world.check("T6")
    counts = record["counts"]
    assert counts["ETHUSDT/funding vs D"]["rows_differing"] == 1
    assert counts["ETHUSDT/funding vs D"]["differences_in_repaired_rows"] == 0
    assert counts["ETHUSDT/funding vs D"]["differences_outside_repaired_rows"] == 1
    assert counts["differences_in_repaired_rows"] == 0 and counts["differences_outside_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("ETHUSDT", EF, REPAIRED_1D)}
    assert all(file != EF for _coin, file, _t in _differing_rows(record, "repaired_rows_without_difference"))
    assert run_all(world, tmp_path / "out") == trust.EXIT_NEEDS_EXPLANATION
    assert "stopped at T6" in capsys.readouterr().out


def test_t6_a_row_on_one_side_only_is_never_a_repaired_row_difference(world: World) -> None:
    t = H_END + 20 * MS_5M
    world.mp.setattr(lock, "REPAIR_5M_MS", (t,))
    world.edit("d", E5, remove_at(20))
    record = world.check("T6")
    report = record["counts"]["ETHUSDT/5m vs D"]
    assert report["rows_only_export"] == 1 and report["rows_differing"] == 0
    assert report["differences_in_repaired_rows"] == 0 and report["differences_outside_repaired_rows"] == 1
    assert record["counts"]["differences_in_repaired_rows"] == 0
    assert record["counts"]["differences_outside_repaired_rows"] == 1
    # the repaired time's row is missing on one side, so it is not a row without difference (only the nine other
    # coins' repaired rows are)
    assert report["repaired_rows_without_difference"] == 0
    assert record["counts"]["repaired_rows_without_difference"] == 9
    assert ("ETHUSDT", E5, t) not in _differing_rows(record, "repaired_rows_without_difference")
    # D is the reference and lacks the row, so the row is on the export's side only
    assert record["times"]["differing_rows_outside_repaired_rows"] == [
        {"coin": "ETHUSDT", "file": E5, "t": t, "side": "only_export"}
    ]
    assert record["times"]["ETHUSDT/5m vs D"]["one_sided_times_outside_repaired_rows"] == [
        {"t": t, "side": "only_export"}
    ]


def test_t6_a_row_missing_from_e2xr_is_listed_outside_with_its_side_and_all_stops(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A row on one side only is in the outside rows, so the list agrees with `differences_outside_repaired_rows`."""
    t = H_END + 100 * MS_5M
    assert t not in lock.REPAIR_5M_MS
    world.edit("e2x", E5, remove_at(576 + 100))
    record = world.check("T6")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["ETHUSDT/5m vs D"]["rows_only_reference"] == 1
    assert counts["ETHUSDT/5m vs D"]["differences_outside_repaired_rows"] == 1
    assert counts["differences_outside_repaired_rows"] == 1
    assert record["times"]["differing_rows_outside_repaired_rows"] == [
        {"coin": "ETHUSDT", "file": E5, "t": t, "side": "only_reference"}
    ]
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_outside_repaired_rows"] == []
    assert record["times"]["ETHUSDT/5m vs D"]["one_sided_times_outside_repaired_rows"] == [
        {"t": t, "side": "only_reference"}
    ]
    assert run_all(world, tmp_path / "out") == trust.EXIT_NEEDS_EXPLANATION
    assert "stopped at T6" in capsys.readouterr().out


def test_t6_a_duplicate_time_at_a_repaired_time_counts_outside_and_not_in_the_repaired_rows(world: World) -> None:
    world.move_repair()
    assert read_rows(world.d / E5)[24]["t"] == REPAIRED_5M
    world.edit("d", E5, lambda rows: rows.insert(25, dict(rows[24])))
    record = world.check("T6")
    report = record["counts"]["ETHUSDT/5m vs D"]
    assert report["duplicate_t_reference"] == 1 and report["rows_differing"] == 0
    assert report["differences_in_repaired_rows"] == 0
    assert report["differences_outside_repaired_rows"] >= 1
    assert record["counts"]["differences_in_repaired_rows"] == 0
    assert record["counts"]["differences_outside_repaired_rows"] >= 1
    assert ("ETHUSDT", E5, REPAIRED_5M) not in _differing_rows(record, "differing_rows_in_repaired_rows")
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_in_repaired_rows"] == []
    assert record["passed"] == trust.NEEDS_EXPLANATION


def test_t6_a_difference_and_a_repaired_row_together_count_in_their_own_groups(world: World) -> None:
    world.move_repair()
    world.edit("e2x", E1H, scale_field(60, "n", 2))  # the repaired 1h row
    world.edit("e2x", E1H, scale_field(70, "n", 2))  # another 1h row
    record = world.check("T6")
    report = record["counts"]["ETHUSDT/1h vs D"]
    assert (report["rows_differing"], report["differences_in_repaired_rows"]) == (2, 1)
    assert report["differences_outside_repaired_rows"] == 1
    assert record["times"]["ETHUSDT/1h vs D"]["differing_times_in_repaired_rows"] == [REPAIRED_1H]
    assert record["times"]["ETHUSDT/1h vs D"]["differing_times_outside_repaired_rows"] == [T_FIRST + 70 * MS_1H]
    assert record["counts"]["total_differences"] == 2


def test_t6b_the_repaired_1h_and_1d_rows_are_listed_and_the_5m_row_is_not_asked_for(world: World) -> None:
    world.move_repair()
    world.edit("e2x", E1H, scale_field(60, "n", 2))
    world.edit("e2x", E1D, scale_field(3, "n", 2))
    record = world.check("T6b")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["total_differences"] == 2
    assert counts["differences_in_repaired_rows"] == 2 and counts["differences_outside_repaired_rows"] == 0
    assert counts["ETHUSDT/1h vs research-p3c"]["differences_in_repaired_rows"] == 1
    assert counts["ETHUSDT/1d vs research-p3c"]["differences_in_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_in_repaired_rows") == {
        ("ETHUSDT", E1H, REPAIRED_1H),
        ("ETHUSDT", E1D, REPAIRED_1D),
    }
    # nine coins, a 1h and a 1d row each; T6b does not compare the 5m files
    listed = _differing_rows(record, "repaired_rows_without_difference")
    assert counts["repaired_rows_without_difference"] == len(listed) == 18
    assert all(file != lock.perp_path(coin, "5m") for coin, file, _t in listed)
    # a difference of research-p3c in another 1h row is outside the repaired rows
    world.edit("p3c", E1H, scale_field(9, "h", 1.001))
    record = world.check("T6b")
    assert record["counts"]["differences_in_repaired_rows"] == 2
    assert record["counts"]["differences_outside_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("ETHUSDT", E1H, T_FIRST + 9 * MS_1H)}


def test_t6_a_difference_in_a_repair2_row_is_a_repaired_row_of_its_coin_only(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Brief 08: the rows of the second repair are repaired rows of their coin (the coin is part of the row)."""
    world.move_repair2()
    assert not {REPAIRED2_5M} & set(lock.REPAIR_5M_MS) and REPAIRED2_1H not in lock.REPAIR_1H_MS
    world.edit("e2x", E5, scale_field(700, "qv", 2.0))
    record = world.check("T6")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["total_differences"] == 1
    assert counts["differences_in_repaired_rows"] == 1 and counts["differences_outside_repaired_rows"] == 0
    assert counts["ETHUSDT/5m vs D"]["differences_in_repaired_rows"] == 1
    assert record["times"]["ETHUSDT/5m vs D"]["differing_times_in_repaired_rows"] == [REPAIRED2_5M]
    assert _differing_rows(record, "differing_rows_in_repaired_rows") == {("ETHUSDT", E5, REPAIRED2_5M)}
    assert record["times"]["differing_rows_outside_repaired_rows"] == []
    # the repair-2 1h and 1d rows of ETHUSDT do not differ here: they are listed as rows without a difference, and
    # the other nine coins have no repair-2 row
    listed = _differing_rows(record, "repaired_rows_without_difference")
    assert listed == {("ETHUSDT", E1H, REPAIRED2_1H), ("ETHUSDT", E1D, REPAIRED2_1D)}
    assert counts["repaired_rows_without_difference"] == 2
    # `all` goes on past T6 and T6b: a repair-2 row that does not differ stops nothing
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == sorted(trust.CHECK_ORDER)
    assert "stopped" not in capsys.readouterr().out
    # the same t on another coin is not a repaired row of that coin: it is outside, and `all` stops at T6
    other = lock.perp_path("BNBUSDT", "5m")
    world.edit("e2x", other, scale_field(700, "qv", 2.0))
    record = world.check("T6")
    counts = record["counts"]
    assert counts["differences_in_repaired_rows"] == 1 and counts["differences_outside_repaired_rows"] == 1
    assert counts["BNBUSDT/5m vs D"]["differences_in_repaired_rows"] == 0
    assert counts["BNBUSDT/5m vs D"]["differences_outside_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_in_repaired_rows") == {("ETHUSDT", E5, REPAIRED2_5M)}
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("BNBUSDT", other, REPAIRED2_5M)}
    out = tmp_path / "again"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == ["T1", "T2", "T3", "T4", "T5", "T6"]
    assert "stopped at T6" in capsys.readouterr().out


def test_t6_the_repair2_times_of_one_kind_are_not_repaired_times_of_another_kind(world: World) -> None:
    """A repaired row is (coin, file and t): a 5m difference at the repair-2 1h time is outside the repaired rows."""
    world.move_repair2()
    index = 80 * 12
    assert T_FIRST + index * MS_5M == REPAIRED2_1H and REPAIRED2_1H != REPAIRED2_5M
    world.edit("e2x", E5, scale_field(index, "qv", 2.0))
    record = world.check("T6")
    counts = record["counts"]
    assert counts["differences_in_repaired_rows"] == 0 and counts["differences_outside_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("ETHUSDT", E5, REPAIRED2_1H)}
    # all three repair-2 rows of ETHUSDT are listed as rows that do not differ
    assert _differing_rows(record, "repaired_rows_without_difference") == {
        ("ETHUSDT", E5, REPAIRED2_5M),
        ("ETHUSDT", E1H, REPAIRED2_1H),
        ("ETHUSDT", E1D, REPAIRED2_1D),
    }


def test_t6b_the_repair2_1h_and_1d_rows_are_listed_for_their_coin_only(world: World) -> None:
    world.move_repair2()
    world.edit("e2x", E1H, scale_field(80, "n", 2))
    record = world.check("T6b")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    counts = record["counts"]
    assert counts["total_differences"] == 1
    assert counts["differences_in_repaired_rows"] == 1 and counts["differences_outside_repaired_rows"] == 0
    assert _differing_rows(record, "differing_rows_in_repaired_rows") == {("ETHUSDT", E1H, REPAIRED2_1H)}
    # the 1d row of the second repair does not differ: listed, not a stop (the repair 2 log marks such a row)
    assert _differing_rows(record, "repaired_rows_without_difference") == {("ETHUSDT", E1D, REPAIRED2_1D)}
    assert counts["repaired_rows_without_difference"] == 1
    # the same row of another coin is outside the repaired rows
    other = lock.perp_path("BNBUSDT", "1h")
    world.edit("e2x", other, scale_field(80, "n", 2))
    record = world.check("T6b")
    assert record["counts"]["differences_in_repaired_rows"] == 1
    assert record["counts"]["differences_outside_repaired_rows"] == 1
    assert _differing_rows(record, "differing_rows_outside_repaired_rows") == {("BNBUSDT", other, REPAIRED2_1H)}


def test_the_first_and_the_second_repair_rows_of_one_coin_are_both_repaired_rows(world: World) -> None:
    world.move_repair()
    world.move_repair2()
    world.edit("e2x", E1H, scale_field(60, "n", 2))  # a first-repair row
    world.edit("e2x", E1H, scale_field(80, "n", 2))  # a second-repair row
    world.edit("e2x", E1H, scale_field(75, "n", 2))  # neither
    record = world.check("T6")
    assert record["counts"]["ETHUSDT/1h vs D"]["rows_differing"] == 3
    assert record["times"]["ETHUSDT/1h vs D"]["differing_times_in_repaired_rows"] == [REPAIRED_1H, REPAIRED2_1H]
    assert record["times"]["ETHUSDT/1h vs D"]["differing_times_outside_repaired_rows"] == [T_FIRST + 75 * MS_1H]


def test_all_goes_on_past_t6b_when_only_the_repaired_rows_differ_and_stops_when_another_row_does(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """E2Xr2 and research-p3c differ in a 1h row before D's span, so only T6b sees it: repaired, `all` goes on."""
    world.move_repair()
    world.mp.setattr(lock, "REPAIR_1H_MS", (T_FIRST + 10 * MS_1H,))  # before D's 1h span: only T6b sees the row
    world.edit("e2x", E1H, scale_field(10, "n", 2))
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert json.loads((out / "T6.json").read_text())["passed"] is True
    t6b = json.loads((out / "T6b.json").read_text())
    assert t6b["passed"] == trust.NEEDS_EXPLANATION
    assert t6b["counts"]["differences_in_repaired_rows"] == 1
    assert t6b["counts"]["differences_outside_repaired_rows"] == 0
    assert sorted(path.stem for path in out.glob("*.json")) == sorted(trust.CHECK_ORDER)
    assert "stopped" not in capsys.readouterr().out
    # the same row, when it is not a repaired row: T6b stops the work
    world.mp.setattr(lock, "REPAIR_1H_MS", (REPAIRED_1H,))
    out = tmp_path / "again"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == ["T1", "T2", "T3", "T4", "T5", "T6", "T6b"]
    assert "stopped at T6b" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# T7
# ---------------------------------------------------------------------------


def test_t7_counts_and_interval_values(world: World) -> None:
    counts = world.check("T7")["counts"]["ETHUSDT"]
    assert (counts["settlements"], counts["settlements_2020_2021"], counts["settlements_after_2021"]) == (12, 6, 6)
    assert counts["h_manifest_settlements"] == counts["h_constant_settlements"] == 6
    assert counts["interval_hours_rows"] == {"8": 12}
    assert counts["gaps_over_8h_1min"] == counts["stamps_off_the_hour"] == counts["duplicated_t"] == 0


def test_t7_fails_when_the_2020_2021_count_differs_from_the_h_manifest(world: World) -> None:
    world.edit("e2x", EF, remove_at(2))
    record = world.check("T7")
    assert record["passed"] is False
    assert any("5 settlements in 2020 to 2021, the H manifest has 6" in p for p in record["problems"])


def test_t7_fails_when_the_h_manifest_and_the_ten_constants_differ(world: World) -> None:
    world.mp.setattr(lock, "H_FUNDING_COUNTS", {**{coin: 6 for coin in COINS}, "BTCUSDT": 7})
    record = world.check("T7")
    assert record["passed"] is False
    assert [p for p in record["problems"] if p.startswith("BTCUSDT: the H manifest counts 6 settlements")]
    assert len(record["problems"]) == 1


def test_t7_lists_a_gap_after_2021_without_failing(world: World) -> None:
    world.edit("e2x", EF, remove_at(8))
    record = world.check("T7")
    assert record["passed"] is True
    assert record["counts"]["ETHUSDT"]["gaps_over_8h_1min"] == 1 and record["counts"]["ETHUSDT"]["gaps_after_2021"] == 1
    assert record["times"]["ETHUSDT"]["gaps"] == [{"from_t": T_FIRST + 7 * 8 * MS_1H, "to_t": T_FIRST + 9 * 8 * MS_1H}]


def test_t7_a_gap_of_exactly_8h_1min_is_not_over_it(world: World) -> None:
    world.edit("e2x", EF, set_field(8, "t", T_FIRST + 8 * 8 * MS_1H + 60_000))  # 8 h 1 min after row 7
    assert world.check("T7")["counts"]["ETHUSDT"]["gaps_over_8h_1min"] == 0
    world.edit("e2x", EF, set_field(8, "t", T_FIRST + 8 * 8 * MS_1H + 60_001))
    record = world.check("T7")
    assert record["counts"]["ETHUSDT"]["gaps_over_8h_1min"] == 1
    assert record["times"]["ETHUSDT"]["gaps"] == [
        {"from_t": T_FIRST + 7 * 8 * MS_1H, "to_t": T_FIRST + 8 * 8 * MS_1H + 60_001}
    ]


def test_t7_lists_changes_of_interval_after_2021_and_null_values(world: World) -> None:
    world.edit("e2x", EF, set_field(9, "intervalHours", 4))
    world.edit("e2x", EF, set_field(10, "intervalHours", None))
    record = world.check("T7")
    assert record["passed"] is True
    counts = record["counts"]["ETHUSDT"]
    assert counts["interval_hours_rows"] == {"4": 1, "8": 10, "null": 1}
    assert counts["interval_changes_after_2021"] == 3
    assert record["times"]["ETHUSDT"]["interval_changes_after_2021"] == [
        {"t": T_FIRST + 9 * 8 * MS_1H, "from": "8", "to": "4"},
        {"t": T_FIRST + 10 * 8 * MS_1H, "from": "4", "to": "null"},
        {"t": T_FIRST + 11 * 8 * MS_1H, "from": "null", "to": "8"},
    ]


def test_t7_lists_a_stamp_off_the_hour_and_a_duplicated_t(world: World) -> None:
    world.edit("e2x", EF, set_field(7, "t", T_FIRST + 7 * 8 * MS_1H + 1))
    world.edit("e2x", EF, lambda rows: rows.insert(10, dict(rows[9])))
    record = world.check("T7")
    assert record["passed"] is True
    counts = record["counts"]["ETHUSDT"]
    assert (counts["stamps_off_the_hour"], counts["duplicated_t"]) == (1, 1)
    assert record["times"]["ETHUSDT"]["stamps_off_the_hour"] == [T_FIRST + 7 * 8 * MS_1H + 1]
    assert record["times"]["ETHUSDT"]["duplicated_t"] == [T_FIRST + 9 * 8 * MS_1H]


# ---------------------------------------------------------------------------
# T8
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "name", "scale"),
    [("o", "open", 1.01), ("h", "high", 1.01), ("l", "low", 0.99), ("c", "close", 1.01), ("v", "volume", 1.000001)],
)
def test_t8_names_the_field_that_disagrees(world: World, field: str, name: str, scale: float) -> None:
    world.edit("e2x", E1H, scale_field(5, field, scale))
    record = world.check("T8")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    assert record["counts"]["ETHUSDT/1h"] == {"bars_checked": 96, "bars_disagreeing": 1}
    assert record["times"]["ETHUSDT/1h"] == [{"t": T_FIRST + 5 * MS_1H, "fields": [name]}]
    assert record["counts"]["ETHUSDT/1d"]["bars_disagreeing"] == 0


def test_t8_volume_is_equal_to_a_relative_1e_9_and_the_other_fields_exactly(world: World) -> None:
    world.edit("e2x", E1H, scale_field(5, "v", 1.0 + 1e-12))
    assert world.check("T8")["passed"] is True
    world.edit("e2x", E1H, scale_field(6, "c", 1.0 + 1e-12))
    assert world.check("T8")["counts"]["ETHUSDT/1h"]["bars_disagreeing"] == 1


def test_t8_a_1d_bar_that_disagrees(world: World) -> None:
    world.edit("e2x", E1D, scale_field(1, "h", 1.01))
    record = world.check("T8")
    assert record["times"]["ETHUSDT/1d"] == [{"t": T_FIRST + MS_1D, "fields": ["high"]}]


def test_t8_a_bar_without_all_its_constituents_disagrees(world: World) -> None:
    world.edit("e2x", E5, remove_at(3))
    record = world.check("T8")
    assert record["passed"] == trust.NEEDS_EXPLANATION
    assert {"t": T_FIRST, "fields": ["constituents"]} in record["times"]["ETHUSDT/1h"]
    assert {"t": T_FIRST, "fields": ["constituents"]} in record["times"]["ETHUSDT/1d"]


# ---------------------------------------------------------------------------
# T9
# ---------------------------------------------------------------------------


def test_t9_counts_the_named_days_and_hours(world: World) -> None:
    counts = world.check("T9")["counts"]
    assert counts["SOLUSDT/2022-01-01/5m"] == {"bars": 288, "expected": 288, "full": True}
    assert counts["XRPUSDT/2022-01-02/1h"] == {"bars": 24, "expected": 24, "full": True}
    assert counts["SOLUSDT/2022-01-02/1d"] == {"bars": 1, "expected": 1, "full": True}
    assert counts[f"ADAUSDT/{ms(2021, 12, 31, 20)}/1h"] == {
        "present": True,
        "volume_above_zero": True,
        "passes_t8": True,
    }
    assert not any(key.startswith("ETHUSDT/2022") for key in counts)


@pytest.mark.parametrize(
    ("interval", "index_for", "key"),
    [
        ("5m", 576 + 30, "SOLUSDT/2022-01-01/5m"),
        ("1h", 72 + 5, "SOLUSDT/2022-01-02/1h"),
        ("1d", 2, "SOLUSDT/2022-01-01/1d"),
    ],
)
def test_t9_a_missing_bar_of_a_named_day_fails_at_each_interval(
    world: World, interval: str, index_for: int, key: str
) -> None:
    world.edit("e2x", lock.perp_path("SOLUSDT", interval), remove_at(index_for))
    record = world.check("T9")
    assert record["passed"] is False
    assert record["counts"][key]["full"] is False
    assert any(p.startswith(key) for p in record["problems"])


def test_t9_a_day_of_a_coin_outside_the_two_is_not_asked_for(world: World) -> None:
    world.edit("e2x", E5, remove_at(576 + 30))
    assert world.check("T9")["passed"] is True


def test_t9_an_hour_needs_a_bar_with_volume_that_passes_t8(world: World) -> None:
    hour = ms(2021, 12, 31, 20)
    index = file_index(read_rows(world.e2x / lock.perp_path("ADAUSDT", "1h")), hour)
    world.edit("e2x", lock.perp_path("ADAUSDT", "1h"), set_field(index, "v", 0.0))
    record = world.check("T9")
    assert record["passed"] is False
    assert record["counts"][f"ADAUSDT/{hour}/1h"]["volume_above_zero"] is False
    world.edit("e2x", lock.perp_path("DOTUSDT", "1h"), scale_field(index, "h", 1.01))
    record = world.check("T9")
    assert record["counts"][f"DOTUSDT/{hour}/1h"] == {"present": True, "volume_above_zero": True, "passes_t8": False}
    second = ms(2021, 12, 31, 21)
    world.edit("e2x", lock.perp_path("LINKUSDT", "1h"), remove_at(index + 1))
    record = world.check("T9")
    assert record["counts"][f"LINKUSDT/{second}/1h"]["present"] is False
    assert record["times"][f"LINKUSDT/{second}/1h"] == [second]


# ---------------------------------------------------------------------------
# T10
# ---------------------------------------------------------------------------


def test_t10_counts_zero_volume_bars_and_voided_days(world: World) -> None:
    counts = world.check("T10")["counts"]
    assert (counts["ETHUSDT"]["zero_volume_2022_to_2026"], counts["ETHUSDT"]["void_days_2022_to_2026"]) == (2, 1)
    assert (counts["BTCUSDT"]["zero_volume_2022_to_2026"], counts["BTCUSDT"]["void_days_2022_to_2026"]) == (3, 2)
    assert counts["BTCUSDT"]["expected_zero_volume"] == 3 and counts["ETHUSDT"]["expected_zero_volume"] == 2


def test_t10_fails_when_a_count_is_off_by_one(world: World) -> None:
    world.edit("e2x", E5, set_field(576 + 20, "v", 0.0))
    record = world.check("T10")
    assert record["passed"] is False
    assert record["problems"] == ["ETHUSDT: 3 zero-volume bars, expected 2"]
    world.edit("e2x", E5, set_field(576 + 20, "v", 5.0))
    assert world.check("T10")["passed"] is True


def test_t10_fails_when_the_voided_days_differ_and_the_count_does_not(world: World) -> None:
    world.edit("e2x", E5, set_field(576 + 10, "v", 5.0))
    world.edit("e2x", E5, set_field(3 * 288 + 5, "v", 0.0))
    record = world.check("T10")
    assert record["passed"] is False
    assert record["counts"]["ETHUSDT"]["zero_volume_2022_to_2026"] == 2
    assert record["problems"] == ["ETHUSDT: 2 voided days, expected 1"]


def test_t10_lists_the_2020_2021_counts_and_does_not_judge_them(world: World) -> None:
    world.edit("e2x", E5, set_field(40, "v", 0.0))
    record = world.check("T10")
    assert record["passed"] is True
    assert record["counts"]["ETHUSDT"]["zero_volume_2020_2021"] == 1
    assert record["times"]["ETHUSDT"]["zero_volume_2020_2021"] == [T_FIRST + 40 * MS_5M]


def test_t10_counts_a_duplicated_bar_once(world: World) -> None:
    world.edit("e2x", E5, lambda rows: rows.insert(577 + 10, dict(rows[576 + 10])))
    assert world.check("T10")["counts"]["ETHUSDT"]["zero_volume_2022_to_2026"] == 2


# ---------------------------------------------------------------------------
# The pure functions
# ---------------------------------------------------------------------------


def test_grid_report_on_hand_made_times() -> None:
    t = np.array([0, 300_000, 600_000, 600_000, 1_800_000, 1_800_001, 1_500_000], dtype=np.int64)
    report = trust.grid_report(t, MS_5M)
    assert report["rows"] == 7 and report["duplicates"] == 1
    assert report["duplicate_times"] == [600_000]
    assert report["non_increasing"] == 2 and report["non_increasing_times"] == [600_000, 1_500_000]
    assert report["off_grid"] == 1 and report["off_grid_times"] == [1_800_001]
    # on the grid and unique: 0, 5, 10, 25 and 30 minutes, so the slots at 15 and 20 minutes are missing (one run)
    assert report["missing_slots"] == 2
    assert report["missing_slot_runs"] == [{"from_t": 900_000, "to_t": 1_200_000, "slots": 2}]


def test_grid_report_lists_every_time_with_no_cap() -> None:
    """K2: more than 200 off-grid times, duplicates and non-increasing steps are all listed."""
    off = trust.grid_report(np.arange(250, dtype=np.int64) * MS_5M + 1, MS_5M)
    assert off["off_grid"] == 250 and len(off["off_grid_times"]) == 250
    doubled = np.repeat(np.arange(250, dtype=np.int64) * MS_5M, 2)
    report = trust.grid_report(doubled, MS_5M)
    assert report["duplicates"] == 250 and len(report["duplicate_times"]) == 250
    backwards = trust.grid_report(np.arange(250, 0, -1, dtype=np.int64) * MS_5M, MS_5M)
    assert backwards["non_increasing"] == 249 and len(backwards["non_increasing_times"]) == 249
    sparse = trust.grid_report(np.arange(0, 500, 2, dtype=np.int64) * MS_5M, MS_5M)
    assert sparse["missing_slots"] == 249 and len(sparse["missing_slot_runs"]) == 249


def test_compare_tables_lists_every_time_with_no_cap() -> None:
    """K2: 250 differing rows and 250 rows on each side only are all listed."""
    n = 250
    left = trust.Table(np.arange(n, dtype=np.int64), {"x": np.arange(n, dtype=np.float64)})
    right_t = np.concatenate((np.arange(n, dtype=np.int64), np.arange(2 * n, 3 * n, dtype=np.int64)))
    right_x = np.concatenate((np.arange(n, dtype=np.float64) + 1.0, np.zeros(n)))
    right = trust.Table(right_t, {"x": right_x})
    report = trust.compare_tables(left, right, window=(None, None), fields=("x",))
    assert report["rows_differing"] == n and len(report["differing_times"]) == n
    wide = trust.compare_tables(
        trust.Table(np.arange(0, 2 * n, 2, dtype=np.int64), {"x": np.zeros(n)}),
        trust.Table(np.arange(1, 2 * n, 2, dtype=np.int64), {"x": np.zeros(n)}),
        window=(None, None),
        fields=("x",),
    )
    assert len(wide["only_export_times"]) == wide["rows_only_export"] == n - 1
    assert len(wide["only_reference_times"]) == wide["rows_only_reference"] == n - 1


def _keep_first_by_hand(t: np.ndarray, x: np.ndarray) -> tuple[list[int], list[float]]:
    """The behaviour trust.dedupe had before it called the frozen helper: sort by t, the first row of a t kept."""
    seen: dict[int, float] = {}
    for time, value in zip(t.tolist(), x.tolist(), strict=True):
        seen.setdefault(time, value)
    return sorted(seen), [seen[time] for time in sorted(seen)]


def test_dedupe_is_the_frozen_helper_and_keeps_the_first_row_of_a_duplicated_t(monkeypatch: pytest.MonkeyPatch) -> None:
    """K10: the same result as the keep-first rule written out by hand, through data._sort_and_dedup_indices."""
    t = np.array([5, 3, 3, 9, 1, 5, 3, 2], dtype=np.int64)
    x = np.array([50.0, 30.0, 31.0, 90.0, 10.0, 51.0, 32.0, 20.0])
    table = trust.Table(t, {"x": x}, 4)
    calls: list[int] = []
    frozen = data._sort_and_dedup_indices

    def spy(ts: np.ndarray) -> np.ndarray:
        calls.append(len(ts))
        return frozen(ts)

    monkeypatch.setattr(data, "_sort_and_dedup_indices", spy)
    result = trust.dedupe(table)
    assert calls == [8]
    expected_t, expected_x = _keep_first_by_hand(t, x)
    assert result.t.tolist() == expected_t == [1, 2, 3, 5, 9]
    assert result.cols["x"].tolist() == expected_x == [10.0, 20.0, 30.0, 50.0, 90.0]
    assert result.bad_fields == 4
    assert t.tolist() == [5, 3, 3, 9, 1, 5, 3, 2]  # the input is left alone
    empty = trust.dedupe(trust.Table(np.array([], dtype=np.int64), {"x": np.array([], dtype=np.float64)}))
    assert len(empty) == 0 and empty.cols["x"].tolist() == []
    assert calls == [8]  # an empty table does not reach the helper (it cannot take one)


def test_grid_report_on_an_empty_file() -> None:
    report = trust.grid_report(np.array([], dtype=np.int64), MS_5M)
    assert report["rows"] == 0 and report["missing_slots"] == 0 and report["first_t"] is None


def test_aggregate_disagreements_on_hand_made_bars() -> None:
    def table(rows: list[tuple[int, float, float, float, float, float]]) -> trust.Table:
        arrays = list(zip(*rows, strict=True))
        return trust.Table(
            np.array(arrays[0], dtype=np.int64),
            {k: np.array(arrays[i + 1], dtype=np.float64) for i, k in enumerate(("o", "h", "l", "c", "v"))},
        )

    five = table([(i * MS_5M, 10 + i, 20 + i, 5 + i, 11 + i, 1.0) for i in range(12)])
    good = table([(0, 10, 31, 5, 22, 12.0)])
    assert trust.aggregate_disagreements(five, good, MS_1H) == {}
    bad = table([(0, 11, 30, 6, 21, 12.5)])
    assert trust.aggregate_disagreements(five, bad, MS_1H) == {0: ["close", "high", "low", "open", "volume"]}
    short = table([(MS_1H, 10, 31, 5, 22, 12.0)])
    assert trust.aggregate_disagreements(five, short, MS_1H) == {MS_1H: ["constituents"]}


def test_compare_tables_on_hand_made_rows() -> None:
    def table(times: list[int], values: list[float]) -> trust.Table:
        return trust.Table(np.array(times, dtype=np.int64), {"x": np.array(values, dtype=np.float64)})

    nan = float("nan")
    left = table([1, 2, 3, 4, 6], [1.0, 2.0, nan, 4.0, 6.0])
    right = table([2, 3, 4, 5, 6, 9], [2.0, nan, 4.5, 5.0, 6.0, 9.0])
    report = trust.compare_tables(left, right, window=(None, None), fields=("x",))
    assert (report["window_from_t"], report["window_to_t"]) == (2, 6)
    assert report["rows_compared"] == 4 and report["rows_differing"] == 1
    assert (report["first_differing_t"], report["last_differing_t"]) == (4, 4)
    assert (report["rows_only_export"], report["rows_only_reference"]) == (0, 1)
    assert report["only_reference_times"] == [5]
    narrow = trust.compare_tables(left, right, window=(3, 4), fields=("x",))
    assert narrow["rows_compared"] == 2 and narrow["rows_only_reference"] == 0


# ---------------------------------------------------------------------------
# The command line, `all`
# ---------------------------------------------------------------------------


def run_all(world: World, out: Path) -> int:
    record = write_t1_record(out.parent)
    return trust.main(
        ["all", "--export", str(world.e2x), "--h", str(world.h), "--d", str(world.d), "--p3c", str(world.p3c)]
        + ["--t1-record", str(record), "--out", str(out)]
    )


def test_all_runs_every_check_in_order(world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_all(world, tmp_path / "out") == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines if line.startswith("T")] == list(trust.CHECK_ORDER)
    assert "stopped" not in "".join(lines)


def test_all_stops_at_the_first_failure(world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def change(entries: list[dict[str, Any]]) -> None:
        next(e for e in entries if e["path"] == E5)["startMs"] += MS_5M

    world.edit_manifest("e2x", change)  # T3 fails, and T4 would refuse on this manifest: it must not run
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_FAILED
    assert sorted(path.name for path in out.glob("*.json")) == ["T1.json", "T2.json", "T3.json"]
    assert "stopped at T3" in capsys.readouterr().out
    assert json.loads((out / "T3.json").read_text())["passed"] is False


def test_all_goes_on_after_t4_needs_an_explanation_and_stops_at_t6(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # a missing slot after 2021 (D's span): T4 needs an explanation, T5 passes, T6 sees a row on one side
    world.edit("e2x", E5, remove_at(576 + 100))
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    names = sorted(path.stem for path in out.glob("*.json"))
    assert names == sorted(["T1", "T2", "T3", "T4", "T5", "T6"])
    assert json.loads((out / "T4.json").read_text())["passed"] == trust.NEEDS_EXPLANATION
    assert json.loads((out / "T5.json").read_text())["passed"] is True
    assert json.loads((out / "T6.json").read_text())["passed"] == trust.NEEDS_EXPLANATION
    assert "stopped at T6" in capsys.readouterr().out


def test_all_ends_with_the_exit_code_of_the_last_explanation_when_nothing_failed(world: World, tmp_path: Path) -> None:
    # The same wrong 1h bar in E2Xr2 and research-p3c (before D's span): only T8 sees it.
    world.edit("e2x", E1H, scale_field(5, "h", 1.01))
    world.edit("p3c", E1H, scale_field(5, "h", 1.01))
    out = tmp_path / "out"
    assert run_all(world, out) == trust.EXIT_NEEDS_EXPLANATION
    assert sorted(path.stem for path in out.glob("*.json")) == sorted(trust.CHECK_ORDER)
    assert json.loads((out / "T8.json").read_text())["passed"] == trust.NEEDS_EXPLANATION
    assert json.loads((out / "T10.json").read_text())["passed"] is True


def test_all_needs_the_t1_record_and_the_references(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = trust.main(
        ["all", "--export", str(world.e2x), "--h", str(world.h), "--d", str(world.d), "--p3c", str(world.p3c)]
        + ["--out", str(tmp_path / "out")]
    )
    assert code == trust.EXIT_REFUSED
    assert "all needs --t1-record" in capsys.readouterr().err
    assert trust.main(["all", "--export", str(world.e2x), "--out", str(tmp_path / "x")]) == 2


def test_all_refuses_typed_t1_values_and_a_t1_record_that_is_not_the_printed_one(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """K5: T1 in `all` reads the printed record. --t1-values is refused, and so is a record without both names."""
    base = ["all", "--export", str(world.e2x), "--h", str(world.h), "--d", str(world.d), "--p3c", str(world.p3c)]
    out = tmp_path / "out"
    assert trust.main([*base, "--t1-values", *T1_VALUES, "--out", str(out)]) == trust.EXIT_REFUSED
    assert "all refuses --t1-values" in capsys.readouterr().err
    record = write_t1_record(tmp_path)
    assert trust.main([*base, "--t1-values", *T1_VALUES, "--t1-record", str(record), "--out", str(out)]) == 2
    assert "all refuses --t1-values" in capsys.readouterr().err
    assert trust.main([*base, "--values", *T1_VALUES, "--t1-record", str(record), "--out", str(out)]) == 2
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert trust.main([*base, "--t1-record", str(empty), "--out", str(out)]) == trust.EXIT_REFUSED
    assert "does not name export-dataset.ts" in capsys.readouterr().err
    assert not out.exists()


def test_t1_records_its_source_and_the_sha256_of_the_record_file(world: World, tmp_path: Path) -> None:
    """K5: a record gives source "record" and the file's sha256, typed values give "values" and no sha256."""
    out = tmp_path / "trust"
    assert run_all(world, out) == 0
    counts = json.loads((out / "T1.json").read_text())["counts"]
    assert counts["source"] == "record"
    assert counts["record_sha256"] == hashlib.sha256((tmp_path / "t1-record.txt").read_bytes()).hexdigest()
    single = tmp_path / "single.json"
    export = ["--export", str(world.e2x)]
    assert trust.main(["t1", "--values", *T1_VALUES, *export, "--out", str(single)]) == 0
    typed = json.loads(single.read_text())["counts"]
    assert (typed["source"], typed["record_sha256"]) == ("values", None)
    assert trust.main(["t1", "--record", str(tmp_path / "t1-record.txt"), *export, "--out", str(single)]) == 0
    assert json.loads(single.read_text())["counts"] == counts
    assert trust.check_t1(*T1_VALUES)["counts"]["source"] == "values"


def test_all_refuses_an_out_folder_that_is_not_empty_before_any_check_runs(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """K7: a stale T*.json would be read by run.trust_manifest_sha and hashed into the anchor."""
    out = tmp_path / "out"
    out.mkdir()
    stale = out / "T3.json"
    stale.write_text("{}")
    assert run_all(world, out) == trust.EXIT_REFUSED
    captured = capsys.readouterr()
    assert "does not exist or is empty" in captured.err
    assert captured.out == ""
    assert sorted(path.name for path in out.iterdir()) == ["T3.json"] and stale.read_text() == "{}"
    # a file in place of the folder is refused too, and an empty folder is accepted
    file_out = tmp_path / "file"
    file_out.write_text("x")
    assert run_all(world, file_out) == trust.EXIT_REFUSED
    stale.unlink()
    assert run_all(world, out) == 0
    assert sorted(path.stem for path in out.glob("*.json")) == sorted(trust.CHECK_ORDER)


def test_a_single_check_on_the_command_line_writes_its_output_and_the_exit_code(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "T4.json"
    assert trust.main(["t4", "--export", str(world.e2x), "--out", str(out)]) == 0
    shown = capsys.readouterr().out
    assert shown.startswith("horizon-v1, trust T4\nlock digest ")
    assert json.loads(shown[shown.index("{") :]) == json.loads(out.read_text())
    world.edit("e2x", E5, remove_at(100))
    assert trust.main(["t4", "--export", str(world.e2x), "--out", str(out)]) == trust.EXIT_NEEDS_EXPLANATION
    world.edit("e2x", E5, lambda rows: rows.insert(51, dict(rows[50])))
    assert trust.main(["t4", "--export", str(world.e2x), "--out", str(out)]) == trust.EXIT_FAILED
    assert trust.main(["t6b", "--export", str(world.e2x), "--p3c", str(world.p3c), "--out", str(out)]) == 0
    world.edit("p3c", E1H, scale_field(9, "h", 1.001))
    code = trust.main(["t6b", "--export", str(world.e2x), "--p3c", str(world.p3c), "--out", str(out)])
    assert code == trust.EXIT_NEEDS_EXPLANATION
    assert json.loads(out.read_text())["passed"] == trust.NEEDS_EXPLANATION
