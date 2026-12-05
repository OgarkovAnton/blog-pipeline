"""Tests for pipeline.util."""

from __future__ import annotations

import json

from pipeline.util import (
    atomic_write_json,
    coerce_threads,
    human_sec,
    human_size,
    read_json,
    rel_posix,
    sha256_json,
    sha256_text,
    utc_stamp,
)


def test_sha256_text_is_stable() -> None:
    assert sha256_text("привет") == sha256_text("привет")
    assert sha256_text("a") != sha256_text("b")


def test_sha256_json_ignores_key_order() -> None:
    assert sha256_json({"a": 1, "b": [1, 2]}) == sha256_json({"b": [1, 2], "a": 1})


def test_atomic_write_json_roundtrip(tmp_path) -> None:
    path = tmp_path / "nested" / "data.json"
    atomic_write_json(path, {"значение": 1})
    assert read_json(path) == {"значение": 1}
    assert json.loads(path.read_text(encoding="utf-8"))["значение"] == 1
    assert not list(path.parent.glob("*.tmp-*"))


def test_rel_posix(tmp_path) -> None:
    child = tmp_path / "a" / "b.txt"
    child.parent.mkdir()
    child.write_text("x", encoding="utf-8")
    assert rel_posix(child, tmp_path) == "a/b.txt"


def test_human_helpers() -> None:
    assert human_sec(12.34) == "12.3 с"
    assert human_sec(75) == "1 мин 15.0 с"
    assert human_size(1536).startswith("1.5 КБ")


def test_coerce_threads() -> None:
    assert coerce_threads("auto") >= 1
    assert coerce_threads(4) == 4
    assert coerce_threads("8") == 8
    assert coerce_threads(True) == 1


def test_utc_stamp_format() -> None:
    stamp = utc_stamp()
    assert len(stamp) == 15 and stamp[8] == "-"
