# Спек: bootstrap — поднять окружение и всех агентов с нуля

> Статус: **реализовано 2026-12-05** (пакет пресетов, скрипты установки и проверки в репозитории)
> Дата: 2026-12-05
> Роль документа: постановка + воспроизводимая процедура. Код продукта не описывает:
> только установку окружения, профиля DSH и DSH-агентов.
> Дополняет: `docs/specs/environment.md` (пины и переменные), `docs/specs/agents.md`
> (состав агентов), `docs/specs/shared.md` (ядро пайплайнов).

## 1. Назначение и границы

Документ описывает **воспроизводимый подъём с нуля**: чистая macOS (Apple Silicon) +
репозиторий blog pipeline → установленный инструментарий, профиль DSH с 18 пресетами
агентов, worktree-поток и проверка готовности.

Три уровня, они независимы:

| Уровень | Что ставится | Раздел |
|---|---|---|
| 1. Системный софт | brew, node, pnpm, ffmpeg, makemyclip (`clip`), whisper.cpp + модель, CapCut desktop, aubio | §4 |
| 2. Python-окружения | `.venv` (P0/P1: pycapcut, mediapipe, librosa…), `.venv-ml` (P2: torch) | §5 |
| 3. DSH-агенты | профиль `desktop`: link-пакет пресетов, bundle, маршруты моделей, worktree-скрипт | §7, §8 |

**Входит:** установка, подключение пресетов, проверка, обновление и откат, траблшутинг.
**Не входит:** публикация контента, облачные GPU/аватары, прод-деплой (вне MVP, см.
`docs/specs/shared.md` §12).

**Принципы:**
1. Идемпотентность: все шаги можно повторять; скрипты не дублируют записи.
2. Один источник истины: пресеты — `dsh-presets/cordis.patch.yml` (генерируется из
   `dsh-presets/generate_presets.py`); профиль подключает их как bundle, а не копией.
3. Проверяемость: после установки работает `scripts/check_env.sh` и
   `dsh-presets/validate_presets.mjs`; «должно работать» не считается.

## 2. Предпосылки

| Компонент | Требование |
|---|---|
| macOS | Apple Silicon (M-серия), brew в `/opt/homebrew`; Xcode Command Line Tools |
| DSH | desktop-приложение DeepSeek Harness, профиль `desktop` (создаётся при первом запуске) |
| Node / pnpm | Node 26.8.1, pnpm 12.26.0 (для профиля и `clip`) |
| Python | 3.13.3 (pyenv); venv на пайплайн |
| Репозиторий | `git clone` blog pipeline; `scripts/worktree_finish.sh` — из него |
| Права | запись в `~/.dsh` (установка пресетов) — потребует подтверждения в DSH |
| Ключ провайдера | `opencode-go` (модели deepseek) — задаётся в Settings → Account |
| Ключ DeepSeek | `DEEPSEEK_API_KEY` — только для LLM-этапов пайплайна; P0 работает без него |

## 3. Раскладка

```
blog pipeline/                     # репозиторий (main)
  docs/specs/                      # спеки: shared, agents, bootstrap, pipelines/
  dsh-presets/                     # пакет @blog-pipeline/dsh-agent-presets
    package.json                   # dsh.bundle.patch → cordis.patch.yml
    generate_presets.py            # источник истины: роли, персоны, наборы инструментов
    cordis.patch.yml               # сгенерированный патч (коммитится)
    validate_presets.mjs           # проверка состава и DoD agents.md §8
  scripts/
    worktree_finish.sh             # финал задачи: commit → merge --no-ff → cleanup
    install_presets.sh             # установка пресетов в профиль DSH
    profile_wire.mjs               # правка профиля (package.json + маршруты моделей)
    check_env.sh                   # проверка окружения и установки
  .agents/worktrees/               # worktree задач (gitignored, `*`)
  work/<run-id>/                   # артефакты прогонов пайплайна (gitignored)

~/.dsh/profiles/desktop/           # профиль DSH
  package.json                     # dependency link + dsh.profile.bundles
  cordis.patch.yml                 # маршруты моделей, sandbox policy, правки UI
  node_modules/                    # link на <repo>/dsh-presets после pnpm install
```

