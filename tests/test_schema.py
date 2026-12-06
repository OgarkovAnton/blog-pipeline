"""Tests for the declarative schema helper."""

from __future__ import annotations

import pytest

from pipeline.errors import ConfigError
from pipeline.schema import Field as F
from pipeline.schema import Schema


def _schema() -> Schema:
    return Schema(
        "demo",
        fields={
            "name": F("str", default="x", choices=("x", "y")),
            "count": F("int", default=2, minimum=1),
            "rate": F("number", default=0.5),
            "flag": F("bool", default=True),
            "nested": F(
                "dict",
                default={},
                fields=Schema("nested", fields={"depth": F("int", default=3)}),
            ),
            "items": F("list", default=[]),
        },
    )


def test_defaults_are_applied() -> None:
    value, warnings = _schema().validate({})
    assert value == {
        "name": "x",
        "count": 2,
        "rate": 0.5,
        "flag": True,
        "nested": {"depth": 3},
        "items": [],
    }
    assert warnings == []


def test_unknown_keys_warn() -> None:
    value, warnings = _schema().validate({"name": "y", "typo": 1})
    assert value["name"] == "y"
    assert any("typo" in warning for warning in warnings)


def test_type_error_mentions_path() -> None:
    with pytest.raises(ConfigError, match="count"):
        _schema().validate({"count": "много"})


def test_choices_are_enforced() -> None:
    with pytest.raises(ConfigError, match="не из списка"):
        _schema().validate({"name": "z"})


def test_bool_is_not_int() -> None:
    with pytest.raises(ConfigError):
        _schema().validate({"count": True})


def test_minimum_is_enforced() -> None:
    with pytest.raises(ConfigError, match="меньше"):
        _schema().validate({"count": 0})


def test_nested_defaults() -> None:
    value, _ = _schema().validate({"nested": {}})
    assert value["nested"]["depth"] == 3


def test_nested_unknown_keys_warn() -> None:
    _, warnings = _schema().validate({"nested": {"depth": 5, "typo": 1}})
    assert any("nested" in warning and "typo" in warning for warning in warnings)
