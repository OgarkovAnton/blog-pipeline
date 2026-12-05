# Спек: окружение, плагины и софт

> Статус: черновик. Дополняет `video-audio-pipeline.md` и `agents.md`.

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

### 2.2 Рекомендуется (для P1)
```bash
brew install scenedetect   # python: pip install scenedetect[opencv]
```

### 2.3 P2 — аватар (позже, тяжёлое)
- TTS-движок: **выбрать** (Piper / Coqui XTTS / Silero).
- Анимация губ: **выбрать** (SadTalker / Wav2Lip / EchoMimic), проверить лицензии.
- Возможен отдельный Python-venv для ML-этапов (PyTorch, torchaudio).

## 3. Проверка окружения (Definition of Done для этого документа)

- [ ] `ffmpeg -version` и `ffprobe -version` работают.
- [ ] `clip doctor` проходит самопроверку.
- [ ] `pnpm -v` работает.
- [ ] `python3 --version` и `node --version` доступны агентам.
- [ ] `MAKEMYCLIP_WHISPER_MODEL` задан, модель скачана полностью.
- [ ] `python -c "import pycapcut"` работает в venv.
- [ ] `DEEPSEEK_API_KEY` задан (для LLM-этапов; P0 работает без него).

## 4. Переменные окружения

| Переменная | Назначение | Обязательна |
|-----------|-----------|-------------|
| `DEEPSEEK_API_KEY` | LLM-агенты (duplicate_pick, планирование) | для LLM-этапов |
| `PIPELINE_WORK` | рабочая директория артефактов (по умолч. `./work`) | нет |
| `MAKEMYCLIP_WHISPER_MODEL` | путь к ggml-модели whisper | **да** для транскрипции/субтитров |
| `CAPCUT_DRAFT_DIR` | каталог проектов CapCut | да для экспорта в CapCut |

Переменные заданы в `~/.zshrc` и `~/.zprofile`:
```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
```

Типичный путь каталога проектов CapCut на macOS:
`~/Movies/CapCut/User Data/Projects/com.lveditor.draft` (уточнить на машине пользователя).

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

## 6. Открытые вопросы

**Whisper-модель — решено**: `ggml-large-v3` (~3 ГБ). Скачивается фоном в `~/.cache/whisper/ggml-large-v3.bin` (лог `~/.cache/whisper/download.log`), докачка через `curl -C -`.
Переменная задана в `~/.zshrc` и `~/.zprofile`:
```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
```

Прочее:
- Каталог проектов CapCut на этой машине (`CAPCUT_DRAFT_DIR`) — уточнить фактический путь.
- TTS и lip-sync модели для P2 (решится при планировании P2).
