"""Persist/edit ``edit_plan.json`` (spec: shared.md §4, §7).

The neutral timeline model is the single source of truth for the edit; adapters
read it and never write back (one-way flow, see shared.md §7).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.editplan.model import PLAN_VERSION, validate_plan
from pipeline.errors import PlanError
from pipeline.util import atomic_write_json, read_json, sha256_json


def load_plan(path: str | Path) -> dict[str, Any]:
    plan_path = Path(path)
    if not plan_path.is_file():
        raise PlanError(f"edit_plan не найден: {plan_path}")
    try:
        raw = read_json(plan_path)
    except ValueError as exc:
        raise PlanError(f"edit_plan: некорректный JSON: {exc}") from exc
    return migrate_plan(validate_plan(raw))


def save_plan(path: str | Path, plan: dict[str, Any]) -> Path:
    return atomic_write_json(path, validate_plan(plan))


def migrate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Future plan migrations land here; v1 is the current schema."""
    version = plan.get("version")
    if version == PLAN_VERSION:
        return plan
    raise PlanError(f"edit_plan версии {version!r} не поддерживается (текущая — {PLAN_VERSION})")


def plan_sha256(plan: dict[str, Any]) -> str:
    return sha256_json(plan)
