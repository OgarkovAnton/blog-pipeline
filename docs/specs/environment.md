# Спек: окружение, плагины и софт

> Статус: черновик; развилки закрыты (2026-12-05). Дополняет `docs/specs/shared.md` и спеки пайплайнов.
> Установка с нуля (софт + профиль DSH + все агенты) — `docs/specs/bootstrap.md`.

## 1. Текущее состояние машины (проверено, установка выполнена)

| Компонент | Статус | Версия/путь |
|-----------|--------|-------------|
| macOS | Apple Silicon (brew в `/opt/homebrew`) | — |
| Python | есть | 3.13.3 (pyenv) |
| Node | есть | 26.8.1 |
| npm | есть | — |
| pnpm | **установлен** | 12.26.0 |
| ffmpeg / ffprobe | **установлен** | 9.1 |
| makemyclip | **установлен** | `@makemyclip/editor@0.6.2`, бинарь `clip` в `/opt/homebrew/bin/clip` |
| whisper.cpp (`whisper-cli`) | установлен (зависимость makemyclip) | `/opt/homebrew/bin/whisper-cli` |
| whisper-модель | **скачивается** (`ggml-large-v3`, 1.3 ГБ из ~3 ГБ) | `~/.cache/whisper/ggml-large-v3.bin` |
| CapCut desktop | **установлен** | 9.9.0 (bundle 301); draft: `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` |
| `pycapcut` | **не установлен** (ставится в venv, §2.1) | 0.0.4 |
| `draftseam` | **не установлен** (fallback) | MIT, Python 3.12+ |

## 2. Команды установки

### 2.0 Выполнено
```bash
brew install ffmpeg                 # ffmpeg/ffprobe 9.1
brew install pnpm                   # pnpm 12.26.0
npm install -g @makemyclip/editor   # бинарь clip
```

### Самопроверка `clip doctor` (результат)
- ✓ Node.js 26.8.1, FFmpeg 6.0 (bundled ffmpeg-static), drawtext, vidstab, workspace, font Arial.
- ✓ whisper.cpp `whisper-cli` установлен.
- ! Whisper-модель не задана → транскрипция/нарезка по транскрипту/субтитры выключены, пока не задать `MAKEMYCLIP_WHISPER_MODEL`.

### 2.1 Для P0 — экспорт в CapCut (Python, отдельный venv)

```bash
python3 -m venv .venv && source .venv/bin/activate

# Генерация draft-проектов CapCut с нуля
pip install pycapcut==0.0.4        # GuanYixuan/pyCapCut; валидирован на CapCut 8.2.0 / 9.5.0.4050

# (опционально) инспекция/патч существующих draft + check-валидация
pip install -e git+https://github.com/SuperMarioYL/draftseam.git#egg=draftseam

# лёгкая детекция одного лица (линия глаз) + парсинг FCPXML
pip install mediapipe opencv-python lxml
```

> `pycapcut` — основной генератор draft; `draftseam` — fallback для патча существующих проектов и `check`-валидации.
> `draftseam` требует Python 3.12+; системный Python 3.13.3 подходит.

### 2.2 Для P1 — сведение и биты
```bash
pip install librosa soundfile      # BPM/onset/beat tracking, анализ уровней
pip install "scenedetect[opencv]"  # отбор шотов/сцен для клипа
brew install aubio                 # (опция) CLI aubioonset/aubiotrack как кросс-проверка
```

### 2.3 Для P2 — аватар и мультфильмы (позже, тяжёлое)
- Отдельный venv для ML (`.venv-ml`), `pip install torch torchaudio` (MPS на Apple Silicon).
- TTS: **выбрать** (Piper / Coqui XTTS v2 / Silero); Piper — бинарь, XTTS — pip-пакет.
- Lip-sync: **выбрать** (Wav2Lip / SadTalker / EchoMimic / LivePortrait); проверить лицензии и
  работу на M-серии (MPS/CPU), зафиксировать в `docs/specs/pipelines/ai-avatar.md`.
- Для мультфильмов (3.2): модели генерации сцен/персонажей — отдельное решение, вне MVP.

## 3. Проверка окружения (Definition of Done для этого документа)

- [ ] `ffmpeg -version` и `ffprobe -version` работают.
- [ ] `clip doctor` проходит самопроверку.
- [ ] `pnpm -v` работает.
- [ ] `python3 --version` и `node --version` доступны агентам.
- [ ] `MAKEMYCLIP_WHISPER_MODEL` задан, модель скачана полностью.
- [ ] `python -c "import pycapcut"` работает в venv.
- [ ] `DEEPSEEK_API_KEY` задан (для LLM-этапов; P0 работает без него).
- [ ] CapCut desktop 9.9.0 установлен; каталог `CAPCUT_DRAFT_DIR` существует.
- [ ] `ffmpeg -filters | grep -E "loudnorm|sidechaincompress|acrossfade"` — фильтры P0/P1 доступны.
- [ ] `python -c "import librosa"` работает (P1).
- [ ] TTS/lip-sync-движки установлены и отвечают на smoke-запросе (P2, после выбора).

## 4. Переменные окружения

| Переменная | Назначение | Обязательна |
|-----------|-----------|-------------|
| `DEEPSEEK_API_KEY` | LLM-агенты (duplicate_pick, планирование) | для LLM-этапов |
| `PIPELINE_WORK` | рабочая директория артефактов (по умолч. `./work`) | нет |
| `MAKEMYCLIP_WHISPER_MODEL` | путь к ggml-модели whisper | **да** для транскрипции/субтитров |
| `CAPCUT_DRAFT_DIR` | каталог проектов CapCut: `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` | да для экспорта в CapCut |
| `TTS_ENGINE` | выбранный TTS-движок (`piper`/`xtts`/`silero`) | для P2 |
| `LIPSYNC_MODEL` | выбранная lip-sync-модель (`wav2lip`/`sadtalker`/`echomimic`) | для P2 |
| `AUDIO_TARGET_LUFS` | целевая громкость микса (по умолчанию `-14`) | нет |

Переменные заданы в `~/.zshrc` и `~/.zprofile`:
```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
```

Каталог проектов CapCut на этой машине (подтверждён 2026-12-05):
`~/Movies/CapCut/User Data/Projects/com.lveditor.draft`.

## 5. Скачивание whisper-модели (в процессе)

Модель: `ggml-large-v3` (~3 ГБ), источник https://huggingface.co/ggerganov/whisper.cpp

```bash
# запущено в фоне с докачкой
curl -sS -L --fail -C - -o ~/.cache/whisper/ggml-large-v3.bin \
  "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin"
```
- Лог: `~/.cache/whisper/download.log`
- Докачка: `curl -C -` (при обрыве просто перезапустить ту же команду).
- Проверка готовности: файл должен быть ~2.95 ГБ; затем `clip doctor` должен показать все ✓.

## 6. Решения (2026-12-05)

**Whisper-модель — решено**: `ggml-large-v3` (~3 ГБ). Скачивается фоном в `~/.cache/whisper/ggml-large-v3.bin` (лог `~/.cache/whisper/download.log`), докачка через `curl -C -`.
Переменная задана в `~/.zshrc` и `~/.zprofile`:
```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
```

**Прочее — решено (2026-12-05):**
- `CAPCUT_DRAFT_DIR` = `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` (подтверждён).
- TTS-движок и lip-sync-модель — bake-off на прототипе (Piper/Silero/XTTS v2; SadTalker старт,
  сравнение с Wav2Lip/EchoMimic/LivePortrait), см. `docs/specs/pipelines/ai-avatar.md` §9.
