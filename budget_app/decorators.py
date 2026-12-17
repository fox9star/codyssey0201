"""Cross-cutting decorators for CLI errors, input validation, logging, and timing.

Used by cli.py (error boundary) and service.py (validation, logging, timing).
"""

from __future__ import annotations

import functools
import inspect
import logging
import os
import sys
import time
from typing import Any, Callable, Optional, TypeVar

from budget_app.exceptions import BudgetAppError, ValidationError

F = TypeVar("F", bound=Callable[..., int])
G = TypeVar("G", bound=Callable[..., Any])

logger = logging.getLogger("budget_app")


def configure_logging(log_file: str = "", verbose: bool = False) -> None:
    """Configure logger without emitting noise during normal CLI usage."""
    shutdown_logging()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    if log_file:
        try:
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError:
            pass

    if verbose or os.environ.get("BUDGET_APP_DEBUG") == "1":
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(logging.DEBUG)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())


def shutdown_logging() -> None:
    """Flush and close all attached logging handlers to release file locks."""
    for handler in list(logger.handlers):
        try:
            handler.flush()
            handler.close()
        except OSError:
            pass
        logger.removeHandler(handler)


def format_error_lines(message: str, hint: Optional[str] = None) -> str:
    """Format an error message and optional hint without any stack trace."""
    lines = [f"[오류] {message}"]
    if hint:
        lines.append(f"[힌트] {hint}")
    return "\n".join(lines)


def handle_cli_errors(func: F) -> F:
    """Catch domain and unexpected exceptions cleanly without exposing tracebacks."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> int:
        try:
            return func(*args, **kwargs)
        except BudgetAppError as exc:
            logger.warning("Handled error in %s: %s", func.__name__, exc.message)
            print(format_error_lines(exc.message, exc.hint), file=sys.stderr)
            return exc.exit_code
        except KeyboardInterrupt:
            print(
                format_error_lines(
                    "사용자에 의해 작업이 중단되었습니다.",
                    "다시 실행하려면 명령을 입력하세요.",
                ),
                file=sys.stderr,
            )
            return 130
        except EOFError:
            print(
                format_error_lines(
                    "입력이 종료되어 작업을 완료할 수 없습니다.",
                    "필요한 값을 모두 입력한 뒤 다시 시도하세요.",
                ),
                file=sys.stderr,
            )
            return 1
        except OSError as exc:
            logger.error("OS error in %s: %s", func.__name__, exc)
            print(
                format_error_lines(
                    f"파일 입출력 중 오류가 발생했습니다: {exc.strerror or exc}",
                    "파일 경로와 읽기/쓰기 권한을 확인하세요.",
                ),
                file=sys.stderr,
            )
            return 1
        except Exception as exc:  # noqa: BLE001
            logger.error("Unexpected error in %s: %s", func.__name__, exc)
            print(
                format_error_lines(
                    f"예기치 않은 오류가 발생했습니다: {exc}",
                    "입력 형식과 데이터 파일을 확인한 뒤 다시 시도하세요.",
                ),
                file=sys.stderr,
            )
            return 1

    return wrapper  # type: ignore[return-value]


def log_execution(func: G) -> G:
    """Log function entry, outcome, and exceptions via the application logger."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        logger.debug("START %s", func.__name__)
        try:
            result = func(*args, **kwargs)
            logger.debug("SUCCESS %s", func.__name__)
            return result
        except BudgetAppError as exc:
            logger.debug("FAIL %s: %s", func.__name__, exc.message)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("ERROR %s: %s", func.__name__, exc)
            raise

    return wrapper  # type: ignore[return-value]


def measure_time(func: G) -> G:
    """Measure execution duration using perf_counter and record it to logger."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            logger.info("TIMING %s elapsed=%.2fms", func.__name__, elapsed_ms)
            if os.environ.get("BUDGET_APP_TIMING") == "1":
                print(
                    f"[성능] {func.__name__}: {elapsed_ms:.2f}ms",
                    file=sys.stderr,
                )

    return wrapper  # type: ignore[return-value]


def validate_args(**field_validators: Callable[[Any], Any]) -> Callable[[G], G]:
    """Validate and normalize named function parameters before method execution.

    Parameters whose value is None are skipped so optional flags remain None.
    """

    def decorator(func: G) -> G:
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            for param_name, validator in field_validators.items():
                if param_name in bound.arguments and bound.arguments[param_name] is not None:
                    bound.arguments[param_name] = validator(bound.arguments[param_name])
            return func(*bound.args, **bound.kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


def validate_date_range(
    from_param: str = "date_from",
    to_param: str = "date_to",
) -> Callable[[G], G]:
    """Verify that start date <= end date whenever both date arguments are provided."""

    def decorator(func: G) -> G:
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            date_from = bound.arguments.get(from_param)
            date_to = bound.arguments.get(to_param)
            if date_from is not None and date_to is not None and date_from > date_to:
                raise ValidationError(
                    f"시작일({date_from})이 종료일({date_to})보다 늦을 수 없습니다.",
                    hint="--from 날짜를 --to 날짜 이전 또는 같은 날짜로 지정하세요.",
                )
            return func(*bound.args, **bound.kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator
