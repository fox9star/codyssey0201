"""Domain and CLI exceptions carrying user-facing messages, hints, and exit codes.

Raised by models/storage/service; caught cleanly by @handle_cli_errors in decorators.py.
"""

from __future__ import annotations

from typing import Optional


class BudgetAppError(Exception):
    """Base exception for all expected application errors."""

    exit_code: int = 1

    def __init__(
        self,
        message: str,
        hint: Optional[str] = None,
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.exit_code = exit_code


class ValidationError(BudgetAppError):
    """Raised when user input or file content fails validation."""


class NotFoundError(BudgetAppError):
    """Raised when a requested entity (transaction, category, budget) does not exist."""


class ConflictError(BudgetAppError):
    """Raised when an operation violates state constraints (e.g., category in use)."""


class StorageError(BudgetAppError):
    """Raised when reading or writing persistent storage fails."""
