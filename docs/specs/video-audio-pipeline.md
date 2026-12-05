# Спек: пайплайн обработки видео и аудио — индекс линейки

> Статус: **черновик; развилки закрыты (2026-12-05), ждёт приёмки лида**
> Дата: 2026-12-05
> Роль документа: **индекс** (карта линейки и приоритеты). Детальные постановки — в
> `docs/specs/pipelines/*.md`, общее ядро — `docs/specs/shared.md`.

## 1. Цель

Собрать локальный (Apple Silicon) конвейер производства видео-контента трёх типов. Всё работает
на этой машине; LLM-агенты — DeepSeek API; тяжёлые операции — ffmpeg / makemyclip / открытые
модели. Публикация в соцсети/Telegram — вне MVP (отдельная задача, см. риски).

Ключевое архитектурное решение — **нейтральная модель таймлайна** `edit_plan.json`: решения о
монтаже принимаются один раз, экспортёры (CapCut / FCPXML / EDL / mp4) — сменные адаптеры
(`shared.md` §7).

## 2. Три пайплайна

| # | Пайплайн | Приоритет | Вход → выход | Ключевые движки | Спека |
|---|---|---|---|---|---|
| 1 | **Редактирование видео** | P0 (первый) | медиа + `editing_behavior.yaml` → CapCut draft / FCPXML / mp4 | ffmpeg, makemyclip, whisper, pycapcut | `pipelines/video-editing.md` |
| 2 | **Сведение музыки + клип** | P1 | видео + аудиодорожки (речь/треки) → микс `master.wav` + клип под бит | ffmpeg (ducking/loudnorm), librosa/aubio | `pipelines/music-clip.md` |
| 3 | **AI-аватар → мультфильмы** | P2 | сценарий + аватар + фон → talking-head видео; далее — мультфильмы | TTS, lip-sync (SadTalker/Wav2Lip/EchoMimic), ffmpeg | `pipelines/ai-avatar.md` |

Пайплайны переиспользуют общее ядро (`shared.md`): CLI `pipeline`, контракт этапов, рабочая
директория прогона, ingest/транскрипция/нормализация, экспортёры, LLM-слой.

## 3. Общие принципы

- **Локально и офлайн:** медиа не покидает машину; P0 работает без LLM (детерминированные этапы).
- **Один CLI** `pipeline run|regen|convert|doctor` (`shared.md` §3); пайплайн выбирается в конфиге.
- **Одна команда на прогон**, понятные ошибки, читаемые логи; каждый этап запускается изолированно.
- **DoD и метрики** у каждого пайплайна свои (в его спеке), общие требования — в `shared.md` §11.
- **DSH-агенты:** 3 лида (по одному на пайплайн) + доменные субагенты; спека — `agents.md`.

## 4. Карта документов

| Документ | Роль |
|---|---|
| `docs/specs/video-audio-pipeline.md` | этот индекс: линейка, приоритеты, сводка рисков |
| `docs/specs/shared.md` | общее ядро: контракты, `edit_plan`, конфиг, LLM, окружение, сквозные риски |
| `docs/specs/pipelines/video-editing.md` | пайплайн 1 (P0): монтаж, CapCut, regen/convert |
| `docs/specs/pipelines/music-clip.md` | пайплайн 2 (P1): сведение аудио, карта битов, клип |
| `docs/specs/pipelines/ai-avatar.md` | пайплайн 3 (P2): talking head, roadmap мультфильмов |
| `docs/specs/capcut-editing.md` | детали CapCut-адаптера и `editing_behavior.yaml` |
| `docs/specs/agents.md` | DSH-лиды и доменные субагенты (пресеты, инструменты, модели) |
| `docs/specs/environment.md` | установка софта, переменные окружения, `pipeline doctor` |

## 5. Приоритеты и порядок работ

1. **P0** даёт ядро: `ingest`, `transcribe`, `edit_plan`, экспортёры, CapCut-адаптер — с него
   начинается вся линейка.
2. **P1** стартует после готовности ядра (достаточно `ingest`/`transcribe`/`edit_plan`/`export_mp4`;
   CapCut-адаптер не обязателен).
3. **P2.1** (talking head) может идти параллельно P1 после ядра: зависимости — TTS/lip-sync/ffmpeg,
   пересечений с монтажом мало.
4. **P2.2** (мультфильмы) — только после приёмки P2.1 и P0/P1 (переиспользует `mix` и `edit_plan`).

## 6. Риски (сводно)

Полные таблицы — в спеках пайплайнов; сквозные — `shared.md` §12.

