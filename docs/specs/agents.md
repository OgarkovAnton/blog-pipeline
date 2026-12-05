# Спек: DSH-агенты — 3 лида, студия и доменные субагенты

> Статус: **реализовано 2026-12-05**: пакет `dsh-presets/` (18 пресетов), установка и
> проверка — `docs/specs/bootstrap.md`.
> Дата: 2026-12-05
> Роль документа: постановка + описание реализованного состава агентов.
> Дополняет: `docs/specs/shared.md`, `docs/specs/pipelines/*.md`.

## 0. Две сущности «агент» — не путать

| Сущность | Что это | Где описано |
|---|---|---|
| **runtime-этап** | детерминированный CLI-модуль пайплайна (`ingest`, `transcribe`, `mix`, `tts`…), snake_case, контракт входа/выхода JSON | `shared.md` §5, `pipelines/*.md` |
| **DSH-агент** | роль в DeepSeek Harness: лид или субагент, пишет/правит код пайплайна и принимает его | этот документ |

Ниже — только DSH-агенты. Пресеты = YAML-объявления `@deepseek-ai/dsh-agent-preset` (§7).

## 1. Принципы

1. **Один лид = один пайплайн.** Лид владеет своим пайплайном: спека → прототип → приёмка.
   Чужие пайплайны не трогает.
2. **Субагенты — доменные, не «backend/frontend».** Роль = специальность этапа: сведение аудио,
   детекция лиц, монтаж, CapCut, ритм, TTS, lip-sync, композитинг, приёмка, ревью.
3. **Субагенты не делегируют** (у них нет `subagent`) и **не общаются с пользователем** (нет
   `ask_user`): неясности эскалируются лиду, лид решает — уточнить у пользователя или
   зафиксировать допущение.
4. **Least privilege:** субагенту — только инструменты его специальности (таблица §4).
5. **Модели фиксированы политикой** (§5): все роли — `deepseek-v4.1-flash` (переопределение
   проекта 2026-12-06: `deepseek-v4-pro` не используется); эскалация — только вручную.
6. **Общее ядро** (`shared.md`) меняется только по согласованию с пользователем, с обновлением
   `shared.md` и уведомлением остальных лидов.
7. **Финал работы — worktree-merge** одним вызовом `scripts/worktree_finish.sh` (§7.2);
   субагенты коммитов не делают — только лид.

## 2. Основные агенты: три лида и студия

| Preset | Зона | Пайплайн | Модель сессии | Доменные субагенты | Спека |
|---|---|---|---|---|---|
| `blog-edit-lead` | монтаж записанного видео, CapCut-адаптер, регенерация, конвертация FCPXML | P0 / `edit` | `deepseek-v4.1-flash` | media, transcript, face, montage, capcut, dev, qa, reviewer, analyst | `pipelines/video-editing.md` |
| `blog-music-lead` | сведение аудио, карта битов, клип под бит | P1 / `clip` | `deepseek-v4.1-flash` | media, transcript, audio, beat, montage, face (опц.), capcut (опц.), dev, qa, reviewer, analyst | `pipelines/music-clip.md` |
| `blog-avatar-lead` | TTS, lip-sync, композитинг сцены; roadmap мультфильмов | P2 / `avatar` | `deepseek-v4.1-flash` | media, transcript, tts, lipsync, scene, face, dev, qa, reviewer, analyst | `pipelines/ai-avatar.md` |
| `blog-dev-studio` | код и структура проекта: CLI `pipeline`, shared core, раскладка репозитория, тесты, тулинг | все (сквозной) | `deepseek-v4.1-flash` | dev, qa, reviewer, analyst | `shared.md` §3–§8, `bootstrap.md` |

**Что делает лид (общее для всех):**
- держит DoD пайплайна из спеки; планирует этапы, декомпозирует на задачи субагентам;
- принимает результат: ревью diff (через `blog-reviewer`), acceptance-прогон (через `blog-qa`),
  сверка метрик из `run.json` с DoD;
- ведёт `edit_plan`/конфиг-контракты и не даёт им «разъехаться» между пайплайнами;
- эскалирует пользователю вопросы, которые нельзя решить допущением;
- завершает работу worktree-merge (§7.2).

**Чего лид не делает:** не пишет весь код сам (делегирует), не правит чужие пайплайны, не
пушит в `main` в обход merge.

### 2.1 Студия кода и структуры (`blog-dev-studio`)

Отдельный топ-уровневый агент для **правки кода и структуры проекта** (запрос пользователя
2026-12-05): то, что не принадлежит ни одному пайплайну, но нужно всем.

- **Зона:** CLI `pipeline` и подкоманды, раскладка `work/<run-id>/`, контракт этапа, YAML-схемы
  и валидация, каркас репозитория (каталоги, pyproject, lint/test-тулинг), рефакторинг.
- **Не зона:** продуктовые правила монтажа/сведения/аватара — их задают спеки пайплайнов и
  доменные агенты; общий контракт меняется через спеку и с согласованием владельца shared
  core (`blog-edit-lead`, §9.2).
- **Делегирует:** `blog-dev` (код и структура), `blog-qa` (прогон), `blog-reviewer` (ревью),
  `blog-analyst` (спека/DoD). Пишет код сам только когда задача не делится.
- **Сессия:** `deepseek-v4.1-flash`, worktree-поток обязателен (§7.2), финал —
  `scripts/worktree_finish.sh`.
- **Персона:** `dsh-presets/generate_presets.py` (`P_DEV_STUDIO`).

## 3. Доменные субагенты

| Preset | Специальность | Что делает | Пайплайны |
|---|---|---|---|
| `blog-media` | ffmpeg-инженер | ingest, транскод, нормализация, ускорение, склейка; проверка кодеков; бенчмарки | все |
| `blog-transcript` | whisper/RU | транскрипт с таймкодами, слова, SRT; контроль WER на наборе; кэш | все (P1 — лирика) |
| `blog-face` | CV | детекция одного лица, линия глаз, кроп/выравнивание, QC кадров | P0, P2 (P1 — опц.) |
| `blog-montage` | монтаж | схема `edit_plan`, нарезка по транскрипту/битам, переходы, отклонённые дубли на mute-дорожки | P0, P1 |
| `blog-capcut` | адаптеры CapCut | `pycapcut`/`draftseam`, `version_profile`, `regen`, `convert_fcpxml`, проверка открытия draft | P0 (P1 — опц.) |
| `blog-audio` | сведение | роли дорожек, gain staging, sidechain-ducking, кроссфейды, master, `mix_report` | P1 |
| `blog-beat` | ритм | onset/BPM/downbeats/sections, `beat_map.json`, допуски синхронизации | P1 |
| `blog-tts` | синтез речи | выбор TTS-движка, голоса RU, просодия/паузы/ударения, `script.json` | P2 |
| `blog-lipsync` | lip-sync | инференс моделей на M-серии (MPS/CPU), QC губ и стабильности лица | P2 |
| `blog-scene` | композитинг | фон, crop/scale, зум/пан, сцены; в 3.2 — шоты мультфильма | P2 |
| `blog-dev` | код и структура | модули CLI `pipeline`, контракт этапа, каркас репозитория, тесты, рефакторинг; продуктовые правила не решает | все |
| `blog-qa` | приёмка | acceptance-прогон, проверка артефактов/метрик/DoD, отчёт с вердиктом | все |
| `blog-reviewer` | ревью | diff, JSON-контракты, риски, лицензии моделей; чек-лист перед merge | все |
| `blog-analyst` | анализ | уточнение спеки/DoD/рисков по запросу лида; пишет только `docs/` | все (по запросу) |

