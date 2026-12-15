"""Tests for sandbox.studies.sh1_short_holds, part 1: config, declaration, market, plan, look-ahead cases, preflight.

Frames are drawn by `walk_frame` from the seeds 45,400 to 45,499 only (each written as an integer literal at its call),
or written by hand. Tiny pulls are written under `tmp_path` (one month of 2020, so no file of the sealed span
exists), or stubbed by patching `pulls.open_pull`, `pulls.load_bars` and `t1_bars.load_funding`. No real pull is read,
no null is drawn and no line is scored. No test calls `check_all` or `check_causal` without a seed of the range, and a
test that builds the cases first replaces `CASE_SEED` with a seed of the range.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import re
import types
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_t1_bars as bt

from sandbox import (
    EXPLORE_END_MS,
    calibrate_x1,
    causality,
    pulls,
    runner,
    sh1_declaration,
    sh1_frames,
    sh1_scoring,
    sh1_signals,
    t1_bars,
)
from sandbox.bars import BAR_COLUMNS
from sandbox.studies import sh1_short_holds as m
from sandbox.studies import t1_time_series

STEP = sh1_scoring.STEP_MS
T0 = 1_577_836_800_000  # 2020-01-01 00:00 UTC
EIGHT_HOURS = 8 * 3_600_000
TWO = ("BTCUSDT", "ETHUSDT")
N_TINY = 400
SMALL_FLOOR = 50
STUDY = "sandbox.studies.sh1_short_holds"
COMMIT = "b" * 40
FP = {"um-5m": "1" * 64, "um-funding": "2" * 64, "sh1-treated-missing": "3" * 64}
DIGEST = "4" * 64
REGISTERED = sh1_declaration.REGISTERED_NULL_SEED
SIGN = sh1_declaration.SIGN_NULL_SEED
RESERVED = (
    sh1_declaration.REGISTERED_NULL_SEED,
    sh1_declaration.SIGN_NULL_SEED,
    sh1_declaration.SHIFT_VIEW_SEED,
    sh1_declaration.CAUSAL_CASES_SEED,
    sh1_declaration.TIMING_SEED,
)


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """No worker count from the environment, and no market left over from another test."""
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    m._MARKET.clear()
    yield
    m._MARKET.clear()


# 1. Helpers


def datasets_of(paths: dict[str, Path] | None = None) -> list[dict[str, str]]:
    found = paths or {}
    return [
        {"id": name, "path": str(found.get(name, f"/x/{name}")), "kind": kind} for name, kind in m.DATASET_KINDS.items()
    ]


def config_of(
    declaration_hash: str = "a" * 64, datasets: list[dict[str, str]] | None = None, **changes: Any
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": REGISTERED,
        "sign_seed": SIGN,
        "datasets": datasets if datasets is not None else datasets_of(),
        "declarationHash": declaration_hash,
    }
    config.update(changes)
    return config


def context_of(
    config: dict[str, Any], fingerprints: list[dict[str, str]], paths: dict[str, Path], run_dir: Path
) -> Any:
    return runner.Context(
        config=config,
        study=STUDY,
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(fingerprints),
        paths=paths,
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


def fake_context(tmp_path: Path, declaration_hash: str | None = None, **changes: Any) -> Any:
    """A context with invented fingerprints and no file: for the tests that patch `load_market`."""
    fingerprints = [{"id": name, "sha256": FP[name]} for name in m.DATASET_KINDS]
    if declaration_hash is None:
        declaration_hash = m.rebuild_declaration(fingerprints)[1]
    config = config_of(declaration_hash, **changes)
    paths = {name: tmp_path / name for name in m.DATASET_KINDS}
    return context_of(config, fingerprints, paths, tmp_path / "run")


def good_funding(first: int = T0, count: int = 6) -> pd.DataFrame:
    """Funding rows as `t1_bars.load_funding_rows` returns them: one settlement every 8 hours, one millisecond late."""
    return pd.DataFrame(
        {
            "time": np.array([first + k * EIGHT_HOURS + 1 for k in range(count)], dtype=np.int64),
            "rate": np.full(count, 0.0001),
            "intervalHours": np.full(count, 8.0),
        }
    )


def hand_coin(symbol: str, frame: pd.DataFrame, funding: pd.DataFrame | None = None) -> Any:
    reasons = types.MappingProxyType(dict.fromkeys(sh1_frames.REASONS, 0))
    coin_frame = sh1_frames.CoinFrame(
        symbol=symbol,
        frame=frame,
        raw_rows=len(frame),
        cut_rows=0,
        dropped=reasons,
        dropped_rows=0,
        missing_steps=0,
        first_open=int(frame["openTime"].iloc[0]),
        last_open=int(frame["openTime"].iloc[-1]),
    )
    return m.Coin(frame=coin_frame, funding=good_funding() if funding is None else funding)


def hand_market(btc: pd.DataFrame, eth: pd.DataFrame, /, **funding: pd.DataFrame) -> dict[str, Any]:
    # The two frames are positional only, so that `btc=` and `eth=` name the funding of a coin.
    return {
        "BTCUSDT": hand_coin("BTCUSDT", btc, funding.get("btc")),
        "ETHUSDT": hand_coin("ETHUSDT", eth, funding.get("eth")),
    }


def write_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty list of treated-missing bars for the ten coins, as Stage 0 writes it, with its sha256 patched in."""
    ten = t1_time_series.SIGNAL_COINS
    doc = {
        "coins": list(ten),
        "marking": sh1_frames.MARKING,
        "perCoin": {coin: {reason: [] for reason in sh1_frames.REASONS} for coin in ten},
        "schema": sh1_frames.TREATED_MISSING_SCHEMA,
    }
    data = (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    path = tmp_path / "treated-missing.json"
    path.write_bytes(data)
    monkeypatch.setattr(sh1_frames, "TREATED_MISSING_SHA256", hashlib.sha256(data).hexdigest())
    return path


def write_bars_pull(directory: Path, frames: dict[str, pd.DataFrame]) -> Path:
    """A pulled `um-5m` folder: one monthly zip per coin, in the archive's CSV layout, all in 2020-01."""
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, frame in frames.items():
        key = f"data/futures/um/monthly/klines/{symbol}/5m/{symbol}-5m-2020-01.zip"
        rows = frame[list(BAR_COLUMNS)].itertuples(index=False, name=None)
        text = "\n".join([bt.KLINE_HEADER, *(bt.kline_line(row, STEP) for row in rows)]) + "\n"
        sums.append(bt._write_zip(directory, key, f"{symbol}-5m-2020-01.csv", text))
        entries.append({"symbol": symbol, "flags": [], "files": 1})
        manifest.append({"key": key, "symbol": symbol, "period": "2020-01"})
    return bt._finish_pull(directory, "um-5m", entries, manifest, sums)


def make_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, torn_row: int | None = None) -> dict[str, Path]:
    """Two coins of 400 bars in tiny pulls, their funding, and the empty list. The module is set to the two coins and a
    floor of 50 bars. With `torn_row` the first coin holds a bar whose high is below its low, which the list does not
    name."""
    btc = m.walk_frame(45_420, N_TINY).copy()
    eth = m.walk_frame(45_421, N_TINY).copy()
    if torn_row is not None:
        btc.loc[torn_row, "high"] = btc.loc[torn_row, "low"] - 1.0
    paths = {
        m.BARS_ID: write_bars_pull(tmp_path / "um-5m", {"BTCUSDT": btc, "ETHUSDT": eth}),
        m.FUNDING_ID: bt.build_funding_pull(tmp_path / "um-funding", {s: bt.settle_rows(T0, 12) for s in TWO}),
        m.MISSING_ID: write_missing(tmp_path, monkeypatch),
    }
    monkeypatch.setattr(m, "COINS", TWO)
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    return paths