Правила:
- пресеты подключаются **только** через `dsh.profile.bundles` (патч-слой профиля);
  `cordis.yml` профиля — пустой список, его не правим;
- worktree сессий живут **внутри** репозитория (`.agents/worktrees/<slug>`), поэтому
  `additionalWritableRoots` для git не нужен: `.git` и worktree попадают в workspace;
- если worktree вынести наружу (как в Spamer, `spamer.worktrees/`), в профиль
  добавляется `sandbox-policy.additionalWritableRoots` — иначе каждая git-команда
  просит approval.

## 4. Шаг 1 — системный софт

```bash
# базовое
xcode-select --install                       # если не установлены CLT
brew install ffmpeg pnpm aubio               # ffmpeg 9.1, pnpm 12.26, aubio (кросс-проверка битов)
npm install -g @makemyclip/editor            # бинарь clip 0.6.2 (+ whisper.cpp как зависимость)
```

Модель whisper (~3 ГБ, докачка):

```bash
mkdir -p ~/.cache/whisper
curl -sS -L --fail -C - -o ~/.cache/whisper/ggml-large-v3.bin \
  "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin"
# проверка: размер ~2.95 ГБ
ls -lh ~/.cache/whisper/ggml-large-v3.bin
```

CapCut desktop — установить вручную (на машине 9.9.0, bundle 301). Каталог проектов:
`~/Movies/CapCut/User Data/Projects/com.lveditor.draft` — должен существовать (создаётся
при первом сохранении проекта в CapCut).

Проверка шага:

```bash
ffmpeg -version | head -1
ffprobe -version | head -1
pnpm -v && node -v
clip doctor
```

Ожидаемо: `clip doctor` — все ✓, включая whisper-модель (после скачивания).

## 5. Шаг 2 — Python-окружения

### 5.1 P0/P1 — рабочее окружение

```bash
cd "<repo>"
python3 -m venv .venv && source .venv/bin/activate

pip install pycapcut==0.0.4                         # P0: генерация CapCut draft
pip install -e git+https://github.com/SuperMarioYL/draftseam.git#egg=draftseam  # P0: fallback/check
pip install mediapipe opencv-python lxml            # P0: лицо/линия глаз, FCPXML
pip install librosa soundfile "scenedetect[opencv]" # P1: биты, сведение, шоты
```

`pycapcut` валидирован на CapCut 8.2.0 / 9.5.0.4050; `draftseam` требует Python 3.12+
(системный 3.13.3 подходит).

### 5.2 P2 — ML-окружение (отдельный venv, тяжёлое)

```bash
python3 -m venv .venv-ml && source .venv-ml/bin/activate
pip install torch torchaudio            # MPS на Apple Silicon
# TTS/lip-sync-движки выбираются bake-off'ом на прототипе (agents.md §3, ai-avatar.md §9)
```

Проверка: `python -c "import pycapcut, mediapipe, librosa"` в `.venv`.

## 6. Шаг 3 — переменные окружения

В `~/.zshrc` и `~/.zprofile`:

```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
export CAPCUT_DRAFT_DIR="$HOME/Movies/CapCut/User Data/Projects/com.lveditor.draft"
export PIPELINE_WORK="./work"
# export DEEPSEEK_API_KEY="..."   # LLM-этапы; P0 работает без ключа
# export TTS_ENGINE="piper"       # P2, после bake-off
# export LIPSYNC_MODEL="sadtalker" # P2, после bake-off
```

Полная таблица — `docs/specs/environment.md` §4.

## 7. Шаг 4 — профиль DSH и маршруты моделей

