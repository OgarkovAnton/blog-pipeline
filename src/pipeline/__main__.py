"""Entry point for ``python -m pipeline``."""

from pipeline.cli import main

if __name__ == "__main__":  # pragma: no cover - thin wrapper
    raise SystemExit(main())
