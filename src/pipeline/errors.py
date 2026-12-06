"""Error types and exit codes (spec: shared.md §3, §5).

Exit codes: 0 success, 2 invalid input/config, 3 partial success.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_PARTIAL = 3


class PipelineError(Exception):
    """Base error; carries the CLI exit code."""

    exit_code = EXIT_INPUT


class ConfigError(PipelineError):
    """Invalid run config or behaviour YAML (exit 2)."""


class PlanError(PipelineError):
    """Invalid edit_plan.json (exit 2)."""


class InputError(PipelineError):
    """Missing/invalid source media or user supplied path (exit 2)."""


class StageError(PipelineError):
    """Stage failed while executing (mapped to partial success, exit 3)."""

    exit_code = EXIT_PARTIAL