def world_config(paths: dict[str, Path], declaration_hash: str | None = None, **changes: Any) -> dict[str, Any]:
    datasets = datasets_of(paths)
    if declaration_hash is None:
        declaration_hash = m.rebuild_declaration(runner.fingerprint(datasets))[1]
    return config_of(declaration_hash, datasets, **changes)


def world_context(tmp_path: Path, paths: dict[str, Path], declaration_hash: str | None = None, **changes: Any) -> Any:
    config = world_config(paths, declaration_hash, **changes)
    fingerprints = runner.fingerprint(config["datasets"])
    return context_of(config, fingerprints, {e["id"]: Path(e["path"]) for e in config["datasets"]}, tmp_path / "run")


def fail_if_called(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("this function must not be called")


# 2. Constants


def test_the_constants_of_the_study() -> None:
    assert m.STUDY_ID == "sh1-short-holds"
    assert m.COINS == t1_time_series.SIGNAL_COINS
    assert m.CONFIG_KEYS == ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
    assert m.DATASET_KINDS == {"um-5m": "sums", "um-funding": "sums", "sh1-treated-missing": "file"}
    assert list(m.DATASET_KINDS) == ["um-5m", "um-funding", "sh1-treated-missing"]
    assert m.FINGERPRINT_NAMES == ("um-5m", "um-funding", "sh1-treated-missing")
    assert set(m.DATASET_KINDS.values()) <= set(runner.DATASET_KINDS)
    assert m.WORKERS_ENV == "SH1_WORKERS"
    assert m.MAX_WORKERS == sh1_scoring.MAX_WORKERS == 6
    assert m.FLOW_RUN is True
    assert m.TRIAL_LINES == sh1_declaration.lines(True)
    assert len(m.TRIAL_LINES) == 286
    assert len(set(m.TRIAL_LINES)) == 286
    assert m.CONTROL_IDS == ("sh1-baseline-5m",)
    assert sh1_declaration.BASELINE_ID not in m.TRIAL_LINES
    assert len(m.TRIAL_LINES) + len(m.CONTROL_IDS) == sh1_declaration.run_count(True) == 287
    assert sh1_declaration.held_lines(True) == ()
    assert m.MIN_COIN_BARS == sh1_declaration.FLOW_WINDOW + sh1_declaration.FLOW_MIN_DEFINED == 3_024
    assert m.CASE_SEED == sh1_declaration.CAUSAL_CASES_SEED
    assert m.CASE_BARS == 6_000
    assert m.STEP_MS == 300_000
    assert callable(m.run)  # the run is brief 57d2's (the lead changed this line when 57d2 added it)


def test_the_cost_of_a_side_is_the_one_of_t1() -> None:
    assert m.cost_of is t1_time_series.cost_of
    for symbol in t1_time_series.SIGNAL_COINS:
        assert m.cost_of(symbol) == t1_time_series.cost_of(symbol)


# 3. Config


def test_the_good_config_parses() -> None:
    settings = m.parse_config(config_of())

    assert settings.seed == REGISTERED
    assert settings.sign_seed == SIGN
    assert settings.declaration_hash == "a" * 64


@pytest.mark.parametrize("key", m.CONFIG_KEYS)
def test_a_missing_config_key_is_refused(key: str) -> None:
    config = config_of()
    del config[key]

    with pytest.raises(m.ConfigError, match="missing"):
        m.parse_config(config)


@pytest.mark.parametrize("extra", ["workers", "draws", "symbols", "calibration_seed", "shift_seed"])
def test_an_unknown_config_key_is_refused_and_workers_come_from_the_environment_only(extra: str) -> None:
    with pytest.raises(m.ConfigError, match="unknown"):
        m.parse_config(config_of(**{extra: 4}))


def test_a_config_that_is_not_a_dict_is_refused() -> None:
    for bad in (None, [1], "config"):
        with pytest.raises(m.ConfigError, match="must be a dict"):
            m.parse_config(bad)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("include_holdout_a", False),
        ("include_holdout_a", None),
        ("include_lockbox", False),
        ("include_lockbox", 1),
        ("seed", SIGN),
        ("seed", True),
        ("seed", float(REGISTERED)),
        ("seed", str(REGISTERED)),
        ("seed", REGISTERED + 1),
        ("sign_seed", REGISTERED),
        ("sign_seed", False),
        ("sign_seed", None),
        ("sign_seed", float(SIGN)),
        ("declarationHash", "A" * 64),
        ("declarationHash", "a" * 63),
        ("declarationHash", "a" * 65),
        ("declarationHash", "g" * 64),
        ("declarationHash", 5),
    ],
)
def test_a_wrong_config_value_is_refused(key: str, value: Any) -> None:
    with pytest.raises(m.ConfigError):
        m.parse_config(config_of(**{key: value}))


def test_the_datasets_must_be_the_three_of_the_study_each_once_with_a_path() -> None:
    good = datasets_of()
    last = good[-1]
    for bad in (
        good[:-1],
        [*good, {"id": "um-1h", "path": "/x", "kind": "sums"}],
        [*good[:-1], {**last, "kind": "sums"}],
        [good[0], {**good[1], "kind": "file"}, last],
        [*good[:-1], {**last, "id": "other"}],
        [*good[:2], good[0]],
        [*good[:-1], {"id": last["id"], "kind": "file"}],
        [*good[:-1], {**last, "path": ""}],
        [*good[:-1], {**last, "path": 5}],
        "not a list",
        None,
    ):
        # Set after `config_of`, whose `datasets=None` means the good list.
        config = config_of()
        config["datasets"] = bad
        with pytest.raises(m.ConfigError, match="datasets"):
            m.parse_config(config)


