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
| whisper-модель | **скачивается** (`ggml-large-v3`) | `~/.cache/whisper/ggml-large-v3.bin` |

## 2. Выполненные команды установки (итог)

```bash
brew install ffmpeg        # ffmpeg/ffprobe 9.1
brew install pnpm          # pnpm 12.26.0
npm install -g @makemyclip/editor   # бинарь clip
```

### Самопроверка `clip doctor` (результат)
- ✓ Node.js 26.8.1, FFmpeg 6.0 (bundled ffmpeg-static), drawtext, vidstab, workspace, font Arial.
- ✓ whisper.cpp `whisper-cli` установлен.
- ! Whisper-модель не задана → транскрипция/нарезка по транскрипту/субтитры выключены, пока не задать `MAKEMYCLIP_WHISPER_MODEL`.

### 2.1 Рекомендуется (для P1)
```bash
brew install scenedetect   # python: pip install scenedetect[opencv]
```

### 2.3 P2 — аватар (позже, тяжёлое)
- whisper.cpp — модель для транскрипции (может поставляться makemyclip или отдельно).
- TTS-движок: **выбрать** (Piper / Coqui XTTS / Silero).
- Анимация губ: **выбрать** (SadTalker / Wav2Lip / EchoMimic), проверить лицензии.
- Возможен Python-venv для ML-этапов (PyTorch, torchaudio).

## 3. Проверка окружения (Definition of Done для этого документа)

- [ ] `ffmpeg -version` и `ffprobe -version` работают.
- [ ] `clip --version` (или `npx -y @makemyclip/editor doctor`) проходит самопроверку.
- [ ] `pnpm -v` работает (если приняли pnpm).
- [ ] `python3 --version` и `node --version` доступны агентам.
- [ ] `DEEPSEEK_API_KEY` задан в env (для LLM-этапов; P0 работает без него).

## 4. Переменные окружения

| Переменная | Назначение | Обязательна |
|------------|-----------|-------------|
| `DEEPSEEK_API_KEY` | LLM-агенты (DeepSeek) | только P2 / планирование |
| `PIPELINE_WORK` | рабочая директория артефактов (по умолч. `./work`) | нет |
| `WHISPER_MODEL` | модель whisper (`small/medium/large-v3`) | нет (дефолт) |
| `MAKEMYCLIP_WHISPER_MODEL` | путь к ggml-модели whisper для makemyclip | **да** для транскрипции/субтитров |

## 5. Открытые вопросы

- Куда ставить whisper.cpp: как часть makemyclip или отдельный бинарь? → **решено: используется bundled `whisper-cli` из makemyclip**.
- Какие TTS и lip-sync модели (решится при планировании P2)?

## 6. Следующий шаг: whisper-модель (блокирует транскрипцию)

Транскрипция, нарезка по транскрипту и субтитры требуют ggml-модель whisper.
Для **русской речи** нужна мультиязычная модель (не `base.en`). Кандидаты:

| Модель | Размер | RU-качество | Примечание |
|--------|--------|-------------|------------|
| `ggml-base` | ~142 МБ | базовое | быстрая, слабая точность RU |
| `ggml-small` | ~466 МБ | среднее | разумный баланс на Mac |
| `ggml-medium` | ~1.5 ГБ | хорошее | медленнее |
| `ggml-large-v3` | ~3 ГБ | лучшее | тяжёлая |

Источник: https://huggingface.co/ggerganov/whisper.cpp

**Решено**: модель `ggml-large-v3` (~3 ГБ). Скачивается фоном в `~/.cache/whisper/ggml-large-v3.bin` (лог `~/.cache/whisper/download.log`), докачка через `curl -C -`.
Переменная задана в `~/.zshrc` и `~/.zprofile`:
```bash
export MAKEMYCLIP_WHISPER_MODEL="$HOME/.cache/whisper/ggml-large-v3.bin"
```