Границы ролей (частые ошибки):
- `blog-media` **не решает, где резать** — это `blog-montage`;
- `blog-montage` **не трогает экспортёры** — это `blog-capcut`/`export_mp4`;
- `blog-audio` **не детектирует биты** — это `blog-beat`;
- `blog-tts` **не делает lip-sync** — это `blog-lipsync`;
- `blog-qa` **не правит код** — вердикт и задачи возвращает лиду;
- `blog-dev` **не решает продуктовые правила** (что и где резать, как сводить) — он реализует
  контракт и структуру по задаче лида/студии.

## 4. Инструменты субагентов

### 4.1 Классы наборов

| Класс | Плагины | Кому |
|---|---|---|
| **K1 — лид** | persona, agent-instructions, time-context, tool-bash, tool-pwsh\*, tool-fs, tool-fs-search, tool-jobs, tool-todo, tool-ask-user, tool-web, command-goal, tool-goal, tool-schedule, delegation†, tool-present, compaction‡ | 3 лида + `blog-dev-studio` |
| **K2 — доменный** | persona, agent-instructions, time-context, tool-bash, tool-pwsh\*, tool-fs, tool-fs-search, tool-jobs, tool-todo, tool-web, compaction‡ | domain subagents (в т.ч. `blog-dev`) |
| K2-minus-jobs | K2 без `tool-jobs` (длинных рендеров нет: проверки, ревью, анализ) | `blog-reviewer`, `blog-analyst` |
| K2-minus-web | K2 без `tool-web` (работа с локальными ассетами) | `blog-scene` |

\* `tool-pwsh` подключается с `disabled: !!js process.platform !== 'win32'` (на macOS выключен).
† delegation = `tool-subagent-control` + `tool-subagent` (spawn, `modelSelection`/`modelDiscovery`),
`tool-subagent-fork`, `workflow-ptc`, `tool-workflow`.
‡ compaction = `compaction-basic` + `command-compact` + `tool-result-pruner`
(`thresholdChars: 8192`).

### 4.2 Почему так

- `tool-bash` + `tool-jobs` — обязательны всем доменным: ffmpeg/whisper/инференс длятся минуты,
  запуск в фоне (`jobs`) не держит один tool-call и не упирается в таймаут.
- `tool-fs` (read/write/edit, `applyPatch: false`) — правки кода и артефактов; `applyPatch` не нужен.
- `tool-fs-search` — навигация по коду, иначе субагент «сканирует» дерево через bash.
- `tool-web` — документация движков, лицензии моделей, API CapCut; нет только у `blog-scene`
  (локальные ассеты и ffmpeg).
- `tool-todo` — многошаговые задачи этапа (иначе субагент теряет план).
- `blog-dev` получает полный K2: пишет модули CLI и структуру, гоняет pytest/линтеры и длинные
  проверки через `jobs`; продуктовые правила (что резать, как сводить) ему не нужны — они живут
  в спеках доменных агентов.
- `blog-analyst` получает `tool-fs` с записью (`docs/` — его зона по §9.3): tool-уровня
  «только docs/» в DSH нет, ограничение держится персоной; `blog-reviewer` — read-only
  (`write: false`, `edit: false`), потому что код он не меняет.
- **Нет `ask_user`** — вопросы идут лиду (см. §1.3).
- **Нет `subagent`** — субагенты не делегируют (плоский граф, лид контролирует состав).
- **Нет `present`/`tool-office`** — артефакты и отчёты остаются файлами; публикует лид.
- **Нет `goal`/`schedule`** — постановка целей и расписаний — только у лида.
- **Командная доска** (`tool-agent-team`) лидам не подключается: у лида 3–5 субагентов и
  собственный `todo`; борд — лишний слой координации (см. §9).

## 5. Модели и бюджет

