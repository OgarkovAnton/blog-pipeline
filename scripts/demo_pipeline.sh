#!/usr/bin/env bash
# End-to-end smoke run of all three pipelines on synthetic media.
#
# What it proves (no LLM key, no TTS/lip-sync models needed):
#   P0 edit   → ingest/transcribe(silence fallback)/silence/duplicate_pick/timeline → export mp4
#   P1 clip   → audio_analyze/mix/master/beat_map/shot_select/timeline → export mp4
#   P2 avatar → script/tts(degraded)/lipsync(degraded)/compose → export mp4
#
# Usage: scripts/demo_pipeline.sh [output-dir] [--kind edit|clip|avatar|all]
# Exit code mirrors the worst pipeline result (0 ok, 3 partial success).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${VENV:-$ROOT/.venv}"
PIPELINE="$VENV/bin/pipeline"
PY="$VENV/bin/python"
OUT="${1:-$(mktemp -d -t blog-pipeline-demo)}"
KINDS="all"
if [[ "${2:-}" == "--kind" && -n "${3:-}" ]]; then KINDS="$3"; fi

if [[ ! -x "$PIPELINE" ]]; then
  echo "нет $PIPELINE — создайте окружение: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" >&2
  exit 2
fi
mkdir -p "$OUT/media" "$OUT/p2"
cd "$OUT"

echo "== демо в $OUT =="
quote_ffmpeg() { ffmpeg -y -hide_banner -loglevel error "$@"; }

# --- P0: talking-head-ish source: real RU speech when macOS `say` has a RU voice
echo "→ генерирую исходники P0"
SPEECH_WAV="$OUT/media/speech.wav"
RU_VOICE="$(say -v '?' 2>/dev/null | awk '/ru_RU/ {print $1; exit}')"
if [[ -n "$RU_VOICE" ]]; then
  say -v "$RU_VOICE" -o "$OUT/media/speech.aiff" \
    "Привет! Это демонстрация пайплайна. Сегодня мы проверяем нарезку, дубли и субтитры. Короткая запись для теста."
  quote_ffmpeg -i "$OUT/media/speech.aiff" -ar 48000 -ac 1 "$SPEECH_WAV"
  SPEECH_DUR="$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$SPEECH_WAV")"
  quote_ffmpeg -f lavfi -i "testsrc=size=640x360:rate=30:duration=$SPEECH_DUR" \
    -i "$SPEECH_WAV" -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest "$OUT/media/speech.mp4"
else
  quote_ffmpeg -f lavfi -i "testsrc=size=640x360:rate=30:duration=6" \
    -f lavfi -i "sine=frequency=220:duration=6" \
    -af "volume='if(lt(mod(t,2),1.2),0.6,0.02)':eval=frame" \
    -c:v libx264 -pix_fmt yuv420p -c:a aac -shortest "$OUT/media/speech.mp4"
fi

cat > "$OUT/edit.yaml" <<YAML
schema_version: 1
pipeline:
  kind: edit
inputs:
  - media/speech.mp4
common:
  work_dir: $OUT/work
  keep_intermediate: true
llm:
  enabled: false
export:
  target: mp4
edit:
  captions:
    style: srt
YAML

# --- P1: video + voice/music tracks -----------------------------------------
echo "→ генерирую исходники P1"
mkdir -p "$OUT/clip-media"
quote_ffmpeg -f lavfi -i "testsrc=size=640x360:rate=30:duration=6" \
  -c:v libx264 -pix_fmt yuv420p "$OUT/clip-media/shot1.mp4"
quote_ffmpeg -f lavfi -i "sine=frequency=330:duration=6" \
  -af "volume='if(lt(mod(t,1),0.6),0.5,0.05)':eval=frame" -ar 48000 "$OUT/clip-media/voice_1.wav"
quote_ffmpeg -f lavfi -i "sine=frequency=110:duration=6" -ar 48000 "$OUT/clip-media/track_1.wav"

cat > "$OUT/clip.yaml" <<YAML
schema_version: 1
pipeline:
  kind: clip
inputs:
  - clip-media/
common:
  work_dir: $OUT/work
llm:
  enabled: false
export:
  target: mp4
clip:
  clip:
    captions:
      enabled: false      # синтетические тоны: лирику/речь не проверяем
YAML

# --- P2: script + portrait + background -------------------------------------
echo "→ генерирую исходники P2"
printf '%s\n' "Привет! Это демонстрация пайплайна AI-аватара." "Сценарий: два предложения без сложной разметки." > "$OUT/p2/script.md"
quote_ffmpeg -f lavfi -i "color=c=0x2b5f8a:size=720x1280:duration=1" -frames:v 1 "$OUT/p2/avatar.png"
quote_ffmpeg -f lavfi -i "color=c=0x101820:size=1080x1920:duration=1" -frames:v 1 "$OUT/p2/background.png"

cat > "$OUT/avatar.yaml" <<YAML
schema_version: 1
pipeline:
  kind: avatar
inputs:
  - p2/script.md
  - p2/avatar.png
  - p2/background.png
common:
  work_dir: $OUT/work
llm:
  enabled: false
export:
  target: mp4
avatar:
  script:
    max_duration_sec: 30
  compose:
    width: 540
    height: 960
    fps: 30
YAML

WORST=0

run_one() {
  local kind="$1" config="$2"
  echo
  echo "== pipeline run: $kind =="
  set +e
  "$PIPELINE" run "$config" --fresh --json > "$OUT/$kind.run.json"
  local code=$?
  set -e
  "$PY" - "$OUT/$kind.run.json" "$code" <<'PYEOF'
import json, sys
path, code = sys.argv[1], int(sys.argv[2])
data = json.load(open(path))
print(f"  exit={code} status={data['status']} run={data['run_id']}")
for stage in data["stages"]:
    warnings = stage.get("warnings") or []
    print(f"  - {stage['name']:<16} {stage['status']:<8} {'; '.join(warnings)[:80]}")
PYEOF
  if (( code > WORST )); then WORST=$code; fi
}

if [[ "$KINDS" == "all" || "$KINDS" == "edit" ]]; then run_one edit "$OUT/edit.yaml"; fi
if [[ "$KINDS" == "all" || "$KINDS" == "clip" ]]; then run_one clip "$OUT/clip.yaml"; fi
if [[ "$KINDS" == "all" || "$KINDS" == "avatar" ]]; then run_one avatar "$OUT/avatar.yaml"; fi

echo
echo "== артефакты =="
find "$OUT/work" -maxdepth 4 -type f \( -name '*.mp4' -o -name 'edit_plan.json' -o -name 'run.json' \
  -o -name 'transcript.json' -o -name 'mix_report.json' -o -name 'beat_map.json' \
  -o -name 'voice.wav' -o -name 'master.wav' -o -name 'script.json' \) | sed "s|$OUT/||" | sort
echo
echo "демо-каталог: $OUT"
echo "worst exit code: $WORST"
exit "$WORST"
