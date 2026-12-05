"""``duplicate_pick``: choose the best take among repeated speech segments (P0).

Candidates come from the transcript, trimmed by detected silence and merged
into chunks of at least ``cut.min_segment_sec``. Repeated takes are grouped by
text similarity (``difflib`` ≥ ``splice_quality.min_match_score``) plus time
proximity. Each take is scored as ``0.6 × LLM continuity + 0.4 × normalised
SNR`` (spec: capcut-editing.md §4, §10); when the LLM is unavailable the stage
degrades to the DSP path with a warning. Rejected takes are kept in the
artifact for ``timeline_build`` (muted adjacent tracks).
"""

from __future__ import annotations

import difflib
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import run_cmd
from pipeline.registry import register
from pipeline.util import atomic_write_json, read_json

SEGMENTS_FILE = "segments.json"
MAX_LLM_CALLS = 10
MAX_DUPLICATE_GAP_SEC = 30.0
LLM_NEUTRAL_CONTINUITY = 0.7
DSP_NEUTRAL_SNR_NORM = 0.5
TIME_MATCH_TOL_SEC = 0.25
AUDIO_EXTENSIONS = (".m4a", ".wav", ".aiff", ".aif", ".mp3", ".aac", ".flac")


@register
class DuplicatePick(Stage):
    name = "duplicate_pick"
    kind = "edit"
    version = "1"
    requires = ("ingest", "transcribe", "silence")

    def run(self, ctx: StageContext) -> StageReport:
        behavior = ctx.behavior or {}
        cut = behavior.get("cut") or {}
        pick = behavior.get("duplicate_pick") or {}
        clarity = pick.get("audio_clarity") or {}
        splice = pick.get("splice_quality") or {}

        min_segment = float(cut.get("min_segment_sec", 1.0))
        keep_tail = float(cut.get("keep_tail_sec", 0.0))
        threshold = float(splice.get("min_match_score", 0.6))
        min_snr = float(clarity.get("min_snr_db", 12.0))
        reject_clipping = bool(clarity.get("reject_clipping", True))

        media_files = _media_files(ctx)
        transcript = _upstream_json(ctx, "transcribe", ("transcript",))
        silences = _upstream_json(ctx, "silence", ("silences",))

        candidates = _candidates_from_transcript(
            ctx, transcript, silences, media_files, min_segment, keep_tail
        )
        if not candidates:
            candidates = _fallback_candidates(ctx, silences, media_files, min_segment)
        if not candidates:
            ctx.warn("нет ни транскрипта, ни тишины, ни media-info — резать нечего")

        _score_candidates(ctx, candidates, min_snr, threshold)
        _select(candidates, threshold, reject_clipping, ctx)
        _ensure_selected(ctx, candidates, threshold)

        segments = _artifact_segments(candidates)
        selected_count = sum(1 for item in segments if item["selected"])
        rejected_count = len(segments) - selected_count

        path = ctx.ensure_dir("edit") / SEGMENTS_FILE
        atomic_write_json(
            path,
            {
                "segments": segments,
                "selected_count": selected_count,
                "rejected_count": rejected_count,
                "threshold": threshold,
            },
        )
        metrics = {
            "candidates": len(segments),
            "selected": selected_count,
            "rejected": rejected_count,
            "threshold": threshold,
            "min_snr_db": min_snr,
            "llm_calls": _llm_calls(ctx),
        }
        ctx.log(
            f"дубли: кандидатов {len(segments)}, выбрано {selected_count}, "
            f"отклонено {rejected_count} (порог {threshold:.2f})"
        )
        return ctx.report(
            artifacts=[ctx.artifact(path, "segments", selected=selected_count)],
            metrics=metrics,
        )


# -- inputs ------------------------------------------------------------------


def _upstream_json(ctx: StageContext, stage: str, roles: tuple[str, ...]) -> dict[str, Any] | None:
    if ctx.upstream(stage) is None:
        return None
    for role in roles:
        try:
            path = ctx.upstream_artifact(stage, role)
        except StageError:
            continue
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            ctx.warn(f"{stage}: не удалось прочитать {path.name}: {exc}")
            return None
        if isinstance(data, dict):
            return data
        ctx.warn(f"{stage}: {path.name} — ожидался JSON-объект")
        return None
    return None