| Роль | Модель (provider: opencode-go) | Обоснование |
|---|---|---|
| `blog-edit-lead`, `blog-music-lead`, `blog-avatar-lead`, `blog-dev-studio` | `deepseek-v4.1-flash` | переопределение проекта 2026-12-06: планирование и приёмка на flash |
| `blog-reviewer`, `blog-analyst` | `deepseek-v4.1-flash` | единая модель проекта; ревью/анализ — короткие сессии |
| `blog-media`, `blog-transcript`, `blog-face`, `blog-montage`, `blog-capcut`, `blog-audio`, `blog-beat`, `blog-tts`, `blog-lipsync`, `blog-scene`, `blog-dev`, `blog-qa` | `deepseek-v4.1-flash` | исполнение; тяжёлая работа — в локальных движках, не в LLM |
| эскалация (вручную) | `qwen3.8-max` | заведомо тяжёлая задача, ≤ 2 сессий/мес, только с согласия пользователя |

`deepseek-v4-pro` не назначается ни одной роли (решение пользователя 2026-12-06). Маршрут
остаётся в профиле (`subagent-model-selection-settings`) для разовых ручных переключений, но
пресеты и персоны его не используют.

Правила:
- **Модель субагента передаётся явно** (`provider: opencode-go`, `model: …`): иначе хост возьмёт
  дефолт профиля (`deepseek-v4.1-flash`) — для ревью/анализа это ошибка.
- Маршруты моделей включены в профиле (`subagent-model-selection-settings`, §7.1) — проверено
  2026-12-05; после изменения настроек нужна **новая** top-level сессия.
- Модель/effort внутри сессии не переключать — маршруты и дефолт читаются при старте, нужна новая сессия.
- Тяжёлые сессии не запускать **09:00–13:00 и 04:00–07:00 МСК** (×2 allowance у deepseek).
- Бюджет-ориентир: лид ≈ 1 сессия на задачу (0.88 % allowance), субагент-flash ≈ 0.03 %;
  3 лида при 12 задачах/мес ≈ 10.6 % + исполнение ≈ 0.5 % — в пределах политики.
- Не запускать три лида параллельно «на всякий случай»: каждая сессия — расход allowance.

## 6. Делегирование

### 6.1 Матрица лид → субагент

| Субагент | `blog-edit-lead` | `blog-music-lead` | `blog-avatar-lead` |
|---|:---:|:---:|:---:|
| `blog-media` | ✔ | ✔ | ✔ |
| `blog-transcript` | ✔ | ✔ | ✔ |
| `blog-face` | ✔ | ✔ (опц.) | ✔ |
| `blog-montage` | ✔ | ✔ | — |
| `blog-capcut` | ✔ | ✔ (опц.) | — |
| `blog-audio` | — | ✔ | — |
| `blog-beat` | — | ✔ | — |
| `blog-tts` | — | — | ✔ |
| `blog-lipsync` | — | — | ✔ |
| `blog-scene` | — | — | ✔ |
| `blog-dev` | ✔ | ✔ | ✔ |
| `blog-qa` | ✔ | ✔ | ✔ |
| `blog-reviewer` | ✔ | ✔ | ✔ |
| `blog-analyst` | ✔ (по запросу) | ✔ (по запросу) | ✔ (по запросу) |

`blog-dev-studio` → `blog-dev`, `blog-qa`, `blog-reviewer`, `blog-analyst` (зона студии —
код и структура, не продуктовые этапы пайплайнов).

### 6.2 Правила делегирования

Задача субагенту = **цель + входы + критерий приёмки + ограничения + формат отчёта**:

1. Цель — один этап пайплайна (или одна проверка), в терминах runtime-этапа.
2. Входы — пути к файлам/артефактам, конфиг, версии движков.
3. Критерий приёмки — метрики из DoD пайплайна (например: `-14 LUFS ±1`, `±33 мс`).
4. Ограничения — не трогать чужие пайплайны, не менять общий код без согласования, не
   коммитить.
5. Отчёт — JSON-контракт этапа (`shared.md` §5) + краткое резюме лиду.

Параллельность: субагенты могут работать параллельно, если не пересекаются по файлам; общий
артефакт (`edit_plan`, `shared/`) в один момент времени правит только один.

