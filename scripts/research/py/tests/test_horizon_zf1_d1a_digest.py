"""Tests of `lock.lock_digest` (Part D1a): the sha256 of the package files, built as the text's header says, over
fixture folders written into `tmp_path`."""

from __future__ import annotations

import hashlib
from pathlib import Path

from horizon.zf1 import lock, run


def by_hand(files: list[tuple[str, bytes]]) -> str:
    """The digest written out step by step: for each file in the order given, its name in UTF-8, a NUL byte, its bytes
    and a NUL byte."""
    digest = hashlib.sha256()
    for name, content in files:
        digest.update(name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(content)
        digest.update(b"\x00")
    return digest.hexdigest()


def test_the_digest_of_two_files_is_the_hand_built_hash_in_name_order(tmp_path: Path) -> None:
    # written in the reverse order, so a digest in the order of writing or of the listing would differ
    (tmp_path / "b_second.py").write_bytes(b"second = 2\n")
    (tmp_path / "a_first.py").write_bytes(b"first = 1\n")
    expected = by_hand([("a_first.py", b"first = 1\n"), ("b_second.py", b"second = 2\n")])
    assert lock.lock_digest(tmp_path) == expected
    assert lock.lock_digest(str(tmp_path)) == expected


def test_a_changed_byte_changes_the_digest(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    (tmp_path / "b.py").write_bytes(b"y = 2\n")
    before = lock.lock_digest(tmp_path)
    (tmp_path / "b.py").write_bytes(b"y = 3\n")
    after = lock.lock_digest(tmp_path)
    assert after != before
    assert after == by_hand([("a.py", b"x = 1\n"), ("b.py", b"y = 3\n")])


def test_a_renamed_file_changes_the_digest_because_the_name_is_hashed(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    before = lock.lock_digest(tmp_path)
    (tmp_path / "a.py").rename(tmp_path / "c.py")
    assert lock.lock_digest(tmp_path) != before
    assert lock.lock_digest(tmp_path) == by_hand([("c.py", b"x = 1\n")])


def test_a_file_that_is_not_python_and_a_sub_folder_are_ignored(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    expected = lock.lock_digest(tmp_path)
    (tmp_path / "notes.txt").write_bytes(b"not code\n")
    (tmp_path / "data.json").write_bytes(b"{}\n")
    (tmp_path / "a.pyc").write_bytes(b"compiled\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "inner.py").write_bytes(b"z = 3\n")
    # a folder whose name ends in .py is not a regular file either
    (tmp_path / "x.py").mkdir()
    (tmp_path / "x.py" / "inner.py").write_bytes(b"w = 4\n")
    assert lock.lock_digest(tmp_path) == expected == by_hand([("a.py", b"x = 1\n")])


def test_an_empty_folder_has_the_digest_of_nothing(tmp_path: Path) -> None:
    assert lock.lock_digest(tmp_path) == hashlib.sha256().hexdigest()


def test_the_digest_is_not_cached(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    first = lock.lock_digest(tmp_path)
    (tmp_path / "a.py").write_bytes(b"x = 2\n")
    assert lock.lock_digest(tmp_path) != first
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    assert lock.lock_digest(tmp_path) == first


def test_the_default_folder_is_the_package_and_equals_the_package_digest_of_the_dry_run_record() -> None:
    # Part C's carry: the `package_digest` of the dry-run record is the digest that the anchor names
    folder = Path(lock.__file__).resolve().parent
    assert lock.lock_digest() == lock.lock_digest(folder) == run.package_digest()
    assert len(lock.lock_digest()) == 64
