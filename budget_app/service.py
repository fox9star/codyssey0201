"""Application service layer encapsulating business rules and streaming pipelines."""

from __future__ import annotations

import calendar
import csv
import heapq
import os
from pathlib import Path
import tempfile
from typing import Any, Iterator, Optional

from budget_app.decorators import log_execution, measure_time
from budget_app.exceptions import (
    ConflictError,
    NotFoundError,
    StorageError,
    ValidationError,
)
from budget_app.models import (
    Budget,
    Category,
    MonthlySummary,
    RecurringRule,
    Transaction,
    parse_rec_numeric_id,
    parse_tags,
    validate_category_name,
    validate_date,
    validate_day_of_month,
    validate_month,
    validate_positive_amount,
    validate_positive_int,
    validate_transaction_type,
)
from budget_app.storage import StorageManager

CSV_COLUMNS = ("date", "type", "category", "amount", "memo", "tags")
CSV_REQUIRED_COLUMNS = ("date", "type", "category", "amount")


def filter_transactions(
    stream: Iterator[Transaction],
    *,
    month: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    category: Optional[str] = None,
    tx_type: Optional[str] = None,
    query: Optional[str] = None,
    tag: Optional[str] = None,
) -> Iterator[Transaction]:
    """Yield transactions matching all specified criteria in a single streaming pass."""
    lowered_query = query.lower() if query is not None else None
    month_prefix = f"{month}-" if month is not None else None

    for tx in stream:
        if month_prefix is not None and not tx.date.startswith(month_prefix):
            continue
        if date_from is not None and tx.date < date_from:
            continue
        if date_to is not None and tx.date > date_to:
            continue
        if category is not None and tx.category != category:
            continue
        if tx_type is not None and tx.type != tx_type:
            continue
        if lowered_query is not None and lowered_query not in tx.memo.lower():
            continue
        if tag is not None and tag not in tx.tags:
            continue
        yield tx


