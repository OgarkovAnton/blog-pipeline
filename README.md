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