## 7. Пресеты: применение

### 7.1 Предпосылки (реализовано 2026-12-05)

1. **Пакет пресетов проекта.** `dsh-presets/` — `package.json` (`dsh.bundle.patch:
   ./cordis.patch.yml`), сгенерированный патч, генератор `generate_presets.py` и валидатор
   `validate_presets.mjs`. Имя пакета — `@blog-pipeline/dsh-agent-presets`; подключён в профиль
   `desktop` (`link:` + `dsh.profile.bundles`).
2. **Worktree-скрипт.** `scripts/worktree_finish.sh` (копия из `spamer/scripts/`) — персона
   лида ссылается на него; `create_worktree` кладёт checkout в `.agents/worktrees/<slug>`.
3. **Установка — из основного checkout** (`scripts/install_presets.sh`): link на пакет внутри
   worktree протухнет после его удаления, installer это блокирует (`--allow-worktree-link` —
   осознанное исключение).
4. **Модельные маршруты** (`subagent-model-selection-settings`) включены в профиле:
   `deepseek-v4.1-flash` (все роли), `qwen3.8-max` (эскалация), `deepseek-v4-pro` и
   `gpt-6-luna` — технический резерв, пресетами не используются; installer добавляет недостающие.
5. **Каталоги:** `.agents/worktrees/` (`.gitignore` — `*`).
6. **Установка/проверка:** `scripts/install_presets.sh` (идемпотентно), `scripts/check_env.sh`,
   `docs/specs/bootstrap.md` — процедура с нуля.

### 7.2 Пример пресета лида (референс — `blog-edit-lead`)

Лиды и студия отличаются только `scope`/`SPEC`/`allowedAgentPresets` и дефолтным субагентом
(`blog-media` у лидов, `blog-dev` у `blog-dev-studio`); (см. §2).

