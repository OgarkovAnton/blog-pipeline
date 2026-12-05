#!/usr/bin/env bash
# Проверка окружения blog pipeline и установки агентов.
#
# Ничего не устанавливает и не меняет: печатает ✓/!/✗ по пунктам
# docs/specs/bootstrap.md §9. Код возврата 1 — есть незакрытые обязательные пункты.
#
# Usage:
#   scripts/check_env.sh [--profile-dir <dir>] [--soft]
#
#   --profile-dir <dir>  каталог профиля DSH (по умолчанию ${DSH_HOME:-~/.dsh}/profiles/desktop)
#   --soft               не считать провалы ошибкой (только отчёт)
#
# Скрипт рассчитан на macOS (BSD stat/пути); на Linux часть проверок даст предупреждения.
#
# Обязательные (✗ fails): git, node, pnpm, python3, ffmpeg/ffprobe, профиль DSH,
#   подключённый пакет пресетов, валидные пресеты, scripts/worktree_finish.sh.
# Остальное (whisper-модель, CapCut, clip, venv-пакеты) — предупреждения: пайплайн
#   P0/P1/P2 имеют разные требования, см. docs/specs/environment.md.

set -uo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
repo="$(cd "$script_dir/.." && pwd -P)"
profile_dir="${DSH_HOME:-$HOME/.dsh}/profiles/desktop"
soft=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --profile-dir) [ $# -ge 2 ] || { echo "error: --profile-dir needs a value" >&2; exit 2; }
                   profile_dir="$2"; shift 2 ;;
    --soft) soft=1; shift ;;
    *) echo "error: unexpected argument: $1" >&2; exit 2 ;;
  esac
done

fails=0
warns=0

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; warns=$((warns + 1)); }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*"; fails=$((fails + 1)); }
section() { printf '\n%s\n' "$*"; }

have() { command -v "$1" >/dev/null 2>&1; }

section "Инструменты (обязательные)"
have git    && ok "git $(git --version | awk '{print $3}')"            || bad "git не найден"
have node   && ok "node $(node --version)"                             || bad "node не найден"
have pnpm   && ok "pnpm $(pnpm --version 2>/dev/null)"                 || bad "pnpm не найден (brew install pnpm)"
have python3 && ok "python3 $(python3 --version 2>&1 | awk '{print $2}')" || bad "python3 не найден"
if have ffmpeg && have ffprobe; then
  ok "ffmpeg $(ffmpeg -version 2>/dev/null | head -1 | awk '{print $3}') / ffprobe"
  # pipefail + `grep -q` даёт SIGPIPE и ложный «нет фильтров»: сначала снимаем вывод.
  filters="$(ffmpeg -hide_banner -filters 2>/dev/null || true)"
  if printf '%s\n' "$filters" | grep -q loudnorm && printf '%s\n' "$filters" | grep -q sidechaincompress; then
    ok "фильтры loudnorm + sidechaincompress доступны"
  else
    warn "нет фильтров loudnorm/sidechaincompress (P0/P1)"
  fi
else
  bad "ffmpeg/ffprobe не найдены (brew install ffmpeg)"
fi

section "Медиа-инструменты (P0/P1/P2)"
if have clip; then
  if clip doctor >/tmp/blog-clip-doctor.log 2>&1; then
    ok "clip doctor проходит"
  else
    warn "clip doctor не проходит (см. /tmp/blog-clip-doctor.log)"
  fi
else
  warn "clip (makemyclip) не установлен: npm install -g @makemyclip/editor"
fi
if have whisper-cli; then
  ok "whisper-cli $(whisper-cli --help 2>&1 | head -1 | cut -c1-40)"
  model="${MAKEMYCLIP_WHISPER_MODEL:-}"
  if [ -n "$model" ] && [ -f "$model" ]; then
    size_mb=$(( $(stat -f%z "$model" 2>/dev/null || echo 0) / 1024 / 1024 ))
    [ "$size_mb" -ge 2800 ] && ok "whisper-модель $model (${size_mb} MB)" \
      || warn "whisper-модель неполная: $model (${size_mb} MB из ~2950)"
  else
    warn "MAKEMYCLIP_WHISPER_MODEL не задан или файл не найден"
  fi