### 7.1 Приложение и профиль

1. Установить DSH desktop (DMG) и запустить один раз: создаётся профиль
   `~/.dsh/profiles/desktop` (`package.json`, `cordis.patch.yml`, `cordis.yml`).
2. В Settings → Account задать ключ провайдера `opencode-go`; проверить, что модели
   `deepseek-v4-pro`, `deepseek-v4.1-flash`, `qwen3.8-max`, `gpt-6-luna` доступны (роли
   проекта используют `deepseek-v4.1-flash`, §7.2).
3. Профиль правится **только** через `cordis.patch.yml` (патч-слой поверх bundles).

### 7.2 Маршруты моделей для субагентов

В `~/.dsh/profiles/desktop/cordis.patch.yml` нужна запись (installer добавляет
недостающие маршруты сам):

```yaml
- id: subagent-model-selection-settings
  name: '@deepseek-ai/dsh-tool-subagent/model-selection-settings'
  config:
    enabled: true
    allowedModels:
      - provider: opencode-go
        model: qwen3.8-max          # только эскалация, по согласию пользователя
      - provider: opencode-go
        model: deepseek-v4-pro      # технический резерв, ролям не назначается (2026-12-06)
      - provider: opencode-go
        model: deepseek-v4.1-flash  # все роли проекта (лиды, студия, субагенты)
      - provider: opencode-go
        model: gpt-6-luna           # fallback при лимитах; ролям не назначается
```

Все роли, включая лидов и ревью/анализ, идут на `deepseek-v4.1-flash` (решение 2026-12-06).
`deepseek-v4-pro` остаётся в списке маршрутов для разовых ручных переключений.

После изменения настроек нужна **новая** top-level сессия: маршруты читаются при старте.

### 7.3 Пакет пресетов

```bash
cd "<repo>"
scripts/install_presets.sh
```

Что делает скрипт (`scripts/profile_wire.mjs` + `pnpm install`):

1. `package.json` профиля: зависимость
   `"@blog-pipeline/dsh-agent-presets": "link:<repo>/dsh-presets"` и bundle в
   `dsh.profile.bundles` (идемпотентно, порядок ключей сохраняется);
2. `cordis.patch.yml`: добавляет недостающие маршруты моделей (§7.2); комментарии
   пользователя не теряются;
3. `pnpm install` в каталоге профиля — появляется link в `node_modules`;
4. `dsh-presets/validate_presets.mjs` — проверка состава пресетов.

**Запускать только из основного checkout.** Worktree задачи удаляется в финале
(`scripts/worktree_finish.sh`), поэтому link на пакет внутри `.agents/worktrees/` протухнет
и DSH не загрузит пресеты после перезапуска. Скрипт отказывается работать из worktree
(exit 2); осознанный запуск — флаг `--allow-worktree-link`.

Флаги: `--dry-run` (план), `--check` (ничего не менять, код 1 при расхождении),
`--profile-dir <dir>` (нестандартный профиль), `--no-install`, `--no-model-routes`.

Установка требует записи в `~/.dsh` — DSH попросит подтверждение; одного подтверждения
достаточно на весь скрипт (все git-подобные операции собраны в одном вызове).

После установки **перезапустить DSH**: пресеты читаются при старте профиля.

## 8. Шаг 5 — агенты

Состав (18 пресетов; таблица ролей и матрица делегирования — `docs/specs/agents.md`):

| Группа | Пресеты | Набор | Модель |
|---|---|---|---|
| Лиды | `blog-edit-lead`, `blog-music-lead`, `blog-avatar-lead` | K1 | `deepseek-v4.1-flash` |
| Студия | `blog-dev-studio` | K1 | `deepseek-v4.1-flash` |
| Доменные субагенты | `blog-media`, `blog-transcript`, `blog-face`, `blog-montage`, `blog-capcut`, `blog-audio`, `blog-beat`, `blog-tts`, `blog-lipsync`, `blog-scene`, `blog-dev`, `blog-qa` | K2 (scene — K2-minus-web) | `deepseek-v4.1-flash` |
| Ревью/анализ | `blog-reviewer`, `blog-analyst` | K2-minus-jobs | `deepseek-v4.1-flash` |