def test_the_worker_count_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.worker_count() == 1
    for text, expected in (("1", 1), ("6", 6)):
        monkeypatch.setenv(m.WORKERS_ENV, text)
        assert m.worker_count() == expected
    for bad in ("7", "0", "01", "x"):
        monkeypatch.setenv(m.WORKERS_ENV, bad)
        with pytest.raises(ValueError, match=m.WORKERS_ENV):
            m.worker_count()


# 4. The declaration


def test_the_declaration_holds_the_grid_and_its_json_is_canonical() -> None:
    declaration = m.build_declaration(FP, DIGEST)
    mapping = declaration.as_mapping()

    assert set(mapping) == {
        "study",
        "timeframe",
        "entries",
        "exits",
        "timeStopBars",
        "delays",
        "flowRun",
        "flow",
        "lines",
        "baseline",
        "seeds",
        "draws",
        "shiftOffsets",
        "counts",
        "fingerprints",
        "codeDigest",
    }
    assert set(mapping["flow"]) == {"window", "minDefined", "levels"}
    assert set(mapping["seeds"]) == {"registeredNull", "signNull", "shiftView", "causalCases"}
    assert set(mapping["counts"]) == {"trialLines", "controls", "charged"}
    assert mapping["counts"] == {"trialLines": 286, "controls": 1, "charged": 287}
    assert mapping["fingerprints"] == FP
    assert mapping["codeDigest"] == DIGEST
    assert mapping["lines"] == list(sh1_declaration.lines(True))
    assert mapping["entries"] == list(sh1_declaration.ENTRIES)
    assert mapping["exits"] == list(sh1_declaration.EXITS)
    assert mapping["flowRun"] is True
    assert mapping["draws"] == 200
    assert mapping["shiftOffsets"] == 200

    text = m.declaration_json(declaration)
    assert text == json.dumps(mapping, sort_keys=True, separators=(",", ":"), allow_nan=False)
    loaded = json.loads(text)
    assert list(loaded) == sorted(loaded)
    assert loaded["lines"] == list(sh1_declaration.lines(True))
    assert len(loaded["lines"]) == 286
    assert m.declaration_hash(declaration) == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", m.declaration_hash(declaration))


def test_the_declaration_does_not_follow_a_replaced_trial_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    before = m.declaration_hash(m.build_declaration(FP, DIGEST))
    monkeypatch.setattr(m, "TRIAL_LINES", m.TRIAL_LINES[:2])

    after = m.build_declaration(FP, DIGEST)

    assert m.declaration_hash(after) == before
    assert len(after.lines) == 286


def test_changing_any_fingerprint_or_the_code_digest_changes_the_hash() -> None:
    seen = {m.declaration_hash(m.build_declaration(FP, DIGEST))}
    for name in FP:
        seen.add(m.declaration_hash(m.build_declaration({**FP, name: "9" * 64}, DIGEST)))
    seen.add(m.declaration_hash(m.build_declaration(FP, "9" * 64)))

    assert len(seen) == 5


def test_changing_any_key_of_the_mapping_changes_the_sha256_of_its_json() -> None:
    declaration = m.build_declaration(FP, DIGEST)
    mapping = declaration.as_mapping()
    digest = m.declaration_hash(declaration)

    def sha(value: Any) -> str:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    assert sha(mapping) == digest
    for key in mapping:
        assert sha({**mapping, key: "changed"}) != digest, key
    for key in ("timeStopBars", "flow", "seeds", "counts", "fingerprints"):
        for inner in mapping[key]:
            assert sha({**mapping, key: {**mapping[key], inner: "changed"}}) != digest, (key, inner)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("study", "t1-time-series"),
        ("timeframe", "1h"),
        ("entries", sh1_declaration.ENTRIES[:-1]),
        ("entries", tuple(reversed(sh1_declaration.ENTRIES))),
        ("exits", sh1_declaration.EXITS[:-1]),
        ("time_stop_bars", {"t1": 1, "t3": 3, "t12": 12, "t24": 24, "t48": 49}),
        ("delays", (0,)),
        ("flow_run", False),
        ("flow_run", 1),
        ("flow", {"window": 2016, "minDefined": 1008, "levels": (0.1, 0.5, 0.95)}),
        ("flow", {"window": 2015, "minDefined": 1008, "levels": (0.1, 0.5, 0.9)}),
        ("lines", sh1_declaration.lines(True)[:-1]),
        ("lines", sh1_declaration.lines(False)),
        ("lines", tuple(reversed(sh1_declaration.lines(True)))),
        ("baseline", "t1-baseline-1h"),
        ("seeds", {"registeredNull": 1, "signNull": 2, "shiftView": 3, "causalCases": 4}),
        ("draws", 199),
        ("draws", 200.0),
        ("shift_offsets", 100),
        ("counts", {"trialLines": 286, "controls": 1, "charged": 286}),
    ],
)
def test_a_declaration_with_a_changed_field_is_refused(field: str, value: Any) -> None:
    declaration = m.build_declaration(FP, DIGEST)

    with pytest.raises(sh1_declaration.DeclarationError, match=field):
        dataclasses.replace(declaration, **{field: value})


def test_a_missing_or_extra_fingerprint_and_a_malformed_hex_are_refused() -> None:
    for bad in (
        {key: value for key, value in FP.items() if key != "um-5m"},
        {**FP, "um-1h": "5" * 64},
        {**FP, "um-5m": "A" * 64},
        {**FP, "um-5m": "1" * 63},
        {**FP, "um-5m": 7},
    ):
        with pytest.raises(sh1_declaration.DeclarationError):
            m.build_declaration(bad, DIGEST)
    for digest in ("A" * 64, "4" * 63, 4, None):
        with pytest.raises(sh1_declaration.DeclarationError):
            m.build_declaration(FP, digest)  # type: ignore[arg-type]


