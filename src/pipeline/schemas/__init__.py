"""Behaviour schemas per pipeline kind.

Defaults are taken verbatim from the specs: ``capcut-editing.md`` §4 (edit),
``music-clip.md`` §8 (clip), ``ai-avatar.md`` §9 (avatar). A schema module may
expose ``post(data)`` for cross-field normalisation.
"""

from __future__ import annotations

import importlib
from typing import Any

from pipeline.errors import ConfigError

BEHAVIOR_VERSION = 1

_MODULES = {
    "edit": "pipeline.schemas.edit",
    "clip": "pipeline.schemas.clip",
    "avatar": "pipeline.schemas.avatar",
}


def validate_behavior(kind: str, data: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    module_id = _MODULES.get(kind)
    if module_id is None:
        raise ConfigError(f"неизвестный kind «{kind}»: допустимо {', '.join(_MODULES)}")
    module = importlib.import_module(module_id)
    value, warnings = module.SCHEMA.validate(data or {}, kind)
    if hasattr(module, "post"):
        try:
            value, extra_warnings = module.post(value)
        except ConfigError:
            raise
        except ValueError as exc:
            raise ConfigError(f"{kind}: {exc}") from exc
        warnings.extend(extra_warnings)
    version = value.get("version", BEHAVIOR_VERSION)
    if version != BEHAVIOR_VERSION:
        raise ConfigError(f"{kind}: неподдерживаемая версия поведения {version}")
    return value, warnings
