"""Stage registry.

Stage names are unique per pipeline kind (``timeline_build`` exists in P0 and
P1 with different semantics), so lookup goes by ``(kind, name)`` first and falls
back to a shared stage registered with ``kind=None``.
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Stage
from pipeline.errors import ConfigError

_REGISTRY: dict[tuple[str | None, str], type[Stage]] = {}


def register(cls: type[Stage]) -> type[Stage]:
    key = (cls.kind, cls.name)
    existing = _REGISTRY.get(key)
    if existing is not None and existing is not cls:
        raise ConfigError(
            f"этап «{cls.name}» (kind={cls.kind!r}) уже зарегистрирован классом {existing.__name__}"
        )
    _REGISTRY[key] = cls
    return cls


def get_stage(name: str, kind: str | None = None) -> type[Stage] | None:
    if kind is not None:
        found = _REGISTRY.get((kind, name))
        if found is not None:
            return found
    return _REGISTRY.get((None, name))


def require_stage(name: str, kind: str | None = None) -> type[Stage]:
    stage = get_stage(name, kind)
    if stage is None:
        raise ConfigError(f"неизвестный этап «{name}» (kind={kind or 'shared'})")
    return stage


def registered_stages() -> dict[tuple[str | None, str], type[Stage]]:
    return dict(_REGISTRY)


def clear_registry() -> None:
    """Test helper: forget registered stages."""
    _REGISTRY.clear()


def stage_listing() -> list[dict[str, Any]]:
    rows = []
    for (kind, name), cls in sorted(
        _REGISTRY.items(), key=lambda item: (item[0][1], item[0][0] or "")
    ):
        rows.append(
            {
                "name": name,
                "kind": kind,
                "version": getattr(cls, "version", "1"),
                "requires": list(getattr(cls, "requires", ())),
                "module": cls.__module__,
            }
        )
    return rows