def test_rebuild_declaration_gives_the_hand_built_mapping_and_its_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_x1, "code_digest", lambda package_dir=None: "5" * 64)
    datasets = [
        {"id": "sh1-treated-missing", "sha256": "3" * 64},
        {"id": "um-funding", "sha256": "2" * 64},
        {"id": "um-5m", "sha256": "1" * 64},
        {"id": "unrelated", "sha256": "7" * 64},
    ]

    declaration, digest = m.rebuild_declaration(datasets)

    expected = {
        "study": "sh1-short-holds",
        "timeframe": "5m",
        "entries": list(sh1_declaration.ENTRIES),
        "exits": list(sh1_declaration.EXITS),
        "timeStopBars": {"t1": 1, "t3": 3, "t12": 12, "t24": 24, "t48": 48},
        "delays": [0, 1],
        "flowRun": True,
        "flow": {"window": 2016, "minDefined": 1008, "levels": [0.1, 0.5, 0.9]},
        "lines": list(sh1_declaration.lines(True)),
        "baseline": "sh1-baseline-5m",
        "seeds": {
            "registeredNull": sh1_declaration.REGISTERED_NULL_SEED,
            "signNull": sh1_declaration.SIGN_NULL_SEED,
            "shiftView": sh1_declaration.SHIFT_VIEW_SEED,
            "causalCases": sh1_declaration.CAUSAL_CASES_SEED,
        },
        "draws": 200,
        "shiftOffsets": 200,
        "counts": {"trialLines": 286, "controls": 1, "charged": 287},
        "fingerprints": {"um-5m": "1" * 64, "um-funding": "2" * 64, "sh1-treated-missing": "3" * 64},
        "codeDigest": "5" * 64,
    }
    assert declaration.as_mapping() == expected
    text = json.dumps(expected, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert digest == hashlib.sha256(text.encode("utf-8")).hexdigest()
    with pytest.raises(m.ConfigError, match="fingerprint"):
        m.rebuild_declaration(datasets[:2])


def test_rebuild_declaration_uses_the_code_digest_of_the_package() -> None:
    datasets = [{"id": name, "sha256": FP[name]} for name in m.DATASET_KINDS]

    declaration, digest = m.rebuild_declaration(datasets)

    assert declaration.code_digest == calibrate_x1.code_digest()
    assert digest == m.declaration_hash(declaration)


# 5. The market


def test_load_market_reads_the_two_coins_of_a_tiny_pull(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = make_world(tmp_path, monkeypatch)

    market = m.load_market(paths)

    assert list(market) == list(TWO)
    for symbol, seed in (("BTCUSDT", 45_420), ("ETHUSDT", 45_421)):
        coin = market[symbol]
        assert isinstance(coin, m.Coin)
        pd.testing.assert_frame_equal(coin.frame.frame, m.walk_frame(seed, N_TINY), check_exact=True, check_dtype=False)
        assert coin.frame.symbol == symbol
        assert coin.frame.raw_rows == N_TINY
        assert coin.frame.dropped_rows == 0
        assert list(coin.funding.columns) == ["time", "rate", "intervalHours"]
        assert len(coin.funding) == 12


def test_a_torn_bar_that_the_list_does_not_name_is_refused_before_any_record_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch, torn_row=100)
    monkeypatch.setattr(m, "planned_records", fail_if_called)

    with pytest.raises(sh1_frames.FramesError, match="BTCUSDT"):
        m.plan(world_context(tmp_path, paths))

    assert not m._MARKET


def test_a_pull_folder_of_another_dataset_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = make_world(tmp_path, monkeypatch)
    swapped = {**paths, m.BARS_ID: paths[m.FUNDING_ID], m.FUNDING_ID: paths[m.BARS_ID]}

    with pytest.raises(ValueError, match="holds the dataset"):
        m.load_market(swapped)


def stub_pulls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, funding_files: dict[str, tuple[tuple[str, str], ...]]
) -> dict[str, Path]:
    """Stub the opening of the two pulls and the bars (30 bars from `walk_frame` per coin), funding files as given."""
    bars = types.SimpleNamespace(
        dataset="um-5m", files={s: (("2020-01", "k"),) for s in t1_time_series.SIGNAL_COINS}, directory=tmp_path / "b"
    )
    funding = types.SimpleNamespace(dataset="um-funding", files=funding_files, directory=tmp_path / "f")
    stubs = {"bars": bars, "funding": funding}
    monkeypatch.setattr(pulls, "open_pull", lambda directory: stubs[Path(directory).name])
    monkeypatch.setattr(pulls, "load_bars", lambda pull, symbol: m.walk_frame(45_440, 30).copy())
    monkeypatch.setattr(m, "COINS", TWO)
    return {
        m.BARS_ID: tmp_path / "bars",
        m.FUNDING_ID: tmp_path / "funding",
        m.MISSING_ID: write_missing(tmp_path, monkeypatch),
    }


def test_load_market_on_stubbed_pulls_patches_the_funding_reader_by_its_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = {s: (("2020-01", "a"), ("2024-12", "b")) for s in TWO}
    paths = stub_pulls(monkeypatch, tmp_path, ok)
    calls: list[str] = []

    def fake_funding(pull: Any, symbol: str) -> pd.DataFrame:
        calls.append(symbol)
        return good_funding()

    monkeypatch.setattr(t1_bars, "load_funding", fake_funding)

    market = m.load_market(paths)

    assert list(market) == list(TWO)
    assert calls == list(TWO)
    pd.testing.assert_frame_equal(market["BTCUSDT"].funding, good_funding(), check_exact=True)
    assert market["ETHUSDT"].frame.raw_rows == 30


def test_a_funding_manifest_with_a_period_at_or_after_the_history_end_is_refused_before_the_rows_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = {"BTCUSDT": (("2020-01", "a"), ("2026-11", "b")), "ETHUSDT": (("2020-01", "a"),)}
    paths = stub_pulls(monkeypatch, tmp_path, late)
    monkeypatch.setattr(t1_bars, "load_funding_rows", fail_if_called)

    with pytest.raises(sh1_frames.FramesError, match="BTCUSDT") as info:
        m.load_market(paths)

    assert "2026" not in str(info.value)
    assert "2020" not in str(info.value)
    assert str(tmp_path) not in str(info.value)

    # A period of a wrong shape, and a pull without a file list, are refused the same way.
    wrong = {"BTCUSDT": ((202001, "a"),), "ETHUSDT": (("2020-01", "a"),)}
    paths = stub_pulls(monkeypatch, tmp_path, wrong)
    monkeypatch.setattr(t1_bars, "load_funding_rows", fail_if_called)
    with pytest.raises(sh1_frames.FramesError, match="wrong shape"):
        m.load_market(paths)


def test_prepare_builds_the_prepared_of_the_market_in_coin_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "COINS", TWO)
    market = hand_market(m.walk_frame(45_433, 80), m.walk_frame(45_434, 90), eth=good_funding(T0 + 3_600_000, 4))

    prepared = m.prepare(market)

    assert isinstance(prepared, sh1_scoring.Prepared)
    assert prepared.symbols == TWO
    assert prepared.costs == {symbol: m.cost_of(symbol) for symbol in TWO}
    assert prepared.settlements is not None
    for symbol in TWO:
        frame = market[symbol].frame.frame
        assert np.array_equal(prepared.arrays[symbol].open_time, frame["openTime"].to_numpy())
        assert np.array_equal(prepared.arrays[symbol].close, frame["close"].to_numpy())
        times, rates = prepared.settlements[symbol]
        expected = t1_bars.settlements(market[symbol].funding)
        assert np.array_equal(times, expected["settleTime"].to_numpy())
        assert np.array_equal(rates, expected["rate"].to_numpy())


