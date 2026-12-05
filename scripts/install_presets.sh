#!/usr/bin/env bash
# Установка пресетов DSH-агентов blog pipeline в профиль DSH.
#
# Что делает:
#   1. подключает пакет `@blog-pipeline/dsh-agent-presets` (link на `<repo>/dsh-presets`)
#      в package.json профиля и в `dsh.profile.bundles` (scripts/profile_wire.mjs);
#   2. добавляет недостающие маршруты моделей в `subagent-model-selection-settings`
#      (deepseek-v4-pro, deepseek-v4.1-flash, qwen3.8-max, gpt-6-luna);
#   3. `pnpm install` в каталоге профиля (link-зависимость появляется в node_modules);
#   4. проверяет пресеты (dsh-presets/validate_presets.mjs).
#
# Usage:
#   scripts/install_presets.sh [--profile-dir <dir>] [--dry-run] [--check]
#                              [--no-install] [--no-model-routes]
#
#   --profile-dir <dir>   каталог профиля DSH (по умолчанию ${DSH_HOME:-~/.dsh}/profiles/desktop)
#   --dry-run             показать план, ничего не менять
#   --check               ничего не менять; код 1, если профиль не настроен
#   --no-install          не запускать pnpm install (только правка конфигов)
#   --no-model-routes     не трогать маршруты моделей
#   --allow-worktree-link разрешить запуск из worktree (по умолчанию запрещён: link протухнет
#                         после удаления worktree — ставить нужно из основного checkout)
#
# После установки перезапусти DSH: пресеты читаются при старте профиля.
# Exit codes: 0 — успех, 1 — профиль не настроен (--check), 2 — ошибка окружения.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
repo="$(cd "$script_dir/.." && pwd -P)"
profile_dir=""
dry_run=0
check=0
do_install=1
wire_args=()

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "error: $*" >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --profile-dir) [ $# -ge 2 ] || die "--profile-dir needs a value"; profile_dir="$2"; shift 2 ;;
    --dry-run) dry_run=1; wire_args+=(--dry-run); shift ;;
    --check) check=1; wire_args+=(--check); shift ;;
    --no-install) do_install=0; shift ;;
    --no-model-routes) wire_args+=(--no-model-routes); shift ;;
    --allow-worktree-link) wire_args+=(--allow-worktree-link); shift ;;
    -*) die "unknown option: $1 (see --help)" ;;
    *) die "unexpected argument: $1" ;;
  esac
done

if [ -z "$profile_dir" ]; then
  dsh_home="${DSH_HOME:-$HOME/.dsh}"
  profile_dir="$dsh_home/profiles/desktop"
fi

[ -d "$profile_dir" ] || die "profile dir not found: $profile_dir"
[ -f "$repo/dsh-presets/package.json" ] || die "presets package not found: $repo/dsh-presets"
command -v node >/dev/null 2>&1 || die "node not found in PATH"

echo "== профиль: $profile_dir"
echo "== пакет:   $repo/dsh-presets"

node "$repo/scripts/profile_wire.mjs" --profile-dir "$profile_dir" --repo "$repo" "${wire_args[@]+"${wire_args[@]}"}"

if [ "$dry_run" -eq 1 ] || [ "$check" -eq 1 ]; then
  echo "== конфиги не изменены (dry-run/check)"
  exit 0
fi

if [ "$do_install" -eq 1 ]; then
  command -v pnpm >/dev/null 2>&1 || die "pnpm not found in PATH (см. docs/specs/bootstrap.md §4)"
  echo "== pnpm install ($profile_dir)"
  ( cd "$profile_dir" && pnpm install --reporter=append-only )
else
  echo "== pnpm install пропущен (--no-install): выполни его вручную в $profile_dir"
fi

echo "== проверка пресетов"
node "$repo/dsh-presets/validate_presets.mjs" --patch "$repo/dsh-presets/cordis.patch.yml"

cat <<EOF

Готово. Дальше:
  1. перезапусти DSH (пресеты читаются при старте профиля);
  2. открой новую сессию и выбери пресет «Лид · Пайплайн 1: редактирование» (blog-edit-lead);
  3. в первом ответе сессии проверь строку с preset и моделью (должно быть deepseek-v4-pro);
  4. smoke-делегирование: попроси лида поставить blog-qa задачу «прогнать acceptance P0».

Проверка конфигурации без изменений: scripts/install_presets.sh --check
EOF