Проверка после перезапуска:

1. в списке пресетов GUI — 18 пресетов `blog-*`;
2. новая сессия с `blog-edit-lead`: первый ответ содержит preset и модель, модель —
   `deepseek-v4.1-flash` (если другая — предупреждение, см. §11);
3. `list_subagent_models` в сессии лида показывает маршруты `opencode-go`;
4. `subagent`-список лида содержит только его `allowedAgentPresets` (agents.md §6.1);
5. smoke-делегирование: лид ставит `blog-qa` задачу «прогнать acceptance-сценарий P0»
   — субагент стартует на flash, возвращает отчёт с вердиктом;
6. smoke-кода: сессия с `blog-dev-studio` создаёт worktree, правит файл, финал —
   `bash scripts/worktree_finish.sh <slug>` с exit 0.

## 9. Шаг 6 — сквозная проверка

На чистой машине порядок важен: валидатору нужен `js-yaml`, который появляется в
`node_modules` профиля только после `pnpm install` (его делает installer).

```bash
cd "<repo>"                     # основной checkout, не worktree
scripts/install_presets.sh      # конфиги профиля + pnpm install + валидация пресетов
scripts/check_env.sh            # окружение + установка агентов, exit 1 при провалах
scripts/install_presets.sh --check
python3 dsh-presets/generate_presets.py --check
node dsh-presets/validate_presets.mjs
```

`scripts/check_env.sh` проверяет: git/node/pnpm/python3, ffmpeg + фильтры P0/P1,
`clip doctor`, whisper-модель (полнота), каталог CapCut, `.venv` (pycapcut/librosa),
профиль DSH, link-пакет и bundle, валидность пресетов, `worktree_finish.sh`,
переменные окружения. Обязательные пункты — ошибки (✗), остальные — предупреждения (!).

DoD документа (§12) закрывается **только** прогоном этих команд на чистой машине.

## 10. Обновление и откат

Обновление агентов после `git pull`:

```bash
python3 dsh-presets/generate_presets.py       # перегенерировать патч (если менялся генератор)
node dsh-presets/validate_presets.mjs
scripts/install_presets.sh                    # идемпотентно, из основного checkout
# перезапустить DSH
```

Откат (убрать агентов из профиля):

```bash
# 1) убрать bundle и зависимость из ~/.dsh/profiles/desktop/package.json
# 2) удалить запись subagent-model-selection-settings (если добавлялась installer'ом)
# 3) pnpm install в профиле; перезапустить DSH
```

Другой способ — `scripts/install_presets.sh --check` покажет, что именно расходится, и
позволит вернуть состояние точечно.

## 11. Траблшутинг