else
  warn "whisper-cli не найден (зависимость makemyclip)"
fi
draft_dir="${CAPCUT_DRAFT_DIR:-$HOME/Movies/CapCut/User Data/Projects/com.lveditor.draft}"
[ -d "$draft_dir" ] && ok "каталог draft CapCut: $draft_dir" \
  || warn "нет каталога draft CapCut: $draft_dir (CAPCUT_DRAFT_DIR)"
if [ -x "$repo/.venv/bin/python" ]; then
  "$repo/.venv/bin/python" -c "import pycapcut" 2>/dev/null \
    && ok "pycapcut в .venv" || warn "pycapcut не установлен в .venv"
  "$repo/.venv/bin/python" -c "import librosa" 2>/dev/null \
    && ok "librosa в .venv" || warn "librosa не установлена в .venv (P1)"
else
  warn "нет .venv (P0: pycapcut/mediapipe, P1: librosa)"
fi

section "DSH и агенты"
if [ -d "$profile_dir" ]; then
  ok "профиль DSH: $profile_dir"
  if node -e '
    const fs = require("fs");
    const pkg = JSON.parse(fs.readFileSync(process.argv[1] + "/package.json", "utf8"));
    const deps = pkg.dependencies ?? {};
    const bundles = pkg.dsh?.profile?.bundles ?? [];
    process.exit(deps["@blog-pipeline/dsh-agent-presets"] && bundles.includes("@blog-pipeline/dsh-agent-presets") ? 0 : 1);
  ' "$profile_dir"; then
    ok "пакет @blog-pipeline/dsh-agent-presets подключён (dependency + bundle)"
  else
    bad "пакет пресетов не подключён к профилю (scripts/install_presets.sh)"
  fi
  if [ -e "$profile_dir/node_modules/@blog-pipeline/dsh-agent-presets" ]; then
    ok "link в node_modules профиля установлен"
  else
    bad "нет link в node_modules профиля (scripts/install_presets.sh)"
  fi
else
  bad "нет профиля DSH: $profile_dir (запусти DSH один раз или укажи --profile-dir)"
fi
if node "$repo/dsh-presets/validate_presets.mjs" --profile-dir "$profile_dir" >/tmp/blog-presets-validate.log 2>&1; then
  ok "пресеты валидны ($(grep -o 'пресеты: [^(]*' /tmp/blog-presets-validate.log | head -1))"
else
  bad "пресеты не проходят проверку: node dsh-presets/validate_presets.mjs"
fi
[ -x "$repo/scripts/worktree_finish.sh" ] && ok "scripts/worktree_finish.sh исполняемый" \
  || bad "scripts/worktree_finish.sh отсутствует или не исполняемый"
# В task-worktree каталога .agents/worktrees нет по определению — смотрим и в основном checkout.
common_dir="$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
main_repo="$repo"
if [ -n "$common_dir" ]; then main_repo="$(dirname "$common_dir")"; fi
if [ -d "$repo/.agents/worktrees" ] || [ -d "$main_repo/.agents/worktrees" ]; then
  ok "каталог worktree: .agents/worktrees"
else
  warn "нет каталога .agents/worktrees"
fi

section "Переменные окружения"
for var in DEEPSEEK_API_KEY MAKEMYCLIP_WHISPER_MODEL CAPCUT_DRAFT_DIR TTS_ENGINE LIPSYNC_MODEL; do
  if [ -n "${!var:-}" ]; then
    ok "$var задан"
  else
    case "$var" in
      DEEPSEEK_API_KEY) warn "$var не задан (LLM-этапы работают в деградации)" ;;
      TTS_ENGINE|LIPSYNC_MODEL) warn "$var не задан (нужен для P2)" ;;
      *) warn "$var не задан" ;;
    esac
  fi
done

printf '\nИтог: ошибок %d, предупреждений %d\n' "$fails" "$warns"
if [ "$fails" -gt 0 ] && [ "$soft" -eq 0 ]; then
  exit 1
fi
exit 0
