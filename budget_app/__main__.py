"""Entry point for `python -m budget_app`."""

from __future__ import annotations

import sys

from budget_app.cli import run_cli


def main() -> int:
    """Execute the budget_app CLI and return process exit code."""
    return run_cli()


if __name__ == "__main__":
    sys.exit(main())