| Риск | Уровень | Где детали |
|---|---|---|
| **ToS Telegram** при будущей публикации (вне MVP) | Высокий | `shared.md` §12 |
| **FloodWait / rate limit** DeepSeek API | Средний | `shared.md` §12 |
| **KYC облачных сервисов** (аватар/TTS) | Средний | `shared.md` §12, `pipelines/ai-avatar.md` |
| **Юр. риски РФ** (персданные, маркировка, контент) | Высокий | `shared.md` §12 |
| **Авторские права на музыку и визуал** (клипы) | **Высокий** | `pipelines/music-clip.md` §10 |
| **Права на лицо / deepfake** (аватар) | **Высокий** | `pipelines/ai-avatar.md` §8 |
| **Лицензии открытых моделей** (TTS, lip-sync, CapCut-инструменты) | Средний/Высокий | `pipelines/ai-avatar.md` §8, `capcut-editing.md` §9 |
| **Версия CapCut ломает draft-формат** | Средний | `pipelines/video-editing.md` §8 |
| **Производительность на Apple Silicon** (нет CUDA) | Средний | `pipelines/*`, `shared.md` §11 |

## 7. Решения по развилкам (2026-12-05)

Развилки закрыты; остались только задачи прототипа (калибровка, бенчмарки), они не блокируют старт.

| Вопрос | Решение | Где зафиксировано |
|---|---|---|
| Стиль аватара и мультфильмов | **2D-стилизованный (мультяшный)** | `pipelines/ai-avatar.md` §5, §9 |
| Источник аватара | **сгенерированный персонаж**; фото пользователя — вне MVP (позже только с письменным согласием) | `pipelines/ai-avatar.md` §3, §9 |
| TTS-движок | **bake-off на прототипе**: Piper / Silero / XTTS v2 на 5 RU-фразах; критерии — качество, скорость на M-серии, лицензия | `pipelines/ai-avatar.md` §5, §9 |
| Lip-sync-модель | **bake-off на прототипе, старт с SadTalker** (сравнить с Wav2Lip / EchoMimic / LivePortrait) | `pipelines/ai-avatar.md` §5, §9 |
| Облачный GPU/сервисы | **только локально** (Apple Silicon); облако — отдельное решение позже | `pipelines/ai-avatar.md` §2, §9 |
| Whisper-модель | `ggml-large-v3` (скачивается) | `environment.md` §5 |
| Версия CapCut | установлена **9.9.0**; целевой профиль — **`9.5`** (последний валидированный), проверка открытия + калибровка fixture | `capcut-editing.md` §6.2, §10 |
| Каталог CapCut | `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` (подтверждён) | `environment.md` §1 |
| Лицензии музыки | **предупреждение + чек-лист**, экспорт не блокируется | `pipelines/music-clip.md` §5, §11 |
| Выход клипа P1 | `mp4` + **опциональный** CapCut draft | `pipelines/music-clip.md` §3, §11 |
| Лирика/субтитры в клипе | **в MVP** (SRT по транскрипту; караоке-подсветка по битам — опция) | `pipelines/music-clip.md` §7, §9 |
| Владелец shared core | лид P0 (`blog-edit-lead`), изменения по спеке с уведомлением лидов | `agents.md` §9, `shared.md` §13 |
| Имена пресетов | `blog-*` | `agents.md` §2, §9 |
| Единый CLI | один бинарь `pipeline`, пайплайн — `pipeline.kind` в конфиге | `shared.md` §3, §13 |
| Схема `edit_plan` | v1 фиксируется сейчас как база; расширения — с миграцией в `regen` | `shared.md` §7, §13 |
| `work/` | `./work` в cwd (в `.gitignore`), путь — в конфиге | `shared.md` §4, §13 |
| `run.json` | внутренний контракт; публичным станет при появлении UI | `shared.md` §4, §13 |
| Бюджет LLM | 20 вызовов/прогон (в `duplicate_pick` — до 10) | `shared.md` §9, §13 |
| Лимит шагов / командная доска | лимита нет; `tool-agent-team` не используем | `agents.md` §4, §9 |
| `present` у лида | да, для отчётов приёмки | `agents.md` §4, §9 |

## 8. Зависимости и софт

Полный список и команды установки — `docs/specs/environment.md`; процедура с нуля
(софт + профиль DSH + все агенты) — `docs/specs/bootstrap.md`. Кратко:

- `ffmpeg`/`ffprobe` 9.1 — установлено;
- `@makemyclip/editor` 0.6.2 (бинарь `clip`) — установлено;
- whisper.cpp + `ggml-large-v3` — установлено/скачивается;
- Python 3.13.3, Node 26.8.1, pnpm 12.26.0 — установлено;
- **CapCut desktop 9.9.0** — установлен; draft-каталог подтверждён (`environment.md` §1);
- `pycapcut` 0.0.4, `draftseam`, `mediapipe`/`opencv-python`, `lxml` — ставятся в venv (§2.1);
- P1: `librosa`/`aubio` — не установлены;
- P2: TTS/lip-sync-модели, PyTorch-venv — не установлены.
