"""Tests of the registration anchor of `horizon/zf1/lock.py` (Part D1a, rule 12): `load_anchor`, `named_digest`,
`anchor_problems`, `check_anchor` and `AnchorChecked`.

Every test runs on a fixture in `tmp_path`: ten day files (2026-06-21 to 2026-06-30) of plain bytes with distinctive
sizes, the small metadata files, a folder of records and an anchor that agrees with all of them. `SPAN_FIRST` is
monkeypatched to the Monday 2026-06-22 and `HARD_LAST` is kept. No function of `data` is patched, except in the three
tests that spy on a call or count the day files read. Every refusal below is also a leak test: its text holds no
size, no sha256 of a day file and no float of the spread record."""

from __future__ import annotations

import ast
import copy
import dataclasses
import datetime as dt
import hashlib
import json
import os
import pickle
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from horizon.zf1 import data, lock, run_pattern, skeleton

PACKAGE_DIR = Path(lock.__file__).resolve().parent
SPAN_FIRST = dt.date(2026, 6, 22)
DAYS = data.day_range(SPAN_FIRST - dt.timedelta(days=1), data.HARD_LAST)
SIZES = [70_021, 104_729, 30_011, 30_013, 30_029, 30_031, 30_047, 30_059, 30_071, 30_089]
S_REF_VALUE = 2.718281828459045
SHARE_VALUE = 0.1 / S_REF_VALUE
EXCLUDED = ("2026-04", "2026-02")
OTHER_HEX = "ab" * 32
FOURTH_HEX = "cd" * 32
DELETE = object()
CHECK_NAMES = ("horizon_zf1_check_c1.json", "horizon_zf1_check_c5.json")
DRYRUN_NAMES = ("horizon_zf1_dryrun.json", "horizon_zf1_dryrun_r1.json")
AMENDMENT_RECORD = "horizon_zf1_dryrun_a1.json"
FOUND_KEYS = {
    "density_record_sha256",
    "spread_record_sha256",
    "fold_manifest_sha256",
    "markets_sha256",
    "check_records",
    "dryrun_records",
    "file_manifest",
}


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@dataclass
class Env:
    root: Path
    anchor_path: Path
    archive: Path
    markets: Path
    density: Path
    spread: Path
    fold: Path
    records: Path
    digest: str
    anchor: dict[str, Any]
    day_names: list[str]
    day_sizes: dict[str, int]
    day_shas: dict[str, str]


def plain(doc: str) -> str:
    """The text with every placeholder replaced by plain words, as the lead fills it before the signature."""
    for form in dict.fromkeys(lock.placeholder_problems(doc)):
        doc = doc.replace(form, "plain words")
    return doc


def fill_lock(patch: pytest.MonkeyPatch) -> None:
    """Every bracket filled, the text free of placeholders, `SPAN_FIRST` a Monday and `S_REF` and `SHARE` the floats of
    the fixture's spread record."""
    values: dict[str, Any] = {
        "SPAN_FIRST": SPAN_FIRST,
        "EXCLUDED_MONTHS": EXCLUDED,
        "CLOCK_COLUMN": "transaction_time",
        "CLOCK_UNIT": "us",
        "MAKER_FEE_COLUMN": "maker_fee",
        "TAKER_FEE_COLUMN": "taker_fee",
        # the taker P key "196" is the one whose hold in rule 6 is the shortest (140 ms), so the view of the lock agrees
        "FEE_SETS": {"maker": {"P": ["20"]}, "taker": {"P": ["196"]}},
        "TAKER_EVENT_RULE": "order",
        "D_Z": 300_000,
        "D_P": {"196": 140_000},
        "REGISTERED_LEGS": ("M", "T"),
        "STRUCK_LEGS": {},
        "NON_CRYPTO": {},
        "S_REF": S_REF_VALUE,
        "SHARE": SHARE_VALUE,
    }
    for name in lock.BRACKETS:
        patch.setattr(lock, name, values.get(name, "filled"))
    assert lock.__doc__ is not None
    patch.setattr(lock, "__doc__", plain(lock.__doc__))


def signed_amendment(digest: str, **override: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "digest": digest,
        "date": "2026-12-21",
        "reason": "a defect found before the first real run",
        "how": "the owner's message",
        "signature": {"date": "2026-12-21", "digest": digest},
    }
    entry.update(override)
    return entry


def build(
    tmp_path: Path,
    patch: pytest.MonkeyPatch,
    *,
    amendment: str | None = None,
    spread: Callable[[dict[str, Any]], None] | None = None,
    spread_bytes: bytes | None = None,
) -> Env:
    """The fixture. `amendment` is None (no amendment), `"with_record"` or `"without_record"` (one signed amendment
    that names the digest of the package, with or without a dry-run record). `spread` edits the spread record's content
    before it is written and `spread_bytes` replaces its bytes, the anchor holding the sha256 of what is written."""
    fill_lock(patch)
    root = tmp_path / "env"
    root.mkdir()
    archive = root / "archive"
    names: list[str] = []
    sizes: dict[str, int] = {}
    shas: dict[str, str] = {}
    for index, day in enumerate(DAYS):
        archive.mkdir(parents=True, exist_ok=True)
        content = bytes([index + 1]) * SIZES[index]
        (archive / f"date={day.isoformat()}.trades.parquet").write_bytes(content)
        name = data.archive_day_name(day)
        names.append(name)
        sizes[name] = len(content)
        shas[name] = sha(content)
    markets, density, fold = root / "markets.json", root / "density.json", root / "fold_manifest.jsonl"
    markets.write_bytes(b'{"order_books": []}\n')
    density.write_bytes(b'{"study": "horizon-zf1", "stage": "B"}\n')
    fold.write_bytes(b'{"date": "2026-06-21"}\n')
    records = root / "records"
    records.mkdir()
    contents = {name: f'{{"record": "{name}"}}\n'.encode() for name in (*CHECK_NAMES, *DRYRUN_NAMES, AMENDMENT_RECORD)}
    for name, content in contents.items():
        (records / name).write_bytes(content)
    spread_record: dict[str, Any] = {
        "S_ref": S_REF_VALUE,
        "SHARE": SHARE_VALUE,
        "fold_manifest_sha256": sha(fold.read_bytes()),
        "markets_sha256": sha(markets.read_bytes()),
        "arguments": {"span_first": SPAN_FIRST.isoformat(), "excluded_months": sorted(EXCLUDED)},
    }
    if spread is not None:
        spread(spread_record)
    raw = json.dumps(spread_record).encode("utf-8") if spread_bytes is None else spread_bytes
    spread_path = root / "spread.json"
    spread_path.write_bytes(raw)
    digest = lock.lock_digest()
    signed = OTHER_HEX if amendment is not None else digest
    amendments: list[dict[str, Any]] = []
    if amendment is not None:
        entry = signed_amendment(digest)
        if amendment == "with_record":
            entry["dryrun_record"] = {"name": AMENDMENT_RECORD, "sha256": sha(contents[AMENDMENT_RECORD])}
        amendments.append(entry)
    anchor: dict[str, Any] = {
        "study_id": "horizon-zf1",
        "lock_digest": signed,
        "check_records": {name: sha(contents[name]) for name in CHECK_NAMES},
        "density_record_sha256": sha(density.read_bytes()),
        "spread_record_sha256": sha(raw),
        "fold_manifest_sha256": sha(fold.read_bytes()),
        "markets_sha256": sha(markets.read_bytes()),
        "file_manifest": [{"name": name, "bytes": sizes[name], "sha256": shas[name]} for name in names],
        "f1": {"lock_digest": FOURTH_HEX, "head": "e" * 40, "code_signature_record_exists": True},
        "dry_runs": [
            {"record": DRYRUN_NAMES[0], "sha256": sha(contents[DRYRUN_NAMES[0]]), "seeds": [1, 2], "outcome": "fail"},
            {"record": DRYRUN_NAMES[1], "sha256": sha(contents[DRYRUN_NAMES[1]]), "seeds": [3, 4], "outcome": "pass"},
        ],
        "signature": {"date": "2026-12-20", "digest": signed, "how": "the owner's message"},
        "amendments": amendments,
    }
    env = Env(
        root,
        root / lock.ANCHOR_NAME,
        archive,
        markets,
        density,
        spread_path,
        fold,
        records,
        digest,
        anchor,
        names,
        sizes,
        shas,
    )
    write_anchor(env, anchor)
    return env


