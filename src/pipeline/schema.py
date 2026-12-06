"""Minimal declarative validation for YAML blocks (no external schema deps).

Behaviour files (``editing_behavior.yaml``, ``clip_behavior.yaml``,
``avatar_behavior.yaml``) and the shared run config are validated with the same
small helper: defaults are applied (including nested ones), unknown keys produce
warnings, wrong types raise :class:`pipeline.errors.ConfigError` with a dotted
path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pipeline.errors import ConfigError

MISSING: Any = object()


@dataclass
class Field:
    type: str | tuple[str, ...] = "any"
    default: Any = MISSING
    required: bool = False
    choices: tuple[Any, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    items: Schema | None = None
    fields: Schema | None = None
    nullable: bool = False


@dataclass
class Schema:
    name: str
    fields: dict[str, Field] = field(default_factory=dict)
    allow_extra: bool = True

    def validate(self, data: Any, path: str = "") -> tuple[dict[str, Any], list[str]]:
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ConfigError(f"{_label(path)}: ожидался объект, получено {type(data).__name__}")
        result: dict[str, Any] = {}
        warnings: list[str] = []
        for key, spec in self.fields.items():
            child_path = f"{path}.{key}" if path else key
            if key not in data or data[key] is None:
                if spec.required and spec.default is MISSING:
                    raise ConfigError(f"{_label(child_path)}: обязательный параметр не задан")
                if spec.default is not MISSING:
                    value, nested_warnings = _materialise_default(spec, child_path)
                    result[key] = value
                    warnings.extend(nested_warnings)
                elif spec.required:
                    result[key] = None
                continue
            value, nested_warnings = _validate_field(spec, data[key], child_path)
            result[key] = value
            warnings.extend(nested_warnings)
        if self.allow_extra:
            for key in data:
                if key not in self.fields:
                    warnings.append(f"{_label(path)}: неизвестный ключ «{key}» проигнорирован")
        return result, warnings


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list):
        return list(value)
    return value


def _materialise_default(spec: Field, path: str) -> tuple[Any, list[str]]:
    """Copy a default and expand nested defaults (schemas inside defaults)."""
    value = _copy(spec.default)
    if spec.type == "dict" and spec.fields is not None:
        return spec.fields.validate(value, path)
    if spec.type == "list" and spec.items is not None and spec.items.fields is not None:
        items: list[Any] = []
        warnings: list[str] = []
        for index, item in enumerate(value):
            item_value, item_warnings = spec.items.validate(_copy(item), f"{path}[{index}]")
            items.append(item_value)
            warnings.extend(item_warnings)
        return items, warnings
    return value, []


def _label(path: str) -> str:
    return path or "конфиг"


def _validate_field(spec: Field, value: Any, path: str) -> tuple[Any, list[str]]:
    if value is None:
        if spec.nullable:
            return None, []
        raise ConfigError(f"{_label(path)}: ожидалось значение {_type_name(spec.type)}")
    if spec.type == "any":
        return value, []
    if spec.type == "dict":
        if not isinstance(value, dict):
            raise ConfigError(f"{_label(path)}: ожидался объект")
        if spec.fields is not None:
            return spec.fields.validate(value, path)
        return dict(value), []
    if spec.type == "list":
        if not isinstance(value, (list, tuple)):
            raise ConfigError(f"{_label(path)}: ожидался список")
        items: list[Any] = []
        warnings: list[str] = []
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if spec.items is not None and spec.items.fields:
                if not isinstance(item, dict):
                    raise ConfigError(f"{_label(item_path)}: ожидался объект")
                item_value, item_warnings = spec.items.validate(item, item_path)
                items.append(item_value)
                warnings.extend(item_warnings)
            else:
                items.append(item)
        return items, warnings
    if spec.type == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{_label(path)}: ожидалось true/false")
        return value, []
    if spec.type in ("int", "float", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{_label(path)}: ожидалось число")
        number = int(value) if spec.type == "int" else float(value)
        if spec.minimum is not None and number < spec.minimum:
            raise ConfigError(f"{_label(path)}: значение {number} меньше {spec.minimum}")
        if spec.maximum is not None and number > spec.maximum:
            raise ConfigError(f"{_label(path)}: значение {number} больше {spec.maximum}")
        return number, []
    if spec.type == "str":
        if not isinstance(value, str):
            raise ConfigError(f"{_label(path)}: ожидалась строка")
        text = value.strip()
        if spec.choices and text not in spec.choices:
            raise ConfigError(
                f"{_label(path)}: «{text}» не из списка {', '.join(map(str, spec.choices))}"
            )
        if spec.minimum is not None and len(text) < spec.minimum:
            raise ConfigError(f"{_label(path)}: строка короче {int(spec.minimum)} символов")
        return text, []
    raise ConfigError(f"{_label(path)}: неизвестный тип схемы {spec.type!r}")


def _type_name(spec_type: str | tuple[str, ...]) -> str:
    if isinstance(spec_type, tuple):
        return "/".join(spec_type)
    return {
        "str": "строка",
        "int": "целое",
        "float": "число",
        "number": "число",
        "bool": "true/false",
        "list": "список",
        "dict": "объект",
    }.get(spec_type, spec_type)
