"""Streaming JSONL persistence layer and repository classes with atomic writes.

Called by service.py; uses models.py for entity serialization and exceptions.py for I/O errors.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Callable, Iterable, Iterator, Optional

from budget_app.exceptions import NotFoundError, StorageError
from budget_app.models import (
    DEFAULT_CATEGORIES,
    Budget,
    Category,
    RecurringRule,
    Transaction,
    parse_rec_numeric_id,
    parse_tx_numeric_id,
)

TRANSACTIONS_FILENAME = "transactions.jsonl"
CATEGORIES_FILENAME = "categories.jsonl"
BUDGETS_FILENAME = "budgets.jsonl"
RECURRING_FILENAME = "recurring.jsonl"


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Yield parsed JSON objects one line at a time without loading the file into memory."""
    if not path.exists():
        return
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line_no, raw_line in enumerate(fh, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    data = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise StorageError(
                        f"저장 파일 손상 ({path.name}:{line_no}): JSON 파싱 실패 ({exc.msg})",
                        hint="해당 줄의 JSON 형식을 확인하거나 백업 파일에서 복구하세요.",
                    ) from exc
                if not isinstance(data, dict):
                    raise StorageError(
                        f"저장 파일 형식 오류 ({path.name}:{line_no}): 객체가 아닙니다.",
                        hint="각 줄은 유효한 JSON 객체여야 합니다.",
                    )
                yield data
    except OSError as exc:
        raise StorageError(
            f"파일을 읽는 중 오류가 발생했습니다: {path}",
            hint="파일 경로와 읽기 권한을 확인하세요.",
        ) from exc


def append_jsonl(path: Path, item: dict[str, Any]) -> None:
    """Append a single JSON object as one line to a JSONL file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(item, ensure_ascii=False) + "\n"
    try:
        with path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        raise StorageError(
            f"파일에 기록하는 중 오류가 발생했습니다: {path}",
            hint="디스크 여유 공간과 쓰기 권한을 확인하세요.",
        ) from exc


def atomic_transform_jsonl(
    path: Path,
    transform: Callable[[Iterator[dict[str, Any]]], Iterable[dict[str, Any]]],
) -> None:
    """Stream records through a transform into a temp file, then atomically replace target.

    Reading completes before os.replace() so Windows never rejects the rename with a file lock.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            newline="\n",
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            for item in transform(iter_jsonl(path)):
                tmp_file.write(json.dumps(item, ensure_ascii=False) + "\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(str(tmp_path), str(path))
        tmp_path = None
    except StorageError:
        raise
    except OSError as exc:
        raise StorageError(
            f"파일 저장 중 오류가 발생했습니다: {path}",
            hint="디스크 여유 공간과 쓰기 권한을 확인하세요.",
        ) from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_jsonl(path: Path, items: Iterable[dict[str, Any]]) -> None:
    """Atomically replace a JSONL file with an iterable of JSON objects."""
    atomic_transform_jsonl(path, lambda _existing: items)


class StorageManager:
    """Coordinates data directory initialization, repositories, and backups."""

    def __init__(self, data_dir: Path | str = Path("data")) -> None:
        self.data_dir = Path(data_dir)
        self.transactions_path = self.data_dir / TRANSACTIONS_FILENAME
        self.categories_path = self.data_dir / CATEGORIES_FILENAME
        self.budgets_path = self.data_dir / BUDGETS_FILENAME
        self.recurring_path = self.data_dir / RECURRING_FILENAME

        self.transactions = TransactionRepository(self.transactions_path)
        self.categories = CategoryRepository(self.categories_path)
        self.budgets = BudgetRepository(self.budgets_path)
        self.recurring = RecurringRepository(self.recurring_path)

    def ensure_initialized(self) -> list[str]:
        """Create missing storage files and seed default categories on first run.

        Returns a list of newly created file names.
        """
        created: list[str] = []
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(
                f"데이터 디렉토리를 생성할 수 없습니다: {self.data_dir}",
                hint="올바른 경로와 디렉토리 생성 권한을 확인하세요.",
            ) from exc

        for empty_file in (self.transactions_path, self.budgets_path, self.recurring_path):
            if not empty_file.exists():
                atomic_write_jsonl(empty_file, ())
                created.append(empty_file.name)

        if not self.categories_path.exists():
            defaults = (Category(name=name).to_dict() for name in DEFAULT_CATEGORIES)
            atomic_write_jsonl(self.categories_path, defaults)
            created.append(self.categories_path.name)

        return created

    def create_backup(self, out_dir: Optional[Path | str] = None) -> Path:
        """Copy all persistent storage files into a timestamped backup directory."""
        self.ensure_initialized()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        base_dir = Path(out_dir) if out_dir is not None else self.data_dir / "backups"
        target_dir = base_dir / f"backup_{timestamp}"
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            for src in (
                self.transactions_path,
                self.categories_path,
                self.budgets_path,
                self.recurring_path,
            ):
                if src.exists():
                    shutil.copy2(str(src), str(target_dir / src.name))
        except OSError as exc:
            raise StorageError(
                f"백업 생성에 실패했습니다: {target_dir}",
                hint="대상 경로와 쓰기 권한을 확인하세요.",
            ) from exc
        return target_dir


class TransactionRepository:
    """Repository for Transaction entities backed by streaming JSONL."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def iter_all(self) -> Iterator[Transaction]:
        """Stream all transactions one by one without loading the full file."""
        for raw in iter_jsonl(self.path):
            try:
                yield Transaction.from_dict(raw)
            except KeyError as exc:
                raise StorageError(
                    f"거래 데이터에 필수 필드({exc.args[0]})가 누락되었습니다.",
                    hint="transactions.jsonl 파일의 스키마를 확인하세요.",
                ) from exc

    def next_id(self) -> str:
        """Compute the next sequential transaction ID by streaming existing IDs."""
        max_num = 0
        for tx in self.iter_all():
            num = parse_tx_numeric_id(tx.id)
            if num > max_num:
                max_num = num
        return f"TX-{max_num + 1:06d}"

    def next_id_sequence(self) -> int:
        """Return the highest existing numeric ID suffix via streaming."""
        max_num = 0
        for tx in self.iter_all():
            num = parse_tx_numeric_id(tx.id)
            if num > max_num:
                max_num = num
        return max_num

    def append(self, tx: Transaction) -> None:
        """Append a single transaction to storage."""
        append_jsonl(self.path, tx.to_dict())

    def append_batch_atomic(self, new_transactions: list[Transaction]) -> None:
        """Atomically persist newly added transactions alongside existing records."""
        if not new_transactions:
            return

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            for record in existing:
                yield record
            for tx in new_transactions:
                yield tx.to_dict()

        atomic_transform_jsonl(self.path, transform)

    def find_by_id(self, tx_id: str) -> Optional[Transaction]:
        """Stream records until a transaction with matching ID is found."""
        for tx in self.iter_all():
            if tx.id == tx_id:
                return tx
        return None

    def update(self, tx_id: str, updater: Callable[[Transaction], Transaction]) -> Transaction:
        """Update a transaction atomically by streaming through a temp file."""
        updated_holder: list[Transaction] = []

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            for raw in existing:
                tx = Transaction.from_dict(raw)
                if tx.id == tx_id:
                    updated_tx = updater(tx)
                    updated_holder.append(updated_tx)
                    yield updated_tx.to_dict()
                else:
                    yield raw
            if not updated_holder:
                raise NotFoundError(
                    f"없는 데이터입니다. 거래 ID를 찾을 수 없습니다: {tx_id}",
                    hint="'python -m budget_app list' 명령으로 존재하는 거래 ID를 확인하세요.",
                )

        atomic_transform_jsonl(self.path, transform)
        return updated_holder[0]

    def delete(self, tx_id: str) -> Transaction:
        """Delete a transaction atomically by streaming through a temp file."""
        deleted_holder: list[Transaction] = []

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            for raw in existing:
                tx = Transaction.from_dict(raw)
                if tx.id == tx_id and not deleted_holder:
                    deleted_holder.append(tx)
                    continue
                yield raw
            if not deleted_holder:
                raise NotFoundError(
                    f"없는 데이터입니다. 거래 ID를 찾을 수 없습니다: {tx_id}",
                    hint="'python -m budget_app list' 명령으로 존재하는 거래 ID를 확인하세요.",
                )

        atomic_transform_jsonl(self.path, transform)
        return deleted_holder[0]

    def count_by_category(self, category_name: str) -> int:
        """Count transactions belonging to a category via streaming."""
        count = 0
        for tx in self.iter_all():
            if tx.category == category_name:
                count += 1
        return count

    def replace_category(self, old_name: str, new_name: str) -> int:
        """Atomically migrate all transactions from old_name to new_name."""
        migrated = 0

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            nonlocal migrated
            for raw in existing:
                tx = Transaction.from_dict(raw)
                if tx.category == old_name:
                    tx.category = new_name
                    migrated += 1
                    yield tx.to_dict()
                else:
                    yield raw

        atomic_transform_jsonl(self.path, transform)
        return migrated


class CategoryRepository:
    """Repository for Category entities backed by JSONL."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def iter_all(self) -> Iterator[Category]:
        """Stream all registered categories."""
        for raw in iter_jsonl(self.path):
            try:
                yield Category.from_dict(raw)
            except KeyError as exc:
                raise StorageError(
                    f"카테고리 데이터에 필수 필드({exc.args[0]})가 누락되었습니다.",
                    hint="categories.jsonl 파일 형식을 확인하세요.",
                ) from exc

    def list_names(self) -> list[str]:
        """Return all registered category names in stored order."""
        return [cat.name for cat in self.iter_all()]

    def exists(self, name: str) -> bool:
        """Return True if a category exists."""
        return any(cat.name == name for cat in self.iter_all())

    def add(self, category: Category) -> None:
        """Append a category to storage."""
        append_jsonl(self.path, category.to_dict())

    def remove(self, name: str) -> bool:
        """Atomically remove a category by name; return True if removed."""
        removed = False

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            nonlocal removed
            for raw in existing:
                cat = Category.from_dict(raw)
                if cat.name == name and not removed:
                    removed = True
                    continue
                yield raw

        atomic_transform_jsonl(self.path, transform)
        return removed


class BudgetRepository:
    """Repository for monthly Budget entities backed by JSONL."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def iter_all(self) -> Iterator[Budget]:
        """Stream all configured monthly budgets."""
        for raw in iter_jsonl(self.path):
            try:
                yield Budget.from_dict(raw)
            except KeyError as exc:
                raise StorageError(
                    f"예산 데이터에 필수 필드({exc.args[0]})가 누락되었습니다.",
                    hint="budgets.jsonl 파일 형식을 확인하세요.",
                ) from exc

    def get_by_month(self, month: str) -> Optional[Budget]:
        """Return the budget for a given YYYY-MM month, if configured."""
        for budget in self.iter_all():
            if budget.month == month:
                return budget
        return None

    def upsert(self, budget: Budget) -> None:
        """Insert or update a monthly budget atomically."""
        replaced = False

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            nonlocal replaced
            for raw in existing:
                current = Budget.from_dict(raw)
                if current.month == budget.month:
                    if not replaced:
                        replaced = True
                        yield budget.to_dict()
                else:
                    yield raw
            if not replaced:
                yield budget.to_dict()

        atomic_transform_jsonl(self.path, transform)

    def list_all(self) -> list[Budget]:
        """Return all budgets sorted by month descending."""
        return sorted(self.iter_all(), key=lambda b: b.month, reverse=True)


class RecurringRepository:
    """Repository for RecurringRule templates backed by JSONL."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def iter_all(self) -> Iterator[RecurringRule]:
        """Stream all recurring transaction rules."""
        for raw in iter_jsonl(self.path):
            try:
                yield RecurringRule.from_dict(raw)
            except KeyError as exc:
                raise StorageError(
                    f"반복 내역 데이터에 필수 필드({exc.args[0]})가 누락되었습니다.",
                    hint="recurring.jsonl 파일 형식을 확인하세요.",
                ) from exc

    def next_id(self) -> str:
        """Compute the next sequential recurring rule ID."""
        max_num = 0
        for rule in self.iter_all():
            num = parse_rec_numeric_id(rule.id)
            if num > max_num:
                max_num = num
        return f"REC-{max_num + 1:06d}"

    def add(self, rule: RecurringRule) -> None:
        """Append a recurring rule."""
        append_jsonl(self.path, rule.to_dict())

    def remove(self, rec_id: str) -> bool:
        """Atomically remove a recurring rule by ID."""
        removed = False

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            nonlocal removed
            for raw in existing:
                rule = RecurringRule.from_dict(raw)
                if rule.id == rec_id and not removed:
                    removed = True
                    continue
                yield raw

        atomic_transform_jsonl(self.path, transform)
        return removed

    def mark_applied(self, rule_ids: set[str], month: str) -> None:
        """Atomically record that a month was applied for the given rule IDs."""
        if not rule_ids:
            return

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            for raw in existing:
                rule = RecurringRule.from_dict(raw)
                if rule.id in rule_ids and month not in rule.applied_months:
                    rule.applied_months.append(month)
                    yield rule.to_dict()
                else:
                    yield raw

        atomic_transform_jsonl(self.path, transform)

    def count_by_category(self, category_name: str) -> int:
        """Count recurring rules referencing a category."""
        return sum(1 for rule in self.iter_all() if rule.category == category_name)

    def replace_category(self, old_name: str, new_name: str) -> int:
        """Atomically migrate recurring rules from old_name to new_name."""
        migrated = 0

        def transform(existing: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            nonlocal migrated
            for raw in existing:
                rule = RecurringRule.from_dict(raw)
                if rule.category == old_name:
                    rule.category = new_name
                    migrated += 1
                    yield rule.to_dict()
                else:
                    yield raw

        atomic_transform_jsonl(self.path, transform)
        return migrated