def write_anchor(env: Env, anchor: Any) -> None:
    env.anchor_path.write_text(json.dumps(anchor, indent=1), encoding="utf-8")


def run_check(env: Env) -> lock.AnchorChecked:
    return lock.check_anchor(
        env.anchor_path,
        archive_root=env.archive,
        markets_path=env.markets,
        density_path=env.density,
        spread_path=env.spread,
        fold_manifest_path=env.fold,
        records_dir=env.records,
    )


def assert_no_leak(env: Env, text: str) -> None:
    # the 12 hex characters of the code digests that a text may show could hold five digits by chance
    for shown in (env.digest, OTHER_HEX, FOURTH_HEX):
        text = text.replace(shown[:12], "")
    for size in SIZES:
        assert str(size) not in text and f"{size:,}" not in text, size
    for name, digest in env.day_shas.items():
        assert digest not in text and digest[:12] not in text, name
    assert repr(S_REF_VALUE) not in text and repr(SHARE_VALUE) not in text


def refused(env: Env, anchor: Any = None) -> list[str]:
    """Write the anchor (or the fixture's own), run `check_anchor`, expect an `AnchorError` and return its lines."""
    if anchor is not None:
        write_anchor(env, anchor)
    with pytest.raises(lock.AnchorError) as caught:
        run_check(env)
    text = str(caught.value)
    assert_no_leak(env, text)
    assert text and "" not in text.split("\n")
    return text.split("\n")


def edit(anchor: dict[str, Any], path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    """A deep copy of `anchor` with the value at `path` replaced (or deleted when `value` is `DELETE`)."""
    result = copy.deepcopy(anchor)
    target: Any = result
    for key in path[:-1]:
        target = target[key]
    if value is DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return result


# ---------------------------------------------------------------- success, and what it returns


def test_the_fixture_agrees_with_everything_and_check_anchor_returns_an_anchor_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    checked = run_check(env)
    assert isinstance(checked, lock.AnchorChecked)
    assert checked.named_digest == env.digest
    assert dict(checked.file_manifest) == {name: (env.day_sizes[name], env.day_shas[name]) for name in env.day_names}
    assert isinstance(checked.file_manifest, MappingProxyType)
    assert len(checked.file_manifest) == 10


@pytest.mark.parametrize("kind", ["with_record", "without_record"])
def test_a_signed_amendment_names_the_digest_and_its_dry_run_record_is_optional(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, amendment=kind)
    assert env.anchor["signature"]["digest"] == OTHER_HEX != env.digest
    assert ("dryrun_record" in env.anchor["amendments"][0]) == (kind == "with_record")
    assert run_check(env).named_digest == env.digest


def test_check_anchor_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)

    def snapshot() -> dict[str, bytes]:
        return {
            str(path.relative_to(tmp_path)): path.read_bytes() for path in sorted(tmp_path.rglob("*")) if path.is_file()
        }

    before = snapshot()
    run_check(env)
    assert snapshot() == before


def test_the_manifest_days_are_the_days_of_the_skeleton_study_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the range is defined in two places (`skeleton.study_days` and `check_anchor`) and pinned equal here
    env = build(tmp_path, monkeypatch)
    expected = [data.archive_day_name(day) for day in skeleton.study_days(SPAN_FIRST)]
    assert env.day_names == expected
    assert [entry["name"] for entry in env.anchor["file_manifest"]] == expected
    assert list(run_check(env).file_manifest) == expected
    assert len(expected) == 10 and expected[0] == "date=2026-06-21.trades.parquet"


def test_the_record_names_are_the_ones_of_the_dry_run_command() -> None:
    for index in range(0, 6):
        assert lock._repeat_record_name(index) == run_pattern.record_name(0, index)
    for position in range(1, 6):
        assert lock._amendment_record_name(position) == run_pattern.record_name(position, 0)


def test_check_anchor_passes_all_seven_keys_and_the_spread_values_to_anchor_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    calls: list[tuple[Any, ...]] = []
    original = lock.anchor_problems

    def spy(anchor: Mapping[str, Any], *, digest: str, found: Mapping[str, Any], spread_values: Any) -> list[str]:
        calls.append((digest, dict(found), spread_values))
        return original(anchor, digest=digest, found=found, spread_values=spread_values)

    monkeypatch.setattr(lock, "anchor_problems", spy)
    run_check(env)
    assert len(calls) == 1
    digest, found, spread_values = calls[0]
    assert digest == env.digest
    assert set(found) == FOUND_KEYS
    assert spread_values is not None
    assert spread_values == (
        S_REF_VALUE,
        SHARE_VALUE,
        env.anchor["fold_manifest_sha256"],
        env.anchor["markets_sha256"],
        "2026-06-22",
        ["2026-02", "2026-04"],
    )
    assert set(found["check_records"]) == set(CHECK_NAMES)
    assert set(found["dryrun_records"]) == set(DRYRUN_NAMES)
    assert list(found["file_manifest"]) == env.day_names