| Симптом | Причина | Лечение |
|---|---|---|
| Пресетов `blog-*` нет в GUI | bundle не в `dsh.profile.bundles`, не сделан `pnpm install`, DSH не перезапущен | `scripts/install_presets.sh`, перезапуск |
| DSH не стартует после установки | неверное имя плагина/структура патча | `node dsh-presets/validate_presets.mjs`; убрать bundle, перезапустить, разбирать diff |
| `link:`-зависимость не резолвится | профиль и репозиторий на разных дисках/правах, `pnpm install` не выполнен | `pnpm install --force` в профиле (крайняя мера: пересоздаёт lockfile профиля); проверить путь в `package.json` |
| Пресеты пропали после удаления worktree | `install_presets.sh` запускали из worktree — link указывает на удалённый каталог | `scripts/install_presets.sh` из основного checkout, перезапуск DSH |
| Сессия лида на `deepseek-v4-pro` или другой модели | ручной выбор модели в сессии | политика проекта (2026-12-06) — все роли на `deepseek-v4.1-flash`; переключить в новой сессии |
| `list_subagent_models` пуст | нет `subagent-model-selection-settings` / сессия старая | installer, затем **новая** сессия |
| `subagent` падает «preset not allowed» | `allowedAgentPresets` лида не содержит роль | agents.md §6.1, перегенерировать пресеты |
| `worktree_finish.sh` exit 3 | конфликт merge, скрипт сделал `merge --abort` | показать конфликт пользователю, решать вручную; worktree и ветку не удалять |
| `worktree_finish.sh` exit 4 | worktree не чист после commit-шага | разобрать `git status`, дочистить, повторить |
| Каждая git-команда просит approval | worktree вне workspace | `sandbox-policy.additionalWritableRoots` в профиле (§3) |
| whisper-модель неполная | обрыв скачивания | `curl -C -` той же командой; `clip doctor` |
| `clip doctor` без модели | не задан `MAKEMYCLIP_WHISPER_MODEL` | экспорт в `~/.zshrc`/`~/.zprofile`, перезапуск шелла |

## 12. Критерии готовности (DoD bootstrap)

- [ ] `scripts/check_env.sh` — 0 ошибок (предупреждения по P2/LLM допустимы).
- [ ] `node dsh-presets/validate_presets.mjs` — OK, 18 пресетов (3 лида, студия, 14 субагентов).
- [ ] `python3 dsh-presets/generate_presets.py --check` — патч соответствует генератору.
- [ ] `scripts/install_presets.sh --check` — exit 0 (профиль настроен).
- [ ] После перезапуска DSH в GUI доступны 18 пресетов; лид стартует на `deepseek-v4.1-flash`.
- [ ] Smoke-делегирование `blog-qa` из сессии лида проходит (субагент на flash, отчёт с вердиктом).
- [ ] Smoke-кода `blog-dev-studio`: worktree → правка → `scripts/worktree_finish.sh` exit 0.
- [ ] `clip doctor` — все ✓; `ffmpeg` фильтры `loudnorm`/`sidechaincompress` доступны.
- [ ] `.venv` с pycapcut/mediapipe/librosa (P0/P1); `.venv-ml` — когда начнётся P2.
- [ ] Переменные из §6 заданы; `DEEPSEEK_API_KEY` — для LLM-этапов.

## 13. Решения (2026-12-05)

1. **Пресеты — отдельный пакет `dsh-presets/`**, подключённый как bundle; не копия в
   профиль. Один источник истины — `generate_presets.py` → `cordis.patch.yml`.
2. **Установка — один скрипт** `scripts/install_presets.sh` (link + bundle + маршруты
   моделей + `pnpm install` + валидация), идемпотентный, с `--dry-run`/`--check`.
3. **Проверка — скрипты, не чек-лист руками**: `check_env.sh`, `validate_presets.mjs`,
   `generate_presets.py --check`.
4. **Worktree — внутри репозитория** (`.agents/worktrees/`), поэтому
   `additionalWritableRoots` не требуется; правило зафиксировано в §3.
5. **Порядок шагов** (1→2→3→4→5→6) не перемешивать: agенты проверяются после
   инструментов, иначе smoke-прогон пайплайна невозможен.

## 14. Связанные документы

- `docs/specs/agents.md` — состав агентов, наборы инструментов, матрица делегирования.
- `docs/specs/environment.md` — пины версий, установленные компоненты, переменные.
- `docs/specs/shared.md` — ядро пайплайнов, контракт этапа, `edit_plan`, LLM-слой.
- `docs/specs/pipelines/*.md` — DoD пайплайнов P0/P1/P2.
- `dsh-presets/README.md` — состав пресетов и команды работы с пакетом.
- `docs/agent-worktree-flow.md` (внешний репозиторий Spamer) — модель worktree-потока.