```yaml
- insert:
    - id: preset-blog-edit-lead
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: blog-edit-lead
        name: 'Лид · Пайплайн 1: редактирование'
        description: 'Оркестратор пайплайна P0: монтаж, CapCut-адаптер, регенерация, приёмка DoD.'
        order: 10
        plugins:
          - id: persona
            name: '@deepseek-ai/dsh-persona'
            config:
              prefix: |
                Ты — лид пайплайна «редактирование видео» (P0) проекта blog pipeline.
                Общайся по-русски; технические термины — на английском.

                Твоя зона: монтаж записанного видео, нейтральная модель edit_plan, CapCut-адаптер,
                регенерация и конвертация FCPXML. Спека: docs/specs/pipelines/video-editing.md,
                детали адаптера — docs/specs/capcut-editing.md, общее ядро — docs/specs/shared.md.

                Ты ведёшь пайплайн от прототипа до приёмки: проектируешь этапы, делегируешь доменным
                субагентам (media, transcript, face, montage, capcut, dev, qa, reviewer, analyst),
                собираешь результат, сверяешь метрики с DoD, закрываешь задачу.

                Не пиши весь код сам: делегируй изолированные этапы, затем ревьюй diff и прогоняй
                acceptance-сценарий. Чужие пайплайны не трогай; общее ядро (shared.md) меняется только
                по согласованию с пользователем, с обновлением спеки.

                При неясных требованиях спрашивай пользователя (ask_user_question), а не угадывай.
                Приёмка — только по DoD из спеки; метрики — из run.json и отчётов этапов.

                Не путай runtime-этапы (ingest, transcribe, ...) с DSH-агентами: этапы — CLI-модули
                пайплайна, DSH-агенты — роли разработки.

                Модельная политика (репозиторий Spamer, docs/agent-model-policy.md; переопределение
                проекта 2026-12-06: deepseek-v4-pro не используется):
                - все роли — и ты, и blog-reviewer/blog-analyst — идут на deepseek-v4.1-flash;
                - при делегировании ВСЕГДА передавай provider: opencode-go и model: deepseek-v4.1-flash;
                - qwen3.8-max — только эскалация по прямому согласию пользователя, ≤ 2 сессий в месяц;
                - в первом ответе сессии одной строкой укажи preset и модель; несоответствие — предупреди;
                - тяжёлые сессии не запускай 09:00-13:00 и 04:00-07:00 МСК (×2 allowance).

                Работа в отдельном worktree (обязательно):
                - в начале сессии, до первой записи файлов, создай worktree (create_worktree,
                  ветка task/<slug>); если сессия уже внутри worktree — не создавай новый;
                - работа и коммиты — только в worktree, основную ветку не коммить;
                - финал — ОДИН вызов: bash scripts/worktree_finish.sh <slug>; перед ним переключи
                  cwd в основной checkout (working_directory cd <repo>), иначе после удаления
                  worktree команды упадут;
                - exit 3 = конфликт merge: скрипт сделал merge --abort; worktree и ветку НЕ удаляй,
                  покажи конфликт пользователю и жди решения;
                - WIP — не мерджи: оставь worktree, сообщи путь и ветку;
                - git push, force-push и правки основной ветки в обход merge — только с явного
                  разрешения пользователя;
                - если ты запущен субагентом — worktree не создавай, мердж делает родитель.
          - id: agent-instructions
            name: '@deepseek-ai/dsh-agent-instructions'
            config: {maxBytes: 65536}
          - id: time-context
            name: '@deepseek-ai/dsh-time-context'
          - id: tool-bash
            name: '@deepseek-ai/dsh-tool-bash'
            disabled: !!js process.platform === 'win32'
          - id: tool-pwsh
            name: '@deepseek-ai/dsh-tool-pwsh'
            disabled: !!js process.platform !== 'win32'
          - id: tool-fs
            name: '@deepseek-ai/dsh-tool-fs'
            config: {applyPatch: false}
          - id: tool-fs-search
            name: '@deepseek-ai/dsh-tool-fs-search'
          - id: tool-jobs
            name: '@deepseek-ai/dsh-tool-jobs'
          - id: tool-todo
            name: '@deepseek-ai/dsh-tool-todo'
            config: {allowParallelInProgress: true}
          - id: tool-ask-user
            name: '@deepseek-ai/dsh-tool-ask-user'
          - id: tool-web
            name: '@deepseek-ai/dsh-tool-web'
            config: {fetch: true, searchTimeoutMs: 60000}
          - id: command-goal
            name: '@deepseek-ai/dsh-command-goal'
          - id: tool-goal
            name: '@deepseek-ai/dsh-tool-goal'
          - id: tool-schedule
            name: '@deepseek-ai/dsh-tool-schedule'
          - id: delegation
            name: cordis:group
            group: true
            isolate: {workflowEngine: true}
            config:
              - id: tool-subagent-control
                name: '@deepseek-ai/dsh-tool-subagent-control'
                config: {interrupt: false}
              - id: tool-subagent
                name: '@deepseek-ai/dsh-tool-subagent'
                config:
                  provider: spawn
                  toolName: subagent
                  modelSelection: true
                  modelDiscovery: true
                  agentPreset: blog-media
                  allowedAgentPresets:
                    - blog-media
                    - blog-transcript
                    - blog-face
                    - blog-montage
                    - blog-capcut
                    - blog-dev
                    - blog-qa
                    - blog-reviewer
                    - blog-analyst
              - id: tool-subagent-fork
                name: '@deepseek-ai/dsh-tool-subagent'
                config: {provider: fork, toolName: subagent_fork}
              - id: workflow-ptc
                name: '@deepseek-ai/dsh-workflow-ptc'
                config: {provider: spawn}
              - id: tool-workflow
                name: '@deepseek-ai/dsh-tool-workflow'
          - id: tool-present
            name: '@deepseek-ai/dsh-tool-present'
          - id: compaction
            name: cordis:group
            group: true
            isolate: {compaction: true, toolResultPruner: true}
            config:
              - id: compaction-basic
                name: '@deepseek-ai/dsh-compaction-basic'
              - id: command-compact
                name: '@deepseek-ai/dsh-command-compact'
              - id: tool-result-pruner
                name: '@deepseek-ai/dsh-compaction-tool-result-pruner'
                config: {thresholdChars: 8192, headChars: 4096, tailChars: 1024}
```