def test_the_spread_record_is_read_once_and_never_hashed_as_a_metadata_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    resolved: list[str] = []
    hashed: list[Path] = []
    real_resolve, real_hash = data.resolve_metadata_file, data.sha256_file

    def resolve_spy(path: Path | str, what: str) -> Path:
        resolved.append(what)
        return real_resolve(path, what)

    def hash_spy(path: Path | str) -> str:
        hashed.append(Path(path))
        return real_hash(path)

    monkeypatch.setattr(data, "resolve_metadata_file", resolve_spy)
    monkeypatch.setattr(data, "sha256_file", hash_spy)
    run_check(env)
    assert resolved.count("spread record") == 1
    assert env.spread not in hashed and env.spread.resolve() not in hashed
    assert {path.name for path in hashed} >= {"markets.json", "density.json", "fold_manifest.jsonl", *CHECK_NAMES}


def test_the_day_files_are_not_read_while_span_first_is_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "SPAN_FIRST", None)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a day file was resolved")

    monkeypatch.setattr(data, "resolve_day_file", forbidden)
    monkeypatch.setattr(data, "sha256_day_file", forbidden)
    lines = refused(env)
    assert "brackets not filled: SPAN_FIRST" in lines


# ---------------------------------------------------------------- the anchor file


def test_a_missing_anchor_is_an_anchor_error_with_a_fixed_text(tmp_path: Path) -> None:
    with pytest.raises(lock.AnchorError) as caught:
        lock.load_anchor(tmp_path / "nothing.json")
    assert str(caught.value) == "the registration anchor is absent"


def test_check_anchor_on_a_missing_anchor_raises_before_it_reads_anything_else(tmp_path: Path) -> None:
    with pytest.raises(lock.AnchorError, match="absent"):
        lock.check_anchor(
            tmp_path / "nothing.json",
            archive_root=tmp_path,
            markets_path=tmp_path / "m.json",
            density_path=tmp_path / "d.json",
            spread_path=tmp_path / "s.json",
            fold_manifest_path=tmp_path / "f.json",
            records_dir=tmp_path,
        )


@pytest.mark.parametrize(
    ("content", "text"),
    [
        (b"\xff\xfe\x00", "the registration anchor cannot be read: UnicodeDecodeError"),
        (b"{not json", "the registration anchor cannot be read: JSONDecodeError"),
        (b"", "the registration anchor cannot be read: JSONDecodeError"),
        (b"[1, 2]", "the registration anchor is not a JSON object"),
        (b'"text"', "the registration anchor is not a JSON object"),
        (b"null", "the registration anchor is not a JSON object"),
        (b'{"a": 1, "a": 2}', "the registration anchor repeats a key in an object"),
        (b'{"f1": {"head": "x", "head": "y"}}', "the registration anchor repeats a key in an object"),
        (b'{"amendments": [{"digest": 1, "digest": 2}]}', "the registration anchor repeats a key in an object"),
    ],
)
def test_an_anchor_that_cannot_be_read_is_an_anchor_error_with_a_fixed_text_and_a_class_name_only(
    content: bytes, text: str, tmp_path: Path
) -> None:
    path = tmp_path / "anchor.json"
    path.write_bytes(content)
    with pytest.raises(lock.AnchorError) as caught:
        lock.load_anchor(path)
    assert str(caught.value) == text


def test_an_anchor_with_distinct_keys_is_read_as_the_json_object(tmp_path: Path) -> None:
    path = tmp_path / "anchor.json"
    path.write_text('{"a": 1, "b": {"a": 2}, "c": [{"a": 3}]}', encoding="utf-8")
    assert lock.load_anchor(path) == {"a": 1, "b": {"a": 2}, "c": [{"a": 3}]}


def test_a_refused_path_is_a_data_error_that_is_not_an_anchor_error(tmp_path: Path) -> None:
    parquet = tmp_path / "anchor.parquet"
    parquet.write_bytes(b"{}")
    with pytest.raises(data.DataError) as caught:
        lock.load_anchor(parquet)
    assert type(caught.value) is data.DataError and "day file" in str(caught.value)
    dangling = tmp_path / "dangling.json"
    os.symlink(tmp_path / "nowhere.json", dangling)
    with pytest.raises(data.DataError) as caught:
        lock.load_anchor(dangling)
    assert type(caught.value) is data.DataError


def test_the_docstring_of_load_anchor_lists_every_field_and_every_nested_key() -> None:
    doc = lock.load_anchor.__doc__
    assert doc is not None
    for field in (*lock.ANCHOR_FIELDS, "code_signature_record_exists", "head", "seeds", "outcome", "how", "reason"):
        assert f"`{field}`" in doc or f'"{field}"' in doc, field
    assert lock.ANCHOR_NAME == "horizon_zf1_registration.json"
    assert lock.ANCHOR_FIELDS == (
        "study_id",
        "lock_digest",
        "check_records",
        "density_record_sha256",
        "spread_record_sha256",
        "fold_manifest_sha256",
        "markets_sha256",
        "file_manifest",
        "f1",
        "dry_runs",
        "signature",
        "amendments",
    )


# ---------------------------------------------------------------- named_digest


def test_the_digest_named_without_an_amendment_is_the_one_of_the_signature() -> None:
    anchor = {"signature": {"date": "d", "digest": OTHER_HEX, "how": "h"}, "amendments": []}
    assert lock.named_digest(anchor) == (OTHER_HEX, [])


def test_the_newest_signed_amendment_names_the_digest() -> None:
    anchor = {
        "signature": {"date": "d", "digest": OTHER_HEX, "how": "h"},
        "amendments": [signed_amendment(FOURTH_HEX), signed_amendment("12" * 32)],
    }
    assert lock.named_digest(anchor) == ("12" * 32, [])


def test_an_unsigned_amendment_in_the_middle_does_not_stop_a_later_signed_one_from_being_named() -> None:
    unsigned = signed_amendment(FOURTH_HEX, signature={"date": "2026-12-21", "digest": OTHER_HEX})
    anchor = {
        "signature": {"date": "d", "digest": OTHER_HEX, "how": "h"},
        "amendments": [signed_amendment("12" * 32), unsigned, signed_amendment("34" * 32)],
    }
    assert lock.named_digest(anchor) == (
        "34" * 32,
        ["amendment 2: the signature names another digest than the amendment"],
    )
    # an unsigned last amendment is never accepted: the earlier signed one stays named
    anchor["amendments"] = [signed_amendment("12" * 32), unsigned]
    assert lock.named_digest(anchor) == (
        "12" * 32,
        ["amendment 2: the signature names another digest than the amendment"],
    )


