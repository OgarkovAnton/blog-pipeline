# blog pipeline

Пайплайн обработки видео/аудио. Спек-документы — в `docs/specs/`.

## Агенты (DeepSeek Harness)

В репозитории — пакет пресетов `@blog-pipeline/dsh-agent-presets` (`dsh-presets/`):
3 лида пайплайнов (`blog-edit-lead`, `blog-music-lead`, `blog-avatar-lead`), студия кода и
структуры (`blog-dev-studio`) и 14 доменных субагентов.

```bash
scripts/install_presets.sh      # подключить пресеты к профилю DSH desktop
scripts/check_env.sh            # проверить окружение и установку агентов
```

- состав ролей и матрица делегирования — [docs/specs/agents.md](docs/specs/agents.md);
- установка с нуля (софт + профиль + агенты) — [docs/specs/bootstrap.md](docs/specs/bootstrap.md);
- пакет пресетов — [dsh-presets/README.md](dsh-presets/README.md).

## Код пайплайна

Ядро — Python-пакет `src/pipeline/` с точкой входа `pipeline` (CLI: `run`, `regen`,
`convert`, `doctor`, `stages`). Контракты — `docs/specs/shared.md` §3–§8, графы этапов —
`docs/specs/pipelines/*.md`.

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"   # установка (PyYAML + dev-тулинг)

.venv/bin/pipeline doctor                    # проверка окружения (ffmpeg, whisper, pycapcut, LLM)
.venv/bin/pipeline stages                    # этапы, версии, графы пайплайнов
scripts/demo_pipeline.sh /tmp/blog-demo          # готовый сквозной прогон (P0+P1+P2)
.venv/bin/pipeline regen --from work/<run>/edit/edit_plan.json --target capcut --version 9.5
.venv/bin/pipeline convert --from project.fcpxml --to capcut --profile 9.5
```

Коды возврата: `0` — успех, `2` — ошибка входа/конфига, `3` — частичный успех
(артефакты есть, но с предупреждениями или этап упал).

### Раскладка

```
src/pipeline/
  cli.py config.py contract.py runner.py workdir.py regen.py convert.py doctor.py
  editplan/     # нейтральная модель таймлайна edit_plan.json v1
  llm/          # DeepSeek: JSON-ответы, кэш по промпту, бюджет, деградация
  exporters/    # mp4 / capcut / fcpxml / edl + импорт FCPXML
  media/        # ffmpeg/ffprobe хелперы
  pipelines/    # графы этапов P0/P1/P2
  schemas/      # валидация поведений (editing_behavior / clip_behavior / avatar_behavior)
  stages/       # runtime-этапы: common/ + edit/ + clip/ + avatar/
tests/          # pytest
examples/       # примеры конфигов и behaviour-файлов
```

Прогон пишет `work/<kind>-<YYYYMMDD-HHMMSS>-<hash8>/` (`inputs/`, `ingest/`, `transcript/`,
`edit/`, `export/`, `logs/`, `run.json`) — спецификация `docs/specs/shared.md` §4.
`work/` и артефакты в git не попадают.

### Кэш и повторные прогоны

Ключ этапа — `sha256(входные файлы + поведение + версия этапа + артефакты предыдущих этапов)`.
Повторный запуск того же конфига продолжает последний прогон: совпавший этап получает
`status: skip`. `--fresh` создаёт новый каталог прогона, `--force` игнорирует кэш,
`--from <stage>` продолжает с указанного этапа.

### Деградация

Конвейер продолжает работу без необязательных компонентов и фиксирует предупреждения в
`run.json`:

- нет `DEEPSEEK_API_KEY` / `llm.enabled: false` → `duplicate_pick`, `script` работают на
  детерминированных правилах;
- нет whisper-модели → транскрипция пустая, субтитры/нарезка по транскрипту пропускаются;
- нет `pycapcut` → `export_capcut` падает с подсказкой; используйте `--target mp4`/`fcpxml`;
- нет TTS/lip-sync-моделей → P2 собирает видео с заглушкой (тишина/статичный портрет)
  и предупреждает; `pipeline doctor` показывает, что установить.

### Сквозная проверка

```bash
scripts/demo_pipeline.sh                 # P0 edit + P1 clip + P2 avatar на синтетических исходниках
scripts/demo_pipeline.sh /tmp/demo --kind edit   # только один пайплайн
```

Демо генерирует тестовые медиа (ffmpeg), прогоняет три пайплайна с `--target mp4`
и печатает отчёт по этапам. Без LLM-ключа, TTS/lip-sync-моделей и `pycapcut`
прогон завершается кодом `3` (предупреждения о деградации) — это ожидаемо.

Артефакт `export_capcut` — указатель `export/capcut_draft.json` на проект внутри
`CAPCUT_DRAFT_DIR`: сам draft обязан лежать в каталоге CapCut (вне `work/<run>/`),
а указатель остаётся внутри прогона (`docs/specs/capcut-editing.md` §6).

### Локальные движки и модели

Всё работает локально; `pipeline doctor` показывает статус каждого компонента.

| Компонент | Где лежит | Этапы |
|---|---|---|
| whisper.cpp `ggml-large-v3` (~2.9 ГБ) | `~/.cache/whisper/ggml-large-v3.bin` (`MAKEMYCLIP_WHISPER_MODEL`) | `transcribe`, `captions` |
| mediapipe 1.x + `blaze_face_short_range.tflite` | `.venv`, `~/.local/share/mediapipe/` (`MEDIAPIPE_FACE_MODEL`) | `eye_line` |
| opencv (`cv2`) | `.venv` | `eye_line` (fallback Haar), `shot_select` |
| librosa, soundfile | `.venv` | `beat_map`, `audio_analyze` |
| scenedetect | `.venv` | `shot_select` |
| pycapcut 0.0.4, draftseam | `.venv` | `export_capcut`, fallback |
| Piper + голос `ru_RU-irina-medium` | `/opt/homebrew/bin/piper`, `~/.local/share/piper/` (`TTS_ENGINE=piper`, `TTS_VOICE_PATH`) | `tts` |
| Wav2Lip (`wav2lip_gan.pth` + s3fd) + `.venv-ml` (Python 3.11, torch 2.5) | `~/.local/share/wav2lip/` (`LIPSYNC_MODEL=wav2lip`, `LIPSYNC_CMD=.../run.sh {portrait} {voice} {output}`) | `lipsync` |
| ffmpeg/ffprobe 9.1, `whisper-cli`, `clip` | `/opt/homebrew/bin` | все этапы |

Установка (пример): `.venv/bin/pip install mediapipe librosa soundfile "scenedetect[opencv]" piper-tts`,
модель лица — `blaze_face_short_range.tflite` из mediapipe-models, голос Piper — из
`rhasspy/piper-voices` (`ru/ru_RU/irina/medium`). Wav2Lip живёт вне репозитория
(`~/.local/share/wav2lip/`), его код и веса **некоммерческие** — для публикации нужна
проверка лицензии; этап `lipsync` при отсутствии движка собирает статичный портрет с
предупреждением, поэтому офлайн-режим P2 без модели остаётся рабочим.

### Тесты и линтеры

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
.venv/bin/python -m ruff format --check src tests
```