def _media_files(ctx: StageContext) -> list[dict[str, Any]]:
    """In-run media entries (``path`` is relative to the run dir)."""
    media_info = _upstream_json(ctx, "ingest", ("media_info", "media"))
    files: list[dict[str, Any]] = []
    if media_info:
        for item in media_info.get("files") or []:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            files.append(dict(item))
    if not files:
        for item in ctx.run.inputs:
            path = str(item.get("path") or "")
            if path:
                files.append({"src": item.get("src"), "path": path, "role": "video"})
        if files:
            ctx.warn("ingest: нет media-info.json — беру входы прогона как есть")
    return files


def _video_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    videos = [item for item in files if str(item.get("role") or "video") == "video"]
    if videos:
        return videos
    return [
        item for item in files if not str(item.get("path", "")).lower().endswith(AUDIO_EXTENSIONS)
    ]


# -- candidates --------------------------------------------------------------


def _candidates_from_transcript(
    ctx: StageContext,
    transcript: dict[str, Any] | None,
    silences: dict[str, Any] | None,
    media_files: list[dict[str, Any]],
    min_segment: float,
    keep_tail: float,
) -> list[dict[str, Any]]:
    raw = _transcript_segments(transcript)
    if not raw:
        return []
    raw = _merge_short(raw, min_segment)
    silence_spans = _spans(silences, "silences")
    videos = _video_files(media_files)
    starts = _offsets(videos)

    candidates: list[dict[str, Any]] = []
    for item in raw:
        pieces = _subtract_silence(
            item["start"], item["end"], silence_spans, min_segment, keep_tail
        )
        for start, end in pieces:
            source = _locate_source(videos, starts, start)
            if source is None:
                continue
            file_item, local = source
            src_in = max(0.0, local)
            candidates.append(
                {
                    "src": str(file_item.get("path")),
                    "src_in": round(src_in, 4),
                    "src_out": round(src_in + (end - start), 4),
                    "text": item["text"].strip(),
                }
            )
    if not candidates and silence_spans:
        ctx.warn("после вычитания тишины не осталось речи — беру исходные сегменты")
        for item in raw:
            source = _locate_source(videos, starts, item["start"])
            if source is None:
                continue
            file_item, local = source
            candidates.append(
                {
                    "src": str(file_item.get("path")),
                    "src_in": round(max(0.0, local), 4),
                    "src_out": round(max(0.0, local) + (item["end"] - item["start"]), 4),
                    "text": item["text"].strip(),
                }
            )
    return candidates