@pytest.mark.parametrize(
    ("entry", "line"),
    [
        (signed_amendment(FOURTH_HEX, reason=""), "amendment 1: a digest, a date, a reason and a how are required"),
        (signed_amendment(FOURTH_HEX, how="  "), "amendment 1: a digest, a date, a reason and a how are required"),
        (signed_amendment(FOURTH_HEX, date=5), "amendment 1: a digest, a date, a reason and a how are required"),
        (signed_amendment("xyz"), "amendment 1: a digest, a date, a reason and a how are required"),
        ("text", "amendment 1: a digest, a date, a reason and a how are required"),
        (
            signed_amendment(FOURTH_HEX, signature={"date": "", "digest": FOURTH_HEX}),
            "amendment 1: the owner's signature is missing or incomplete (a date and a digest are needed)",
        ),
        (
            signed_amendment(FOURTH_HEX, signature={"date": "d", "digest": "short"}),
            "amendment 1: the owner's signature is missing or incomplete (a date and a digest are needed)",
        ),
        (
            signed_amendment(FOURTH_HEX, signature=None),
            "amendment 1: the owner's signature is missing or incomplete (a date and a digest are needed)",
        ),
        (
            signed_amendment(FOURTH_HEX, signature={"date": "d", "digest": "12" * 32}),
            "amendment 1: the signature names another digest than the amendment",
        ),
    ],
)
def test_an_amendment_that_fails_a_condition_is_a_problem_and_never_named(entry: Any, line: str) -> None:
    anchor = {"signature": {"date": "d", "digest": OTHER_HEX, "how": "h"}, "amendments": [entry]}
    assert lock.named_digest(anchor) == (OTHER_HEX, [line])


@pytest.mark.parametrize(
    "signature",
    [
        None,
        {},
        {"date": "d", "digest": OTHER_HEX},
        {"date": "", "digest": OTHER_HEX, "how": "h"},
        {"date": "d", "digest": OTHER_HEX.upper(), "how": "h"},
        {"date": "d", "digest": OTHER_HEX, "how": " "},
        "signed",
    ],
)
def test_a_signature_that_is_incomplete_names_nothing(signature: Any) -> None:
    named, problems = lock.named_digest({"signature": signature, "amendments": []})
    assert named is None
    assert problems == [
        "anchor: the owner's signature is missing or incomplete (a date, a digest and a how are needed)"
    ]


def test_amendments_that_are_not_a_list_are_a_problem() -> None:
    anchor = {"signature": {"date": "d", "digest": OTHER_HEX, "how": "h"}, "amendments": "none"}
    assert lock.named_digest(anchor) == (OTHER_HEX, ["anchor amendments is not a list"])
    assert lock.named_digest({"signature": anchor["signature"]}) == (OTHER_HEX, ["anchor amendments is not a list"])


# ---------------------------------------------------------------- anchor_problems on its own


def test_an_anchor_that_agrees_has_no_problem_and_a_key_absent_from_found_is_not_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    assert lock.anchor_problems(env.anchor, digest=env.digest, found={}, spread_values=None) == []


def test_each_key_of_found_is_compared_on_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)

    def problems(found: dict[str, Any]) -> list[str]:
        return lock.anchor_problems(env.anchor, digest=env.digest, found=found, spread_values=None)

    assert problems({"markets_sha256": env.anchor["markets_sha256"]}) == []
    assert problems({"markets_sha256": OTHER_HEX}) == ["the anchor's markets_sha256 differs from the file found"]
    assert problems({"markets_sha256": None}) == ["the anchor's markets_sha256 differs from the file found"]
    assert problems({"check_records": dict(env.anchor["check_records"])}) == []
    assert problems({"check_records": {CHECK_NAMES[0]: None, CHECK_NAMES[1]: OTHER_HEX}}) == [
        f"check record {CHECK_NAMES[0]} is missing",
        f"check record {CHECK_NAMES[1]} differs from the anchor",
    ]
    # a name that the found mapping does not hold at all is missing too
    assert problems({"check_records": {}}) == [f"check record {name} is missing" for name in CHECK_NAMES]
    assert problems({"dryrun_records": {DRYRUN_NAMES[0]: env.anchor["dry_runs"][0]["sha256"]}}) == [
        f"dry-run record {DRYRUN_NAMES[1]} is missing"
    ]
    manifest = {name: (env.day_sizes[name], env.day_shas[name]) for name in env.day_names}
    assert problems({"file_manifest": manifest}) == []


