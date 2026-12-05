# Спек: общие компоненты пайплайнов (shared core)

> Статус: **черновик; развилки закрыты (2026-12-05), ждёт приёмки лида**
> Дата: 2026-12-05
> Роль документа: постановка задачи для лида. Код продукта не меняет.
> Индекс: `docs/specs/video-audio-pipeline.md`. Пайплайны: `docs/specs/pipelines/*.md`.

## 1. Назначение

Три пайплайна продуктовой линейки — редактирование (P0), музыкальный клип (P1), AI-аватар (P2) —
переиспользуют одно ядро: CLI-оркестратор, контракт этапа, рабочую директорию прогона,
ingest/транскрипцию/нормализацию, нейтральную модель таймлайна, экспортёры, окружение и
LLM-слой. Документ фиксирует это ядро, чтобы спеки пайплайнов описывали только отличия.

Терминология:

- **Пайплайн** — продуктовый конвейер (P0/P1/P2).
- **Этап (runtime-агент)** — детерминированный CLI-модуль с контрактом входа/выхода (§5).
- **DSH-агент** — роль в DeepSeek Harness (лид/субагент), которая разрабатывает и принимает
  пайплайн; спека — `docs/specs/agents.md`. Это не runtime-этап.

## 2. Границы общего ядра

### Общее для всех пайплайнов
- CLI `pipeline` с подкомандами (§3).
- Контракт этапа и JSON-отчёт (§5).
- Раскладка рабочей директории прогона и манифест `run.json` (§4).
- Нейтральная модель таймлайна `edit_plan.json` и адаптеры экспорта (§7).
- Общие этапы: `ingest`, `transcribe`, `normalize`, `captions`, `eye_line`,
  `export_*`, `convert_fcpxml` (§6).
- YAML-конфиг прогона, схема и валидация (§8).
- LLM-слой DeepSeek и правила деградации (§9).
- Окружение, пины версий, Apple Silicon, офлайн-режим (§10).
- Сквозные нефункциональные требования и общие риски (§11–12).

### Не общее (живёт в спеке пайплайна)
- Граф этапов и их порядок.
- Специфичные этапы: `mix`/`master`/`beat_map` (P1), `tts`/`lipsync`/`compose` (P2).
- Специфичные конфиги поведения (`editing_behavior.yaml`, `clip_behavior.yaml`,
  `avatar_behavior.yaml`) и их дефолты.
- DoD, метрики и риски пайплайна.

## 3. CLI и подкоманды

Одна точка входа — бинарь `pipeline`. Пайплайн выбирается **в конфиге** (`pipeline.kind`),
подкоманда не меняет реализацию этапов.

```bash
pipeline run <config.yaml>                     # прогон пайплайна, выбранного в конфиге
pipeline run <config.yaml> --from <stage>      # продолжить с этапа (кэш предыдущих)
pipeline regen --from work/<run>/edit/edit_plan.json --target capcut --version 9.5
pipeline convert --from project.fcpxml --to capcut --profile 9.5
pipeline doctor                                # проверка окружения (см. environment.md)
pipeline stages                                # список этапов и версий
```

- `regen` и `convert` — независимые команды: не перезапускают транскрипцию и не пересчитывают
  решения, работают от уже готового `edit_plan.json`.
- Код возврата: `0` — успех, `2` — ошибка входа/конфига, `3` — частичный успех
  (артефакты есть, но с предупреждениями).

## 4. Рабочая директория прогона

```
work/<run-id>/                 # run-id = <kind>-<YYYYMMDD-HHMMSS>-<hash8>
  inputs/                      # ссылки/копии исходников (не модифицируются)
  ingest/                      # нормализованные входы, media-info.json
  transcript/                  # transcript.json, transcript.srt
  edit/                        # edit_plan.json — нейтральная модель таймлайна
  audio/                       # P1: audio_analyze, роли дорожек
  mix/                         # P1: mix.wav, master.wav, mix_report.json
  beat/                        # P1: beat_map.json
  script/                      # P2: script.json (разметка пауз/ударений)
  tts/                         # P2: voice.wav
  lipsync/                     # P2: avatar.mp4 до композитинга
  render/                      # промежуточные рендеры
  export/                      # финальные артефакты (draft / fcpxml / mp4)
  logs/<stage>.log
  run.json                     # манифест прогона
```