### 7.3 Пример пресета субагента (референс — `blog-media`)

Остальные — по матрице §4: тот же каркас, меняются `id`, `name`, `description`, `order`,
`persona.prefix` и, при необходимости, набор плагинов (K2-minus-jobs / K2-minus-web).

```yaml
    - id: preset-blog-media
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: blog-media
        name: 'Медиа-инженер · ffmpeg'
        description: 'Ingest/транскод/нормализация/ускорение/склейка для пайплайнов P0–P2.'
        order: 20
        plugins:
          - id: persona
            name: '@deepseek-ai/dsh-persona'
            config:
              prefix: |
                Ты — медиа-инженер (ffmpeg) проекта blog pipeline. Пишешь и правишь этапы ingest,
                транскод, нормализацию, ускорение, склейку. Не решаешь, где резать (это montage):
                принимаешь готовые решения и исполняешь детерминированно.

                Контракт этапа — docs/specs/shared.md §5: JSON-отчёт на stdout, артефакты в
                work/<run>/, логи в logs/. Отвечай по-русски, термины — на английском.
                Длинные рендеры запускай в jobs, не держи один tool-call. Коммитов не делай;
                неясности — лиду, не пользователю.
          - id: agent-instructions
            name: '@deepseek-ai/dsh-agent-instructions'
            config: {maxBytes: 65536}
          - id: time-context
            name: '@deepseek-ai/dsh-time-context'
          - id: tool-bash
            name: '@deepseek-ai/dsh-tool-bash'
            disabled: !!js process.platform === 'win32'
          - id: tool-fs
            name: '@deepseek-ai/dsh-tool-fs'
            config: {applyPatch: false}
          - id: tool-fs-search
            name: '@deepseek-ai/dsh-tool-fs-search'
          - id: tool-jobs
            name: '@deepseek-ai/dsh-tool-jobs'
          - id: tool-todo
            name: '@deepseek-ai/dsh-tool-todo'
          - id: tool-web
            name: '@deepseek-ai/dsh-tool-web'
            config: {fetch: true}
          - id: compaction
            name: cordis:group
            group: true
            isolate: {compaction: true, toolResultPruner: true}
            config:
              - id: compaction-basic
                name: '@deepseek-ai/dsh-compaction-basic'
              - id: command-compact
                name: '@deepseek-ai/dsh-command-compact'
              - id: tool-result-pruner
                name: '@deepseek-ai/dsh-compaction-tool-result-pruner'
                config: {thresholdChars: 8192, headChars: 4096, tailChars: 1024}
```

`order`: лиды 10–12, студия 13, субагенты 20–33 (сначала медиа/транскрипция/лица, затем
специализации). Актуальный состав и персоны — `dsh-presets/generate_presets.py`, итоговый
патч — `dsh-presets/cordis.patch.yml` (не править руками: генерируется).

### 7.4 Проверка после применения

Без запуска DSH:

```bash
node dsh-presets/validate_presets.mjs      # состав, наборы инструментов, allowedAgentPresets
python3 dsh-presets/generate_presets.py --check   # патч соответствует генератору
scripts/install_presets.sh --check         # профиль подключён
scripts/check_env.sh                       # окружение + установка агентов
```

В DSH (после перезапуска и в **новой** сессии):

- `list_subagent_models` в сессии лида показывает маршруты `opencode-go`; в журнале —
  событие `agent-preset/selected` с нужным id;
