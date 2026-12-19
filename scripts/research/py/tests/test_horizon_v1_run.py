"""Tests for horizon/v1/run.py: data-check, count, coverage, register-check and run, on synthetic exports only.

The synthetic export has ten coins that all start on 2024-10-01 and end on 2026-06-30 (638 days of 288 five-minute bars
from a seeded random walk with a shared volatility factor and two planted bursts, so that both states have spells).
The first refit with a fit is 2025-05-01, so JUDGE_FIRST is 2026-05-01 and N is 60 judged days. It is built once per
module and the bars are loaded once per module (a cache in front of `data.load_bars`).
"""

from __future__ import annotations

import builtins
import contextlib
import dataclasses
import datetime as dt
import gzip
import hashlib
import io
import json
import re
import shutil
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.v1 import data as data_mod
from horizon.v1 import judge, lock, null, run, state, stream

COINS = lock.SIGNAL_COINS
START = dt.date(2024, 10, 1)
END = dt.date(2026, 6, 30)
N_DAYS = (END - START).days + 1
BARS_PER_DAY = 288
BAR_MS = 300_000
MS_PER_DAY = 86_400_000
BURSTS = ((dt.date(2026, 5, 8), dt.date(2026, 5, 19)), (dt.date(2026, 6, 8), dt.date(2026, 6, 20)))
BURST_FACTOR = 6.0
TEST_SEED = 313131  # never SEED, SEED_F or a seed of synthetic.py
SMALL_DRAWS = 200
SMALL_CIRCULAR = 50
ENV = {"HORIZON_GIT_HEAD": "feedface" * 5, "HORIZON_TREE_CLEAN": "1"}
ORIGINAL_DOC = lock.__doc__ or ""
FILLED_DOC = re.sub(r"<(?:TO BE FILLED|LIST EACH OUTPUT|SESSIONS AND THE OWNER)[^>]*>", "FILLED", ORIGINAL_DOC)
KLINE_ROW = '{"t":%d,"o":%r,"h":%r,"l":%r,"c":%r,"v":%r,"qv":%r,"n":%d,"tbv":%r}'
BARS_OVERRIDE: dict[str, Callable[[data_mod.Bars], data_mod.Bars]] = {}


def _day_number(day: dt.date) -> int:
    return (day - dt.date(1970, 1, 1)).days


# ---------------------------------------------------------------------------
# The synthetic export (the exporter's format: gzip JSON lines and a manifest.json)
# ---------------------------------------------------------------------------


def _day_factor(rng: np.random.Generator) -> np.ndarray:
    z = np.zeros(N_DAYS)
    for i in range(1, N_DAYS):
        z[i] = 0.97 * z[i - 1] + 0.15 * rng.standard_normal()
    factor = np.exp(z)
    for first, last in BURSTS:
        factor[(first - START).days : (last - START).days + 1] *= BURST_FACTOR
    return factor


def _coin_arrays(rng: np.random.Generator, factor: np.ndarray) -> dict[str, np.ndarray]:
    n_days = len(factor)
    n_bars = n_days * BARS_PER_DAY
    t = _day_number(START) * MS_PER_DAY + np.arange(n_bars, dtype=np.int64) * BAR_MS
    sigma_day = 0.012 * factor * np.exp(0.15 * rng.standard_normal(n_days))
    sigma_bar = np.repeat(sigma_day / np.sqrt(BARS_PER_DAY), BARS_PER_DAY)
    close = 100.0 * np.exp(np.cumsum(sigma_bar * rng.standard_normal(n_bars)))
    open_ = np.concatenate(([100.0], close[:-1]))
    wick = np.abs(sigma_bar * rng.standard_normal(n_bars)) * 0.5
    return {
        "t": t,
        "o": open_,
        "h": np.maximum(open_, close) * np.exp(wick),
        "l": np.minimum(open_, close) * np.exp(-wick),
        "c": close,
        "v": rng.uniform(10.0, 1000.0, n_bars),
    }


def _kline_payload(arrays: dict[str, np.ndarray], rows: slice | None = None) -> bytes:
    view = {key: value[rows] if rows is not None else value for key, value in arrays.items()}
    quote = view["v"] * view["c"]
    lines = [
        KLINE_ROW % (t, o, h, low, c, v, q, 5, v / 2.0)
        for t, o, h, low, c, v, q in zip(
            view["t"].tolist(),
            view["o"].tolist(),
            view["h"].tolist(),
            view["l"].tolist(),
            view["c"].tolist(),
            view["v"].tolist(),
            quote.tolist(),
            strict=True,
        )
    ]
    return ("\n".join(lines) + "\n").encode()


def _settlement_payload(times: np.ndarray) -> bytes:
    lines = [f'{{"t":{t},"rate":0.0001,"intervalHours":8}}' for t in times.tolist()]
    return ("\n".join(lines) + "\n").encode()


def _write_gz(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=1, mtime=0) as gz:
        gz.write(payload)


