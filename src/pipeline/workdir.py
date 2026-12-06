"""Run directory layout and ``run.json`` manifest (spec: shared.md §4).

``work/<run-id>/`` holds every artifact of one run; paths inside the manifest and
in ``edit_plan.json`` are always relative to this directory.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from pipeline.errors import ConfigError
from pipeline.util import (
    atomic_write_json,
    ensure_dir,
    random_id,
    read_json,
    sha256_file,
    utc_now_iso,
    utc_stamp,
)

MANIFEST_SCHEMA = "run/v1"
MANIFEST_NAME = "run.json"

# Ordered roughly as stages produce them (shared.md §4).
LAYOUT: dict[str, str] = {
    "inputs": "ссылки на исходники (не модифицируются)",
    "ingest": "нормализованные входы, media-info.json",
    "transcript": "transcript.json, transcript.srt",
    "edit": "edit_plan.json — нейтральная модель таймлайна",
    "audio": "P1: анализ дорожек и роли",
    "mix": "P1: mix.wav, master.wav, mix_report.json",
    "beat": "P1: beat_map.json",
    "script": "P2: script.json",
    "tts": "P2: voice.wav",
    "lipsync": "P2: avatar.mp4 до композитинга",
    "render": "промежуточные рендеры",
    "export": "финальные артефакты",
    "logs": "логи этапов",
}

# Removed by ``common.keep_intermediate: false``; final artifacts survive.
INTERMEDIATE_DIRS = (
    "ingest",
    "transcript",
    "audio",
    "mix",
    "beat",
    "script",
    "tts",
    "lipsync",
    "render",
)
KEEP_DIRS = ("inputs", "edit", "export", "logs")


class RunDir:
    """One run under ``work/<run-id>/``."""

    def __init__(self, root: Path, manifest: dict[str, Any]) -> None:
        self.root = root.resolve()
        self.manifest_data = manifest

    # -- construction --------------------------------------------------

    @classmethod
    def create(
        cls,
        work_dir: Path | str,
        kind: str,
        *,
        config_path: Path | None = None,
        config_sha256: str | None = None,
        run_id: str | None = None,
    ) -> RunDir:
        work_path = ensure_dir(Path(work_dir))
        run_id = run_id or f"{kind}-{utc_stamp()}-{random_id(8)}"
        root = work_path / run_id
        if root.exists():
            raise ConfigError(f"каталог прогона уже существует: {root}")
        ensure_dir(root)
        run = cls(
            root,
            {
                "schema": MANIFEST_SCHEMA,
                "run_id": run_id,
                "kind": kind,
                "created_at": utc_now_iso(),
                "config": {
                    "path": str(config_path) if config_path else None,
                    "sha256": config_sha256,
                },
                "inputs": [],
                "stages": [],
                "warnings": [],
                "status": "running",
            },
        )
        run.ensure_dirs()
        run.save()
        return run

    @classmethod
    def open(cls, root: Path | str) -> RunDir:
        root = Path(root).resolve()
        manifest_path = root / MANIFEST_NAME
        if not manifest_path.is_file():
            raise ConfigError(f"не найден манифест прогона: {manifest_path}")
        manifest = read_json(manifest_path)
        if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
            raise ConfigError(f"неподдерживаемый манифест: {manifest_path}")
        return cls(root, manifest)

    @classmethod
    def find_latest(cls, work_dir: Path | str, config_sha256: str, kind: str) -> RunDir | None:
        """Latest unfinished/any run of the same config — the stage cache lives there."""
        work_path = Path(work_dir)
        if not work_path.is_dir():
            return None
        best: tuple[str, Path] | None = None
        for manifest_path in work_path.glob(f"*/{MANIFEST_NAME}"):
            try:
                manifest = read_json(manifest_path)
            except (OSError, ValueError):
                continue
            if not isinstance(manifest, dict):
                continue
            if manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("kind") != kind:
                continue
            if (manifest.get("config") or {}).get("sha256") != config_sha256:
                continue
            created = str(manifest.get("created_at") or "")
            if best is None or created > best[0]:
                best = (created, manifest_path.parent)
        if best is None:
            return None
        return cls.open(best[1])

    @property
    def run_id(self) -> str:
        return str(self.manifest_data.get("run_id") or self.root.name)

    @property
    def kind(self) -> str:
        return str(self.manifest_data.get("kind") or "edit")

    @property
    def manifest_path(self) -> Path:
        return self.root / MANIFEST_NAME

    # -- paths ---------------------------------------------------------

    def ensure_dirs(self) -> None:
        for name in LAYOUT:
            ensure_dir(self.root / name)

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def rel(self, path: Path | str) -> str:
        """POSIX path relative to the run directory; rejects escapes.

        The final component is not resolved, so symlinked inputs still report
        their in-run path (``inputs/a.mov``) instead of the link target.
        """
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        normalized = Path(os.path.realpath(str(candidate.parent))) / candidate.name
        try:
            return normalized.relative_to(self.root).as_posix()
        except ValueError as exc:
            raise ConfigError(f"путь вне каталога прогона: {normalized}") from exc

    def resolve(self, rel_path: str) -> Path:
        """Logical path inside the run (symlinks of ``inputs/`` are not followed)."""
        candidate = Path(rel_path)
        return candidate if candidate.is_absolute() else self.root / candidate

    def log_path(self, stage: str) -> Path:
        return self.root / "logs" / f"{stage}.log"

    # -- manifest ------------------------------------------------------

    @property
    def stages(self) -> list[dict[str, Any]]:
        return self.manifest_data.setdefault("stages", [])

    @property
    def warnings(self) -> list[str]:
        return self.manifest_data.setdefault("warnings", [])

    def save(self) -> Path:
        return atomic_write_json(self.manifest_path, self.manifest_data)

    def stage_entry(self, name: str) -> dict[str, Any] | None:
        for entry in self.stages:
            if entry.get("name") == name:
                return entry
        return None

    def record_stage(self, entry: dict[str, Any]) -> None:
        """Insert or replace a stage entry, then persist the manifest."""
        for index, existing in enumerate(self.stages):
            if existing.get("name") == entry.get("name"):
                self.stages[index] = entry
                break
        else:
            self.stages.append(entry)
        self.save()

    def add_warning(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
            self.save()

    def finish(self, status: str) -> None:
        self.manifest_data["status"] = status
        self.manifest_data["finished_at"] = utc_now_iso()
        self.save()

    def cached_stage(self, name: str, cache_key: str) -> dict[str, Any] | None:
        entry = self.stage_entry(name)
        if not entry:
            return None
        if entry.get("cache_key") != cache_key:
            return None
        if entry.get("status") not in ("ok", "skip"):
            return None
        for artifact in entry.get("artifacts") or []:
            rel_path = artifact.get("path")
            if not rel_path or not (self.root / rel_path).exists():
                return None
        return entry

    # -- inputs --------------------------------------------------------

    def link_inputs(self, sources: list[Path]) -> list[dict[str, Any]]:
        """Link (or copy) sources into ``inputs/`` and remember the mapping."""
        inputs_dir = ensure_dir(self.root / "inputs")
        mapping: list[dict[str, Any]] = []
        for source in sources:
            source = Path(source).resolve()
            target = inputs_dir / source.name
            counter = 2
            while target.exists() and not _same_source(source, target):
                target = inputs_dir / f"{source.stem}-{counter}{source.suffix}"
                counter += 1
            if not target.exists():
                try:
                    os.symlink(source, target)
                except OSError:
                    shutil.copy2(source, target)
            mapping.append({"src": str(source), "path": self.rel(target)})
        self.manifest_data["inputs"] = mapping
        self.save()
        return mapping

    @property
    def inputs(self) -> list[dict[str, Any]]:
        return list(self.manifest_data.get("inputs") or [])

    # -- housekeeping --------------------------------------------------

    def cleanup_intermediate(self) -> list[str]:
        removed: list[str] = []
        for name in INTERMEDIATE_DIRS:
            directory = self.root / name
            if directory.is_dir():
                shutil.rmtree(directory)
                removed.append(name)
        for name in KEEP_DIRS:
            ensure_dir(self.root / name)
        return removed


def _same_source(source: Path, target: Path) -> bool:
    try:
        return target.resolve() == source
    except OSError:
        return False


def stage_cache_key(
    *,
    name: str,
    version: str,
    kind: str,
    behavior: dict[str, Any],
    options: dict[str, Any],
    input_digests: dict[str, str],
    upstream_digests: dict[str, str],
) -> str:
    """Cache key = sha256(inputs + relevant config + stage version) (shared.md §4)."""
    from pipeline.util import sha256_json

    return sha256_json(
        {
            "stage": name,
            "version": version,
            "kind": kind,
            "behavior": behavior,
            "options": options,
            "inputs": input_digests,
            "upstream": upstream_digests,
        }
    )


def digest_files(
    paths: list[Path], cache: dict[tuple[str, int, int], str] | None = None
) -> dict[str, str]:
    digests: dict[str, str] = {}
    for path in paths:
        try:
            digests[str(path)] = sha256_file(path, cache=cache)
        except OSError:
            digests[str(path)] = "missing"
    return digests