def _transcript_segments(transcript: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not transcript:
        return []
    result: list[dict[str, Any]] = []
    for item in transcript.get("segments") or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        result.append({"start": start, "end": end, "text": str(item.get("text") or "")})
    return sorted(result, key=lambda item: item["start"])


def _merge_short(segments: list[dict[str, Any]], min_segment: float) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for item in segments:
        if not merged:
            merged.append(dict(item))
            continue
        current = merged[-1]
        short = (current["end"] - current["start"]) < min_segment
        gap = item["start"] - current["end"]
        if short and gap <= max(1.0, min_segment):
            current["end"] = max(current["end"], item["end"])
            if item["text"]:
                current["text"] = (current["text"] + " " + item["text"]).strip()
        else:
            merged.append(dict(item))
    return merged


def _spans(payload: dict[str, Any] | None, key: str) -> list[tuple[float, float]]:
    if not payload:
        return []
    spans: list[tuple[float, float]] = []
    for item in payload.get(key) or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start:
            spans.append((start, end))
    return sorted(spans)


def _subtract_silence(
    start: float,
    end: float,
    silences: list[tuple[float, float]],
    min_segment: float,
    keep_tail: float,
) -> list[tuple[float, float]]:
    pieces: list[tuple[float, float]] = []
    cursor = start
    for silence_start, silence_end in silences:
        if silence_end <= start or silence_start >= end:
            continue
        cut = min(silence_start, end)
        if cut > cursor:
            pieces.append((cursor, cut))
        cursor = max(cursor, min(silence_end, end))
        if cursor >= end:
            break
    if cursor < end:
        pieces.append((cursor, end))
    result: list[tuple[float, float]] = []
    for piece_start, piece_end in pieces:
        extended = min(end, piece_end + keep_tail) if keep_tail > 0 else piece_end
        if extended - piece_start >= min_segment:
            result.append((piece_start, extended))
    return result


def _offsets(videos: list[dict[str, Any]]) -> list[float]:
    offsets: list[float] = []
    cursor = 0.0
    for item in videos:
        offsets.append(cursor)
        try:
            cursor += float(item.get("duration_sec") or 0.0)
        except (TypeError, ValueError):
            pass
    return offsets


def _locate_source(
    videos: list[dict[str, Any]], offsets: list[float], time_sec: float
) -> tuple[dict[str, Any], float] | None:
    if not videos:
        return None
    if len(videos) == 1:
        return videos[0], time_sec
    for index in range(len(videos) - 1, -1, -1):
        if time_sec >= offsets[index]:
            return videos[index], time_sec - offsets[index]
    return videos[0], time_sec


def _fallback_candidates(
    ctx: StageContext,
    silences: dict[str, Any] | None,
    media_files: list[dict[str, Any]],
    min_segment: float,
) -> list[dict[str, Any]]:
    """No transcript segments: cut by speech spans, else take the full source."""
    videos = _video_files(media_files)
    if not videos:
        return []
    speech = _spans(silences, "speech")
    candidates: list[dict[str, Any]] = []
    if speech:
        starts = _offsets(videos)
        for start, end in speech:
            if end - start < min_segment:
                continue
            source = _locate_source(videos, starts, start)
            if source is None:
                continue
            file_item, local = source
            candidates.append(
                {
                    "src": str(file_item.get("path")),
                    "src_in": round(max(0.0, local), 4),
                    "src_out": round(max(0.0, local) + (end - start), 4),
                    "text": "",
                }
            )
        if candidates:
            ctx.warn("транскрипт пуст: нарезка по тишине (speech-сегменты)")
            return candidates
    first = videos[0]
    duration = _file_duration(first)
    if duration is None:
        duration = _probe_duration(ctx, str(first.get("path")))
    if duration is None or duration <= 0:
        ctx.warn("длительность первого видео неизвестна — беру 1 с")
        duration = 1.0
    ctx.warn("транскрипт и тишина недоступны: один сегмент на весь первый видеофайл")
    return [
        {
            "src": str(first.get("path")),
            "src_in": 0.0,
            "src_out": round(float(duration), 4),
            "text": "",
        }
    ]


def _file_duration(item: dict[str, Any]) -> float | None:
    try:
        value = float(item.get("duration_sec"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _probe_duration(ctx: StageContext, rel_path: str) -> float | None:
    path = ctx.run.resolve(rel_path)
    if not path.is_file():
        return None
    try:
        result = run_cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            check=False,
            quiet=True,
        )
    except StageError:
        return None
    try:
        return float(result.stdout.strip().splitlines()[0])
    except (IndexError, ValueError):
        return None


# -- DSP ---------------------------------------------------------------------


def _measure_fragment(
    ctx: StageContext, rel_path: str, start: float, end: float
) -> dict[str, float] | None:
    """RMS / noise floor / peak of one fragment via ffmpeg ``astats``."""
    path = ctx.run.resolve(rel_path)
    if not path.is_file():
        return None
    duration = max(0.01, end - start)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-ss",
        f"{start:.6f}",
        "-t",
        f"{duration:.6f}",
        "-i",
        str(path),
        "-vn",
        "-af",
        "astats=metadata=1:reset=0",
        "-f",
        "null",
        "-",
    ]
    try:
        result = run_cmd(command, check=False, quiet=True)
    except StageError:
        return None
    if result.returncode != 0:
        return None
    stats: dict[str, float] = {}
    for line in result.stderr.splitlines():
        line = line.strip()
        for key, name in (
            ("RMS level dB:", "rms_db"),
            ("Noise floor dB:", "noise_db"),
            ("Peak level dB:", "peak_db"),
        ):
            if key in line:
                stats[name] = _db_value(line.split(key, 1)[1])
    if "rms_db" not in stats:
        return None
    return stats


def _db_value(text: str) -> float:
    raw = text.strip().split()[0] if text.strip() else ""
    if raw.lower() in {"-inf", "inf"}:
        return -120.0 if raw.startswith("-") else 0.0
    try:
        return float(raw)
    except ValueError:
        return -120.0


def _normalise_snr(snr_db: float, min_snr_db: float) -> float:
    ceiling = max(2.0 * max(min_snr_db, 0.1), 0.1)
    return max(0.0, min(1.0, snr_db / ceiling))


# -- scoring -----------------------------------------------------------------


def _score_candidates(
    ctx: StageContext,
    candidates: list[dict[str, Any]],
    min_snr_db: float,
    threshold: float,
) -> None:
    dsp_failed = False
    for item in candidates:
        analysis = _measure_fragment(ctx, item["src"], item["src_in"], item["src_out"])
        if analysis is None:
            dsp_failed = True
            item["snr_db"] = None
            item["snr_norm"] = DSP_NEUTRAL_SNR_NORM
            item["clipping"] = False
            item["clipped"] = False
            continue
        rms = analysis.get("rms_db")
        noise = analysis.get("noise_db")
        peak = analysis.get("peak_db")
        snr = None if rms is None or noise is None else max(0.0, rms - noise)
        item["snr_db"] = None if snr is None else round(snr, 2)
        item["snr_norm"] = DSP_NEUTRAL_SNR_NORM if snr is None else _normalise_snr(snr, min_snr_db)
        item["clipping"] = peak is not None and peak >= -0.1
        item["clipped"] = bool(item["clipping"])
    if dsp_failed:
        ctx.warn("DSP-замер SNR недоступен — часть фрагментов оценена без аудио")

    groups = _duplicate_groups(candidates, threshold)
    continuity = _llm_continuity(ctx, candidates, groups)
    for index, item in enumerate(candidates):
        value = continuity.get(index)
        if value is None:
            value = 1.0 if not groups else LLM_NEUTRAL_CONTINUITY
        item["continuity"] = round(float(value), 4)
        if item["text"]:
            score = 0.6 * item["continuity"] + 0.4 * float(item["snr_norm"])
        else:
            score = float(item["snr_norm"])
        item["score"] = round(max(0.0, min(1.0, score)), 4)

    if any(item["clipping"] for item in candidates):
        ctx.warn(f"клиппинг в {sum(1 for item in candidates if item['clipping'])} фрагмент(ах)")


def _duplicate_groups(candidates: list[dict[str, Any]], threshold: float = 0.6) -> list[list[int]]:
    groups: list[list[int]] = []
    for index, item in enumerate(candidates):
        if not item["text"]:
            continue
        for group in groups:
            representative = candidates[group[0]]
            if _similar_text(item["text"], representative["text"], threshold) and _near_in_time(
                candidates[group[-1]], item
            ):
                group.append(index)
                break
        else:
            groups.append([index])
    return [group for group in groups if len(group) > 1]


def _similar_text(left: str, right: str, threshold: float = 0.6) -> bool:
    left_norm = " ".join(left.lower().split())
    right_norm = " ".join(right.lower().split())
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    return difflib.SequenceMatcher(None, left_norm, right_norm).ratio() >= threshold


def _near_in_time(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left["src"] != right["src"]:
        return False
    return abs(right["src_in"] - left["src_out"]) <= MAX_DUPLICATE_GAP_SEC


def _llm_continuity(
    ctx: StageContext, candidates: list[dict[str, Any]], groups: list[list[int]]
) -> dict[int, float]:
    if not groups:
        return {}
    result: dict[int, float] = {}
    degraded = False
    calls = 0
    for group in groups:
        for position in group:
            if calls >= MAX_LLM_CALLS:
                degraded = True
                break
            prompt = _prompt(candidates, position)
            response = ctx.llm().complete_json(
                prompt,
                purpose="duplicate_pick",
                max_calls=MAX_LLM_CALLS,
            )
            if response.status == "degraded" or response.data is None:
                degraded = True
                break
            calls += 1
            score = _score_from_payload(response.data)
            if score is None:
                ctx.warn("LLM вернул ответ без score — беру нейтральную оценку")
                continue
            result[position] = score
        if degraded:
            break
    if degraded:
        ctx.warn(
            "дубли оценены без LLM (смысловая непрерывность нейтральна) — работает DSP-деградация"
        )
    return result


def _prompt(candidates: list[dict[str, Any]], position: int) -> str:
    item = candidates[position]
    previous = candidates[position - 1] if position > 0 else None
    following = candidates[position + 1] if position + 1 < len(candidates) else None
    return (
        "Ты — монтажёр говорящей головы. Оцени, насколько фрагмент связно продолжает "
        "предыдущий и подводит к следующему (0 — режет слух, 1 — безупречная склейка).\n"
        f"Предыдущий: «{previous['text'] if previous else ''}»\n"
        f"Фрагмент: «{item['text']}»\n"
        f"Следующий: «{following['text'] if following else ''}»\n"
        'Верни строго JSON: {"score": <число 0..1>, "reason": "<кратко>"}'
    )


def _score_from_payload(data: dict[str, Any]) -> float | None:
    value = data.get("score") if isinstance(data, dict) else None
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, number))


