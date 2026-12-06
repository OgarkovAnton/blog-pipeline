"""``script`` stage: text → script.json markup (spec: ai-avatar.md §4).

Input is ``script.md`` / ``script.txt`` from the run inputs (``ingest/media-info.json``
when the shared ingest stage produced it). The DeepSeek call is optional: without a
key, budget or with ``llm.enabled: false`` the text is split deterministically by
punctuation. Pauses: ``. ! ?`` → 400 ms, ``,`` → 150 ms; no emphasis.

``script.json`` (role ``script``) is the single contract consumed by ``tts``::

    {"lang": "ru", "sentences": [{"id": 0, "text": "...", "pause_after_ms": 400,
     "emphasis": [0]}], "duration_estimate_sec": 34.2, "source": "llm|deterministic",
     "model": "deepseek-chat|null"}
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.registry import register
from pipeline.util import atomic_write_json, read_json

TEXT_SUFFIXES = (".md", ".txt", ".markdown")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v", ".mkv", ".webm")

# RU speaking rate used for the duration estimate and the max_duration_sec cut.
CHARS_PER_SEC = 14.0
PAUSE_SENTENCE_MS = 400
PAUSE_COMMA_MS = 150
PAUSE_COLON_MS = 250
PAUSE_PARAGRAPH_MS = 600

DEFAULT_MODEL = "deepseek-chat"
LLM_SYSTEM = (
    "Ты — редактор сценария для озвучивания. Отвечай только JSON-объектом без пояснений. "
    "Язык текста — русский (если исходник на другом языке, сохрани его)."
)
LLM_PROMPT = """Разметь текст для TTS. Верни JSON:
{{"lang": "ru", "sentences": [{{"id": 0, "text": "...", "pause_after_ms": 400,
"emphasis": [0]}}]}}

Правила:
- одно предложение = один элемент; текст дословно, без пересказа и без добавления слов;
- pause_after_ms: 200–1200, после точки/восклицания/вопроса ~400, после запятой ~150;
- emphasis: индексы слов (с нуля), которые стоит выделить интонацией; пустой список допустим;
- не больше 40 предложений, суммарно не больше {max_chars} символов.