# 6. Plan


def test_the_plan_on_a_tiny_pull_declares_286_trial_lines_and_the_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch)
    config = world_config(paths)
    context = world_context(tmp_path, paths)

    planned = m.plan(context)

    runner.validate_plan(planned)
    assert len(planned) == 287
    assert [item.record_id for item in planned] == [*sh1_declaration.lines(True), "sh1-baseline-5m"]
    assert [item.kind for item in planned] == ["trial"] * 286 + ["control"]
    assert sum(item.configurations for item in planned) == 287
    assert {item.universe for item in planned} == {"BTCUSDT,ETHUSDT"}
    # The span is the first open to the last close of the frames: 400 bars from 2020-01-01 00:00 UTC.
    assert {item.span for item in planned} == {(T0, T0 + N_TINY * STEP)}
    # One declaration hash: the config's, which the plan rebuilt and found equal.
    assert config["declarationHash"] == m.rebuild_declaration(context.datasets)[1]
    # The market and its Prepared are kept for `run`.
    loaded = m._MARKET[m._market_key(context)]
    assert list(loaded.market) == list(TWO)
    assert isinstance(loaded.prepared, sh1_scoring.Prepared)
    assert loaded.prepared.symbols == TWO
    assert list(m._MARKET) == [f"{context.config_hash}:{COMMIT}"]


def test_the_plan_of_replaced_trial_lines_follows_them_and_adds_the_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch)
    monkeypatch.setattr(m, "TRIAL_LINES", ("sh1-tsm3-t1-5m-f-d0", "sh1-tb1c-sig-5m-f-d1"))

    planned = m.plan(world_context(tmp_path, paths))

    assert [(p.record_id, p.kind, p.input, p.horizon, p.target) for p in planned] == [
        ("sh1-tsm3-t1-5m-f-d0", "trial", "price-ohlcv", "1m-15m", "direction"),
        ("sh1-tb1c-sig-5m-f-d1", "trial", "volume-taker-flow", "mixed", "direction"),
        ("sh1-baseline-5m", "control", "price-ohlcv", "mixed", "control"),
    ]


def test_a_wrong_declaration_hash_is_refused_before_anything_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "load_market", fail_if_called)

    with pytest.raises(m.ConfigError, match="differs from the rebuilt one"):
        m.plan(fake_context(tmp_path, declaration_hash="0" * 64))


def test_a_config_that_parse_config_refuses_and_a_bad_worker_count_are_refused_before_anything_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "load_market", fail_if_called)
    with pytest.raises(m.ConfigError, match="sign_seed"):
        m.plan(fake_context(tmp_path, sign_seed=REGISTERED))

    monkeypatch.setenv(m.WORKERS_ENV, "9")
    with pytest.raises(ValueError, match=m.WORKERS_ENV):
        m.plan(fake_context(tmp_path))


def refused_by_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, market: dict[str, Any], error: type[Exception], match: str
) -> str:
    """Plan a hand-built market that must be refused: before any record exists and before anything is kept for `run`.
    The message of the refusal is returned."""
    context = fake_context(tmp_path)
    monkeypatch.setattr(m, "COINS", TWO)
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    monkeypatch.setattr(m, "load_market", lambda paths: market)
    monkeypatch.setattr(m, "planned_records", fail_if_called)

    with pytest.raises(error, match=match) as info:
        m.plan(context)

    assert not m._MARKET
    message = str(info.value)
    assert re.search(r"\d\.\d", message) is None  # no value of a bar or of a row
    return message


def test_a_good_hand_built_market_is_planned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "COINS", TWO)
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    market = hand_market(m.walk_frame(45_435, 60), m.walk_frame(45_436, 70))
    monkeypatch.setattr(m, "load_market", lambda paths: market)

    planned = m.plan(fake_context(tmp_path))

    assert len(planned) == 287
    assert {item.span for item in planned} == {(T0, T0 + 70 * STEP)}
    assert list(m._MARKET.values())[0].market is market


def test_a_coin_with_too_few_bars_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    market = hand_market(m.walk_frame(45_437, 60), m.walk_frame(45_438, SMALL_FLOOR - 1))

    message = refused_by_plan(tmp_path, monkeypatch, market, m.ConfigError, "fewer than")

    assert "ETHUSDT" in message
    assert "BTCUSDT" not in message


def test_the_real_floor_is_3024_bars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    market = hand_market(m.walk_frame(45_439, 3_023), m.walk_frame(45_441, 3_023))
    monkeypatch.setattr(m, "COINS", TWO)
    monkeypatch.setattr(m, "load_market", lambda paths: market)

    with pytest.raises(m.ConfigError, match="fewer than 3024 bars"):
        m.plan(fake_context(tmp_path))


def torn(frame: pd.DataFrame, row: int, how: str) -> pd.DataFrame:
    out = frame.copy()
    if how == "high_under_low":
        out.loc[row, "high"] = out.loc[row, "low"] - 1.0
    elif how == "nan_open":
        out.loc[row, "open"] = np.nan
    elif how == "zero_close":
        out.loc[row, "close"] = 0.0
    elif how == "negative_low":
        out.loc[row, "low"] = -1.0
    return out


@pytest.mark.parametrize("how", ["high_under_low", "nan_open", "zero_close", "negative_low"])
def test_a_bar_that_the_engine_refuses_is_refused_naming_the_coin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    market = hand_market(torn(m.walk_frame(45_442, 60), 10, how), m.walk_frame(45_443, 60))

    message = refused_by_plan(tmp_path, monkeypatch, market, m.ConfigError, "refuses")

    assert "BTCUSDT" in message
    assert "ETHUSDT" not in message


def late_frame(seed: int, n: int, last_open: int) -> pd.DataFrame:
    frame = m.walk_frame(seed, n).copy()
    frame["openTime"] = last_open - STEP * np.arange(n - 1, -1, -1, dtype=np.int64)
    return frame