class BudgetService:
    """High-level service coordinating transactions, categories, budgets, and CSV I/O."""

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage

    def initialize(self) -> list[str]:
        """Ensure underlying storage directory and files exist."""
        return self.storage.ensure_initialized()

    def ensure_category_registered(self, category_name: str) -> str:
        """Validate a category name and verify it exists in registered categories."""
        cleaned = validate_category_name(category_name)
        categories = self.storage.categories.list_names()
        if not categories:
            raise ConflictError(
                "등록된 카테고리가 없습니다.",
                hint="'python -m budget_app category add' 명령으로 카테고리를 먼저 추가하세요.",
            )
        if cleaned not in categories:
            raise ValidationError(
                f"등록되지 않은 카테고리입니다: {cleaned}",
                hint=(
                    f"사용 가능한 카테고리: {', '.join(categories)} "
                    "(새로 등록하려면 'python -m budget_app category add' 실행)"
                ),
            )
        return cleaned

    @log_execution
    @measure_time
    def add_transaction(
        self,
        *,
        date: str,
        tx_type: str,
        category: str,
        amount: Any,
        memo: str = "",
        tags: Any = None,
    ) -> Transaction:
        """Validate and persist a new transaction."""
        validated_category = self.ensure_category_registered(category)
        tx_id = self.storage.transactions.next_id()
        tx = Transaction(
            id=tx_id,
            type=tx_type,
            date=date,
            amount=amount,
            category=validated_category,
            memo=memo,
            tags=tags if tags is not None else [],
        )
        self.storage.transactions.append(tx)
        return tx

    @log_execution
    @measure_time
    def list_transactions(self, limit: int = 20) -> list[Transaction]:
        """Return newest transactions up to `limit` using bounded streaming memory."""
        validated_limit = validate_positive_int(limit, label="조회 건수(limit)")
        stream = self.storage.transactions.iter_all()
        return heapq.nlargest(validated_limit, stream, key=lambda tx: tx.sort_key)

    @log_execution
    @measure_time
    def search_transactions(
        self,
        *,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        category: Optional[str] = None,
        tx_type: Optional[str] = None,
        query: Optional[str] = None,
        tag: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[Transaction]:
        """Stream and filter transactions, returning matches in newest-first order."""
        valid_from = validate_date(date_from) if date_from is not None else None
        valid_to = validate_date(date_to) if date_to is not None else None
        if valid_from is not None and valid_to is not None and valid_from > valid_to:
            raise ValidationError(
                f"검색 시작일({valid_from})이 종료일({valid_to})보다 늦을 수 없습니다.",
                hint="--from 날짜를 --to 날짜 이전 또는 같은 날짜로 지정하세요.",
            )

        valid_category = validate_category_name(category) if category is not None else None
        valid_type = validate_transaction_type(tx_type) if tx_type is not None else None
        valid_query = query.strip() if query is not None else None
        valid_tag = tag.strip() if tag is not None else None
        valid_limit = validate_positive_int(limit, label="조회 건수(limit)") if limit is not None else None

        filtered = filter_transactions(
            self.storage.transactions.iter_all(),
            date_from=valid_from,
            date_to=valid_to,
            category=valid_category,
            tx_type=valid_type,
            query=valid_query,
            tag=valid_tag,
        )
        if valid_limit is not None:
            return heapq.nlargest(valid_limit, filtered, key=lambda tx: tx.sort_key)
        return sorted(filtered, key=lambda tx: tx.sort_key, reverse=True)

    @log_execution
    @measure_time
    def update_transaction(
        self,
        tx_id: str,
        *,
        date: Optional[str] = None,
        tx_type: Optional[str] = None,
        category: Optional[str] = None,
        amount: Any = None,
        memo: Optional[str] = None,
        tags: Optional[str] = None,
    ) -> Transaction:
        """Update specified fields of an existing transaction atomically."""
        cleaned_id = tx_id.strip()
        if not cleaned_id:
            raise ValidationError(
                "수정할 거래 ID를 입력해야 합니다.",
                hint="예: python -m budget_app update --id TX-000001 --amount 12000",
            )

        if all(value is None for value in (date, tx_type, category, amount, memo, tags)):
            raise ValidationError(
                "수정할 항목이 지정되지 않았습니다.",
                hint="--date, --type, --category, --amount, --memo, --tags 중 하나 이상을 지정하세요.",
            )

        new_date = validate_date(date) if date is not None else None
        new_type = validate_transaction_type(tx_type) if tx_type is not None else None
        new_category = self.ensure_category_registered(category) if category is not None else None
        new_amount = validate_positive_amount(amount) if amount is not None else None
        new_memo = memo.strip() if memo is not None else None
        new_tags = parse_tags(tags) if tags is not None else None

        def apply_update(tx: Transaction) -> Transaction:
            return Transaction(
                id=tx.id,
                type=new_type if new_type is not None else tx.type,
                date=new_date if new_date is not None else tx.date,
                amount=new_amount if new_amount is not None else tx.amount,
                category=new_category if new_category is not None else tx.category,
                memo=new_memo if new_memo is not None else tx.memo,
                tags=new_tags if new_tags is not None else list(tx.tags),
            )

        return self.storage.transactions.update(cleaned_id, apply_update)

    @log_execution
    @measure_time
    def delete_transaction(self, tx_id: str) -> Transaction:
        """Delete a transaction by ID atomically."""
        cleaned_id = tx_id.strip()
        if not cleaned_id:
            raise ValidationError(
                "삭제할 거래 ID를 입력해야 합니다.",
                hint="예: python -m budget_app delete --id TX-000001",
            )
        return self.storage.transactions.delete(cleaned_id)

    @log_execution
    @measure_time
    def summarize_month(self, month: str, top: int = 5) -> MonthlySummary:
        """Aggregate monthly totals, top expense categories, and budget status via streaming."""
        valid_month = validate_month(month)
        valid_top = validate_positive_int(top, label="TOP 건수(top)")

        total_income = 0
        total_expense = 0
        record_count = 0
        expense_by_category: dict[str, int] = {}

        monthly_stream = filter_transactions(
            self.storage.transactions.iter_all(),
            month=valid_month,
        )
        for tx in monthly_stream:
            record_count += 1
            if tx.type == "income":
                total_income += tx.amount
            else:
                total_expense += tx.amount
                expense_by_category[tx.category] = (
                    expense_by_category.get(tx.category, 0) + tx.amount
                )

        top_categories = sorted(
            expense_by_category.items(),
            key=lambda item: (-item[1], item[0]),
        )[:valid_top]

        budget = self.storage.budgets.get_by_month(valid_month)
        budget_amount: Optional[int] = None
        budget_usage_pct: Optional[float] = None
        is_over_budget = False
        over_amount = 0

        if budget is not None:
            budget_amount = budget.amount
            budget_usage_pct = (total_expense / budget.amount) * 100.0
            is_over_budget = total_expense > budget.amount
            over_amount = max(0, total_expense - budget.amount)

        return MonthlySummary(
            month=valid_month,
            total_income=total_income,
            total_expense=total_expense,
            balance=total_income - total_expense,
            record_count=record_count,
            top_categories=top_categories,
            budget_amount=budget_amount,
            budget_usage_pct=budget_usage_pct,
            is_over_budget=is_over_budget,
            over_amount=over_amount,
        )

    @log_execution
    def set_budget(self, month: str, amount: Any) -> Budget:
        """Create or update a monthly budget."""
        budget = Budget(month=month, amount=amount)
        self.storage.budgets.upsert(budget)
        return budget

    @log_execution
    def get_budget(self, month: str) -> Optional[Budget]:
        """Retrieve a monthly budget if configured."""
        valid_month = validate_month(month)
        return self.storage.budgets.get_by_month(valid_month)

    @log_execution
    def list_budgets(self) -> list[Budget]:
        """List all configured monthly budgets."""
        return self.storage.budgets.list_all()

    @log_execution
    def list_categories(self) -> list[str]:
        """List all registered categories."""
        return self.storage.categories.list_names()

    @log_execution
    def add_category(self, name: str) -> Category:
        """Register a new category if it does not already exist."""
        category = Category(name=name)
        if self.storage.categories.exists(category.name):
            raise ConflictError(
                f"이미 존재하는 카테고리입니다: {category.name}",
                hint="'python -m budget_app category list'로 등록된 카테고리를 확인하세요.",
            )
        self.storage.categories.add(category)
        return category

    def get_category_usage_count(self, name: str) -> int:
        """Return total number of transactions and recurring rules using a category."""
        cleaned = validate_category_name(name)
        if not self.storage.categories.exists(cleaned):
            raise NotFoundError(
                f"존재하지 않는 카테고리입니다: {cleaned}",
                hint="'python -m budget_app category list'로 등록된 카테고리를 확인하세요.",
            )
        tx_count = self.storage.transactions.count_by_category(cleaned)
        rec_count = self.storage.recurring.count_by_category(cleaned)
        return tx_count + rec_count

    @log_execution
    def remove_category(
        self,
        name: str,
        replace_with: Optional[str] = None,
    ) -> tuple[str, int]:
        """Remove a category, migrating dependent records when replace_with is provided."""
        cleaned = validate_category_name(name)
        if not self.storage.categories.exists(cleaned):
            raise NotFoundError(
                f"존재하지 않는 카테고리입니다: {cleaned}",
                hint="'python -m budget_app category list'로 등록된 카테고리를 확인하세요.",
            )

        tx_count = self.storage.transactions.count_by_category(cleaned)
        rec_count = self.storage.recurring.count_by_category(cleaned)
        total_in_use = tx_count + rec_count

        migrated_count = 0
        if total_in_use > 0:
            if replace_with is None:
                raise ConflictError(
                    f"카테고리 '{cleaned}'은(는) {total_in_use}건의 내역에서 사용 중이므로 삭제할 수 없습니다.",
                    hint=(
                        "--replace-with <대체카테고리> 옵션을 지정해 기존 내역을 이동한 후 삭제하세요."
                    ),
                )
            target = validate_category_name(replace_with)
            if target == cleaned:
                raise ValidationError(
                    "대체 카테고리는 삭제할 카테고리와 달라야 합니다.",
                    hint="다른 등록된 카테고리를 --replace-with로 지정하세요.",
                )
            if not self.storage.categories.exists(target):
                raise NotFoundError(
                    f"대체 카테고리가 존재하지 않습니다: {target}",
                    hint="'python -m budget_app category list'로 등록된 카테고리를 확인하세요.",
                )
            migrated_count += self.storage.transactions.replace_category(cleaned, target)
            migrated_count += self.storage.recurring.replace_category(cleaned, target)
        elif replace_with is not None:
            target = validate_category_name(replace_with)
            if target == cleaned:
                raise ValidationError(
                    "대체 카테고리는 삭제할 카테고리와 달라야 합니다.",
                    hint="다른 등록된 카테고리를 지정하세요.",
                )
            if not self.storage.categories.exists(target):
                raise NotFoundError(
                    f"대체 카테고리가 존재하지 않습니다: {target}",
                    hint="'python -m budget_app category list'로 등록된 카테고리를 확인하세요.",
                )

        self.storage.categories.remove(cleaned)
        return cleaned, migrated_count

    @log_execution
    @measure_time
    def import_csv(self, csv_path: Path | str) -> tuple[int, list[str]]:
        """Bulk-import transactions from a UTF-8 CSV file with per-row validation."""
        source = Path(csv_path)
        if not source.exists():
            raise NotFoundError(
                f"CSV 파일을 찾을 수 없습니다: {source}",
                hint="올바른 파일 경로를 --from 옵션으로 지정하세요.",
            )
        if not source.is_file():
            raise ValidationError(
                f"올바른 파일이 아닙니다: {source}",
                hint="디렉토리가 아닌 CSV 파일 경로를 지정하세요.",
            )

        registered_categories = set(self.storage.categories.list_names())
        if not registered_categories:
            raise ConflictError(
                "등록된 카테고리가 없어 CSV를 가져올 수 없습니다.",
                hint="'python -m budget_app category add'로 카테고리를 먼저 추가하세요.",
            )

        valid_transactions: list[Transaction] = []
        skipped_warnings: list[str] = []
        base_seq = self.storage.transactions.next_id_sequence()

        try:
            with source.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                if reader.fieldnames is None:
                    raise ValidationError(
                        "CSV 파일에 헤더가 없습니다.",
                        hint=f"필수 헤더 컬럼: {', '.join(CSV_REQUIRED_COLUMNS)}",
                    )
                normalized_fields = [name.strip() for name in reader.fieldnames]
                reader.fieldnames = normalized_fields
                missing_cols = [
                    col for col in CSV_REQUIRED_COLUMNS if col not in normalized_fields
                ]
                if missing_cols:
                    raise ValidationError(
                        f"CSV 필수 컬럼이 누락되었습니다: {', '.join(missing_cols)}",
                        hint=f"CSV 헤더에는 최소 {', '.join(CSV_REQUIRED_COLUMNS)} 컬럼이 포함되어야 합니다.",
                    )

                for row_num, row in enumerate(reader, start=2):
                    if None in row:
                        skipped_warnings.append(
                            f"[건너뜀] {row_num}행: 컬럼 개수가 헤더와 일치하지 않습니다."
                        )
                        continue
                    try:
                        cat = validate_category_name(str(row.get("category") or ""))
                        if cat not in registered_categories:
                            raise ValidationError(
                                f"등록되지 않은 카테고리입니다: {cat}",
                            )
                        candidate_id = f"TX-{base_seq + len(valid_transactions) + 1:06d}"
                        tx = Transaction(
                            id=candidate_id,
                            type=str(row.get("type") or ""),
                            date=str(row.get("date") or ""),
                            amount=str(row.get("amount") or ""),
                            category=cat,
                            memo=str(row.get("memo") or ""),
                            tags=str(row.get("tags") or ""),
                        )
                        valid_transactions.append(tx)
                    except ValidationError as exc:
                        skipped_warnings.append(f"[건너뜀] {row_num}행: {exc.message}")
        except UnicodeDecodeError as exc:
            raise ValidationError(
                f"CSV 파일 인코딩 오류: UTF-8 형식이 아닙니다 ({source}).",
                hint="CSV 파일을 UTF-8 인코딩으로 저장한 뒤 다시 시도하세요.",
            ) from exc
        except csv.Error as exc:
            raise ValidationError(
                f"CSV 파싱 오류가 발생했습니다: {exc}",
                hint="CSV 구문(따옴표, 쉼표)을 확인하세요.",
            ) from exc
        except OSError as exc:
            raise StorageError(
                f"CSV 파일을 읽을 수 없습니다: {source}",
                hint="파일 경로와 읽기 권한을 확인하세요.",
            ) from exc

        self.storage.transactions.append_batch_atomic(valid_transactions)
        return len(valid_transactions), skipped_warnings

    @log_execution
    @measure_time
    def export_csv(
        self,
        out_path: Path | str,
        *,
        month: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> int:
        """Stream matching transactions directly to an atomic UTF-8 CSV file."""
        if month is None and date_from is None and date_to is None:
            raise ValidationError(
                "내보내기 조건이 지정되지 않았습니다.",
                hint="--month YYYY-MM 또는 --from YYYY-MM-DD --to YYYY-MM-DD 조건을 지정하세요.",
            )
        if month is not None and (date_from is not None or date_to is not None):
            raise ValidationError(
                "--month 조건과 --from/--to 조건은 동시에 사용할 수 없습니다.",
                hint="--month만 지정하거나 --from/--to만 지정하세요.",
            )

        valid_month = validate_month(month) if month is not None else None
        valid_from = validate_date(date_from) if date_from is not None else None
        valid_to = validate_date(date_to) if date_to is not None else None
        if valid_from is not None and valid_to is not None and valid_from > valid_to:
            raise ValidationError(
                f"시작일({valid_from})이 종료일({valid_to})보다 늦을 수 없습니다.",
                hint="--from 날짜를 --to 날짜 이전 또는 같은 날짜로 지정하세요.",
            )

        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Optional[Path] = None
        exported_count = 0

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
                newline="",
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                writer = csv.writer(tmp_file)
                writer.writerow(list(CSV_COLUMNS))

                stream = filter_transactions(
                    self.storage.transactions.iter_all(),
                    month=valid_month,
                    date_from=valid_from,
                    date_to=valid_to,
                )
                for tx in stream:
                    writer.writerow(
                        [
                            tx.date,
                            tx.type,
                            tx.category,
                            tx.amount,
                            tx.memo,
                            ",".join(tx.tags),
                        ]
                    )
                    exported_count += 1

                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            os.replace(str(tmp_path), str(target))
            tmp_path = None
        except OSError as exc:
            raise StorageError(
                f"CSV 파일을 저장할 수 없습니다: {target}",
                hint="출력 경로와 쓰기 권한을 확인하세요.",
            ) from exc
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return exported_count

    @log_execution
    @measure_time
    def create_backup(self, out_dir: Optional[str] = None) -> Path:
        """Create a timestamped backup snapshot of all storage files."""
        return self.storage.create_backup(out_dir=out_dir)

    @log_execution
    def add_recurring_rule(
        self,
        *,
        tx_type: str,
        day: Any,
        category: str,
        amount: Any,
        memo: str = "",
        tags: Any = None,
    ) -> RecurringRule:
        """Register a monthly recurring transaction template."""
        validated_category = self.ensure_category_registered(category)
        rule = RecurringRule(
            id=self.storage.recurring.next_id(),
            type=tx_type,
            day=day,
            category=validated_category,
            amount=amount,
            memo=memo,
            tags=tags if tags is not None else [],
        )
        self.storage.recurring.add(rule)
        return rule

    @log_execution
    def list_recurring_rules(self) -> list[RecurringRule]:
        """Return all registered recurring rules sorted by ID."""
        return sorted(
            self.storage.recurring.iter_all(),
            key=lambda rule: parse_rec_numeric_id(rule.id),
        )

    @log_execution
    def remove_recurring_rule(self, rec_id: str) -> str:
        """Remove a recurring transaction rule by ID."""
        cleaned = rec_id.strip()
        if not cleaned:
            raise ValidationError(
                "삭제할 반복 내역 ID를 입력하세요.",
                hint="예: python -m budget_app recurring remove --id REC-000001",
            )
        if not self.storage.recurring.remove(cleaned):
            raise NotFoundError(
                f"존재하지 않는 반복 내역 ID입니다: {cleaned}",
                hint="'python -m budget_app recurring list'로 등록된 ID를 확인하세요.",
            )
        return cleaned

    @log_execution
    @measure_time
    def apply_recurring_rules(self, month: str) -> tuple[list[Transaction], int]:
        """Generate transactions for `month` from recurring rules not yet applied."""
        valid_month = validate_month(month)
        year_str, month_str = valid_month.split("-")
        last_day = calendar.monthrange(int(year_str), int(month_str))[1]

        rules = list(self.storage.recurring.iter_all())
        if not rules:
            return [], 0

        next_seq = self.storage.transactions.next_id_sequence()
        created: list[Transaction] = []
        applied_rule_ids: set[str] = set()
        skipped_already_applied = 0

        for rule in rules:
            if valid_month in rule.applied_months:
                skipped_already_applied += 1
                continue
            day = min(rule.day, last_day)
            tx_date = f"{valid_month}-{day:02d}"
            next_seq += 1
            created.append(
                Transaction(
                    id=f"TX-{next_seq:06d}",
                    type=rule.type,
                    date=tx_date,
                    amount=rule.amount,
                    category=rule.category,
                    memo=rule.memo,
                    tags=list(rule.tags),
                )
            )
            applied_rule_ids.add(rule.id)

        self.storage.transactions.append_batch_atomic(created)
        self.storage.recurring.mark_applied(applied_rule_ids, valid_month)
        return created, skipped_already_applied