def test_a_found_manifest_is_compared_name_by_name_both_ways(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    first, second, third = env.day_names[:3]
    manifest: dict[str, Any] = {name: (env.day_sizes[name], env.day_shas[name]) for name in env.day_names}
    manifest[first] = None
    manifest[second] = (env.day_sizes[second] + 1, env.day_shas[second])
    manifest[third] = (env.day_sizes[third], OTHER_HEX)
    del manifest[env.day_names[3]]
    manifest["date=2026-07-01.trades.parquet"] = (1, OTHER_HEX)
    found = {"file_manifest": manifest}
    assert lock.anchor_problems(env.anchor, digest=env.digest, found=found, spread_values=None) == [
        f"day file {first} is missing",
        f"day file {second}: the size differs from the anchor manifest",
        f"day file {third}: the sha256 differs from the anchor manifest",
        f"day file {env.day_names[3]} is in the anchor manifest and was not read",
        "day file date=2026-07-01.trades.parquet is read and is not in the anchor manifest",
    ]


# ---------------------------------------------------------------- the fields of the anchor, one test per kind


def case(path: tuple[Any, ...], value: Any, line: str, name: str) -> Any:
    return pytest.param(path, value, line, id=name)


MANIFEST_0 = "anchor field file_manifest[0]"
MANIFEST_1 = "anchor field file_manifest[1]"
F1 = "anchor field f1"
DRYRUN_0 = "anchor field dry_runs[0]"
DRYRUN_1 = "anchor field dry_runs[1]"
AMENDMENT_1 = "anchor field amendments[1]"
S_REF_LINE = "the spread record's S_ref is missing or not a number"
SHARE_LINE = "the spread record's SHARE is missing or not a number"

SCHEMA_CASES = [
    case(("markets_sha256",), DELETE, "anchor field markets_sha256 is missing", "field-missing"),
    case(("f1",), DELETE, "anchor field f1 is missing", "f1-missing"),
    case(("extra",), 1, "anchor field extra is not in the table", "field-extra"),
    case(("lock_digest",), "XYZ", "anchor field lock_digest is not 64 lowercase hex", "lock-digest-short"),
    case(("lock_digest",), OTHER_HEX.upper(), "anchor field lock_digest is not 64 lowercase hex", "lock-digest-upper"),
    case(("lock_digest",), 5, "anchor field lock_digest is not 64 lowercase hex", "lock-digest-int"),
    case(("density_record_sha256",), "q" * 64, "anchor field density_record_sha256 is not 64 lowercase hex", "density"),
    case(("spread_record_sha256",), None, "anchor field spread_record_sha256 is not 64 lowercase hex", "spread"),
    case(("fold_manifest_sha256",), "ab", "anchor field fold_manifest_sha256 is not 64 lowercase hex", "fold"),
    case(("markets_sha256",), "AB" * 32, "anchor field markets_sha256 is not 64 lowercase hex", "markets"),
    case(("check_records",), {}, "anchor field check_records is not an object with at least one entry", "checks-empty"),
    case(("check_records",), [], "anchor field check_records is not an object with at least one entry", "checks-list"),
    case(
        ("check_records", "sub/x.json"),
        OTHER_HEX,
        "anchor field check_records: sub/x.json is not a plain file name ending in .json",
        "checks-slash",
    ),
    case(
        ("check_records", "x.txt"),
        OTHER_HEX,
        "anchor field check_records: x.txt is not a plain file name ending in .json",
        "checks-suffix",
    ),
    case(
        ("check_records", CHECK_NAMES[0]),
        "nothex",
        f"anchor field check_records: the sha256 of {CHECK_NAMES[0]} is not 64 lowercase hex",
        "checks-sha",
    ),
    case(("file_manifest",), {}, "anchor field file_manifest is not a list", "manifest-object"),
    case(("file_manifest", 0, "bytes"), DELETE, MANIFEST_0 + ": the key bytes is missing", "manifest-key"),
    case(("file_manifest", 0, "extra"), 1, MANIFEST_0 + ": the key extra is not in the table", "manifest-extra"),
    case(("file_manifest", 1), "text", MANIFEST_1 + " is not an object", "manifest-entry-text"),
    case(("file_manifest", 1, "bytes"), True, MANIFEST_1 + ": bytes is not an integer above 0", "bytes-bool"),
    case(("file_manifest", 1, "bytes"), 0, MANIFEST_1 + ": bytes is not an integer above 0", "bytes-zero"),
    case(("file_manifest", 1, "bytes"), -4, MANIFEST_1 + ": bytes is not an integer above 0", "bytes-negative"),
    case(("file_manifest", 1, "bytes"), "5", MANIFEST_1 + ": bytes is not an integer above 0", "bytes-text"),
    case(("file_manifest", 1, "bytes"), 5.0, MANIFEST_1 + ": bytes is not an integer above 0", "bytes-float"),
    case(("file_manifest", 1, "sha256"), "x", MANIFEST_1 + ": sha256 is not 64 lowercase hex", "manifest-sha"),
    case(("file_manifest", 1, "name"), "", MANIFEST_1 + ": name is not a text", "manifest-name-empty"),
    case(("file_manifest", 1, "name"), 7, MANIFEST_1 + ": name is not a text", "manifest-name-int"),
    case(("f1",), [], F1 + " is not an object", "f1-list"),
    case(("f1", "head"), DELETE, F1 + ": the key head is missing", "f1-head-missing"),
    case(("f1", "extra"), 1, F1 + ": the key extra is not in the table", "f1-extra"),
    case(("f1", "lock_digest"), "x", F1 + ": lock_digest is not 64 lowercase hex", "f1-digest"),
    case(("f1", "head"), "e" * 39, F1 + ": head is not 40 lowercase hex", "f1-head-short"),
    case(("f1", "head"), "E" * 40, F1 + ": head is not 40 lowercase hex", "f1-head-upper"),
    case(("f1", "head"), "e" * 64, F1 + ": head is not 40 lowercase hex", "f1-head-long"),
    case(("f1", "code_signature_record_exists"), "yes", F1 + ": code_signature_record_exists is not a bool", "f1-bool"),
    case(("f1", "code_signature_record_exists"), 1, F1 + ": code_signature_record_exists is not a bool", "f1-int"),
    case(("dry_runs",), [], "anchor field dry_runs is not a list with at least one entry", "dryruns-empty"),
    case(("dry_runs",), {}, "anchor field dry_runs is not a list with at least one entry", "dryruns-object"),
    case(("dry_runs", 0, "outcome"), DELETE, DRYRUN_0 + ": the key outcome is missing", "dryrun-key"),
    case(("dry_runs", 1, "extra"), 1, DRYRUN_1 + ": the key extra is not in the table", "dryrun-extra"),
    case(
        ("dry_runs", 1, "record"),
        "horizon_zf1_dryrun_r2.json",
        DRYRUN_1 + ": record is not horizon_zf1_dryrun_r1.json",
        "dryrun-record-second",
    ),
    case(
        ("dry_runs", 0, "record"),
        "horizon_zf1_dryrun_r1.json",
        DRYRUN_0 + ": record is not horizon_zf1_dryrun.json",
        "dryrun-record-first",
    ),
    case(("dry_runs", 0, "sha256"), "x", DRYRUN_0 + ": sha256 is not 64 lowercase hex", "dryrun-sha"),
    case(("dry_runs", 0, "seeds"), [], DRYRUN_0 + ": seeds is not a non-empty list of integers", "seeds-empty"),
    case(("dry_runs", 0, "seeds"), [True], DRYRUN_0 + ": seeds is not a non-empty list of integers", "seeds-bool"),
    case(("dry_runs", 0, "seeds"), [1.5], DRYRUN_0 + ": seeds is not a non-empty list of integers", "seeds-float"),
    case(("dry_runs", 0, "seeds"), "12", DRYRUN_0 + ": seeds is not a non-empty list of integers", "seeds-text"),
    case(("dry_runs", 1, "outcome"), "PASS", DRYRUN_1 + ": outcome is not pass or fail", "outcome-case"),
    case(("dry_runs", 1, "outcome"), True, DRYRUN_1 + ": outcome is not pass or fail", "outcome-bool"),
    case(("signature", "how"), DELETE, "anchor field signature: the key how is missing", "signature-key"),
    case(("signature", "extra"), 1, "anchor field signature: the key extra is not in the table", "signature-extra"),
    case(("signature",), "signed", "anchor field signature is not an object", "signature-text"),
    case(("amendments",), DELETE, "anchor field amendments is missing", "amendments-missing"),
]


@pytest.mark.parametrize(("path", "value", "line"), SCHEMA_CASES)
def test_a_field_that_is_missing_extra_or_of_the_wrong_form_is_a_problem_by_its_line(
    path: tuple[Any, ...], value: Any, line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    assert line in refused(env, edit(env.anchor, path, value))


AMENDMENT_CASES = [
    case(
        ("amendments", 0, "reason"),
        DELETE,
        "anchor field amendments[1]: the key reason is missing",
        "amendment-key",
    ),
    case(("amendments", 0, "extra"), 1, AMENDMENT_1 + ": the key extra is not in the table", "amendment-extra"),
    case(("amendments", 0), "text", AMENDMENT_1 + " is not an object", "amendment-text"),
    case(
        ("amendments", 0, "signature", "extra"),
        1,
        "anchor field amendments[1] signature: the key extra is not in the table",
        "amendment-signature-extra",
    ),
    case(
        ("amendments", 0, "signature", "date"),
        DELETE,
        "anchor field amendments[1] signature: the key date is missing",
        "amendment-signature-key",
    ),
    case(
        ("amendments", 0, "dryrun_record", "name"),
        DELETE,
        "anchor field amendments[1] dryrun_record: the key name is missing",
        "dryrun-record-key",
    ),
    case(
        ("amendments", 0, "dryrun_record", "extra"),
        1,
        "anchor field amendments[1] dryrun_record: the key extra is not in the table",
        "dryrun-record-extra",
    ),
    case(
        ("amendments", 0, "dryrun_record", "name"),
        "horizon_zf1_dryrun_a2.json",
        "anchor field amendments[1] dryrun_record: the name is not horizon_zf1_dryrun_a1.json",
        "dryrun-record-name",
    ),
    case(
        ("amendments", 0, "dryrun_record", "sha256"),
        "x",
        "anchor field amendments[1] dryrun_record: sha256 is not 64 lowercase hex",
        "dryrun-record-sha",
    ),
    case(("amendments", 0, "dryrun_record"), [], AMENDMENT_1 + " dryrun_record is not an object", "dryrun-record-list"),
    case(
        ("amendments", 0, "reason"),
        "",
        "amendment 1: a digest, a date, a reason and a how are required",
        "amendment-reason-empty",
    ),
    case(
        ("amendments", 0, "signature", "digest"),
        OTHER_HEX,
        "amendment 1: the signature names another digest than the amendment",
        "amendment-unsigned",
    ),
]


@pytest.mark.parametrize(("path", "value", "line"), AMENDMENT_CASES)
def test_the_keys_of_an_amendment_and_of_its_dry_run_record_are_exactly_the_table(
    path: tuple[Any, ...], value: Any, line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, amendment="with_record")
    assert line in refused(env, edit(env.anchor, path, value))


def test_a_bare_anchor_without_the_optional_dry_run_record_has_no_problem_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, amendment="without_record")
    assert "dryrun_record" not in env.anchor["amendments"][0]
    assert lock.anchor_problems(env.anchor, digest=env.digest, found={}, spread_values=None) == []


def test_the_study_id_must_be_horizon_zf1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    assert "the anchor's study_id is not horizon-zf1" in refused(env, edit(env.anchor, ("study_id",), "horizon-zf2"))


# ---------------------------------------------------------------- what is found against the anchor


def test_a_digest_that_the_owner_did_not_sign_is_a_problem_by_its_first_12_hex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    anchor = edit(edit(env.anchor, ("lock_digest",), OTHER_HEX), ("signature", "digest"), OTHER_HEX)
    lines = refused(env, anchor)
    assert f"the lock digest {env.digest[:12]} differs from the digest the owner signed, {OTHER_HEX[:12]}" in lines
    assert not any(env.digest in line or OTHER_HEX in line for line in lines)


def test_the_newest_signed_amendment_must_name_the_digest_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, amendment="with_record")
    anchor = edit(env.anchor, ("amendments", 0, "digest"), FOURTH_HEX)
    anchor = edit(anchor, ("amendments", 0, "signature", "digest"), FOURTH_HEX)
    lines = refused(env, anchor)
    assert f"the lock digest {env.digest[:12]} differs from the digest the owner signed, {FOURTH_HEX[:12]}" in lines