Текст:
{text}
"""


def input_role(path: Path) -> str:
    """Classify one run input by extension (text / image / video / other)."""
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    return "other"


def classify_inputs(ctx: StageContext) -> dict[str, list[Path]]:
    """Inputs grouped by role, preferring ``ingest/media-info.json`` when present.

    The map is ``{"text": [...], "image": [...], "video": [...], "other": [...]}``;
    paths point into the run directory and are safe to read.
    """
    grouped: dict[str, list[Path]] = {"text": [], "image": [], "video": [], "other": []}
    media_info = ctx.path("ingest", "media-info.json")
    if media_info.is_file():
        try:
            payload = read_json(media_info)
        except (OSError, ValueError):
            payload = {}
        files = payload.get("files") if isinstance(payload, dict) else None
        for item in files or []:
            if not isinstance(item, dict):
                continue
            raw = item.get("path") or item.get("src")
            if not raw:
                continue
            candidate = Path(str(raw))
            if not candidate.is_absolute():
                candidate = ctx.run.resolve(str(raw))
            role = str(item.get("role") or input_role(candidate))
            if candidate.is_file():
                grouped.setdefault(role, []).append(candidate)
    if any(grouped.values()):
        return grouped
    for path in ctx.input_files():
        if path.is_file():
            grouped.setdefault(input_role(path), []).append(path)
    return grouped


def pick_input(ctx: StageContext, role: str) -> Path | None:
    """First input with the requested role (``None`` when absent)."""
    for path in classify_inputs(ctx).get(role, []):
        if path.is_file():
            return path
    return None


AVATAR_HINTS = ("avatar", "portrait", "face", "person", "character", "head")
BACKGROUND_HINTS = ("background", "backdrop", "bg", "fon", "back")


def pick_avatar(ctx: StageContext) -> Path | None:
    """Portrait for lip-sync: name hints first, then the first image."""
    images = [path for path in classify_inputs(ctx).get("image", []) if path.is_file()]
    for path in images:
        stem = path.stem.lower()
        if any(hint in stem for hint in AVATAR_HINTS):
            return path
    return images[0] if images else None


def pick_background(ctx: StageContext) -> Path | None:
    """Background image/video: never the portrait, hints first."""
    grouped = classify_inputs(ctx)
    images = [path for path in grouped.get("image", []) if path.is_file()]
    avatar = pick_avatar(ctx)
    for path in images:
        if path == avatar:
            continue
        stem = path.stem.lower()
        if any(hint in stem for hint in BACKGROUND_HINTS):
            return path
    others = [path for path in images if path != avatar]
    if others:
        return others[0]
    videos = [path for path in grouped.get("video", []) if path.is_file()]
    if videos:
        return videos[0]
    return None


def estimate_duration(sentences: list[dict[str, Any]]) -> float:
    """Duration estimate in seconds: text at ``CHARS_PER_SEC`` plus trailing pauses."""
    total = 0.0
    for sentence in sentences:
        total += len(str(sentence.get("text", ""))) / CHARS_PER_SEC
        total += float(sentence.get("pause_after_ms", 0)) / 1000.0
    return round(total, 3)


def split_sentences(text: str) -> list[dict[str, Any]]:
    """Deterministic markup: split on sentence enders and commas within a sentence.

    A comma does not start a new sentence: its pause is attached to the piece that
    ends with the comma, and the next piece is a continuation of the same sentence.
    Simpler and good enough for TTS: every piece becomes one utterance with its own
    trailing pause.
    """
    sentences: list[dict[str, Any]] = []
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for paragraph in paragraphs:
        cleaned = re.sub(r"\s+", " ", paragraph).strip()
        if not cleaned:
            continue
        # Split into sentences by . ! ? … (keeping digits like 3.14 intact).
        raw_sentences = re.split(r"(?<=[.!?…])\s+", cleaned)
        for raw in raw_sentences:
            raw = raw.strip()
            if not raw:
                continue
            pieces = [piece.strip() for piece in re.split(r"(?<=,)\s+", raw) if piece.strip()]
            for index, piece in enumerate(pieces):
                if piece.endswith(("...", "…", ".", "!", "?")):
                    pause = PAUSE_SENTENCE_MS
                elif piece.endswith((",", ";", ":")):
                    pause = PAUSE_COMMA_MS if piece.endswith(",") else PAUSE_COLON_MS
                else:
                    pause = PAUSE_PARAGRAPH_MS if index == len(pieces) - 1 else 0
                sentences.append(
                    {
                        "id": len(sentences),
                        "text": piece,
                        "pause_after_ms": pause,
                        "emphasis": [],
                    }
                )
    return sentences


def normalize_sentences(raw: Any, *, source_text: str) -> tuple[list[dict[str, Any]], str | None]:
    """Validate/repair an LLM or deterministic sentence list; returns (sentences, warning)."""
    if not isinstance(raw, list) or not raw:
        return [], "LLM вернул пустой список предложений"
    sentences: list[dict[str, Any]] = []
    warning: str | None = None
    for item in raw:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text:
            continue
        pause = item.get("pause_after_ms", PAUSE_SENTENCE_MS)
        try:
            pause_ms = max(0, min(5000, int(round(float(pause)))))
        except (TypeError, ValueError):
            pause_ms = PAUSE_SENTENCE_MS
        emphasis_raw = item.get("emphasis") or []
        words = text.split()
        emphasis: list[int] = []
        if isinstance(emphasis_raw, list):
            for value in emphasis_raw:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                index = int(value)
                if 0 <= index < len(words) and index not in emphasis:
                    emphasis.append(index)
        sentences.append(
            {
                "id": len(sentences),
                "text": text,
                "pause_after_ms": pause_ms,
                "emphasis": sorted(emphasis),
            }
        )
    if not sentences:
        return [], "LLM вернул предложения без текста"
    if source_text and not _matches_source(sentences, source_text):
        warning = "LLM переписал текст сценария — использую разметку как есть"
    return sentences, warning


def _matches_source(sentences: list[dict[str, Any]], source_text: str) -> bool:
    """Loose check that the LLM kept the source wording (no paraphrase)."""
    source_words = set(re.findall(r"\w+", source_text.lower()))
    result_words = set()
    for sentence in sentences:
        result_words.update(re.findall(r"\w+", str(sentence["text"]).lower()))
    if not result_words:
        return False
    missing = source_words - result_words
    return len(missing) <= max(3, len(source_words) // 20)


def _truncate(sentences: list[dict[str, Any]], max_duration_sec: float) -> tuple[list, bool]:
    """Drop trailing sentences and trim the last one until the estimate fits."""
    keep: list[dict[str, Any]] = []
    for sentence in sentences:
        candidate = [*keep, sentence]
        if estimate_duration(candidate) > max_duration_sec and keep:
            break
        keep = candidate
    if estimate_duration(keep) > max_duration_sec and keep:
        last = keep[-1]
        words = str(last["text"]).split()
        while words:
            trimmed = {**last, "text": " ".join(words) + "…"}
            if estimate_duration([*keep[:-1], trimmed]) <= max_duration_sec:
                keep[-1] = trimmed
                break
            words.pop()
        if not words:
            keep = keep[:-1]
    if not keep and sentences:
        first = dict(sentences[0])
        max_chars = max(1, int(max_duration_sec * CHARS_PER_SEC) - 40)
        keep = [{**first, "text": str(first["text"])[:max_chars] + "…"}]
    truncated = len(keep) < len(sentences)
    for index, sentence in enumerate(keep):
        sentence["id"] = index
    return keep, truncated


@register
class Script(Stage):
    name = "script"
    kind = "avatar"
    version = "1"

    def run(self, ctx: StageContext) -> StageReport:
        behavior = dict(ctx.behavior.get("script") or {})
        if behavior.get("enabled") is False:
            ctx.log("script: LLM-разметка выключена (script.enabled: false) — детерминированно")

        text_path = pick_input(ctx, "text")
        if text_path is None:
            raise StageError(
                "script: нет текстового входа (script.md/script.txt) — добавьте его в inputs"
            )
        source_text = text_path.read_text(encoding="utf-8", errors="replace").strip()
        if not source_text:
            raise StageError(f"script: текстовый вход пуст: {text_path.name}")

        max_duration_sec = float(behavior.get("max_duration_sec", 60.0))
        model = str(behavior.get("model") or DEFAULT_MODEL)
        sentences: list[dict[str, Any]] = []
        source = "deterministic"

        client = ctx.llm()
        llm_allowed = behavior.get("enabled", True) is not False and bool(
            getattr(ctx.config.llm, "enabled", False)
        )
        if llm_allowed:
            max_chars = int(max_duration_sec * CHARS_PER_SEC)
            prompt = LLM_PROMPT.format(text=source_text[: max_chars * 2], max_chars=max_chars)
            result = client.complete_json(prompt, system=LLM_SYSTEM, purpose="script", model=model)
            if result.data is not None:
                candidates, warning = normalize_sentences(
                    result.data.get("sentences"), source_text=source_text
                )
                if warning:
                    ctx.warn(f"script: {warning}")
                if candidates:
                    sentences = candidates
                    source = "llm"
                    ctx.log(f"script: LLM разметил {len(sentences)} предложений ({model})")
                else:
                    ctx.warn("script: LLM не дал пригодной разметки — детерминированное разбиение")
            else:
                ctx.warn(f"script: LLM недоступен ({result.reason}) — детерминированное разбиение")
        else:
            ctx.log("script: LLM выключен — детерминированное разбиение")

        if not sentences:
            sentences = split_sentences(source_text)
            if not sentences:
                raise StageError("script: не удалось разбить текст на предложения")

        sentences, truncated = _truncate(sentences, max_duration_sec)
        if truncated:
            ctx.warn(
                f"script: сценарий обрезан до {max_duration_sec:.0f} с "
                f"(оценка {CHARS_PER_SEC:.0f} симв./с)"
            )
        duration = estimate_duration(sentences)

        payload = {
            "lang": "ru",
            "sentences": sentences,
            "duration_estimate_sec": duration,
            "source": source,
            "model": model if source == "llm" else None,
        }
        output_path = ctx.ensure_dir("script") / "script.json"
        atomic_write_json(output_path, payload)
        ctx.log(
            f"script: {len(sentences)} предложений, оценка {duration:.1f} с, источник: {source}"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(
                    output_path,
                    "script",
                    sentences=len(sentences),
                    duration_estimate_sec=duration,
                    source=source,
                )
            ],
            metrics={
                "sentences": len(sentences),
                "duration_estimate_sec": duration,
                "source": source,
                "truncated": truncated,
                "chars": len(source_text),
            },
            engine=_llm_engine(ctx),
        )


def _llm_engine(ctx: StageContext) -> dict[str, Any]:
    enabled = bool(getattr(ctx.config.llm, "enabled", False))
    return {
        "name": f"deepseek:{getattr(ctx.config.llm, 'model', DEFAULT_MODEL)}",
        "version": "api",
        "available": enabled,
    }


def load_script(path: str | Path) -> dict[str, Any]:
    """Read a ``script.json`` produced by this stage (used by ``tts``)."""
    payload = read_json(path)
    if not isinstance(payload, dict) or not isinstance(payload.get("sentences"), list):
        raise StageError(f"script.json: ожидался объект с полем sentences: {path}")
    return payload


__all__ = [
    "Script",
    "classify_inputs",
    "estimate_duration",
    "input_role",
    "load_script",
    "pick_avatar",
    "pick_background",
    "pick_input",
    "split_sentences",
]