def _llm_calls(ctx: StageContext) -> int:
    client = ctx._llm_client  # noqa: SLF001 - read-only metrics hook
    if client is None:
        return 0
    stats = getattr(client, "stats", None)
    return int(getattr(stats, "calls", 0)) if stats is not None else 0


# -- selection ---------------------------------------------------------------


def _select(
    candidates: list[dict[str, Any]],
    threshold: float,
    reject_clipping: bool,
    ctx: StageContext,
) -> None:
    groups = _duplicate_groups(candidates)
    in_group = {index for group in groups for index in group}
    for group in groups:
        ordered = sorted(
            group,
            key=lambda index: (
                bool(candidates[index]["clipping"]) and reject_clipping,
                -candidates[index]["score"],
                candidates[index]["src_in"],
            ),
        )
        winner = ordered[0]
        candidates[winner]["selected"] = True
        candidates[winner]["rejected_reason"] = None
        if candidates[winner]["score"] < threshold:
            ctx.warn(
                f"лучший дубль у {candidates[winner]['src_in']:.1f} с "
                f"ниже порога {threshold:.2f} — оставлен принудительно"
            )
        if reject_clipping and candidates[winner]["clipping"]:
            ctx.warn(
                f"все дубли у {candidates[winner]['src_in']:.1f} с с клиппингом — оставлен лучший"
            )
        for index in ordered[1:]:
            candidates[index]["selected"] = False
            reason = "клиппинг" if candidates[index]["clipping"] and reject_clipping else "дубль"
            candidates[index]["rejected_reason"] = (
                f"{reason}: score {candidates[index]['score']:.2f} < {threshold:.2f}"
            )
    for index in range(len(candidates)):
        if index in in_group:
            continue
        item = candidates[index]
        item["selected"] = True
        item["rejected_reason"] = None
        if item["score"] < threshold:
            ctx.warn(
                f"единственный фрагмент {item['src_in']:.1f} с "
                f"ниже порога {threshold:.2f} — оставлен"
            )


def _ensure_selected(ctx: StageContext, candidates: list[dict[str, Any]], threshold: float) -> None:
    if any(item.get("selected") for item in candidates):
        return
    if not candidates:
        return
    best = max(candidates, key=lambda item: (item["score"], -item["src_in"]))
    best["selected"] = True
    best["rejected_reason"] = None
    ctx.warn(
        "не осталось выбранных фрагментов — оставлен лучший по score "
        f"({best['score']:.2f}), проверьте порог {threshold:.2f}"
    )


def _artifact_segments(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(candidates, key=lambda item: (item["src"], item["src_in"]))
    segments: list[dict[str, Any]] = []
    for index, item in enumerate(ordered):
        segments.append(
            {
                "id": index,
                "src": item["src"],
                "src_in": round(float(item["src_in"]), 4),
                "src_out": round(float(item["src_out"]), 4),
                "text": item["text"],
                "score": round(float(item["score"]), 4),
                "selected": bool(item.get("selected")),
                "rejected_reason": item.get("rejected_reason"),
            }
        )
    return segments