`run.json` (минимальный контракт):

```json
{
  "schema": "run/v1",
  "run_id": "edit-20261205-2240-ab12cd34",
  "kind": "edit",
  "config": {"path": "config.yaml", "sha256": "..."},
  "stages": [
    {"name": "transcribe", "status": "ok", "started_at": "...", "finished_at": "...",
     "artifacts": [{"path": "transcript/transcript.json", "role": "transcript"}],
     "metrics": {"segments": 214, "lang": "ru"}, "engine": {"name": "whisper.cpp", "version": "..."}}
  ]
}
```

**Кэш и идемпотентность.** Ключ этапа = `sha256(входные файлы + релевантный блок конфига +
версия этапа)`. Совпадение ключа → `status: skip`, артефакты берутся из кэша. Флаг
`common.keep_intermediate: false` удаляет промежуточные каталоги после экспорта.

## 5. Контракт этапа (runtime-агент)

| Свойство | Требование |
|---|---|
| Вход | аргументы CLI + JSON на stdin (пути, конфиг, ссылки на артефакты предыдущих этапов) |
| Выход stdout | **только** один JSON-объект отчёта |
| Выход stderr | человекочитаемые логи (дублируются в `logs/<stage>.log`) |
| Артефакты | только внутри `work/<run-id>/`, пути относительно run-директории |
| Идемпотентность | повторный запуск с тем же входом не дублирует работу и не меняет артефакты |
| Секреты | не логируются; ключи берутся из env |

Отчёт:

```json
{
  "status": "ok",
  "artifacts": [{"path": "transcript/transcript.json", "role": "transcript"}],
  "metrics": {"duration_sec": 41.2, "lufs_in": -23.1},
  "warnings": ["segment 12: low confidence"],
  "errors": [],
  "timings": {"wall_sec": 812.4},
  "engine": {"name": "whisper.cpp", "version": "1.7.4"}
}
```

Правила: `warnings` не роняют этап; `errors` непустой → `status: failed` и код возврата `3`
(артефакты предыдущих этапов сохраняются); неизвестный этап — код `2`.

## 6. Общие этапы

| Этап | Назначение | Движок | Пайплайны |
|---|---|---|---|
| `ingest` | проверка кодеков, media-info, нормализация контейнера/частоты кадров | ffprobe/ffmpeg | P0, P1, P2 |
| `transcribe` | речь → транскрипт с таймкодами (RU), SRT | whisper.cpp `ggml-large-v3` | P0, P2 (P1 — лирика) |
| `eye_line` | детекция одного лица, линия глаз, кроп/выравнивание | MediaPipe (fallback OpenCV Haar) | P0, P2 (P1 — опц.) |
| `captions` | субтитры: SRT / текстовая дорожка редактора / burned | makemyclip / pycapcut / ffmpeg | P0, P1 (лирика), P2 |
| `normalize` | громкость EBU R128: `-14 LUFS`, true peak `-1 dBTP` | ffmpeg loudnorm | P0, P2 (P1 — `master`) |
| `speed` | ускорение видео+аудио с сохранением синхронизации | ffmpeg / pycapcut | P0, P1 |
| `export_capcut` | `edit_plan` → CapCut draft | pycapcut (fallback draftseam) | P0 (P1 — опц.) |
| `export_fcpxml` | `edit_plan` → FCPXML/EDL | Python (lxml) | P0 |
| `export_mp4` | `edit_plan` → склеенный mp4 | ffmpeg | P0, P1, P2 |
| `convert_fcpxml` | FCPXML (FCP/DaVinci/Premiere) → `edit_plan` | Python (lxml) | P0 (независимый) |