def test_a_bar_that_closes_after_the_end_of_exploration_is_refused_and_the_last_allowed_bar_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    market = hand_market(m.walk_frame(45_444, 60), late_frame(45_445, 60, EXPLORE_END_MS))

    message = refused_by_plan(tmp_path, monkeypatch, market, m.ConfigError, "closes after")

    assert "ETHUSDT" in message

    # The last bar that opens one step before the end closes exactly at the end: allowed.
    monkeypatch.undo()
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    monkeypatch.setattr(m, "COINS", TWO)
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    edge = hand_market(
        late_frame(45_446, 60, EXPLORE_END_MS - STEP),
        late_frame(45_447, 60, EXPLORE_END_MS - STEP),
        btc=good_funding(EXPLORE_END_MS - 30 * 24 * 3_600_000),
        eth=good_funding(EXPLORE_END_MS - 30 * 24 * 3_600_000),
    )
    monkeypatch.setattr(m, "load_market", lambda paths: edge)
    planned = m.plan(fake_context(tmp_path))
    assert {item.span[1] for item in planned} == {EXPLORE_END_MS}


def test_a_funding_row_at_or_after_the_end_is_refused_on_its_raw_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    after = pd.concat([good_funding(), good_funding(EXPLORE_END_MS)], ignore_index=True)
    market = hand_market(m.walk_frame(45_448, 60), m.walk_frame(45_449, 60), eth=after)

    message = refused_by_plan(tmp_path, monkeypatch, market, m.ConfigError, "funding row")

    assert "ETHUSDT" in message
    assert "BTCUSDT" not in message


def test_a_funding_row_that_rounds_to_the_end_is_refused_on_its_settlement_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One millisecond before the end, which rounds up to the end: the raw time passes, the settlement hour does not.
    rounding = pd.DataFrame({"time": [EXPLORE_END_MS - 1], "rate": [0.0001], "intervalHours": [8.0]})
    market = hand_market(m.walk_frame(45_450, 60), m.walk_frame(45_451, 60), btc=rounding)

    message = refused_by_plan(tmp_path, monkeypatch, market, m.ConfigError, "funding settlement")

    assert "BTCUSDT" in message
    assert "ETHUSDT" not in message


def test_a_refusal_of_the_prepared_also_comes_before_any_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two funding rows that round to the same settlement hour: `Prepared` refuses a repeated settlement.
    twice = pd.DataFrame({"time": [T0 + 1, T0 + 2], "rate": [0.0001, 0.0002], "intervalHours": [8.0, 8.0]})
    market = hand_market(m.walk_frame(45_452, 60), m.walk_frame(45_453, 60), eth=twice)

    message = refused_by_plan(tmp_path, monkeypatch, market, sh1_scoring.ScoringError, "strictly increasing")

    assert "ETHUSDT" in message


def test_a_market_that_does_not_hold_the_coins_in_order_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    market = hand_market(m.walk_frame(45_454, 60), m.walk_frame(45_455, 60))
    only_eth = {"ETHUSDT": market["ETHUSDT"]}

    refused_by_plan(tmp_path, monkeypatch, only_eth, m.ConfigError, "does not hold")
    refused_by_plan(
        tmp_path, monkeypatch, {"ETHUSDT": market["ETHUSDT"], "BTCUSDT": market["BTCUSDT"]}, m.ConfigError, "in order"
    )


# 7. The records of the plan, with no market


def expected_horizon(exit_id: str) -> str:
    return {"t1": "1m-15m", "t3": "1m-15m", "t12": "1h", "t24": "4h-8h", "t48": "4h-8h"}.get(exit_id, "mixed")


def test_the_287_records_follow_the_rules_of_the_lead() -> None:
    span = (T0, T0 + 10 * STEP)

    records = m.planned_records(span)

    expected = []
    for line in sh1_declaration.lines(True):
        parts = sh1_declaration.parse_cell_id(line)
        input_ = "volume-taker-flow" if parts.entry.startswith("tb") else "price-ohlcv"
        expected.append((line, "trial", input_, expected_horizon(parts.exit), "direction"))
    expected.append(("sh1-baseline-5m", "control", "price-ohlcv", "mixed", "control"))
    assert [(r.record_id, r.kind, r.input, r.horizon, r.target) for r in records] == expected
    assert len(records) == 287
    assert all(r.input in runner.INPUTS and r.horizon in runner.HORIZONS for r in records)
    assert all(r.target in runner.TARGETS for r in records)
    assert all(r.configurations == 1 for r in records)
    assert all(r.span == span for r in records)
    assert all(r.universe == ",".join(sorted(t1_time_series.SIGNAL_COINS)) for r in records)
    runner.validate_plan(records)
    # The counts by rule: 88 flow lines, and the horizons 52 + 26 + 52 + 157.
    assert sum(r.input == "volume-taker-flow" for r in records) == 88
    horizons = [r.horizon for r in records]
    assert [horizons.count(h) for h in ("1m-15m", "1h", "4h-8h", "mixed")] == [52, 26, 52, 157]


def test_the_horizon_of_an_exit() -> None:
    assert [m.horizon_of(e) for e in sh1_declaration.TIME_EXITS] == ["1m-15m", "1m-15m", "1h", "4h-8h", "4h-8h"]
    assert {m.horizon_of(e) for e in sh1_declaration.DYNAMIC_EXITS} == {"mixed"}


# 8. Look-ahead cases


def test_walk_frame_is_a_valid_frame_of_5_minute_bars_from_its_seed() -> None:
    frame = m.walk_frame(45_460, 300)

    pd.testing.assert_frame_equal(frame, m.walk_frame(45_460, 300), check_exact=True)
    assert not frame["close"].equals(m.walk_frame(45_461, 300)["close"])
    assert list(frame.columns) == list(BAR_COLUMNS)
    assert len(frame) == 300
    assert frame["openTime"].dtype == np.int64
    assert int(frame["openTime"].iloc[0]) == T0
    assert (np.diff(frame["openTime"].to_numpy()) == STEP).all()
    top = frame[["open", "close"]].max(axis=1)
    bottom = frame[["open", "close"]].min(axis=1)
    assert (frame["high"] >= top).all()
    assert (frame["low"] <= bottom).all()
    assert (frame[["open", "high", "low", "close"]] > 0.0).all().all()
    assert frame["volume"].between(1.0, 10.0).all()
    share = frame["takerBuyVolume"] / frame["volume"]
    assert share.between(0.05, 0.95).all()
    assert np.isfinite(frame.to_numpy(dtype=np.float64)).all()