def _write_export(root: Path, arrays_by_coin: dict[str, dict[str, np.ndarray]]) -> dict[str, Any]:
    n_bars = len(arrays_by_coin[COINS[0]]["t"])
    first_ms = int(arrays_by_coin[COINS[0]]["t"][0])
    settle_times = first_ms + np.arange(0, max(n_bars // 96, 1), dtype=np.int64) * 8 * 3_600_000
    entries: list[dict[str, Any]] = []
    for coin in COINS:
        arrays = arrays_by_coin[coin]
        payloads = {
            lock.perp_path(coin, "5m"): (_kline_payload(arrays), len(arrays["t"]), arrays["t"][0], arrays["t"][-1]),
            lock.perp_path(coin, "1h"): (_kline_payload(arrays, slice(0, 3)), 3, arrays["t"][0], arrays["t"][2]),
            lock.perp_path(coin, "1d"): (_kline_payload(arrays, slice(0, 3)), 3, arrays["t"][0], arrays["t"][2]),
            lock.funding_path(coin): (
                _settlement_payload(settle_times),
                len(settle_times),
                settle_times[0],
                settle_times[-1],
            ),
        }
        for relative, (payload, rows, start_ms, end_ms) in payloads.items():
            _write_gz(root / relative, payload)
            kind, symbol, name = relative.split("/")
            entries.append(
                {
                    "path": relative,
                    "kind": kind,
                    "symbol": symbol,
                    "interval": name.split(".")[0],
                    "rowCount": rows,
                    "startMs": int(start_ms),
                    "endMs": int(end_ms),
                    "sha256": hashlib.sha256((root / relative).read_bytes()).hexdigest(),
                }
            )
    manifest = {
        "version": 1,
        "generatedAt": "2026-12-05T00:00:00.000Z",
        "commit": "test",
        "lockboxStart": "2026-07-01T00:00:00.000Z",
        "symbols": sorted(COINS),
        "intervals": ["1d", "1h", "5m"],
        "files": entries,
        "datasetHash": _dataset_hash([entry["sha256"] for entry in entries]),
    }
    write_manifest(root, manifest)
    return manifest


def _dataset_hash(shas: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(shas)).encode()).hexdigest()


def write_manifest(root: Path, manifest: dict[str, Any]) -> str:
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_sha(root)


def manifest_sha(root: Path) -> str:
    return hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()


def read_manifest(root: Path) -> dict[str, Any]:
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def build_big_export(root: Path) -> dict[str, Any]:
    factor = _day_factor(np.random.default_rng([TEST_SEED, 0]))
    arrays = {coin: _coin_arrays(np.random.default_rng([TEST_SEED, 1 + i]), factor) for i, coin in enumerate(COINS)}
    return _write_export(root, arrays)


def build_tiny_export(root: Path) -> dict[str, Any]:
    factor = np.ones(1)
    arrays = {coin: _coin_arrays(np.random.default_rng([TEST_SEED, 100 + i]), factor) for i, coin in enumerate(COINS)}
    return _write_export(root, arrays)


@pytest.fixture(scope="module")
def big_export(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("horizon_v1_big_export")
    build_big_export(root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module", autouse=True)
def cached_bars() -> Iterator[None]:
    """Load each 5m file once per module. An entry of BARS_OVERRIDE (by coin) edits the bars handed to the caller."""
    original = data_mod.load_bars
    cache: dict[str, data_mod.Bars] = {}

    def cached(path: str | Path) -> data_mod.Bars:
        key = str(path)
        if key not in cache:
            cache[key] = original(path)
        override = BARS_OVERRIDE.get(Path(path).parent.name)
        return override(cache[key]) if override is not None else cache[key]

    patch = pytest.MonkeyPatch()
    patch.setattr(data_mod, "load_bars", cached)
    yield
    patch.undo()


@pytest.fixture(autouse=True)
def data_sha256_unfilled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Draft 17 fills lock.DATA_SHA256 with E2Xr2's datasetHash. The small exports here are not E2Xr2, so every test
    runs under the condition it was written for (no value on record). `register_lock` and the tests of a filled value
    set it themselves."""
    monkeypatch.setattr(lock, "DATA_SHA256", None)


@pytest.fixture
def tiny_export(tmp_path: Path) -> Path:
    root = tmp_path / "tiny_export"
    build_tiny_export(root)
    return root


def register_lock(monkeypatch: pytest.MonkeyPatch, data_sha256: str | None) -> None:
    """The lock as it stands after the lead filled the placeholders and DATA_SHA256."""
    monkeypatch.setattr(lock, "__doc__", FILLED_DOC)
    monkeypatch.setattr(lock, "DATA_SHA256", data_sha256)


def write_trust(folder: Path, sha: str, *, name: str = "T2.json", export: str = lock.TRUST_EXPORT_NAME) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps({"check": "T2", lock.TRUST_MANIFEST_KEY: {export: sha}}), encoding="utf-8")
    return folder


def write_anchor(
    root: Path,
    *,
    manifest: str,
    data_sha: str,
    counts: dict[str, Any],
    digest: str | None = None,
    edit: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    signed = digest or lock.lock_digest()
    anchor: dict[str, Any] = {
        "lock_digest": signed,
        "data_sha256": data_sha,
        "manifest_sha256": manifest,
        "repair_log_sha256": "0" * 64,
        "repair2_log_sha256": "0" * 64,
        "judge_first": counts["judge_first"],
        "judge_last": counts["judge_last"],
        "n": counts["n"],
        "trials": {"M": dict(counts["M"]), "F": dict(counts["F"])},
        "ledger_ids": {"M": lock.LEDGER_ID, "F": lock.LEDGER_ID_F},
        "check_output_sha256": {"data_check": "0" * 64},
        "explained_differences": [],
        "signature": {"date": "2026-12-10", "digest": signed},
        "amendments": [],
    }
    if edit is not None:
        edit(anchor)
    path = root / lock.ANCHOR_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(anchor), encoding="utf-8")
    return path


FAKE_COUNTS: dict[str, Any] = {
    "judge_first": "2026-05-01",
    "judge_last": "2026-06-29",
    "n": 60,
    "M": {"k_spells": 2, "high_days": 20, "position_changes": 3, "days_without_reading": 0},
    "F": {"k_spells": 4, "high_days": 14, "position_changes": 8, "days_without_reading": 0},
}


def invoke(capsys: pytest.CaptureFixture[str], argv: list[Any], root: Path, **kwargs: Any) -> tuple[int, str, str]:
    code = run.main(
        [str(arg) for arg in argv],
        root=root,
        env=kwargs.pop("env", ENV),
        git_here=root,
        draws=kwargs.pop("draws", SMALL_DRAWS),
        circular_draws=kwargs.pop("circular_draws", SMALL_CIRCULAR),
        **kwargs,
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def split_output(stdout: str) -> tuple[list[str], dict[str, Any]]:
    """The banner lines and the JSON record of a command's stdout."""
    start = stdout.index("{\n")
    return stdout[:start].splitlines(), json.loads(stdout[start:])


@dataclasses.dataclass
class CountRun:
    record: dict[str, Any]
    stdout: str
    file_text: str
    root: Path
    trust: Path
    manifest: str


@pytest.fixture(scope="module")
def count_run(big_export: Path, tmp_path_factory: pytest.TempPathFactory) -> CountRun:
    """One `count` on the big export, through the Python function, with the lock filled and the trust folder given."""
    root = tmp_path_factory.mktemp("horizon_v1_count_root")
    manifest = read_manifest(big_export)
    trust = write_trust(root / "trust", manifest_sha(big_export))
    out = root / "count.json"
    buffer = io.StringIO()
    with pytest.MonkeyPatch.context() as patch:
        register_lock(patch, manifest["datasetHash"])
        with contextlib.redirect_stdout(buffer):
            run.cmd_count(run.Context(root=root, env=ENV, git_here=root), big_export, out, trust)
    file_text = out.read_text(encoding="utf-8")
    return CountRun(json.loads(file_text), buffer.getvalue(), file_text, root, trust, manifest_sha(big_export))


def anchor_counts(record: dict[str, Any]) -> dict[str, Any]:
    """The anchor's counts, as the count printed them."""
    return {
        "judge_first": record["judge_first"],
        "judge_last": lock.JUDGE_LAST_DATE.isoformat(),
        "n": record["n"],
        "M": {field: record["trial_M"][field] for field in lock.ANCHOR_COUNT_FIELDS},
        "F": {field: record["trial_F"][field] for field in lock.ANCHOR_COUNT_FIELDS},
    }


@pytest.fixture(scope="module")
def study_data(big_export: Path) -> tuple[run.StudyState, dict[str, data_mod.Bars], dict[str, data_mod.Settlements]]:
    sink: dict[str, data_mod.Bars] = {}
    study = run.build_study_state(big_export, bars_sink=sink)
    settlements = {coin: data_mod.load_settlements(big_export / lock.funding_path(coin)) for coin in COINS}
    return study, sink, settlements


# ---------------------------------------------------------------------------
# Helpers of the commands
# ---------------------------------------------------------------------------


def test_dataset_hash_is_the_sorted_values_joined_by_newlines_without_a_trailing_newline() -> None:
    values = ["b" * 64, "a" * 64, "c" * 64]
    assert (
        run.dataset_hash(values) == hashlib.sha256(("a" * 64 + "\n" + "b" * 64 + "\n" + "c" * 64).encode()).hexdigest()
    )
    assert (
        run.dataset_hash(values)
        != hashlib.sha256((("a" * 64 + "\n" + "b" * 64 + "\n" + "c" * 64) + "\n").encode()).hexdigest()
    )


def test_the_synthetic_export_has_the_layout_of_the_exporter(big_export: Path) -> None:
    manifest = read_manifest(big_export)
    assert [entry["path"] for entry in manifest["files"]] == list(lock.ALL_FILES)
    assert manifest["datasetHash"] == run.dataset_hash([entry["sha256"] for entry in manifest["files"]])
    entry = next(e for e in manifest["files"] if e["path"] == lock.perp_path("BTCUSDT", "5m"))
    assert entry["rowCount"] == N_DAYS * BARS_PER_DAY == 183_744
    with gzip.open(big_export / lock.perp_path("BTCUSDT", "5m"), "rt", encoding="utf-8") as handle:
        row = json.loads(handle.readline())
    assert set(row) == {"t", "o", "h", "l", "c", "v", "qv", "n", "tbv"}
    with gzip.open(big_export / lock.funding_path("BTCUSDT"), "rt", encoding="utf-8") as handle:
        row = json.loads(handle.readline())
    assert set(row) == {"t", "rate", "intervalHours"}


def test_git_state_with_a_repository(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    calls: list[list[str]] = []

    def clean(cmd: list[str]) -> Any:
        calls.append(cmd)
        return types.SimpleNamespace(returncode=0, stdout="abc123\n" if "rev-parse" in cmd else "")

    assert run.git_state(clean, {}, tmp_path) == {"head": "abc123", "clean": True, "how": "git"}
    assert calls[0] == ["git", "-C", str(tmp_path), "rev-parse", "HEAD"]
    assert calls[1] == ["git", "-C", str(tmp_path), "status", "--porcelain", "--", "."]

    def dirty(cmd: list[str]) -> Any:
        return types.SimpleNamespace(returncode=0, stdout="abc123\n" if "rev-parse" in cmd else " M x.py\n")

    state_dirty = run.git_state(dirty, {}, tmp_path)
    assert state_dirty["clean"] is False
    with pytest.raises(run.Refusal, match="not clean"):
        run.require_clean(state_dirty)

    def broken(cmd: list[str]) -> Any:
        return types.SimpleNamespace(returncode=128, stdout="")

    with pytest.raises(run.Refusal, match="rev-parse"):
        run.git_state(broken, {}, tmp_path)


def test_git_state_attested_by_environment(tmp_path: Path) -> None:
    attested = run.git_state(None, {"HORIZON_GIT_HEAD": " cafe ", "HORIZON_TREE_CLEAN": "1"}, tmp_path)
    assert attested == {"head": "cafe", "clean": True, "how": "attested by environment"}
    unclean = run.git_state(None, {"HORIZON_GIT_HEAD": "cafe", "HORIZON_TREE_CLEAN": "0"}, tmp_path)
    assert unclean["clean"] is False
    with pytest.raises(run.Refusal, match="HORIZON_TREE_CLEAN"):
        run.require_clean(unclean)
    with pytest.raises(run.Refusal, match="HORIZON_GIT_HEAD"):
        run.git_state(None, {}, tmp_path)


def test_atomic_write_leaves_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "records" / "out.json"
    run.write_json_atomic(target, {"b": float("nan"), "a": [1, 2.5]})
    assert json.loads(target.read_text()) == {"a": [1, 2.5], "b": None}
    run.write_text_atomic(target, "second\n")
    assert target.read_text() == "second\n"
    assert [p.name for p in target.parent.iterdir()] == ["out.json"]


def test_exclusive_write_links_the_file_and_never_overwrites_an_existing_one(tmp_path: Path) -> None:
    target = tmp_path / "records" / "result.json"
    run.write_json_exclusive(target, {"b": float("nan"), "a": [1, 2.5]})
    assert json.loads(target.read_text()) == {"a": [1, 2.5], "b": None}
    assert [p.name for p in target.parent.iterdir()] == ["result.json"]
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        run.write_text_exclusive(target, "second\n")
    assert target.read_bytes() == before
    assert [p.name for p in target.parent.iterdir()] == ["result.json"]


def test_exclusive_write_fsyncs_the_file_before_the_link_and_the_folder_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out.json"
    steps: list[str] = []
    real_fsync, real_link = run.os.fsync, run.os.link

    def fsync(fd: int) -> None:
        steps.append("fsync")
        real_fsync(fd)

    def link(src: Any, dst: Any) -> None:
        steps.append("link")
        real_link(src, dst)

    monkeypatch.setattr(run.os, "fsync", fsync)
    monkeypatch.setattr(run.os, "link", link)
    run.write_text_exclusive(target, "x\n")
    assert steps == ["fsync", "link", "fsync"]
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]


def test_jsonable_handles_dataclasses_numpy_and_non_finite_numbers() -> None:
    @dataclasses.dataclass
    class Sample:
        values: tuple[int, ...]
        by_year: dict[int, float]

    out = run.jsonable(
        {"s": Sample((1, 2), {2026: float("inf")}), "n": np.int64(4), "f": np.float64(0.5), "b": np.bool_(True)}
    )
    assert out == {"s": {"values": [1, 2], "by_year": {"2026": None}}, "n": 4, "f": 0.5, "b": True}
    with pytest.raises(TypeError):
        run.jsonable(object())


def test_the_command_line_has_no_draw_option() -> None:
    parser = run.build_parser()
    with pytest.raises(SystemExit) as caught:
        parser.parse_args(["run", "--data", "x", "--draws", "5"])
    assert caught.value.code == 2
    options = {a for action in parser._actions for a in action.option_strings}
    assert "--draws" not in options and "--circular-draws" not in options


# ---------------------------------------------------------------------------
# data-check (CHECKS B.1)
# ---------------------------------------------------------------------------


def test_data_check_passes_on_a_clean_export(tiny_export: Path, tmp_path: Path) -> None:
    trust = write_trust(tmp_path / "trust", manifest_sha(tiny_export))
    record = run.data_check(tiny_export, anchor=None, trust_dir=trust)
    manifest = read_manifest(tiny_export)
    assert record["manifest_sha256"] == manifest_sha(tiny_export)
    assert record["dataset_hash"] == manifest["datasetHash"]
    assert record["files_in_manifest"] == 40
    assert record["manifest_compared_with"] == ["trust outputs"]
    assert sorted(record["study_files"]) == sorted(lock.STUDY_FILES)
    for relative, info in record["study_files"].items():
        assert info["sha256"] == hashlib.sha256((tiny_export / relative).read_bytes()).hexdigest()
        assert info["rows"] == next(e["rowCount"] for e in manifest["files"] if e["path"] == relative)


def test_data_check_needs_the_trust_folder_until_the_anchor_exists(tiny_export: Path) -> None:
    with pytest.raises(run.Refusal, match="--trust"):
        run.data_check(tiny_export, anchor=None, trust_dir=None)


def test_data_check_refuses_a_changed_study_file(tiny_export: Path, tmp_path: Path) -> None:
    trust = write_trust(tmp_path / "trust", manifest_sha(tiny_export))
    path = tiny_export / lock.perp_path("SOLUSDT", "5m")
    _write_gz(path, b'{"t":1}\n')
    with pytest.raises(run.Refusal, match=r"SOLUSDT: perp/SOLUSDT/5m.jsonl.gz does not have the sha256"):
        run.data_check(tiny_export, anchor=None, trust_dir=trust)


def test_data_check_refuses_a_changed_manifest_value(tiny_export: Path, tmp_path: Path) -> None:
    manifest = read_manifest(tiny_export)
    entry = next(e for e in manifest["files"] if e["path"] == lock.funding_path("DOGEUSDT"))
    entry["sha256"] = "9" * 64
    manifest["datasetHash"] = _dataset_hash([e["sha256"] for e in manifest["files"]])
    sha = write_manifest(tiny_export, manifest)
    trust = write_trust(tmp_path / "trust", sha)
    with pytest.raises(run.Refusal, match=r"DOGEUSDT: funding/DOGEUSDT/settlements.jsonl.gz does not have the sha256"):
        run.data_check(tiny_export, anchor=None, trust_dir=trust)


def test_data_check_refuses_a_dataset_hash_that_the_40_values_do_not_give(tiny_export: Path, tmp_path: Path) -> None:
    manifest = read_manifest(tiny_export)
    manifest["datasetHash"] = "1" * 64
    sha = write_manifest(tiny_export, manifest)
    with pytest.raises(run.Refusal, match="datasetHash is not the hash of its 40 file sha256 values"):
        run.data_check(tiny_export, anchor=None, trust_dir=write_trust(tmp_path / "trust", sha))


def test_the_1h_and_1d_files_are_bound_by_the_manifest_and_never_opened(
    tiny_export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A changed 1h value with a datasetHash that no longer matches is refused.
    manifest = read_manifest(tiny_export)
    entry = next(e for e in manifest["files"] if e["path"] == lock.perp_path("BTCUSDT", "1h"))
    entry["sha256"] = "7" * 64
    sha = write_manifest(tiny_export, manifest)
    trust = write_trust(tmp_path / "trust", sha)
    with pytest.raises(run.Refusal, match="datasetHash"):
        run.data_check(tiny_export, anchor=None, trust_dir=trust)
    # With a consistent datasetHash the check passes without a read of the 1h file, and no 1h or 1d path is opened.
    manifest["datasetHash"] = _dataset_hash([e["sha256"] for e in manifest["files"]])
    sha = write_manifest(tiny_export, manifest)
    trust = write_trust(tmp_path / "trust2", sha)
    opened: list[str] = []
    real_open = builtins.open

    def recording(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", recording)
    monkeypatch.setattr(io, "open", recording)
    run.data_check(tiny_export, anchor=None, trust_dir=trust)
    monkeypatch.undo()
    assert not [p for p in opened if p.endswith(("1h.jsonl.gz", "1d.jsonl.gz"))]
    assert sum(1 for p in opened if p.endswith("5m.jsonl.gz")) == 10
    assert sum(1 for p in opened if p.endswith("settlements.jsonl.gz")) == 10


@pytest.mark.parametrize(
    ("coin", "relative"),
    [("ADAUSDT", lock.funding_path("ADAUSDT")), ("XRPUSDT", lock.perp_path("XRPUSDT", "5m"))],
)
def test_data_check_names_the_coin_and_the_file_of_a_missing_study_file(
    tiny_export: Path, tmp_path: Path, coin: str, relative: str
) -> None:
    trust = write_trust(tmp_path / "trust", manifest_sha(tiny_export))
    (tiny_export / relative).unlink()
    with pytest.raises(run.Refusal) as caught:
        run.data_check(tiny_export, anchor=None, trust_dir=trust)
    assert str(caught.value) == f"{coin}: the study file {relative} is missing"


def test_data_check_refuses_a_manifest_that_does_not_list_the_40_files(tiny_export: Path, tmp_path: Path) -> None:
    manifest = read_manifest(tiny_export)
    manifest["files"] = [e for e in manifest["files"] if e["path"] != lock.perp_path("LINKUSDT", "1d")]
    sha = write_manifest(tiny_export, manifest)
    with pytest.raises(run.Refusal, match="does not list the 40 files"):
        run.data_check(tiny_export, anchor=None, trust_dir=write_trust(tmp_path / "trust", sha))


def test_data_check_compares_with_data_sha256_when_it_is_filled(
    tiny_export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trust = write_trust(tmp_path / "trust", manifest_sha(tiny_export))
    dataset = read_manifest(tiny_export)["datasetHash"]
    monkeypatch.setattr(lock, "DATA_SHA256", dataset)
    assert run.data_check(tiny_export, anchor=None, trust_dir=trust)["data_sha256_filled"] is True
    monkeypatch.setattr(lock, "DATA_SHA256", "2" * 64)
    with pytest.raises(run.Refusal, match="differs from DATA_SHA256"):
        run.data_check(tiny_export, anchor=None, trust_dir=trust)


def test_data_check_compares_the_manifest_with_the_anchor_and_the_trust_outputs(
    tiny_export: Path, tmp_path: Path
) -> None:
    sha = manifest_sha(tiny_export)
    trust = write_trust(tmp_path / "trust", sha)
    anchor = {"manifest_sha256": sha}
    assert run.data_check(tiny_export, anchor=anchor, trust_dir=None)["manifest_compared_with"] == ["anchor"]
    both = run.data_check(tiny_export, anchor=anchor, trust_dir=trust)
    assert both["manifest_compared_with"] == ["anchor", "trust outputs"]
    with pytest.raises(run.Refusal, match="differs from the anchor's"):
        run.data_check(tiny_export, anchor={"manifest_sha256": "3" * 64}, trust_dir=trust)
    with pytest.raises(run.Refusal, match="differs from the one the trust outputs recorded"):
        run.data_check(tiny_export, anchor=anchor, trust_dir=write_trust(tmp_path / "other", "4" * 64))


def test_data_check_refuses_trust_outputs_that_do_not_name_e2x_or_disagree(tiny_export: Path, tmp_path: Path) -> None:
    sha = manifest_sha(tiny_export)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(run.Refusal, match=f"no trust output names a manifest sha256 for {lock.TRUST_EXPORT_NAME}"):
        run.data_check(tiny_export, anchor=None, trust_dir=empty)
    only_h = write_trust(tmp_path / "only_h", sha, export="H")
    with pytest.raises(run.Refusal, match="no trust output names"):
        run.data_check(tiny_export, anchor=None, trust_dir=only_h)
    # brief 08: the export under test is E2Xr2, so the outputs of the trust run on E2Xr (the first repair) no longer
    # count, however well their sha256 matches
    assert lock.TRUST_EXPORT_NAME == "E2Xr2"
    only_first_repair = write_trust(tmp_path / "only_e2xr", sha, export="E2Xr")
    with pytest.raises(run.Refusal, match="no trust output names a manifest sha256 for E2Xr2"):
        run.data_check(tiny_export, anchor=None, trust_dir=only_first_repair)
    assert run.trust_manifest_sha(write_trust(tmp_path / "e2xr2", sha, export="E2Xr2")) == sha
    disagree = write_trust(tmp_path / "disagree", sha, name="T2.json")
    write_trust(disagree, "5" * 64, name="T3.json")
    with pytest.raises(run.Refusal, match="trust outputs disagree"):
        run.data_check(tiny_export, anchor=None, trust_dir=disagree)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "T2.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(run.Refusal, match="cannot be read"):
        run.data_check(tiny_export, anchor=None, trust_dir=broken)


def test_the_data_check_command_prints_the_banner_and_writes_the_record(
    tiny_export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trust = write_trust(tmp_path / "trust", manifest_sha(tiny_export))
    out = tmp_path / "out" / "data_check.json"
    code, stdout, stderr = invoke(
        capsys, ["data-check", "--data", tiny_export, "--trust", trust, "--out", out], tmp_path
    )
    assert code == 0 and stderr == ""
    banner, record = split_output(stdout)
    assert banner[0] == "horizon-v1, data-check"
    assert banner[1] == f"lock digest {lock.lock_digest()}"
    assert banner[2].startswith("git commit " + ENV["HORIZON_GIT_HEAD"])
    assert banner[3].startswith("numpy ") and ", pandas " in banner[3]
    assert json.loads(out.read_text(encoding="utf-8")) == record
    assert record["banner"]["command"] == "data-check" and record["banner"]["lock_digest"] == lock.lock_digest()
    assert record["manifest_sha256"] == manifest_sha(tiny_export)
    # A refusal is exit 2, a reason on stderr and nothing on stdout.
    (tiny_export / lock.funding_path("DOTUSDT")).unlink()
    code, stdout, stderr = invoke(capsys, ["data-check", "--data", tiny_export, "--trust", trust], tmp_path)
    assert (code, stdout) == (2, "")
    assert stderr == "refused: DOTUSDT: the study file funding/DOTUSDT/settlements.jsonl.gz is missing\n"


# ---------------------------------------------------------------------------
# count (CHECKS B.2)
# ---------------------------------------------------------------------------

TRIAL_KEYS = {
    "days_without_reading",
    "k_spells",
    "high_days",
    "high_run_lengths",
    "normal_run_lengths",
    "episodes",
    "position_changes",
    "rule_11_conditions_that_hold",
}
COIN_KEYS = {"first_forecast_day", "days_without_forecast", "forecasts_absent", "forecasts_above_100x_median", "refits"}
REFIT_KEYS = {"refit", "n_train_days", "condition_number", "beta", "s2"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def test_count_output_has_exactly_the_fields_of_checks_b2(count_run: CountRun) -> None:
    record = count_run.record
    assert set(record) == {"banner", "data_check", "judge_first", "n", "coins", "trial_M", "trial_F", "overlap"}
    assert set(record["banner"]) == {"command", "lock_digest", "git_commit", "git_how", "tree_clean", "numpy", "pandas"}
    assert set(record["data_check"]) == {"manifest_sha256", "dataset_hash"}
    assert set(record["coins"]) == set(COINS)
    for coin_record in record["coins"].values():
        assert set(coin_record) == COIN_KEYS
        assert coin_record["refits"], "a coin with a fit has refits"
        for refit in coin_record["refits"]:
            assert set(refit) == REFIT_KEYS
            assert len(refit["beta"]) == 4
    assert set(record["trial_M"]) == TRIAL_KEYS
    assert set(record["trial_F"]) == TRIAL_KEYS | {"w_exists_on_judge_first"}
    assert record["trial_F"]["w_exists_on_judge_first"] is True
    assert set(record["overlap"]) == {"both_high", "only_model", "only_flag", "neither"}
    assert json.loads(count_run.file_text) == record
    assert sorted(p.name for p in count_run.root.iterdir()) == ["count.json", "trust"]


def test_count_span_of_the_synthetic_export(count_run: CountRun) -> None:
    record = count_run.record
    assert record["judge_first"] == "2026-05-01"
    assert record["n"] == 60
    for coin_record in record["coins"].values():
        assert coin_record["first_forecast_day"] == "2025-05-01"
        assert coin_record["days_without_forecast"] == 0
        assert [r["refit"] for r in coin_record["refits"]] == list(range(len(coin_record["refits"])))
    assert sum(record["overlap"].values()) == record["n"]
    assert record["trial_M"]["high_days"] == sum(record["trial_M"]["high_run_lengths"])
    assert sorted(record["trial_M"]["high_run_lengths"]) == record["trial_M"]["high_run_lengths"]
    assert "e" in record["trial_M"]["rule_11_conditions_that_hold"]  # 60 judged days are under 1,400


def test_count_prints_no_date_other_than_judge_first_and_the_first_forecast_days(count_run: CountRun) -> None:
    record = count_run.record
    allowed = {record["judge_first"]} | {c["first_forecast_day"] for c in record["coins"].values()}
    found = set(DATE.findall(count_run.file_text)) | set(DATE.findall(count_run.stdout))
    assert found and found <= allowed


def test_count_prints_the_banner_and_the_record(count_run: CountRun) -> None:
    banner, record = split_output(count_run.stdout)
    assert banner[0] == "horizon-v1, count"
    assert banner[1] == f"lock digest {lock.lock_digest()}"
    assert record == count_run.record


def test_count_agrees_with_the_counts_the_anchor_takes(
    count_run: CountRun, study_data: tuple[run.StudyState, Any, Any]
) -> None:
    study, _, _ = study_data
    counts = run.counts_of(study)
    # The flag's own last day and N come with the counts, for the comparison with the anchor.
    assert counts.pop("F_span") == {"judge_first": "2026-05-01", "judge_last": "2026-06-29", "n": 60}
    assert counts == anchor_counts(count_run.record)


def test_counts_of_reads_the_last_judged_day_and_n_from_the_built_state_not_from_the_constant(
    study_data: tuple[run.StudyState, Any, Any],
) -> None:
    study, _, _ = study_data
    assert study.judge_last == lock.JUDGE_LAST
    shorter_m = {day: value for day, value in study.states_m.items() if day != lock.JUDGE_LAST}
    counts = run.counts_of(dataclasses.replace(study, states_m=shorter_m))
    assert (counts["judge_last"], counts["n"]) == ("2026-06-28", 59)
    assert counts["F_span"] == {"judge_first": "2026-05-01", "judge_last": "2026-06-29", "n": 60}
    shorter_f = {day: value for day, value in (study.states_f or {}).items() if day != lock.JUDGE_LAST}
    counts = run.counts_of(dataclasses.replace(study, states_f=shorter_f))
    assert (counts["judge_last"], counts["n"]) == ("2026-06-29", 60)
    assert counts["F_span"] == {"judge_first": "2026-05-01", "judge_last": "2026-06-28", "n": 59}
    with pytest.raises(run.Refusal, match="no judged day"):
        run.counts_of(dataclasses.replace(study, states_m={}))


def test_counts_of_reads_the_first_judged_day_from_the_built_state_and_not_from_the_study_field(
    study_data: tuple[run.StudyState, Any, Any],
) -> None:
    study, _, _ = study_data
    first = study.judge_first
    # The study field says one thing, the built state starts a day later: the state is what is counted.
    later_m = {day: value for day, value in study.states_m.items() if day != first}
    counts = run.counts_of(dataclasses.replace(study, states_m=later_m))
    assert (counts["judge_first"], counts["n"]) == ("2026-05-02", 59)
    later_f = {day: value for day, value in (study.states_f or {}).items() if day != first}
    counts = run.counts_of(dataclasses.replace(study, states_f=later_f))
    assert counts["judge_first"] == "2026-05-01"
    assert counts["F_span"] == {"judge_first": "2026-05-02", "judge_last": "2026-06-29", "n": 59}


def test_count_calls_nothing_of_stream_and_opens_no_settlements_file(
    count_run: CountRun, big_export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("count must not call this")

    for name, member in list(vars(stream).items()):
        if not name.startswith("_") and callable(member) and getattr(member, "__module__", "") == stream.__name__:
            monkeypatch.setattr(stream, name, refuse)
    monkeypatch.setattr(data_mod, "load_settlements", refuse)
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    out = tmp_path / "count.json"
    with contextlib.redirect_stdout(io.StringIO()):
        record = run.cmd_count(run.Context(root=tmp_path, env=ENV, git_here=tmp_path), big_export, out, count_run.trust)
    assert record == count_run.record


def test_count_refuses_on_the_unfrozen_text(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "count.json"
    argv = ["count", "--data", big_export, "--out", out, "--trust", count_run.trust]
    # Draft 17's text holds no `<TO BE FILLED`: the refusal is tested with the placeholder put back, and with the
    # constant unfilled (the autouse fixture).
    monkeypatch.setattr(lock, "__doc__", ORIGINAL_DOC + "\nDATA_SHA256 = <TO BE FILLED AFTER THE TRUST CHECKS PASS.")
    code, stdout, stderr = invoke(capsys, argv, tmp_path)
    assert (code, stdout) == (2, "") and not out.exists()
    assert "the lock text still holds the placeholder <TO BE FILLED" in stderr and "DATA_SHA256 is not filled" in stderr
    # The two placeholders of the signature do not stop it, the two of the frozen text and the two constants do.
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    monkeypatch.setattr(lock, "__doc__", FILLED_DOC + " <LIST EACH OUTPUT <SESSIONS AND THE OWNER")
    assert lock.frozen_text_problems() == []
    monkeypatch.setattr(lock, "P3C_SHA256", None)
    code, stdout, stderr = invoke(capsys, argv, tmp_path)
    assert code == 2 and "P3C_SHA256 is not filled" in stderr and stdout == ""


def _states_from_runs(runs: list[tuple[str, int]], first_day: int = 100) -> dict[int, int]:
    states: dict[int, int] = {}
    day = first_day
    for kind, length in runs:
        for _ in range(length):
            states[day] = 1 if kind == "H" else 0
            day += 1
    return states


def test_trial_summary_sorts_the_run_lengths_and_counts_the_rest() -> None:
    states = _states_from_runs([("N", 3), ("H", 5), ("N", 4), ("H", 2), ("N", 6), ("H", 7)])
    readings = {day: 0.5 for day in list(states)[:-2]}
    summary = run.trial_summary(states, readings)
    assert summary["high_run_lengths"] == [2, 5, 7]
    assert summary["normal_run_lengths"] == [3, 4, 6]
    assert summary["k_spells"] == 3 and summary["high_days"] == 14
    assert summary["position_changes"] == 5
    assert summary["episodes"] == 1
    assert summary["days_without_reading"] == 2
    assert summary["rule_11_conditions_that_hold"] == ["a", "c", "e"]


def test_trial_summary_counts_episodes_by_the_gap_of_normal_days() -> None:
    states = _states_from_runs([("H", 5), ("N", 29), ("H", 3), ("N", 30), ("H", 2)])
    summary = run.trial_summary(states, dict.fromkeys(states, 0.5))
    assert summary["episodes"] == 2
    assert summary["high_run_lengths"] == [2, 3, 5] and summary["normal_run_lengths"] == [29, 30]


def test_overlap_counts_on_a_hand_made_pair() -> None:
    states_m = dict(enumerate([1, 1, 0, 0, 1, 0]))
    states_f = dict(enumerate([1, 0, 1, 0, 1, 1]))
    assert run.overlap_counts(states_m, states_f) == {"both_high": 2, "only_model": 1, "only_flag": 2, "neither": 1}


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ((1400, 15, 0, 0, 300), []),
        ((1399, 15, 0, 0, 300), ["e"]),
        ((1400, 14, 0, 0, 300), ["a"]),
        ((1400, 15, 28, 0, 300), []),
        ((1400, 15, 29, 0, 300), ["b"]),
        ((1400, 15, 0, 28, 300), []),
        ((1400, 15, 0, 29, 300), ["c"]),
        ((1400, 15, 0, 0, 139), ["d"]),
        ((1400, 15, 0, 0, 140), []),
        ((1400, 15, 0, 0, 840), []),
        ((1400, 15, 0, 0, 841), ["d"]),
        ((100, 3, 5, 5, 5), ["a", "b", "c", "d", "e"]),
    ],
)
def test_rule_11_conditions_on_hand_made_counts(counts: tuple[int, int, int, int, int], expected: list[str]) -> None:
    assert run.rule_11_letters(*counts) == expected


def test_position_changes_counts_the_changes_of_state() -> None:
    assert run.position_changes(dict(enumerate([0, 0, 1, 1, 0, 1]))) == 3
    assert run.position_changes({5: 1}) == 0


def _flat_rv(n_days: int = 650, seed: int = 1) -> dict[int, float]:
    rng = np.random.default_rng([TEST_SEED, 900, seed])
    return {day: float(v) for day, v in enumerate(np.exp(rng.normal(-8.0, 0.3, n_days)))}


def _rv_with_a_long_gap() -> dict[int, float]:
    rv = _flat_rv(300)
    rv.update({day + 1100: value for day, value in _flat_rv(400, seed=2).items()})
    return rv


def test_refit_gaps_counts_the_missing_month_starts() -> None:
    def month_start(year: int, month: int) -> int:
        return (dt.date(year, month, 1) - dt.date(1970, 1, 1)).days

    consecutive = [month_start(2025, m) for m in (5, 6, 7, 8)]
    assert run.refit_gaps(consecutive) == 0
    assert run.refit_gaps([month_start(2025, 5), month_start(2025, 8)]) == 2
    assert run.refit_gaps([month_start(2025, 12), month_start(2026, 1)]) == 0
    assert run.refit_gaps([]) == 0 and run.refit_gaps([month_start(2025, 5)]) == 0
    with pytest.raises(run.RefitGap):
        run.refit_gaps([month_start(2025, 5) + 3, month_start(2025, 6)])
    with pytest.raises(run.RefitGap):
        run.refit_gaps([month_start(2025, 6), month_start(2025, 5)])


def test_the_hand_made_gap_series_really_has_missing_refits() -> None:
    _, diagnostics = state.coin_forecasts_with_diagnostics(_rv_with_a_long_gap())
    assert run.refit_gaps([refit.refit_day for refit in diagnostics.refits]) > 0
    _, clean = state.coin_forecasts_with_diagnostics(_flat_rv())
    assert run.refit_gaps([refit.refit_day for refit in clean.refits]) == 0


def test_count_stops_on_a_refit_gap_before_it_prints_or_writes_anything(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    monkeypatch.setattr(run, "read_coin_rv", lambda data_dir, coin, bars_sink=None: _rv_with_a_long_gap())
    out = tmp_path / "count.json"
    code, stdout, stderr = invoke(
        capsys, ["count", "--data", big_export, "--out", out, "--trust", count_run.trust], tmp_path
    )
    assert (code, stdout) == (2, "") and not out.exists()
    assert re.fullmatch(r"refused: refit gap: BTCUSDT: \d+ refit instants are missing\n", stderr), stderr


def test_count_passes_on_a_series_without_a_gap(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    monkeypatch.setattr(
        run, "read_coin_rv", lambda data_dir, coin, bars_sink=None: _flat_rv(seed=COINS.index(coin) + 10)
    )
    out = tmp_path / "count.json"
    code, stdout, stderr = invoke(
        capsys, ["count", "--data", big_export, "--out", out, "--trust", count_run.trust], tmp_path
    )
    assert (code, stderr) == (0, "")
    assert json.loads(out.read_text(encoding="utf-8"))["coins"]["BTCUSDT"]["refits"]


# ---------------------------------------------------------------------------
# coverage (CHECKS B.3)
# ---------------------------------------------------------------------------


def _drop_bar(bars: data_mod.Bars, t_ms: int) -> data_mod.Bars:
    keep = bars.t != t_ms
    return data_mod.Bars(t=bars.t[keep], o=bars.o[keep], h=bars.h[keep], l=bars.l[keep], c=bars.c[keep], v=bars.v[keep])


def _zero_volume(bars: data_mod.Bars, t_ms: int) -> data_mod.Bars:
    volume = bars.v.copy()
    volume[bars.t == t_ms] = 0.0
    return data_mod.Bars(t=bars.t, o=bars.o, h=bars.h, l=bars.l, c=bars.c, v=volume)


def _mark_time(day: dt.date) -> int:
    return stream.mark_ms(_day_number(day))


def _numbers_in(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers_in(v)]
    if isinstance(value, list):
        return [n for v in value for n in _numbers_in(v)]
    return [value] if isinstance(value, (int, float)) and not isinstance(value, bool) else []


def _coverage(
    big_export: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, trust: Path
) -> tuple[dict[str, Any], str]:
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    out = tmp_path / "coverage.json"
    code, stdout, stderr = invoke(capsys, ["coverage", "--data", big_export, "--out", out, "--trust", trust], tmp_path)
    assert (code, stderr) == (0, ""), stderr
    banner, record = split_output(stdout)
    assert banner[0] == "horizon-v1, coverage"
    assert json.loads(out.read_text(encoding="utf-8")) == record
    return record, stdout


def test_coverage_on_a_complete_export_prints_no_bar_value(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record, stdout = _coverage(big_export, tmp_path, capsys, monkeypatch, count_run.trust)
    assert record["n_judged_days"] == 60 and record["void_days"] == 0 and record["rule_11_b_holds"] is False
    assert record["invalid_marks_per_coin"] == dict.fromkeys(COINS, 0)
    assert set(record) == {
        "banner",
        "data_check",
        "n_judged_days",
        "void_days",
        "invalid_marks_per_coin",
        "rule_11_b_holds",
    }
    assert not [n for n in _numbers_in(record) if isinstance(n, float)]
    bars = data_mod.load_bars(big_export / lock.perp_path("BTCUSDT", "5m"))
    index = int(np.searchsorted(bars.t, _mark_time(dt.date(2026, 5, 11))))
    for value in (bars.o[index], bars.c[index], bars.h[index], bars.v[index]):
        assert repr(float(value)) not in stdout


def test_coverage_counts_a_missing_and_a_zero_volume_mark_bar_per_coin(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mark = _mark_time(dt.date(2026, 5, 11))
    monkeypatch.setitem(BARS_OVERRIDE, "BTCUSDT", lambda bars: _drop_bar(bars, mark))
    monkeypatch.setitem(BARS_OVERRIDE, "ETHUSDT", lambda bars: _zero_volume(bars, mark))
    record, _ = _coverage(big_export, tmp_path, capsys, monkeypatch, count_run.trust)
    expected = dict.fromkeys(COINS, 0) | {"BTCUSDT": 1, "ETHUSDT": 1}
    assert record["invalid_marks_per_coin"] == expected
    # Two invalid coins leave eight valid ones: no void day.
    assert record["void_days"] == 0 and record["rule_11_b_holds"] is False


def test_coverage_finds_void_days_and_rule_11_b(
    big_export: Path,
    count_run: CountRun,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mark = _mark_time(dt.date(2026, 5, 11))
    monkeypatch.setitem(BARS_OVERRIDE, "BTCUSDT", lambda bars: _drop_bar(bars, mark))
    monkeypatch.setitem(BARS_OVERRIDE, "ETHUSDT", lambda bars: _zero_volume(bars, mark))
    monkeypatch.setitem(BARS_OVERRIDE, "BNBUSDT", lambda bars: _drop_bar(bars, mark))
    record, _ = _coverage(big_export, tmp_path, capsys, monkeypatch, count_run.trust)
    # Three invalid coins at the mark of day D leave seven valid coin returns on D - 1 and on D: two void days of 60.
    assert record["void_days"] == 2
    assert record["invalid_marks_per_coin"]["BNBUSDT"] == 1
    assert record["rule_11_b_holds"] is True  # 2 / 60 is over 2%


# ---------------------------------------------------------------------------
# register-check
# ---------------------------------------------------------------------------


def _ready_root(tmp_path: Path, tiny: Path, monkeypatch: pytest.MonkeyPatch, **edits: Any) -> tuple[Path, str, str]:
    """A root with an anchor that agrees with the tiny export and the real package, and the lock filled."""
    manifest = read_manifest(tiny)
    sha = manifest_sha(tiny)
    register_lock(monkeypatch, manifest["datasetHash"])
    write_anchor(tmp_path, manifest=sha, data_sha=manifest["datasetHash"], counts=FAKE_COUNTS, **edits)
    return tmp_path, sha, manifest["datasetHash"]


def test_register_check_ok_path(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    code, stdout, stderr = invoke(capsys, ["register-check"], root)
    assert (code, stderr) == (0, "")
    assert stdout.splitlines()[0] == "horizon-v1, register-check" and stdout.rstrip().endswith("REGISTERED: ok")
    code, stdout, stderr = invoke(capsys, ["register-check", "--data", tiny_export], root)
    assert (code, stderr) == (0, "") and stdout.rstrip().endswith("REGISTERED: ok")
    trust = write_trust(tmp_path / "trust", sha)
    code, stdout, stderr = invoke(capsys, ["register-check", "--trust", trust], root)
    assert (code, stderr) == (0, "") and stdout.rstrip().endswith("REGISTERED: ok")


def _only_refusal(
    capsys: pytest.CaptureFixture[str], root: Path, argv: list[Any] | None = None, **kwargs: Any
) -> list[str]:
    code, stdout, stderr = invoke(capsys, argv or ["register-check"], root, **kwargs)
    assert code == 2 and stdout == ""
    lines = stderr.splitlines()
    assert lines and all(line.startswith("refused: ") for line in lines)
    return [line.removeprefix("refused: ") for line in lines]


def test_register_check_refuses_every_placeholder_left_in_the_text(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    for pattern in lock.PLACEHOLDER_PATTERNS:
        monkeypatch.setattr(lock, "__doc__", FILLED_DOC + f"\n{pattern} left open>")
        assert _only_refusal(capsys, root) == [f"the lock text still holds the placeholder {pattern}"]
    # Draft 18 filled the two signature placeholders of rule 2, the real text holds none and the ready root registers.
    monkeypatch.setattr(lock, "__doc__", ORIGINAL_DOC)
    code, stdout, stderr = invoke(capsys, ["register-check"], root)
    assert (code, stderr) == (0, "") and stdout.rstrip().endswith("REGISTERED: ok")


def test_register_check_refuses_an_unfilled_data_sha256(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    monkeypatch.setattr(lock, "DATA_SHA256", None)
    assert _only_refusal(capsys, root) == ["DATA_SHA256 is not filled"]


@pytest.mark.parametrize("value", [None, "a" * 64, lock.P3C_PREFIX + "0" * 20])
def test_register_check_refuses_an_unfilled_p3c_sha256(
    tmp_path: Path,
    tiny_export: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    monkeypatch.setattr(lock, "P3C_SHA256", value)
    assert _only_refusal(capsys, root) == lock.p3c_problems(value)


def test_register_check_refuses_an_absent_anchor(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    (root / lock.ANCHOR_PATH).unlink()
    assert _only_refusal(capsys, root) == [f"the registration anchor is absent: {lock.ANCHOR_PATH}"]


def test_register_check_refuses_a_wrong_digest_and_a_missing_signature(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch, digest="e" * 64)
    problems = _only_refusal(capsys, root)
    assert len(problems) == 1 and "differs from the digest the owner signed" in problems[0]

    def unsigned(anchor: dict[str, Any]) -> None:
        del anchor["signature"]

    write_anchor(
        root,
        manifest=manifest_sha(tiny_export),
        data_sha=read_manifest(tiny_export)["datasetHash"],
        counts=FAKE_COUNTS,
        edit=unsigned,
    )
    problems = _only_refusal(capsys, root)
    assert any("the owner's signature is missing" in p for p in problems)


def test_register_check_accepts_a_signed_amendment_digest(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = lock.lock_digest()

    def amend(anchor: dict[str, Any]) -> None:
        anchor["amendments"] = [
            {
                "digest": real,
                "date": "2026-12-12",
                "reason": "defect",
                "signature": {"date": "2026-12-12", "digest": real},
            }
        ]

    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch, digest="e" * 64, edit=amend)
    code, stdout, stderr = invoke(capsys, ["register-check"], root)
    assert (code, stderr) == (0, "") and stdout.rstrip().endswith("REGISTERED: ok")


def test_register_check_refuses_a_changed_frozen_file_unless_the_text_lists_it(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    old = lock.DRY_RUN_PACKAGE_SHA256["data.py"]
    new = lock.package_sha256()["data.py"]
    monkeypatch.setattr(lock, "DRY_RUN_PACKAGE_SHA256", {**lock.DRY_RUN_PACKAGE_SHA256, "data.py": "0" * 64})
    problems = _only_refusal(capsys, root)
    assert len(problems) == 1 and problems[0].startswith("frozen file data.py differs from the dry run")
    listing = FILLED_DOC.replace(
        "register-check compares them.", f"register-check compares them.\ndata.py {'0' * 64} {new} rule 4a", 1
    )
    monkeypatch.setattr(lock, "__doc__", listing)
    code, stdout, stderr = invoke(capsys, ["register-check"], root)
    assert (code, stderr) == (0, "") and stdout.rstrip().endswith("REGISTERED: ok")
    assert old == new  # the real file is the dry run's file


def test_register_check_refuses_a_dirty_tree(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    assert _only_refusal(capsys, root, env={"HORIZON_GIT_HEAD": "cafe", "HORIZON_TREE_CLEAN": "0"}) == [
        "HORIZON_TREE_CLEAN is not 1"
    ]
    assert _only_refusal(capsys, root, env={}) == [
        "the git commit is unknown: there is no .git and HORIZON_GIT_HEAD is not set"
    ]
    (root / ".git").mkdir()

    def dirty(cmd: list[str]) -> Any:
        return types.SimpleNamespace(returncode=0, stdout="cafe\n" if "rev-parse" in cmd else "?? horizon/v1/new.py\n")

    assert _only_refusal(capsys, root, git_runner=dirty) == ["the working tree under horizon/v1 is not clean"]

    def clean(cmd: list[str]) -> Any:
        return types.SimpleNamespace(returncode=0, stdout="cafe\n" if "rev-parse" in cmd else "")

    code, stdout, stderr = invoke(capsys, ["register-check"], root, git_runner=clean)
    assert (code, stderr) == (0, "")
    assert "git commit cafe (git)" in stdout


def test_register_check_with_data_runs_the_data_check(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    (tiny_export / lock.perp_path("AVAXUSDT", "5m")).unlink()
    problems = _only_refusal(capsys, root, ["register-check", "--data", tiny_export])
    assert problems == ["AVAXUSDT: the study file perp/AVAXUSDT/5m.jsonl.gz is missing"]


def test_register_check_compares_the_anchor_manifest_with_the_data_and_the_trust_outputs(
    tmp_path: Path, tiny_export: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha, _ = _ready_root(tmp_path, tiny_export, monkeypatch)
    wrong = write_trust(tmp_path / "wrong_trust", "6" * 64)
    assert _only_refusal(capsys, root, ["register-check", "--trust", wrong]) == [
        "the anchor's manifest_sha256 differs from the one the trust outputs recorded"
    ]
    assert _only_refusal(capsys, root, ["register-check", "--data", tiny_export, "--trust", wrong]) == [
        "the sha256 of manifest.json differs from the one the trust outputs recorded"
    ]
    write_anchor(root, manifest="7" * 64, data_sha=read_manifest(tiny_export)["datasetHash"], counts=FAKE_COUNTS)
    assert _only_refusal(capsys, root, ["register-check", "--data", tiny_export]) == [
        "the sha256 of manifest.json differs from the anchor's"
    ]
    assert sha != "7" * 64


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


@pytest.fixture
def registered_root(
    tmp_path: Path, big_export: Path, count_run: CountRun, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """A root with the anchor the count would give, the lock filled, and the big export."""
    manifest = read_manifest(big_export)
    register_lock(monkeypatch, manifest["datasetHash"])
    write_anchor(
        tmp_path, manifest=count_run.manifest, data_sha=manifest["datasetHash"], counts=anchor_counts(count_run.record)
    )
    return tmp_path, big_export


def _run(capsys: pytest.CaptureFixture[str], root: Path, export: Path) -> tuple[int, str, str]:
    return invoke(capsys, ["run", "--data", export], root)


def _events(root: Path) -> list[str]:
    path = root / lock.ATTEMPTS_PATH
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]


def test_run_refuses_an_unfilled_placeholder(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, export = registered_root
    monkeypatch.setattr(lock, "__doc__", FILLED_DOC + "\nDATA_SHA256 = <TO BE FILLED AFTER THE TRUST CHECKS PASS.")
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "the lock text still holds the placeholder <TO BE FILLED" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


def test_run_refuses_an_absent_anchor(registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    root, export = registered_root
    (root / lock.ANCHOR_PATH).unlink()
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "the registration anchor is absent" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


def test_run_refuses_a_wrong_digest(
    registered_root: tuple[Path, Path], count_run: CountRun, big_export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, export = registered_root
    write_anchor(
        root,
        manifest=count_run.manifest,
        data_sha=read_manifest(big_export)["datasetHash"],
        counts=anchor_counts(count_run.record),
        digest="e" * 64,
    )
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "differs from the digest the owner signed" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


def test_run_stops_when_the_counts_differ_from_the_anchor(
    registered_root: tuple[Path, Path], count_run: CountRun, big_export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, export = registered_root
    counts = anchor_counts(count_run.record)
    counts["M"]["k_spells"] += 1
    counts["F"]["high_days"] += 1
    write_anchor(root, manifest=count_run.manifest, data_sha=read_manifest(big_export)["datasetHash"], counts=counts)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "")
    assert stderr == "refused: the counts differ from the anchor in: M.k_spells, F.high_days (no return was computed)\n"
    assert not (root / lock.RESULT_PATH).exists()
    lines = [json.loads(line) for line in (root / lock.ATTEMPTS_PATH).read_text(encoding="utf-8").splitlines()]
    assert [line["event"] for line in lines] == ["started", "stopped: counts differ"]
    assert lines[1]["fields"] == ["M.k_spells", "F.high_days"]
    assert all(set(line) >= {"time", "commit", "digest", "event"} for line in lines)
    assert lines[0]["commit"] == ENV["HORIZON_GIT_HEAD"] and lines[0]["digest"] == lock.lock_digest()


def test_run_stops_on_judge_first_n_and_a_trial_without_a_flag(
    registered_root: tuple[Path, Path], count_run: CountRun, big_export: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, export = registered_root
    counts = anchor_counts(count_run.record)
    counts["judge_first"] = "2026-05-02"
    counts["n"] = 59
    write_anchor(root, manifest=count_run.manifest, data_sha=read_manifest(big_export)["datasetHash"], counts=counts)
    code, _, stderr = _run(capsys, root, export)
    # The flag's own series (first day 2026-05-01, N 60) is compared with the anchor's as well, so it is named too.
    assert code == 2 and "in: judge_first, n, F.judge_first, F.n (no return was computed)" in stderr
    assert not (root / lock.RESULT_PATH).exists()


def test_run_refuses_a_second_real_run(registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    root, export = registered_root
    result = root / lock.RESULT_PATH
    result.parent.mkdir(parents=True, exist_ok=True)
    result.write_text("the first result\n", encoding="utf-8")
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "a second real run is refused" in stderr
    assert result.read_text(encoding="utf-8") == "the first result\n"
    assert not (root / lock.ATTEMPTS_PATH).exists()


def test_run_writes_the_result_once_with_every_field(
    registered_root: tuple[Path, Path],
    count_run: CountRun,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    reported_calls: list[tuple[str, bool, int, int]] = []
    original_reported = judge.reported

    def watching(*args: Any, **kwargs: Any) -> judge.ReportedMetrics:
        reported_calls.append((kwargs["trial"], kwargs["circular_required"], kwargs["draws"], kwargs["circular_draws"]))
        return original_reported(*args, **kwargs)

    monkeypatch.setattr(judge, "reported", watching)
    seen_before_write: list[tuple[str, bool]] = []
    original_writer = run.write_json_exclusive

    def watching_writer(path: Path, obj: Any) -> None:
        seen_before_write.append((capsys.readouterr().out, path.exists()))
        original_writer(path, obj)

    monkeypatch.setattr(run, "write_json_exclusive", watching_writer)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stderr) == (0, ""), stderr
    # The plain rule of rule 10 reaches the frozen function for both trials, and the draws are the test override.
    assert reported_calls == [("M", False, SMALL_DRAWS, SMALL_CIRCULAR), ("F", False, SMALL_DRAWS, SMALL_CIRCULAR)]
    # Before the one write of the result, stdout held the banner and nothing else, and the file did not exist.
    assert len(seen_before_write) == 1
    before, existed = seen_before_write[0]
    assert existed is False
    assert before.splitlines()[0] == "horizon-v1, run" and "{" not in before and len(before.splitlines()) == 4
    result = json.loads((root / lock.RESULT_PATH).read_text(encoding="utf-8"))
    assert json.loads(stdout[stdout.index("{\n") :]) == result
    assert set(result) == {
        "banner",
        "ledger_ids",
        "lock_digest",
        "git",
        "versions",
        "data_sha256",
        "manifest_sha256",
        "anchor_sha256",
        "judge_first",
        "judge_last",
        "n",
        "draws",
        "circular_draws",
        "circular_required",
        "attempts",
        "trials",
        "side_by_side",
    }
    assert result["ledger_ids"] == {"M": "horizon-v1", "F": "horizon-v1-flag"}
    assert result["lock_digest"] == lock.lock_digest() and result["git"]["head"] == ENV["HORIZON_GIT_HEAD"]
    assert (
        result["data_sha256"] == read_manifest(export)["datasetHash"]
        and result["manifest_sha256"] == count_run.manifest
    )
    assert result["anchor_sha256"] == lock.anchor_sha256(root / lock.ANCHOR_PATH)
    assert (result["judge_first"], result["judge_last"], result["n"]) == (
        count_run.record["judge_first"],
        "2026-06-29",
        60,
    )
    assert result["circular_required"] == {"M": False, "F": False}
    assert [a["event"] for a in result["attempts"]] == ["started"]
    fields = {field.name for field in dataclasses.fields(judge.ReportedMetrics)}
    for trial, ledger_id in (("M", "horizon-v1"), ("F", "horizon-v1-flag")):
        record = result["trials"][trial]
        assert record["ledger_id"] == ledger_id
        assert record["verdict"] in {"PASS", "FAIL", "CANNOT_BE_DECIDED"}
        assert set(record["reported"]) == fields and record["reported"]["trial"] == trial
        assert record["n"] == 60 and record["k"] == record["reported"]["k_spells"]
        assert record["reported"]["verdict"]["status"] == record["verdict"]
        assert "e" in record["rule_11_conditions_that_hold"]
        for view in (
            "p",
            "opposite_tail_p",
            "mean_log_wealth_p",
            "max_drawdown_p",
            "calmar_p",
            "circular_shift_p",
            "s_annual",
        ):
            assert view in record["reported"]
    assert set(result["side_by_side"]) == {
        "both_high",
        "only_model",
        "only_flag",
        "neither",
        "s_model",
        "s_flag",
        "s_difference",
        "s_annual_difference",
    }
    # The counts the run built equal the anchor's, so a second run of the same text is refused only by the result.
    assert result["side_by_side"]["both_high"]["n_days"] == count_run.record["overlap"]["both_high"]
    code, stdout, stderr = _run(capsys, root, export)
    assert code == 2 and "a second real run is refused" in stderr and stdout == ""


def test_trial_m_does_not_depend_on_trial_f(
    study_data: tuple[run.StudyState, dict[str, data_mod.Bars], dict[str, data_mod.Settlements]],
) -> None:
    study, bars, settlements = study_data
    base = run.compute_trials(study, bars, settlements, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    days = sorted(study.states_f or {})
    other_states = {day: 1 if i % 4 == 0 else 0 for i, day in enumerate(days)}
    other_readings = {day: 0.9 if other_states[day] else 0.1 for day in days}
    other = run.compute_trials(
        dataclasses.replace(study, states_f=other_states, readings_f=other_readings),
        bars,
        settlements,
        draws=SMALL_DRAWS,
        circular_draws=SMALL_CIRCULAR,
    )
    assert json.dumps(base["M"], sort_keys=True) == json.dumps(other["M"], sort_keys=True)
    assert json.dumps(base["F"], sort_keys=True) != json.dumps(other["F"], sort_keys=True)
    # Trial M equals a one-trial run on its own generator, created once.
    direct = judge.reported(
        bars,
        settlements,
        study.states_m,
        study.readings_m,
        np.random.default_rng(null.SEED),
        rv_by_coin=study.rv,
        forecasts_by_coin=study.forecasts,
        draws=SMALL_DRAWS,
        circular_draws=SMALL_CIRCULAR,
        trial=judge.TRIAL_M,
        circular_required=False,
    )
    assert base["M"]["reported"] == run.jsonable(direct)


def test_an_exception_in_trial_f_leaves_no_result_logs_an_error_and_prints_no_statistic(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, export = registered_root
    original_reported = judge.reported

    def failing(*args: Any, **kwargs: Any) -> judge.ReportedMetrics:
        if kwargs["trial"] == judge.TRIAL_F:
            raise RuntimeError("injected, carries the number 0.123456")
        return original_reported(*args, **kwargs)

    monkeypatch.setattr(judge, "reported", failing)
    code, stdout, stderr = _run(capsys, root, export)
    assert code == 2 and stderr == "error: RuntimeError\n"
    assert not (root / lock.RESULT_PATH).exists()
    assert _events(root) == ["started", "error: RuntimeError"]
    assert "0.123456" not in (root / lock.ATTEMPTS_PATH).read_text(encoding="utf-8")
    # stdout holds the banner and nothing else: no statistic.
    assert stdout.splitlines()[0] == "horizon-v1, run" and "{" not in stdout and len(stdout.splitlines()) == 4
    # Rule 8: a rerun under the same digest is refused, both lines stay and nothing is written.
    monkeypatch.setattr(judge, "reported", original_reported)
    attempts_before = (root / lock.ATTEMPTS_PATH).read_bytes()
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "")
    assert stderr == "refused: an error attempt under this digest needs a signed amendment first\n"
    assert (root / lock.ATTEMPTS_PATH).read_bytes() == attempts_before
    assert _events(root) == ["started", "error: RuntimeError"]
    assert not (root / lock.RESULT_PATH).exists()


def test_a_rerun_under_another_digest_proceeds_and_lists_all_attempts(
    registered_root: tuple[Path, Path],
    count_run: CountRun,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    original_reported = judge.reported

    def failing(*args: Any, **kwargs: Any) -> judge.ReportedMetrics:
        if kwargs["trial"] == judge.TRIAL_F:
            raise RuntimeError("injected")
        return original_reported(*args, **kwargs)

    monkeypatch.setattr(judge, "reported", failing)
    code, _, stderr = _run(capsys, root, export)
    assert code == 2 and stderr == "error: RuntimeError\n"
    monkeypatch.setattr(judge, "reported", original_reported)
    first_digest = lock.lock_digest()
    amended = "d" * 64

    def amend(anchor: dict[str, Any]) -> None:
        anchor["amendments"] = [
            {
                "digest": amended,
                "date": "2026-12-12",
                "reason": "the defect of trial F",
                "signature": {"date": "2026-12-12", "digest": amended},
            }
        ]

    write_anchor(
        root,
        manifest=count_run.manifest,
        data_sha=read_manifest(export)["datasetHash"],
        counts=anchor_counts(count_run.record),
        digest=first_digest,
        edit=amend,
    )
    monkeypatch.setattr(lock, "lock_digest", lambda directory=None: amended)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stderr) == (0, ""), stderr
    result = json.loads((root / lock.RESULT_PATH).read_text(encoding="utf-8"))
    assert [a["event"] for a in result["attempts"]] == ["started", "error: RuntimeError", "started"]
    assert [a["digest"] for a in result["attempts"]] == [first_digest, first_digest, amended]
    assert result["lock_digest"] == amended
    assert _events(root) == ["started", "error: RuntimeError", "started"]


def test_only_an_error_attempt_bars_a_rerun_under_the_same_digest(
    registered_root: tuple[Path, Path], count_run: CountRun, capsys: pytest.CaptureFixture[str]
) -> None:
    root, export = registered_root
    # A run that stopped on its counts is not an error attempt: the same digest may run again.
    counts = anchor_counts(count_run.record)
    counts["M"]["k_spells"] += 1
    path = write_anchor(root, manifest=count_run.manifest, data_sha=read_manifest(export)["datasetHash"], counts=counts)
    assert _run(capsys, root, export)[0] == 2
    assert _events(root) == ["started", "stopped: counts differ"]
    write_anchor(
        root,
        manifest=count_run.manifest,
        data_sha=read_manifest(export)["datasetHash"],
        counts=anchor_counts(count_run.record),
    )
    assert path.is_file()
    code, _, stderr = _run(capsys, root, export)
    assert (code, stderr) == (0, ""), stderr
    assert _events(root) == ["started", "stopped: counts differ", "started"]


def test_run_stops_on_a_refit_gap_without_a_result_or_a_statistic(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, export = registered_root
    monkeypatch.setattr(run, "read_coin_rv", lambda data_dir, coin, bars_sink=None: _rv_with_a_long_gap())
    code, stdout, stderr = _run(capsys, root, export)
    assert code == 2 and stdout == ""
    assert re.fullmatch(r"refused: refit gap: BTCUSDT: \d+ refit instants are missing\n", stderr), stderr
    assert not (root / lock.RESULT_PATH).exists()
    assert _events(root) == ["started", "error: RefitGap"]


# ---------------------------------------------------------------------------
# After the "started" line: the last day from the built state, the exclusive write, the logged refusals
# ---------------------------------------------------------------------------


def _attempt_lines(root: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (root / lock.ATTEMPTS_PATH).read_text(encoding="utf-8").splitlines()]


def test_run_stops_when_the_built_state_ends_on_another_day_than_the_constant(
    registered_root: tuple[Path, Path],
    study_data: tuple[run.StudyState, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    study, _, _ = study_data
    assert study.judge_last == lock.JUDGE_LAST
    shorter = {day: value for day, value in study.states_m.items() if day != lock.JUDGE_LAST}
    # The state's last day differs from lock.JUDGE_LAST: the builder's output is patched.
    monkeypatch.setattr(
        run, "build_study_state", lambda data_dir, bars_sink=None: dataclasses.replace(study, states_m=shorter)
    )
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "")
    assert stderr.startswith("refused: the counts differ from the anchor in: judge_last, n")
    assert not (root / lock.RESULT_PATH).exists()
    lines = _attempt_lines(root)
    assert [line["event"] for line in lines] == ["started", "stopped: counts differ"]
    assert lines[1]["fields"][:2] == ["judge_last", "n"]


def test_the_result_file_created_between_the_check_and_the_write_is_never_overwritten(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, export = registered_root
    result_path = root / lock.RESULT_PATH
    original = run.compute_trials

    def racing(*args: Any, **kwargs: Any) -> dict[str, Any]:
        trials = original(*args, **kwargs)
        # Another run finishes here: after this run's exists check, before its write.
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_bytes(b"the other run\n")
        return trials

    monkeypatch.setattr(run, "compute_trials", racing)
    code, stdout, stderr = _run(capsys, root, export)
    assert code == 2 and stderr == "refused: the result file exists: a second real run is refused\n"
    assert "{" not in stdout  # the banner only: the result was never printed
    assert result_path.read_bytes() == b"the other run\n"
    assert _events(root) == ["started", "stopped: result exists"]
    assert sorted(p.name for p in result_path.parent.iterdir()) == [
        "horizon_v1_attempts.jsonl",
        "horizon_v1_registration.json",
        "horizon_v1_result.json",
    ]


def test_a_refusal_after_the_started_line_is_logged_with_its_one_line_reason(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, export = registered_root

    def no_first_day(*args: Any, **kwargs: Any) -> int:
        raise ValueError("no day has all ten coin ranks")

    monkeypatch.setattr(state, "judge_first", no_first_day)
    code, stdout, stderr = _run(capsys, root, export)
    reason = "JUDGE_FIRST cannot be found: no day has all ten coin ranks"
    assert (code, stdout, stderr) == (2, "", f"refused: {reason}\n")
    assert _events(root) == ["started", f"stopped: {reason}"]
    assert not (root / lock.RESULT_PATH).exists()
    # JUDGE_FIRST after JUDGE_LAST is another refusal at the same place: it is logged the same way, once.
    monkeypatch.setattr(state, "judge_first", lambda *args, **kwargs: lock.JUDGE_LAST + 5)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout, stderr) == (2, "", "refused: JUDGE_FIRST is after JUDGE_LAST\n")
    assert _events(root) == ["started", f"stopped: {reason}", "started", "stopped: JUDGE_FIRST is after JUDGE_LAST"]


# ---------------------------------------------------------------------------
# Rule 11: trial F struck, the lock registered with trial M alone and one ledger line
# ---------------------------------------------------------------------------


def test_compute_trials_with_trial_f_struck_runs_trial_m_alone_and_leaves_trial_m_bit_identical(
    study_data: tuple[run.StudyState, dict[str, data_mod.Bars], dict[str, data_mod.Settlements]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    study, bars, settlements = study_data
    both = run.compute_trials(study, bars, settlements, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    assert set(both) == {"M", "F", "side_by_side"}
    trials_seen: list[str] = []
    original_reported = judge.reported

    def watching(*args: Any, **kwargs: Any) -> judge.ReportedMetrics:
        trials_seen.append(kwargs["trial"])
        return original_reported(*args, **kwargs)

    monkeypatch.setattr(judge, "reported", watching)
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    # Without a flag reading nothing is refused when F is struck.
    struck_study = dataclasses.replace(study, states_f=None)
    struck = run.compute_trials(struck_study, bars, settlements, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    assert set(struck) == {"M", "side_by_side"} and struck["side_by_side"] == "trial F struck"
    assert trials_seen == [judge.TRIAL_M]
    assert json.dumps(struck["M"], sort_keys=True) == json.dumps(both["M"], sort_keys=True)
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M", "F"))
    with pytest.raises(run.Refusal, match="trial F has no flag reading"):
        run.compute_trials(struck_study, bars, settlements, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)


def test_count_with_trial_f_struck_still_prints_the_counts_of_trial_f(
    count_run: CountRun, big_export: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The strike is decided from the count, so the count shows trial F whatever REGISTERED_TRIALS holds.
    register_lock(monkeypatch, read_manifest(big_export)["datasetHash"])
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    out = tmp_path / "count.json"
    with contextlib.redirect_stdout(io.StringIO()):
        record = run.cmd_count(run.Context(root=tmp_path, env=ENV, git_here=tmp_path), big_export, out, count_run.trust)
    assert record == count_run.record
    assert set(record["trial_F"]) == TRIAL_KEYS | {"w_exists_on_judge_first"} and record["overlap"] is not None


def test_run_with_trial_f_struck_writes_trial_m_alone_with_one_ledger_id(
    registered_root: tuple[Path, Path],
    count_run: CountRun,
    study_data: tuple[run.StudyState, dict[str, data_mod.Bars], dict[str, data_mod.Settlements]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    study, bars, settlements = study_data
    full = run.compute_trials(study, bars, settlements, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    # The anchor of a lock registered with trial M alone: one ledger id, and a count of F that nobody compares.
    counts = anchor_counts(count_run.record)
    counts["F"]["k_spells"] += 1

    def one_line(anchor: dict[str, Any]) -> None:
        anchor["ledger_ids"] = {"M": lock.LEDGER_ID}

    write_anchor(
        root,
        manifest=count_run.manifest,
        data_sha=read_manifest(export)["datasetHash"],
        counts=counts,
        edit=one_line,
    )
    reported_trials: list[str] = []
    original_reported = judge.reported

    def watching(*args: Any, **kwargs: Any) -> judge.ReportedMetrics:
        reported_trials.append(kwargs["trial"])
        return original_reported(*args, **kwargs)

    monkeypatch.setattr(judge, "reported", watching)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stderr) == (0, ""), stderr
    assert reported_trials == ["M"]
    result = json.loads((root / lock.RESULT_PATH).read_text(encoding="utf-8"))
    assert result["ledger_ids"] == {"M": "horizon-v1"}
    assert set(result["trials"]) == {"M"} and result["circular_required"] == {"M": False}
    assert result["side_by_side"] == "trial F struck"
    assert "F" not in result["trials"] and "horizon-v1-flag" not in json.dumps(result)
    # Trial M's numbers are those of the run with both trials.
    assert result["trials"]["M"] == json.loads(run.dumps(full["M"]))
    assert json.loads(stdout[stdout.index("{\n") :]) == result


def test_run_refuses_an_anchor_whose_ledger_ids_do_not_fit_the_registered_trials(
    registered_root: tuple[Path, Path],
    count_run: CountRun,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", ("M",))
    # The anchor written by registered_root still names both ledger ids.
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "the anchor's ledger_ids are not horizon-v1" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


# ---------------------------------------------------------------------------
# Temporary names, the anchor's last day, the registered trials and a torn attempts file
# ---------------------------------------------------------------------------


def test_temporary_files_do_not_depend_on_the_process_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Each `docker run` has its own PID namespace: two runs can have the same PID, so a name built from it can collide.
    monkeypatch.setattr(run.os, "getpid", lambda: 4242)
    folder = tmp_path / "records"
    folder.mkdir()
    squatter = folder / ".a.json.4242.tmp"
    squatter.write_text("another run's file\n")
    made: list[Path] = []
    real_mkstemp = run.tempfile.mkstemp

    def recording(*args: Any, **kwargs: Any) -> tuple[int, str]:
        descriptor, name = real_mkstemp(*args, **kwargs)
        made.append(Path(name))
        return descriptor, name

    monkeypatch.setattr(run.tempfile, "mkstemp", recording)
    run.write_text_exclusive(folder / "a.json", "first\n")
    run.write_text_exclusive(folder / "b.json", "second\n")
    run.write_text_atomic(folder / "c.json", "third\n")
    assert len(made) == 3 and len({path.name for path in made}) == 3
    assert all("4242" not in path.name for path in made)
    assert all(path.parent == folder and path.name.endswith(".tmp") for path in made)
    assert squatter.read_text() == "another run's file\n"
    assert sorted(p.name for p in folder.iterdir()) == [".a.json.4242.tmp", "a.json", "b.json", "c.json"]
    assert (folder / "a.json").read_text() == "first\n" and (folder / "b.json").read_text() == "second\n"


def test_two_writes_in_flight_to_two_targets_do_not_share_a_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run.os, "getpid", lambda: 7)
    first, second = tmp_path / "one.json", tmp_path / "two.json"
    seen: dict[str, list[str]] = {}
    real_link = run.os.link

    def link(src: Any, dst: Any) -> None:
        if Path(dst) == first:
            # The second write starts and ends while the first one is between its fsync and its link.
            seen["during"] = sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp"))
            run.write_text_exclusive(second, "second\n")
            seen["after_second"] = sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp"))
        real_link(src, dst)

    monkeypatch.setattr(run.os, "link", link)
    run.write_text_exclusive(first, "first\n")
    assert len(seen["during"]) == 1 and seen["after_second"] == seen["during"]
    assert first.read_text() == "first\n" and second.read_text() == "second\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["one.json", "two.json"]


def test_a_file_exists_error_at_the_link_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run.os, "getpid", lambda: 7)
    target = tmp_path / "result.json"
    target.write_text("kept\n")
    with pytest.raises(FileExistsError):
        run.write_text_exclusive(target, "new\n")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["result.json"] and target.read_text() == "kept\n"


def test_an_anchor_with_another_judge_last_is_refused_before_the_started_line(
    registered_root: tuple[Path, Path],
    count_run: CountRun,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, export = registered_root
    counts = anchor_counts(count_run.record)
    counts["judge_last"] = "2026-06-28"
    write_anchor(root, manifest=count_run.manifest, data_sha=read_manifest(export)["datasetHash"], counts=counts)
    problems = _only_refusal(capsys, root)
    assert problems == ["the anchor's judge_last is not 2026-06-29"]
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and "the anchor's judge_last is not 2026-06-29" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


def test_run_stops_when_the_built_state_starts_on_another_day_than_the_count_printed(
    registered_root: tuple[Path, Path],
    study_data: tuple[run.StudyState, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, export = registered_root
    study, _, _ = study_data
    # study.judge_first still reads 2026-05-01, but the state series the builder gives starts a day later.
    later = {day: value for day, value in study.states_m.items() if day != study.judge_first}
    monkeypatch.setattr(
        run, "build_study_state", lambda data_dir, bars_sink=None: dataclasses.replace(study, states_m=later)
    )
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "")
    assert stderr.startswith("refused: the counts differ from the anchor in: judge_first, n")
    lines = _attempt_lines(root)
    assert [line["event"] for line in lines] == ["started", "stopped: counts differ"]
    assert lines[1]["fields"][:2] == ["judge_first", "n"]
    assert not (root / lock.RESULT_PATH).exists()


@pytest.mark.parametrize("value", [("F",), ("F", "M"), ()])
def test_register_check_and_run_refuse_registered_trials_that_leave_trial_f_alone_or_none(
    registered_root: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    value: tuple[str, ...],
) -> None:
    root, export = registered_root
    monkeypatch.setattr(lock, "REGISTERED_TRIALS", value)
    message = 'REGISTERED_TRIALS must be ("M", "F") or ("M",)'
    assert message in _only_refusal(capsys, root)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "") and f"refused: {message}" in stderr
    assert not (root / lock.ATTEMPTS_PATH).exists() and not (root / lock.RESULT_PATH).exists()


def test_a_torn_line_of_the_attempts_file_is_refused_with_its_number_and_no_content(
    registered_root: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root, export = registered_root
    attempts = root / lock.ATTEMPTS_PATH
    attempts.parent.mkdir(parents=True, exist_ok=True)
    torn = b'{"event": "started", "digest": "' + lock.lock_digest().encode() + b'"}\n{"event": "err SECRET0.1234'
    attempts.write_bytes(torn)
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout) == (2, "")
    assert stderr == "refused: the attempts file has a line that is not JSON: line 2\n"
    assert "SECRET" not in stderr
    assert attempts.read_bytes() == torn and not (root / lock.RESULT_PATH).exists()
    # A line that is JSON but not an object is refused the same way, a blank line is skipped.
    attempts.write_bytes(b'{"event": "started"}\n\n[1, 2]\n')
    code, stdout, stderr = _run(capsys, root, export)
    assert (code, stdout, stderr) == (2, "", "refused: the attempts file has a line that is not JSON: line 3\n")


def test_written_files_get_the_mode_the_umask_leaves_and_not_the_0600_of_mkstemp(tmp_path: Path) -> None:
    previous = run.os.umask(0o022)
    try:
        run.write_json_exclusive(tmp_path / "records" / "result.json", {"a": 1})
        run.write_json_atomic(tmp_path / "records" / "other.json", {"b": 2})
        assert (tmp_path / "records" / "result.json").stat().st_mode & 0o777 == 0o644
        assert (tmp_path / "records" / "other.json").stat().st_mode & 0o777 == 0o644
        run.os.umask(0o077)
        run.write_json_exclusive(tmp_path / "records" / "private.json", {"c": 3})
        assert (tmp_path / "records" / "private.json").stat().st_mode & 0o777 == 0o600
        # Reading the umask leaves it as it was.
        assert run.os.umask(0o022) == 0o077
    finally:
        run.os.umask(previous)