def test_the_lock_digest_field_must_be_the_digest_of_the_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    lines = refused(env, edit(env.anchor, ("lock_digest",), OTHER_HEX))
    assert "the anchor's lock_digest differs from the digest named by the owner's signature" in lines
    assert len(lines) == 1


@pytest.mark.parametrize(
    "field", ["density_record_sha256", "spread_record_sha256", "fold_manifest_sha256", "markets_sha256"]
)
def test_a_sha256_field_that_differs_from_the_file_found_is_a_problem_by_its_field_name(
    field: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    lines = refused(env, edit(env.anchor, (field,), OTHER_HEX))
    assert f"the anchor's {field} differs from the file found" in lines
    assert not any(OTHER_HEX in line for line in lines)


@pytest.mark.parametrize("kind", ["check", "dry-run"])
@pytest.mark.parametrize("fault", ["missing", "differs"])
def test_a_record_that_is_missing_or_differs_is_a_problem_by_its_name(
    kind: str, fault: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    name = CHECK_NAMES[1] if kind == "check" else DRYRUN_NAMES[1]
    if fault == "missing":
        (env.records / name).unlink()
        expected = f"{kind} record {name} is missing"
    else:
        (env.records / name).write_bytes(b"changed\n")
        expected = f"{kind} record {name} differs from the anchor"
    lines = refused(env)
    assert expected in lines
    assert len(lines) == 1


@pytest.mark.parametrize("fault", ["missing", "differs"])
def test_the_dry_run_record_of_an_amendment_is_compared_too(
    fault: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, amendment="with_record")
    if fault == "missing":
        (env.records / AMENDMENT_RECORD).unlink()
    else:
        (env.records / AMENDMENT_RECORD).write_bytes(b"changed\n")
    what = "is missing" if fault == "missing" else "differs from the anchor"
    expected = f"dry-run record {AMENDMENT_RECORD} " + what
    assert refused(env) == [expected]


def test_the_last_dry_run_must_have_passed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    assert env.anchor["dry_runs"][0]["outcome"] == "fail"  # an earlier failed dry run is the history, not a problem
    lines = refused(env, edit(env.anchor, ("dry_runs", 1, "outcome"), "fail"))
    assert lines == ["the last dry run did not pass"]


def test_a_day_file_that_is_missing_is_a_problem_by_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    (env.archive / "date=2026-06-25.trades.parquet").unlink()
    assert refused(env) == ["day file date=2026-06-25.trades.parquet is missing"]


def test_a_day_file_whose_size_differs_from_the_manifest_is_a_problem_by_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    name = env.day_names[4]
    anchor = edit(env.anchor, ("file_manifest", 4, "bytes"), env.day_sizes[name] + 1)
    assert refused(env, anchor) == [f"day file {name}: the size differs from the anchor manifest"]


def test_a_day_file_whose_sha256_differs_from_the_manifest_is_a_problem_by_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    name = env.day_names[4]
    anchor = edit(env.anchor, ("file_manifest", 4, "sha256"), OTHER_HEX)
    assert refused(env, anchor) == [f"day file {name}: the sha256 differs from the anchor manifest"]


def test_a_day_file_with_the_same_size_and_other_bytes_differs_by_its_sha256_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    path = env.archive / "date=2026-06-25.trades.parquet"
    path.write_bytes(b"\xff" * path.stat().st_size)
    assert refused(env) == [f"day file {env.day_names[4]}: the sha256 differs from the anchor manifest"]


def test_a_day_that_the_manifest_lacks_and_a_name_that_is_not_a_day_of_the_span_are_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    short = copy.deepcopy(env.anchor)
    removed = short["file_manifest"].pop(7)
    assert refused(env, short) == [f"day file {removed['name']} is read and is not in the anchor manifest"]
    longer = copy.deepcopy(env.anchor)
    longer["file_manifest"].insert(0, {"name": "date=2026-06-20.trades.parquet", "bytes": 5, "sha256": OTHER_HEX})
    assert refused(env, longer) == [
        "day file date=2026-06-20.trades.parquet is in the anchor manifest and was not read"
    ]


def test_a_manifest_name_that_occurs_twice_is_a_problem_by_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    anchor = copy.deepcopy(env.anchor)
    anchor["file_manifest"].append(copy.deepcopy(anchor["file_manifest"][0]))
    assert f"anchor field file_manifest[10]: the name {env.day_names[0]} occurs twice" in refused(env, anchor)


def test_a_bracket_still_none_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "CLOCK_UNIT", None)
    monkeypatch.setattr(lock, "OUTPUT_PATH", None)
    assert refused(env) == ["brackets not filled: CLOCK_UNIT, OUTPUT_PATH"]


def test_a_placeholder_still_in_the_text_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "__doc__", "a [first] and a [second] one, with [-CLIP, CLIP] kept")
    assert refused(env) == ["the lock text still holds placeholders: [first]; [second]"]


