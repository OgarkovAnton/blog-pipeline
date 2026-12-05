"""Small shared helpers: hashing, atomic IO, time formatting, paths."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CHUNK = 1 << 20


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp() -> str:
    return utc_now().strftime("%Y%m%d-%H%M%S")


def random_id(length: int = 8) -> str:
    return secrets.token_hex(max(1, length // 2))[:length]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serialisable: {type(value)!r}")


def sha256_json(value: Any) -> str:
    payload = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=_json_default
    )
    return sha256_text(payload)


def sha256_file(path: Path | str, *, cache: dict[tuple[str, int, int], str] | None = None) -> str:
    """SHA-256 of a file; an optional cache keyed by (path, size, mtime_ns) speeds reruns."""
    path = Path(path)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if cache is not None and key in cache:
        return cache[key]
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    result = digest.hexdigest()
    if cache is not None:
        cache[key] = result
    return result


def short_hash(value: Any, length: int = 8) -> str:
    if isinstance(value, str):
        return sha256_text(value)[:length]
    return sha256_json(value)[:length]


def ensure_dir(path: Path | str) -> Path:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write_text(path: Path | str, text: str) -> Path:
    path = Path(path)
    ensure_dir(path.parent)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def atomic_write_json(path: Path | str, value: Any, *, indent: int = 2) -> Path:
    return atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=indent) + "\n")


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def expand_path(value: str | Path) -> Path:
    """Expand ``~`` and ``$VARS`` without resolving symlinks."""
    return Path(os.path.expanduser(os.path.expandvars(str(value))))


def rel_posix(path: Path | str, base: Path | str) -> str:
    """POSIX-style path of ``path`` relative to ``base`` (both must already exist)."""
    return Path(path).resolve().relative_to(Path(base).resolve()).as_posix()


def human_sec(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    seconds = float(seconds)
    if seconds < 60:
        return f"{seconds:.1f} с"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)} мин {rest:04.1f} с"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours} ч {minutes:02d} мин"


def human_size(num_bytes: int | float) -> str:
    value = float(num_bytes)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            return f"{value:.1f} {unit}" if unit != "Б" else f"{int(value)} Б"
        value /= 1024
    return f"{value:.1f} ТБ"


def read_text_tail(path: Path | str, *, max_lines: int = 20) -> str:
    path = Path(path)
    if not path.exists():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def first_line(text: str, limit: int = 300) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def coerce_threads(value: Any) -> int:
    """``threads: auto`` → CPU count; integer values pass through."""
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        return max(1, value)
    if isinstance(value, str) and value.strip().lower() in {"auto", "all"}:
        return os.cpu_count() or 1
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return os.cpu_count() or 1


def walk_files(paths: list[Path], *, extensions: set[str] | None = None) -> list[Path]:
    """Expand files/dirs into a sorted list of files (dirs are walked one level deep)."""
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(p for p in path.iterdir() if p.is_file()))
        elif path.is_file():
            found.append(path)
    if extensions:
        normalized = {ext.lower() for ext in extensions}
        found = [p for p in found if p.suffix.lower() in normalized]
    return found


def map_files(files: list[Path], fn: Callable[[Path], Any]) -> list[Any]:
    return [fn(item) for item in files]
