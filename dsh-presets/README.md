# dsh-presets — пресеты DSH-агентов blog pipeline

Пакет `@blog-pipeline/dsh-agent-presets`: роли DeepSeek Harness для разработки пайплайнов
blog pipeline. Пресеты вставляются в профиль DSH как bundle (`dsh.bundle.patch`), поэтому
отдельного кода и зависимостей у пакета нет — плагины резолвятся из инсталляции DSH.

Состав (18 пресетов) — `docs/specs/agents.md`:

| Пресет | Роль | Набор | Модель сессии |
|---|---|---|---|
| `blog-edit-lead` | лид P0: редактирование, CapCut, приёмка | K1 | `deepseek-v4.1-flash` |
| `blog-music-lead` | лид P1: сведение, биты, клип | K1 | `deepseek-v4.1-flash` |
| `blog-avatar-lead` | лид P2: TTS, lip-sync, композитинг | K1 | `deepseek-v4.1-flash` |
| `blog-dev-studio` | студия кода и структуры (топ-уровень) | K1 | `deepseek-v4.1-flash` |
| `blog-media` | ffmpeg: ingest, транскод, нормализация, ускорение | K2 | `deepseek-v4.1-flash` |
| `blog-transcript` | whisper.cpp RU, SRT, WER | K2 | `deepseek-v4.1-flash` |
| `blog-face` | лицо, линия глаз, QC кадров | K2 | `deepseek-v4.1-flash` |
| `blog-montage` | `edit_plan`, нарезка, переходы | K2 | `deepseek-v4.1-flash` |
| `blog-capcut` | pycapcut/draftseam, regen, convert_fcpxml | K2 | `deepseek-v4.1-flash` |
| `blog-audio` | сведение, ducking, master | K2 | `deepseek-v4.1-flash` |
| `blog-beat` | onset/BPM/downbeats, `beat_map.json` | K2 | `deepseek-v4.1-flash` |
| `blog-tts` | `script.json`, TTS-адаптер RU | K2 | `deepseek-v4.1-flash` |
| `blog-lipsync` | lip-sync на M-серии, QC | K2 | `deepseek-v4.1-flash` |
| `blog-scene` | композитинг, зум/пан, сцены | K2-minus-web | `deepseek-v4.1-flash` |
| `blog-dev` | код и структура (субагент лидов/студии) | K2 | `deepseek-v4.1-flash` |
| `blog-qa` | acceptance-прогон, вердикт по DoD | K2 | `deepseek-v4.1-flash` |
| `blog-reviewer` | ревью diff, read-only | K2-minus-jobs | `deepseek-v4.1-flash` |
| `blog-analyst` | спека/DoD/риски, пишет только `docs/` | K2-minus-jobs | `deepseek-v4.1-flash` |

Все роли идут на `deepseek-v4.1-flash` (переопределение проекта 2026-12-06; `deepseek-v4-pro`
не используется). Модель субагента лид передаёт **явно** (`provider: opencode-go`,
`model: deepseek-v4.1-flash`) — политика моделей и бюджета: `docs/agent-model-policy.md`
в репозитории Spamer (внешний).

## Файлы

```
dsh-presets/
  package.json          # dsh.bundle.patch → cordis.patch.yml
  generate_presets.py   # источник истины: роли, персоны, наборы инструментов
  cordis.patch.yml      # сгенерированный патч профиля (коммитится)
  validate_presets.mjs  # проверка состава и DoD agents.md §8 без запуска DSH
```

## Работа

```bash
# перегенерировать патч после правки генератора
python3 dsh-presets/generate_presets.py

# проверить, что патч соответствует генератору и DoD
node dsh-presets/validate_presets.mjs

# подключить пакет к профилю DSH и поставить зависимости профиля
scripts/install_presets.sh

# проверить, что профиль настроен (ничего не меняет)
scripts/install_presets.sh --check
```

Меняя состав агентов, правь `generate_presets.py`, затем `docs/specs/agents.md` — и
перегенерируй патч. Правки прямо в `cordis.patch.yml` затрутся при следующей генерации.

## Установка с нуля

`docs/specs/bootstrap.md` — окружение, профиль, пресеты, проверка после установки.