Этапы пайплайнов и их порядок — в `docs/specs/pipelines/*.md`; детали CapCut-адаптера —
`docs/specs/capcut-editing.md`.

## 7. Нейтральная модель таймлайна (`edit_plan.json`)

Единственный источник истины о монтаже: решения принимаются один раз, экспортёры — сменные
адаптеры. Минимальная схема v1 (уточняется на прототипе P0):

```json
{
  "version": 1,
  "source": {"media": ["inputs/a.mov"], "fps": 30, "width": 1080, "height": 1920},
  "tracks": [
    {"id": "v1", "kind": "video", "muted": false, "segments": [
      {"src": "inputs/a.mov", "src_in": 12.5, "src_out": 48.2, "timeline_in": 0.0,
       "speed": 1.05, "effects": [], "transitions": [{"at": 35.7, "kind": "dissolve", "duration": 0.3}]}
    ]},
    {"id": "a1", "kind": "audio", "segments": [{"src": "inputs/music.wav", "src_in": 0, "src_out": 180.0,
       "timeline_in": 0.0, "volume_db": -18}]},
    {"id": "t1", "kind": "text", "caption_style": "capcut_text_track", "segments": []}
  ],
  "captions": [{"start": 0.5, "end": 2.1, "text": "Привет"}],
  "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
  "meta": {"created_by": "pipeline", "kind": "edit", "config_sha256": "..."}
}
```

Правила:
- схемы версионируются (`version`); несовместимое изменение → новая версия + миграция в `regen`;
- `edit_plan` не содержит абсолютных путей (только относительно run-директории);
- правки человека в CapCut не возвращаются в `edit_plan` (односторонний поток), поэтому
  `regen` — только повторный рендер из сохранённого плана.

## 8. Конфигурация прогона

Один YAML на прогон; общая часть + блок пайплайна.

```yaml
schema_version: 1
pipeline:
  kind: edit                      # edit | clip | avatar
common:
  work_dir: work                  # относительно cwd
  keep_intermediate: true
  threads: auto                   # ffmpeg/whisper
  retry: {max: 3, backoff_sec: 2}
llm:
  enabled: true                   # false → детерминированный режим
  model: deepseek-chat
export:
  target: capcut                  # capcut | fcpxml | edl | mp4
edit: {...}                       # блок пайплайна P0 (editing_behavior.yaml)
```

- `pipeline.kind` выбирает граф этапов; неизвестный kind — ошибка валидации (код `2`).
- Схема и дефолты каждого блока — в спеке пайплайна; `schema_version` несовместимо меняется
  только вместе с кодом и спекой.

## 9. LLM-слой (DeepSeek)

**Где используется:** `duplicate_pick` (смысловая часть выбора дубля, P0), `script` (P2.1),
`shot_select` (P1, опц.), `storyboard` (P2.2). **Где не используется:** ingest, транскрипция, тишина,
линия глаз, сведение, beat detection, lip-sync — всё детерминированно.

- Модели: `deepseek-chat` — быстрые решения; `deepseek-reasoner` — планирование/сложный выбор.
- Ответы в JSON (structured output), температура низкая (0–0.3), seed фиксируется, ответы
  кэшируются по `sha256(prompt)`.
- Ключ: `DEEPSEEK_API_KEY`; бюджет: `llm.max_calls_per_run` (дефолт 20) и таймаут 60 с на вызов;
  retry с экспоненциальным backoff на 429/5xx (это rate limit API, не Telegram FloodWait).
- **Деградация:** при `llm.enabled: false`, отсутствии ключа или исчерпании бюджета пайплайн
  продолжает работу на детерминированных правилах, в `run.json` — предупреждение.
- **Приватность:** в облако уходят только текстовые фрагменты (транскрипт, сценарий), аудио и
  видео — никогда. Персональные данные в речи — риск (см. §12).

## 10. Окружение и воспроизводимость

Детали установки — `docs/specs/environment.md`. Базовые пины:

| Компонент | Версия |
|---|---|
| macOS / Apple Silicon | brew в `/opt/homebrew`, M-серия |
| Python | 3.13.3 (pyenv), venv на пайплайн/ML |
| Node / pnpm | 26.8.1 / 12.26.0 |
| ffmpeg / ffprobe | 9.1 |
| makemyclip (`clip`) | `@makemyclip/editor@0.6.2` |
| whisper.cpp | `whisper-cli`, модель `ggml-large-v3` (~3 ГБ) |
| pycapcut | 0.0.4 (CapCut 8.2.0 / 9.5.0.4050) |

Требования: всё работает локально, без облачных GPU; P0 полностью офлайнен (LLM-этапы —
опциональны); версии пинуются, апгрейд — через спеку и `doctor`.

## 11. Сквозные нефункциональные требования

- **Одна команда** на прогон; ошибки понятны без чтения логов; логи на русском.
- **Производительность:** 10-минутный исходник P0 ≤ 15 минут на M1/M2 (транскрипция — самый
  долгий этап, бенчмарк до выбора режима `large-v3`); P1 — сведение ≤ 2× длительности;
  P2 — рендер ≤ 10× realtime (см. DoD пайплайна).
- **Диск:** промежуточные артефакты чистятся флагом; оценка объёма на прогон — 2–5 ГБ.
- **Сегментация и детерминизм:** одинаковые вход+конфиг → одинаковый `edit_plan` (LLM-ответы
  кэшируются по промпту).
- **Безопасность:** медиа не покидает машину; секреты — только env; логи без ключей.

## 12. Общие риски

| Риск | Уровень | Митигация |
|---|---|---|
| **ToS Telegram** при публикации результатов (вне MVP) | Высокий | публикация — отдельная задача с ревью лимитов; в MVP только локальные файлы |
| **FloodWait / rate limit** DeepSeek API | Средний | backoff/retry, бюджет вызовов, кэш ответов, офлайн-деградация |
| **KYC облачных аватар/TTS-сервисов** | Средний | MVP — открытые модели; облако — только заглушка-интерфейс |
| **Юр. риски РФ** (персональные данные в речи, маркировка, авторские права) | Высокий | чек-лист перед публикацией; вне кода; минимизация текста в LLM |
| **Лицензии моделей/софта** (pycapcut, draftseam, TTS, lip-sync, звуковые библиотеки) | Средний | проверка лицензий до включения в прод; фиксация в спеке пайплайна |
| **Приватность** (аудио/видео уходят в LLM/облако) | Средний | только текст в LLM; запрет загрузки медиа; локальный режим по умолчанию |
| **Воспроизводимость** на чистом Mac | Средний | пины версий, `pipeline doctor`, smoke-набор |
| **Диск/память** (large-v3 + промежуточные) | Низкий | флаг очистки, лимит кэша |

## 13. Решения (2026-12-05)

1. **Один бинарь** `pipeline`; пайплайн выбирается `pipeline.kind` в конфиге (§3). Три бинаря
   не заводим.
2. **Схема `edit_plan` v1 фиксируется** этим документом как база (§7); расширения —
   обратносовместимо, иначе `version: 2` + миграция в `regen`.
3. **`work/` — `./work`** рядом с конфигом (в репозитории, каталог в `.gitignore`); путь
   переопределяется `common.work_dir`.
4. **`run.json` — внутренний контракт**; публичным (для UI/уведомлений) станет отдельным решением.
5. **Бюджет LLM — 20 вызовов/прогон**, в `duplicate_pick` — не более 10 (§9).
6. **Владелец shared core — лид P0** (`blog-edit-lead`): правки через спеку `shared.md`, с
   уведомлением остальных лидов; чужие пайплайны не трогает.

## 14. Связанные документы

- `docs/specs/video-audio-pipeline.md` — индекс линейки.
- `docs/specs/pipelines/video-editing.md`, `music-clip.md`, `ai-avatar.md` — пайплайны.
- `docs/specs/agents.md` — DSH-лиды и субагенты.
- `docs/specs/capcut-editing.md` — детали CapCut-адаптера.
- `docs/specs/environment.md` — установка и переменные окружения.
