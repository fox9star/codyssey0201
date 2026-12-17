"""Domain data models and field-level validators (called by storage/service; no I/O)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as dt_date
import re
from typing import Any, Iterable, Optional

from budget_app.exceptions import ValidationError

VALID_TRANSACTION_TYPES = ("income", "expense")
DEFAULT_CATEGORIES = (
    "food",
    "transport",
    "rent",
    "utilities",
    "shopping",
    "health",
    "entertainment",
    "salary",
    "allowance",
    "etc",
)

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_PATTERN = re.compile(r"^\d{4}-\d{2}$")
_TX_ID_PATTERN = re.compile(r"^TX-(\d+)$")
_REC_ID_PATTERN = re.compile(r"^REC-(\d+)$")


def validate_date(value: str) -> str:
    """Validate YYYY-MM-DD calendar date and return normalized string."""
    cleaned = value.strip()
    if not _DATE_PATTERN.match(cleaned):
        raise ValidationError(
            "날짜 형식이 올바르지 않습니다 (YYYY-MM-DD).",
            hint="예: 2024-01-15",
        )
    try:
        dt_date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(
            f"유효하지 않은 날짜입니다: {cleaned}",
            hint="존재하는 달력 날짜를 YYYY-MM-DD 형식으로 입력하세요 (예: 2024-01-15).",
        ) from exc
    return cleaned


def validate_month(value: str) -> str:
    """Validate YYYY-MM year-month string and return normalized value."""
    cleaned = value.strip()
    if not _MONTH_PATTERN.match(cleaned):
        raise ValidationError(
            "월 형식이 올바르지 않습니다 (YYYY-MM).",
            hint="예: 2024-01",
        )
    year_str, month_str = cleaned.split("-")
    year = int(year_str)
    month = int(month_str)
    if year < 1900 or year > 9999 or not (1 <= month <= 12):
        raise ValidationError(
            f"유효하지 않은 월입니다: {cleaned}",
            hint="월은 01~12 사이여야 합니다 (예: 2024-01).",
        )
    return cleaned


def validate_transaction_type(value: str) -> str:
    """Validate transaction type ('income' or 'expense')."""
    cleaned = value.strip().lower()
    if cleaned not in VALID_TRANSACTION_TYPES:
        raise ValidationError(
            f"허용되지 않은 거래 타입입니다: {value!r}",
            hint="'income' 또는 'expense' 중 하나를 입력하세요.",
        )
    return cleaned


def validate_positive_amount(value: Any, label: str = "금액") -> int:
    """Validate and parse a positive integer amount (> 0)."""
    if isinstance(value, bool):
        raise ValidationError(
            f"{label}은(는) 양의 정수여야 합니다.",
            hint="예: 15000",
        )
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned or not re.fullmatch(r"[+-]?\d+", cleaned):
            raise ValidationError(
                f"{label}은(는) 정수로 입력해야 합니다: {value!r}",
                hint="0보다 큰 정수를 입력하세요 (예: 15000).",
            )
        amount = int(cleaned)
    else:
        raise ValidationError(
            f"{label} 형식이 올바르지 않습니다.",
            hint="0보다 큰 정수를 입력하세요 (예: 15000).",
        )

    if amount <= 0:
        raise ValidationError(
            f"{label}은(는) 0보다 큰 양수여야 합니다: {amount}",
            hint="1 이상의 정수를 입력하세요 (예: 15000).",
        )
    return amount


def validate_positive_int(value: Any, label: str = "값") -> int:
    """Validate a positive integer parameter such as --limit or --top."""
    return validate_positive_amount(value, label=label)


def validate_limit_count(value: Any) -> int:
    """Validate positive --limit integer parameter."""
    return validate_positive_int(value, label="조회 건수(limit)")


def validate_top_count(value: Any) -> int:
    """Validate positive --top integer parameter."""
    return validate_positive_int(value, label="TOP 건수(top)")


def validate_budget_amount(value: Any) -> int:
    """Validate positive monthly budget amount."""
    return validate_positive_amount(value, label="예산 금액")


def validate_tx_id(value: str) -> str:
    """Validate and normalize a non-empty transaction ID."""
    cleaned = str(value).strip()
    if not cleaned:
        raise ValidationError(
            "거래 ID를 입력해야 합니다.",
            hint="예: python -m budget_app list 명령으로 거래 ID(TX-000001)를 확인하세요.",
        )
    return cleaned


def validate_rec_id(value: str) -> str:
    """Validate and normalize a non-empty recurring rule ID."""
    cleaned = str(value).strip()
    if not cleaned:
        raise ValidationError(
            "반복 내역 ID를 입력해야 합니다.",
            hint="예: python -m budget_app recurring list 명령으로 ID(REC-000001)를 확인하세요.",
        )
    return cleaned


def normalize_optional_text(value: Any) -> str:
    """Strip surrounding whitespace from optional string arguments."""
    return str(value).strip()


def validate_day_of_month(value: Any) -> int:
    """Validate day of month (1..31) for recurring rules."""
    day = validate_positive_amount(value, label="반복 일자")
    if day > 31:
        raise ValidationError(
            f"반복 일자는 1~31 사이여야 합니다: {day}",
            hint="1에서 31 사이의 숫자를 입력하세요 (예: 25).",
        )
    return day


def validate_category_name(value: str) -> str:
    """Validate category name (non-empty, single line)."""
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(
            "카테고리 이름은 비어 있을 수 없습니다.",
            hint="예: food, transport, salary",
        )
    if any(ch in cleaned for ch in ("\n", "\r", "\t", ",")):
        raise ValidationError(
            "카테고리 이름에 줄바꿈, 탭 또는 쉼표(,)를 포함할 수 없습니다.",
            hint="공백 없이 간단한 이름을 권장합니다 (예: food).",
        )
    return cleaned


def parse_tags(raw: Any) -> list[str]:
    """Parse tags from comma-separated string or iterable, preserving order without duplicates."""
    if raw is None:
        return []
    if isinstance(raw, str):
        items: Iterable[str] = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = (str(item) for item in raw)
    else:
        raise ValidationError(
            "태그 형식이 올바르지 않습니다.",
            hint="쉼표(,)로 구분된 문자열을 입력하세요 (예: meal,lunch).",
        )

    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        tag = item.strip()
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def parse_tx_numeric_id(tx_id: str) -> int:
    """Extract numeric sequence from a transaction ID for chronological tie-breaking."""
    match = _TX_ID_PATTERN.match(tx_id.strip())
    return int(match.group(1)) if match else 0


def parse_rec_numeric_id(rec_id: str) -> int:
    """Extract numeric sequence from a recurring rule ID."""
    match = _REC_ID_PATTERN.match(rec_id.strip())
    return int(match.group(1)) if match else 0


@dataclass
class Transaction:
    """Represents a single income or expense transaction."""

    id: str
    type: str
    date: str
    amount: int
    category: str
    memo: str = ""
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.id = self.id.strip()
        if not self.id:
            raise ValidationError("거래 ID는 비어 있을 수 없습니다.")
        self.type = validate_transaction_type(self.type)
        self.date = validate_date(self.date)
        self.amount = validate_positive_amount(self.amount)
        self.category = validate_category_name(self.category)
        self.memo = "" if self.memo is None else str(self.memo).strip()
        self.tags = parse_tags(self.tags)

    def to_dict(self) -> dict[str, Any]:
        """Serialize transaction to a JSON-compatible dictionary."""
        return {
            "id": self.id,
            "type": self.type,
            "date": self.date,
            "amount": self.amount,
            "category": self.category,
            "memo": self.memo,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Transaction:
        """Construct a Transaction from a deserialized dictionary."""
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            date=str(data["date"]),
            amount=data["amount"],
            category=str(data["category"]),
            memo=str(data.get("memo", "")),
            tags=data.get("tags", []),
        )

    @property
    def sort_key(self) -> tuple[str, int, str]:
        """Sort key placing newer dates and higher IDs first when reversed."""
        return (self.date, parse_tx_numeric_id(self.id), self.id)


@dataclass
class Category:
    """Represents a registered budget category."""

    name: str

    def __post_init__(self) -> None:
        self.name = validate_category_name(self.name)

    def to_dict(self) -> dict[str, Any]:
        """Serialize category to dictionary."""
        return {"name": self.name}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Category:
        """Construct a Category from dictionary."""
        return cls(name=str(data["name"]))


@dataclass
class Budget:
    """Represents a monthly spending budget."""

    month: str
    amount: int

    def __post_init__(self) -> None:
        self.month = validate_month(self.month)
        self.amount = validate_positive_amount(self.amount, label="예산 금액")

    def to_dict(self) -> dict[str, Any]:
        """Serialize budget to dictionary."""
        return {"month": self.month, "amount": self.amount}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Budget:
        """Construct a Budget from dictionary."""
        return cls(month=str(data["month"]), amount=data["amount"])


@dataclass
class RecurringRule:
    """Represents a monthly recurring transaction template."""

    id: str
    type: str
    day: int
    category: str
    amount: int
    memo: str = ""
    tags: list[str] = field(default_factory=list)
    applied_months: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.id = self.id.strip()
        if not self.id:
            raise ValidationError("반복 내역 ID는 비어 있을 수 없습니다.")
        self.type = validate_transaction_type(self.type)
        self.day = validate_day_of_month(self.day)
        self.category = validate_category_name(self.category)
        self.amount = validate_positive_amount(self.amount)
        self.memo = "" if self.memo is None else str(self.memo).strip()
        self.tags = parse_tags(self.tags)
        self.applied_months = [validate_month(m) for m in self.applied_months]

    def to_dict(self) -> dict[str, Any]:
        """Serialize recurring rule to dictionary."""
        return {
            "id": self.id,
            "type": self.type,
            "day": self.day,
            "category": self.category,
            "amount": self.amount,
            "memo": self.memo,
            "tags": list(self.tags),
            "applied_months": list(self.applied_months),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RecurringRule:
        """Construct a RecurringRule from dictionary."""
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            day=data["day"],
            category=str(data["category"]),
            amount=data["amount"],
            memo=str(data.get("memo", "")),
            tags=data.get("tags", []),
            applied_months=list(data.get("applied_months", [])),
        )


@dataclass
class MonthlySummary:
    """Aggregated monthly report summary."""

    month: str
    total_income: int
    total_expense: int
    balance: int
    record_count: int
    top_categories: list[tuple[str, int]]
    budget_amount: Optional[int] = None
    budget_usage_pct: Optional[float] = None
    is_over_budget: bool = False
    over_amount: int = 0