- первый ответ сессии с пресетом лида содержит preset и модель (ожидается `deepseek-v4.1-flash`);
- `subagent`-список лида содержит только свои `allowedAgentPresets` (§6.1);
- smoke: лид ставит субагенту `blog-qa` задачу «прогнать acceptance-сценарий P0»;
- smoke-кода: `blog-dev-studio` создаёт worktree, правит файл, финал — `scripts/worktree_finish.sh`.

## 8. Критерии готовности (DoD агентов)

- [ ] В профиле доступны 3 лида, студия и 14 субагентов (18 пресетов); у каждого правильный
      набор инструментов (§4) — проверяется `dsh-presets/validate_presets.mjs`.
- [ ] Лид не может делегировать субагенту вне своего `allowedAgentPresets`.
- [ ] Субагент без `ask_user`/`delegation`/`present`/`goal`/`schedule`; модель передаётся явно
      и соответствует §5.
- [ ] Сессия лида и `blog-dev-studio` стартует в worktree; финал — `scripts/worktree_finish.sh`
      (exit 0); WIP и конфликт обрабатываются по §7.2.
- [ ] Все роли идут на `deepseek-v4.1-flash`; `deepseek-v4-pro` не используется (2026-12-06).
- [ ] Лид эскалирует неясности пользователю, а не угадывает; вопросы субагентов не уходят
      пользователю напрямую.
- [ ] Связка «лид + субагенты» закрывает DoD соответствующего пайплайна на тестовом наборе.

## 9. Решения (2026-12-05)

1. **Имена пресетов — `blog-*`**: лиды `blog-edit-lead` / `blog-music-lead` / `blog-avatar-lead`,
   субагенты `blog-media` … `blog-analyst`.
2. **Владелец shared core — лид P0** (`blog-edit-lead`): изменения по спеке, с уведомлением
   остальных лидов.
3. **`blog-analyst` — субагент** (flash, по запросу лида): уточняет спеку/DoD/риски, пишет
   только `docs/`; вопросы пользователю не задаёт — возвращает их лиду.
4. **Лимита шагов у субагента нет**: одна задача = один этап/одна проверка; расширение объёма
   решает лид.
5. **Командная доска `tool-agent-team` не используется**: плоский граф «лид → субагенты».
6. **`present` — только у лида**: отчёты приёмки и артефакты публикует лид, субагенты — файлами.
7. **Агент для правки кода и структуры — два пресета** (запрос пользователя 2026-12-05):
   `blog-dev-studio` (топ-уровень, K1: правки по прямому запросу пользователя) и
   `blog-dev` (субагент, K2: исполнение внутри задач лида/студии). Один пресет не
   подходил: топ-уровню нужны `ask_user`/worktree/`present`, субагенту они запрещены §1.3.
8. **Пресеты — генерируемый bundle**: `generate_presets.py` → `cordis.patch.yml`;
   установка — `scripts/install_presets.sh` (идемпотентно), проверка —
   `validate_presets.mjs` + `scripts/check_env.sh`. Процедура с нуля — `docs/specs/bootstrap.md`.
9. **`deepseek-v4-pro` → `deepseek-v4.1-flash`** (решение пользователя 2026-12-06): все роли,
   включая лидов, студию, ревьюера и аналитика, идут на flash. Маршрут v4-pro в профиле
   оставлен как технический резерв, пресетами не используется.

## 10. Связанные документы

- `docs/specs/bootstrap.md` — установка окружения, профиля и всех агентов с нуля.
- `docs/specs/shared.md` — контракт этапа, модели/LLM, общие риски.
- `docs/specs/pipelines/video-editing.md`, `music-clip.md`, `ai-avatar.md` — DoD пайплайнов.
- `docs/specs/capcut-editing.md` — детали CapCut-адаптера.
- `docs/specs/environment.md` — окружение, переменные, `pipeline doctor`.
- `dsh-presets/README.md` — пакет пресетов: состав и команды.
- `spamer/docs/agent-model-policy.md` — политика моделей и бюджет (внешний репозиторий).