def test_a_hold_that_disagrees_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "D_Z", 150_000)
    assert refused(env) == ["holds that disagree: VIEW_T_HOLDS_US, PLANT_T_LEAD_US"]


def test_legs_that_disagree_are_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "STRUCK_LEGS", {"M": "C4"})
    assert refused(env) == ["legs that disagree: leg M is both registered and struck"]


def test_a_span_first_that_is_not_a_monday_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "SPAN_FIRST", dt.date(2026, 6, 23))
    assert "SPAN_FIRST is not a Monday" in refused(env)


def test_a_span_first_that_is_not_a_date_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "SPAN_FIRST", "2026-06-22")
    assert refused(env) == ["SPAN_FIRST is not a date"]


# ---------------------------------------------------------------- the spread record against the lock and the anchor


def test_s_ref_and_share_of_the_lock_are_compared_exactly_as_floats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    monkeypatch.setattr(lock, "S_REF", S_REF_VALUE + 1e-15)
    assert refused(env) == ["S_REF differs from the spread record"]
    monkeypatch.setattr(lock, "S_REF", S_REF_VALUE)
    monkeypatch.setattr(lock, "SHARE", round(SHARE_VALUE, 6))
    assert refused(env) == ["SHARE differs from the spread record"]


def spread_case(edit_record: Callable[[dict[str, Any]], None], line: str, name: str) -> Any:
    return pytest.param(edit_record, line, id=name)


@pytest.mark.parametrize(
    ("edit_record", "line"),
    [
        spread_case(
            lambda record: record.update(fold_manifest_sha256=OTHER_HEX),
            "the spread record's fold_manifest_sha256 differs from the anchor's",
            "fold",
        ),
        spread_case(
            lambda record: record.update(markets_sha256=OTHER_HEX),
            "the spread record's markets_sha256 differs from the anchor's",
            "markets",
        ),
        spread_case(
            lambda record: record["arguments"].update(span_first="2026-06-15"),
            "the spread record's span_first differs from SPAN_FIRST",
            "span",
        ),
        spread_case(
            lambda record: record["arguments"].update(excluded_months=["2026-02"]),
            "the spread record's excluded_months differ from EXCLUDED_MONTHS",
            "excluded",
        ),
    ],
)
def test_the_spread_record_must_agree_with_the_anchor_and_with_the_span_of_the_lock(
    edit_record: Callable[[dict[str, Any]], None], line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, spread=edit_record)
    assert refused(env) == [line]


def test_the_excluded_months_are_compared_as_sorted_lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # the lock holds ("2026-04", "2026-02") and the record the sorted list
    env = build(tmp_path, monkeypatch)
    assert lock.EXCLUDED_MONTHS == ("2026-04", "2026-02")
    assert json.loads(env.spread.read_text())["arguments"]["excluded_months"] == ["2026-02", "2026-04"]
    run_check(env)


@pytest.mark.parametrize(
    ("edit_record", "line"),
    [
        spread_case(lambda record: record.pop("S_ref"), S_REF_LINE, "s-ref"),
        spread_case(lambda record: record.update(S_ref=True), S_REF_LINE, "bool"),
        spread_case(lambda record: record.update(SHARE=None), SHARE_LINE, "share"),
        spread_case(
            lambda record: record.update(SHARE="0.0367"),
            "the spread record's SHARE is missing or not a number",
            "share-text",
        ),
        spread_case(
            lambda record: record.update(fold_manifest_sha256="xyz"),
            "the spread record's fold_manifest_sha256 is missing or not 64 lowercase hex",
            "fold",
        ),
        spread_case(
            lambda record: record.pop("markets_sha256"),
            "the spread record's markets_sha256 is missing or not 64 lowercase hex",
            "markets",
        ),
        spread_case(
            lambda record: record.pop("arguments"),
            "the spread record's arguments.span_first is missing or not a text",
            "arguments",
        ),
        spread_case(
            lambda record: record["arguments"].update(span_first=20260622),
            "the spread record's arguments.span_first is missing or not a text",
            "span-int",
        ),
        spread_case(
            lambda record: record["arguments"].update(excluded_months="2026-02"),
            "the spread record's arguments.excluded_months is missing or not a list of texts",
            "excluded-text",
        ),
        spread_case(
            lambda record: record["arguments"].update(excluded_months=[202602]),
            "the spread record's arguments.excluded_months is missing or not a list of texts",
            "excluded-int",
        ),
    ],
)
def test_a_spread_record_field_that_is_missing_or_mistyped_is_a_problem_not_an_exception(
    edit_record: Callable[[dict[str, Any]], None], line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, spread=edit_record)
    lines = refused(env)
    assert line in lines
    # with no usable spread values nothing of S_REF or SHARE is compared
    assert not any("differs from the spread record" in text for text in lines)


@pytest.mark.parametrize("raw", [b"\xff\xfe", b"{broken", b""])
def test_a_spread_record_that_is_not_json_is_a_problem(
    raw: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, spread_bytes=raw)
    assert refused(env) == ["the spread record is not valid JSON"]


def test_a_spread_record_that_is_not_an_object_is_reported_by_every_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch, spread_bytes=b"[1, 2]")
    lines = refused(env)
    for field in ("S_ref", "SHARE", "fold_manifest_sha256", "markets_sha256"):
        assert any(f"the spread record's {field} is missing" in line for line in lines), field
    assert any("arguments.span_first" in line for line in lines)
    assert any("arguments.excluded_months" in line for line in lines)


