# Спек: агенты пайплайна

> Статус: черновик. Дополняет `video-audio-pipeline.md`.

Агенты = CLI-скрипты (Node/Python) с единым контрактом входа/выхода. Оркестрацию и «мозги» (планирование графа, сценарии, выбор нарезок) выполняет DeepSeek API; тяжёлые детерминированные операции — ffmpeg / makemyclip / открытые модели.

## 1. Контракт агента (единый)

Каждый агент:

- Получает вход через аргументы CLI или stdin (JSON).
- Возвращает JSON-отчёт на stdout: `{status, files[], logs[], errors[], metrics{}}`.
- Пишет артефакты в рабочую директорию этапа (`work/<stage>/`).
- Идемпотентен: повторный запуск не дублирует работу.
- Логирует в `logs/<stage>.log`.

## 2. Оркестратор (`pipeline`)

- Вход: конфиг пайплайна (YAML/JSON) + входные медиа.
- Планирует граф этапов (с помощью DeepSeek при необходимости).
- Запускает агентов по порядку, пробрасывает артефакты.
- Retry/backoff для внешних вызовов (DeepSeek API — FloodWait).
- Единая точка запуска: `pipeline run <config>`.

## 3. Агенты по этапам

| Агент | Формат | Обязанности | Движок |
|-------|--------|-------------|--------|
| `ingest` | все | нормализация входных файлов, проверка кодеков, медиа-инфо | ffprobe/ffmpeg |
| `transcribe` | P0, P2 | речь → транскрипт с таймкодами (RU) | whisper.cpp (makemyclip) |
| `silence` | P0 | удаление/сжатие тишины | makemyclip `clip` |
| `behavior_load` | P0 | чтение/валидация `editing_behavior.yaml` | — |
| `duplicate_pick` | P0 | отбор дублей: чёткость звука + качество склейки; отклонённые — на mute-дорожки | DSP + DeepSeek |
| `eye_line` | P0 | лёгкая детекция одного лица у точек склейки | MediaPipe / OpenCV Haar |
| `timeline_build` | P0 | сборка нейтрального `edit_plan.json` | Python |
| `assemble` | P0, P1 | нарезка/склейка по таймкодам или битам | ffmpeg / makemyclip |
| `normalize` | P0, P1 | loudnorm, выравнивание громкости | ffmpeg |
| `speed` | P0, P1 | ускорение (factor) видео+аудио | ffmpeg / pycapcut |
| `transitions` | P0 | бесшовные переходы (линия глаз) | ffmpeg / pycapcut |
| `captions` | P0 | SRT / текстовая дорожка CapCut | makemyclip / pycapcut |
| `export_capcut` | P0 | рендер `edit_plan` → CapCut draft (перегенерация по версии) | pycapcut |
| `export_fcpxml` | P0 | рендер `edit_plan` → FCPXML/EDL | Python / makemyclip |
| `convert_fcpxml` | доп. | FCPXML (FCP/DaVinci/Premiere) → `edit_plan` → CapCut | lxml |
| `beat` | P1 | onset/beat detection, карта битов | ffmpeg / scenedetect |
| `script` | P2 | генерация сценария | DeepSeek API |
| `tts` | P2 | синтез речи | TTS-движок (уточнить) |
| `avatar` | P2 | анимация губ/лица | SadTalker/Wav2Lip/EchoMimic (уточнить) |
| `compose` | P2 | композитинг сцены (аватар+фон) | ffmpeg/модель |

### 3.1 Архитектурный принцип

Этап `timeline_build` порождает **нейтральную модель таймлайна** `edit_plan.json` — единственный источник истины о монтаже. Экспортёры (`export_capcut`, `export_fcpxml`, mp4) — взаимозаменяемые адаптеры поверх неё. Отсюда:
- смена целевого формата = смена адаптера, решения не пересчитываются;
- перегенерация под другую версию CapCut — `pipeline regen --from edit_plan.json`;
- конвертация чужих проектов — обратный адаптер `convert_fcpxml`.

Подробно: `docs/specs/capcut-editing.md`.

## 4. DeepSeek-интеграция

- Роль: планирование графа, генерация сценария (P2), помощь в выборе нарезок.
- Модели: `deepseek-chat` (быстрые решения), `deepseek-reasoner` (сложное планирование).
- Ключ из env `DEEPSEEK_API_KEY`. Rate limit → exponential backoff.
- Fallback: если API недоступен, P0-пайплайн работает **без** LLM (детерминированные агенты).

## 5. Критерии готовности

- [ ] `pipeline run` выполняет P0 от ингеста до экспорта одной командой.
- [ ] Каждый агент можно запустить изолированно.
- [ ] JSON-контракты валидны, ошибки прозрачны.
- [ ] P0 не зависит от LLM (работает офлайн).

## 6. Открытые вопросы

- Формат конфига → **решено: YAML**.
- Язык агентов → **решено: смешанно** — Node (pnpm) для монтажа/makemyclip-интеграции, Python для ML-этапов (P2).