def test_the_repair_of_a_frame_works_on_each_row_from_itself_alone() -> None:
    frame = m.walk_frame(45_462, 12).copy()
    frame.loc[2, "open"] = -5.0
    frame.loc[3, "volume"] = -1.0
    frame.loc[4, "takerBuyVolume"] = frame.loc[4, "volume"] * 2.0
    frame.loc[5, "high"] = np.nan
    frame.loc[6, "takerBuyVolume"] = -3.0
    frame.loc[7, "low"] = 1.0e9

    out = m._repaired_frame(frame)

    assert list(out.columns) == list(BAR_COLUMNS)
    assert np.isfinite(out[["open", "high", "low", "close", "volume", "takerBuyVolume"]].to_numpy()).all()
    assert (out[["open", "high", "low", "close"]] > 0.0).all().all()
    assert (out["high"] >= out[["open", "low", "close"]].max(axis=1)).all()
    assert (out["low"] <= out[["open", "high", "close"]].min(axis=1)).all()
    assert (out["volume"] >= 0.0).all()
    assert (out["takerBuyVolume"] >= 0.0).all()
    assert (out["takerBuyVolume"] <= out["volume"]).all()
    assert out.loc[2, "open"] == 1.0
    assert out.loc[3, "volume"] == 0.0 and out.loc[3, "takerBuyVolume"] == 0.0
    assert out.loc[4, "takerBuyVolume"] == out.loc[4, "volume"]
    assert out.loc[6, "takerBuyVolume"] == 0.0
    # Rows that were valid are unchanged.
    for row in (0, 1, 8, 9, 10, 11):
        assert (
            out.loc[row, ["open", "high", "low", "close", "volume", "takerBuyVolume"]].tolist()
            == frame.loc[row, ["open", "high", "low", "close", "volume", "takerBuyVolume"]].tolist()
        )
    # A change of a later row changes no earlier row.
    later = frame.copy()
    later.loc[9:, ["open", "high", "volume"]] = -7.0
    pd.testing.assert_frame_equal(m._repaired_frame(later).iloc[:9], out.iloc[:9], check_exact=True)


POSITION_NAMES = ["sh1-position-tsm12-t3-d1", "sh1-position-don12-s2sig-d1", "sh1-position-tb1c-sig-d0"]


def test_the_causal_cases_are_sixteen_and_pass_the_look_ahead_check(monkeypatch: pytest.MonkeyPatch) -> None:
    seeds: list[int] = []
    real = m.walk_frame

    def wrapped(seed: int, n: int = m.CASE_BARS) -> pd.DataFrame:
        seeds.append(seed)
        return real(seed, n)

    monkeypatch.setattr(m, "CASE_SEED", 45_470)
    monkeypatch.setattr(m, "walk_frame", wrapped)

    cases = m.causal_cases()

    assert seeds == [45_470]
    assert [case.name for case in cases] == [f"sh1-entry-{entry}" for entry in sh1_declaration.ENTRIES] + POSITION_NAMES
    assert len(cases) == 16
    assert all(len(case.frame) == 6_000 for case in cases)
    assert causality.check_all(cases, seed=45_471) == 16


def test_the_causal_cases_have_trades_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "CASE_SEED", 45_476)
    cases = {case.name: case for case in m.causal_cases()}

    for name in POSITION_NAMES:
        out = cases[name].build(cases[name].frame)
        done = out["exitCode"] > 0
        assert done.sum() >= 5, name
        assert {-1, 1} <= set(out.loc[done, "tradeSide"]), name
        assert out["unit"].iloc[:19].isna().all()
        assert set(out["positionAtOpen"]) >= {-1, 0, 1}


def test_the_flow_entry_cases_return_the_share_and_the_three_quantiles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "CASE_SEED", 45_477)
    cases = {case.name: case for case in m.causal_cases()}

    out = cases["sh1-entry-tb12c"].build(cases["sh1-entry-tb12c"].frame)

    assert list(out.columns) == [
        "defined",
        "long",
        "short",
        "exitLong",
        "exitShort",
        "freshLong",
        "freshShort",
        "flowShare",
        "flowQ10",
        "flowQ50",
        "flowQ90",
    ]
    assert out["flowShare"].iloc[:11].isna().all()  # a window of 12 bars needs 12 rows
    assert out["flowShare"].iloc[11:].notna().all()
    assert out["flowQ10"].iloc[:2016].isna().all()  # the quantiles need 2,016 rows before the bar
    assert out["flowQ10"].iloc[2016:].notna().all()
    assert (out["flowQ10"].iloc[2016:] <= out["flowQ50"].iloc[2016:]).all()
    assert (out["flowQ50"].iloc[2016:] <= out["flowQ90"].iloc[2016:]).all()
    price = cases["sh1-entry-tsm3"].build(cases["sh1-entry-tsm3"].frame)
    assert list(price.columns) == ["defined", "long", "short", "exitLong", "exitShort", "freshLong", "freshShort"]


def test_a_flow_quantile_that_reads_a_later_bar_fails_the_check_so_the_cases_can_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = sh1_signals.flow_quantiles

    def peeking(b: Any, window: int, min_defined: int, levels: Any, **kwargs: Any) -> np.ndarray:
        # b2(i) = b(i + 2), the last two rows NaN: the window of row t then reaches b(t + 1), a later bar.
        values = np.asarray(b, dtype=np.float64)
        moved = np.concatenate([values[2:], np.full(2, np.nan)])
        return real(moved, window, min_defined, levels, **kwargs)

    monkeypatch.setattr(sh1_signals, "flow_quantiles", peeking)
    monkeypatch.setattr(m, "CASE_SEED", 45_472)
    cases = {case.name: case for case in m.causal_cases()}

    with pytest.raises(causality.CausalityError, match="look-ahead"):
        causality.check_causal(cases["sh1-entry-tb1c"], seed=45_473)


def test_a_signal_that_reads_the_next_bar_fails_the_check_of_an_entry_case(monkeypatch: pytest.MonkeyPatch) -> None:
    real = sh1_signals.entry_state

    def peeking(entry_id: str, *args: Any, **kwargs: Any) -> Any:
        state = real(entry_id, *args, **kwargs)
        ahead = np.append(state.long[1:], False)  # the condition of the NEXT bar
        return type(state)(state.defined, ahead, state.short, state.exit_long, state.exit_short, state.first_defined)

    monkeypatch.setattr(sh1_signals, "entry_state", peeking)
    monkeypatch.setattr(m, "CASE_SEED", 45_474)
    cases = {case.name: case for case in m.causal_cases()}

    with pytest.raises(causality.CausalityError, match="look-ahead"):
        causality.check_causal(cases["sh1-entry-tsm12"], seed=45_475)


# 9. Preflight