# ---------------------------------------------------------------- DataError of the guards propagates, nothing leaks


def test_a_refused_or_missing_metadata_file_is_a_data_error_that_is_not_an_anchor_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    parquet = env.root / "markets.parquet"
    parquet.write_bytes(b"{}")
    for name in ("markets", "density", "spread", "fold"):
        saved = getattr(env, name)
        setattr(env, name, parquet)
        with pytest.raises(data.DataError) as caught:
            run_check(env)
        assert type(caught.value) is data.DataError, name
        setattr(env, name, env.root / "missing.json")
        with pytest.raises(data.DataError) as caught:
            run_check(env)
        assert type(caught.value) is data.DataError, name
        setattr(env, name, saved)
    run_check(env)


def test_a_day_file_that_is_a_link_to_another_day_is_a_data_error_that_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    path = env.archive / "date=2026-06-25.trades.parquet"
    other = env.archive / "date=2026-06-26.trades.parquet"
    path.unlink()
    os.symlink(other, path)
    with pytest.raises(data.DataError) as caught:
        run_check(env)
    assert type(caught.value) is data.DataError
    assert "not a regular file at its own day name" in str(caught.value)


def test_a_record_that_is_a_link_that_does_not_resolve_is_a_data_error_that_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    path = env.records / CHECK_NAMES[0]
    path.unlink()
    os.symlink(env.root / "nowhere.json", path)
    with pytest.raises(data.DataError) as caught:
        run_check(env)
    assert type(caught.value) is data.DataError


def test_no_text_of_a_failure_holds_a_size_a_day_file_sha256_or_a_float_of_the_spread_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    anchor = copy.deepcopy(env.anchor)
    for entry in anchor["file_manifest"]:
        entry["bytes"] += 7
        entry["sha256"] = OTHER_HEX
    monkeypatch.setattr(lock, "S_REF", S_REF_VALUE * 2)
    monkeypatch.setattr(lock, "SHARE", SHARE_VALUE * 2)
    lines = refused(env, anchor)  # the leak check is inside `refused`
    assert sum("the size differs" in line for line in lines) == 10
    assert sum("the sha256 differs" in line for line in lines) == 10
    assert "S_REF differs from the spread record" in lines and "SHARE differs from the spread record" in lines


# ---------------------------------------------------------------- AnchorChecked


def test_a_direct_construction_without_the_token_raises_type_error() -> None:
    for token in (object(), None, "_TOKEN", 0, lock):
        with pytest.raises(TypeError):
            lock.AnchorChecked(token, {}, "x")
    with pytest.raises(TypeError):
        lock.AnchorChecked({}, "x")  # type: ignore[call-arg]


def test_the_token_is_not_stored_and_the_object_is_frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checked = run_check(build(tmp_path, monkeypatch))
    assert not any(getattr(checked, name, None) is lock._TOKEN for name in dir(checked))
    assert set(type(checked).__slots__) == {"file_manifest", "named_digest"}
    with pytest.raises(AttributeError):
        checked.file_manifest = {}  # type: ignore[misc]
    with pytest.raises(AttributeError):
        checked.named_digest = "x"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        checked.other = 1  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        del checked.named_digest
    with pytest.raises(TypeError):
        checked.file_manifest["date=2026-06-21.trades.parquet"] = (1, "x")  # type: ignore[index]


def test_replace_copy_deepcopy_and_pickle_cannot_build_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = run_check(build(tmp_path, monkeypatch))
    with pytest.raises(TypeError):
        dataclasses.replace(checked, named_digest="x")  # type: ignore[type-var]
    with pytest.raises(TypeError):
        copy.copy(checked)
    with pytest.raises(TypeError):
        copy.deepcopy(checked)
    with pytest.raises(TypeError):
        pickle.dumps(checked)


def test_the_repr_holds_a_count_and_12_hex_of_the_code_digest_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build(tmp_path, monkeypatch)
    text = repr(run_check(env))
    assert text == f"AnchorChecked(files=10, named_digest={env.digest[:12]})"
    assert_no_leak(env, text)


def test_the_docstring_of_anchor_checked_lists_what_part_d2_still_checks() -> None:
    doc = lock.AnchorChecked.__doc__
    assert doc is not None
    flat = " ".join(doc.split())
    for phrase in (
        "no result record exists in the output folder or in `records/`",
        "the attempts file of neither place marks a first real run",
        "the environment attestation of a clean tree",
        "the fold day files",
    ):
        assert phrase in flat, phrase


# ------------------------------------------------------- the token and the class are used only where they may be


def token_uses(source: str) -> list[int]:
    """The lines where `_TOKEN` appears as a name, as an attribute or as a string (`getattr(lock, "_TOKEN")`)."""
    out: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and node.id == "_TOKEN":
            out.append(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == "_TOKEN":
            out.append(node.lineno)
        elif isinstance(node, ast.Constant) and node.value == "_TOKEN":
            out.append(node.lineno)
    return out


def anchor_checked_calls(source: str) -> list[str | None]:
    """The name of the enclosing function of each call `AnchorChecked(...)` or `x.AnchorChecked(...)` (None at module
    level)."""
    found: list[str | None] = []

    def visit(node: ast.AST, enclosing: str | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            enclosing = node.name
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == "AnchorChecked") or (
                isinstance(func, ast.Attribute) and func.attr == "AnchorChecked"
            ):
                found.append(enclosing)
        for child in ast.iter_child_nodes(node):
            visit(child, enclosing)

    visit(ast.parse(source), None)
    return found


def test_the_analysis_sees_each_form_it_names() -> None:
    assert token_uses("x = _TOKEN") == [1]
    assert token_uses("x = lock._TOKEN") == [1]
    assert token_uses("x = getattr(lock, '_TOKEN')") == [1]
    assert token_uses("x = _TOKENS + '_TOKEN_2'") == []
    assert anchor_checked_calls("def f():\n    return AnchorChecked(1)\n") == ["f"]
    assert anchor_checked_calls("x = lock.AnchorChecked(1)\n") == [None]
    assert anchor_checked_calls("def f():\n    def g():\n        return AnchorChecked()\n") == ["g"]
    assert anchor_checked_calls("x = AnchorChecked\ndef f(a: AnchorChecked) -> AnchorChecked: ...\n") == []


def test_the_token_appears_only_in_lock_py_and_the_class_is_called_only_inside_check_anchor() -> None:
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.name == "lock.py":
            assert token_uses(source), "lock.py must use its own token"
            assert anchor_checked_calls(source) == ["check_anchor"]
        else:
            assert token_uses(source) == [], path.name
            assert anchor_checked_calls(source) == [], path.name
            assert "AnchorChecked" not in {
                node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant)
            }, path.name