def run_preflight_lines(config_path: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = m.run_preflight(str(config_path), lines.append)
    return code, lines


def write_config(tmp_path: Path, config: dict[str, Any], name: str = "config.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_the_preflight_prints_counts_and_the_hash_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch)
    config = world_config(paths)

    code, lines = run_preflight_lines(write_config(tmp_path, config))

    assert code == 0
    digest = m.rebuild_declaration(runner.fingerprint(config["datasets"]))[1]
    assert lines[0] == f"declaration hash {digest}"
    assert lines[1] == "config declarationHash matches"
    assert lines[2:9] == [
        "entries 13",
        "exits 11",
        "cells 143",
        "trial_lines 286",
        "controls 1",
        "charged 287",
        "coins 2",
    ]
    assert len(lines) == 16
    text = "\n".join(lines)
    # No number with a decimal point: no price, no return, no figure of a line.
    assert re.search(r"\d\.\d", text) is None
    # No date from 2025-01-01 on.
    dates = re.findall(r"(\d{4})-(\d{2})-(\d{2})", text)
    assert dates
    for year, month, day in dates:
        assert (int(year), int(month), int(day)) < (2025, 1, 1)
    for word in ("price", "return", "gross", "sharpe", "figure", "p-value"):
        assert word not in text.lower()
    first = next(line for line in lines if line.startswith("BTCUSDT 5m bars"))
    assert first.startswith("BTCUSDT 5m bars 400 first_open 2020-01-01T00:00:00Z last_open 2020-01-02T09:15:00Z ")
    assert "raw_rows 400 cut_rows 0 dropped_rows 0 missing_steps 0 " in first
    assert first.endswith("dropped_flatZeroVolume 0 dropped_badRange 0 dropped_knownDefectHour 0 dropped_hourDiffers 0")
    assert sum(1 for line in lines if " 5m bars " in line) == 2
    assert sum(1 for line in lines if "first_defined_bar" in line) == 2
    assert "BTCUSDT funding_rows 12 off_grid_4h 0" in lines
    assert "ETHUSDT funding_rows 12 off_grid_4h 0" in lines
    assert lines[-1] == "pooled bars 800 raw_rows 800 cut_rows 0 dropped_rows 0 missing_steps 0"


def test_the_preflight_prints_the_end_of_each_warm_up_as_a_bar_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch)

    _, lines = run_preflight_lines(write_config(tmp_path, world_config(paths)))

    line = next(line for line in lines if line.startswith("BTCUSDT 5m first_defined_bar"))
    found = dict(item.split("=") for item in line.split()[3:])
    # The unit u is finite from bar 19, so a rule that needs fewer bars starts there. The flow quantiles need 2,016 bars
    # and the panel holds 400, so the four flow entries are never defined.
    assert found == {
        "tsm3": "19",
        "tsm12": "19",
        "tsm48": "48",
        "don12": "19",
        "don48": "48",
        "don288": "288",
        "zs48-2": "47",
        "zs48-3": "47",
        "zs288-2": "287",
        "tb1c": "none",
        "tb12c": "none",
        "tb1f": "none",
        "tb12f": "none",
    }
    assert list(found) == list(sh1_declaration.ENTRIES)


def test_the_preflight_exits_1_when_the_config_hash_differs_and_prints_everything_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = make_world(tmp_path, monkeypatch)

    code, lines = run_preflight_lines(write_config(tmp_path, world_config(paths, declaration_hash="0" * 64)))

    assert code == 1
    assert "config declarationHash DIFFERS" in lines
    assert len(lines) == 16


def test_the_preflight_writer_refuses_a_date_of_the_sealed_span() -> None:
    seen: list[str] = []
    write = m.guarded_writer(seen.append)

    write("last_open 2024-12-31T23:55:00Z")
    for bad in ("2025-01-01T00:00:00Z", "first 2026-03-04", "x 2025-12-31"):
        with pytest.raises(RuntimeError, match="sealed span"):
            write(bad)

    assert seen == ["last_open 2024-12-31T23:55:00Z"]


def test_main_runs_the_preflight_only_and_exits_2_for_a_bad_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = make_world(tmp_path, monkeypatch)
    path = write_config(tmp_path, world_config(paths))

    assert m.main(["--preflight", "--config", str(path)]) == 0
    assert capsys.readouterr().out.startswith("declaration hash ")

    bad = write_config(tmp_path, {"seed": 1}, "bad.json")
    assert m.main(["--preflight", "--config", str(bad)]) == 2
    assert "bad input" in capsys.readouterr().err
    assert m.main(["--preflight"]) == 2
    with pytest.raises(SystemExit) as raised:
        m.main([])
    assert raised.value.code == 2
    assert {action.dest for action in m.build_parser()._actions} == {"help", "preflight", "config"}


# 10. Source tests


def top_level_nodes(tree: ast.Module) -> list[ast.stmt]:
    return [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))]


def test_the_module_names_no_reserved_seed_and_draws_only_in_walk_frame() -> None:
    source = Path(m.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    reserved = set(RESERVED)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, node.lineno
    for number in reserved:
        assert str(number) not in source
        assert f"{number:,}".replace(",", "_") not in source
    drawing = {"default_rng", "Generator", "SeedSequence", "RandomState", "seed"}
    draws = {
        "normal",
        "uniform",
        "standard_t",
        "standard_normal",
        "integers",
        "choice",
        "permutation",
        "shuffle",
        "random",
    }
    in_walk = False
    for node in top_level_nodes(tree):
        names = {
            call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
            for call in ast.walk(node)
            if isinstance(call, ast.Call)
        }
        if node.name == "walk_frame":
            in_walk = "default_rng" in names
            continue
        if node.name == "_run":
            # Step 3 of the run (the shift offsets) draws here: one `default_rng` call, no other draw (brief 57d2).
            calls = [
                call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
                for call in ast.walk(node)
                if isinstance(call, ast.Call)
            ]
            assert names & drawing == {"default_rng"}, node.name
            assert calls.count("default_rng") == 1, node.name
            assert not (names & draws), node.name
            continue
        assert not (names & drawing), node.name
        assert not (names & draws), node.name
    assert in_walk
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert "random" not in {alias.name for alias in node.names}
        if isinstance(node, ast.ImportFrom):
            assert node.module != "random"


def test_the_seeds_of_this_file_are_those_of_the_range_and_none_is_reserved() -> None:
    path = Path(__file__)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    reserved = set(RESERVED)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name == "default_rng":
                (argument,) = node.args
                assert isinstance(argument, ast.Constant) and not isinstance(argument.value, bool), node.lineno
                assert isinstance(argument.value, int) and 45_400 <= argument.value <= 45_499, node.lineno
            if name in ("check_all", "check_causal"):
                seeds = [kw.value for kw in node.keywords if kw.arg == "seed"]
                assert len(seeds) == 1, node.lineno
                assert isinstance(seeds[0], ast.Constant) and 45_400 <= seeds[0].value <= 45_499, node.lineno
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert node.value not in reserved, node.lineno
    for number in reserved:
        assert str(number) not in source
