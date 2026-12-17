"""Pure-stdlib Unicode-aware console table and report formatters.

Called exclusively by cli.py to render models produced by service.py.
"""

from __future__ import annotations

import unicodedata
from typing import Optional, Sequence

from budget_app.models import Budget, MonthlySummary, RecurringRule, Transaction


def display_width(text: str) -> int:
    """Compute monospace display width accounting for East Asian wide characters."""
    width = 0
    for ch in text:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            width += 2
        else:
            width += 1
    return width


def pad_cell(text: str, width: int, align_right: bool = False) -> str:
    """Pad string with spaces to target display width."""
    padding = max(0, width - display_width(text))
    if align_right:
        return (" " * padding) + text
    return text + (" " * padding)


def format_amount(amount: int) -> str:
    """Format integer currency amount with thousands separators."""
    return f"{amount:,}원"


def format_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_align_cols: Optional[set[int]] = None,
) -> str:
    """Render an aligned ASCII table using only standard library string logic."""
    right_cols = right_align_cols or set()
    widths = [display_width(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], display_width(cell))

    header_line = " | ".join(
        pad_cell(header, widths[idx], align_right=(idx in right_cols))
        for idx, header in enumerate(headers)
    )
    divider_line = "-+-".join("-" * w for w in widths)
    body_lines = [
        " | ".join(
            pad_cell(cell, widths[idx], align_right=(idx in right_cols))
            for idx, cell in enumerate(row)
        )
        for row in rows
    ]
    return "\n".join([header_line, divider_line, *body_lines])


def format_transactions_table(transactions: Sequence[Transaction]) -> str:
    """Format transactions into an aligned console table."""
    if not transactions:
        return "조회된 거래 내역이 없습니다."

    headers = ("ID", "날짜", "타입", "카테고리", "금액", "메모", "태그")
    rows = [
        (
            tx.id,
            tx.date,
            tx.type,
            tx.category,
            format_amount(tx.amount),
            tx.memo,
            ",".join(tx.tags),
        )
        for tx in transactions
    ]
    return format_table(headers, rows, right_align_cols={4})


def format_monthly_summary(summary: MonthlySummary) -> str:
    """Format monthly income/expense summary, budget status, and TOP N categories."""
    lines = [f"[{summary.month} 월별 요약]"]

    if summary.record_count == 0:
        lines.append("데이터 없음")
        if summary.budget_amount is not None:
            lines.append(
                f"예산: {format_amount(summary.budget_amount)} (사용률 0.0%)"
            )
        return "\n".join(lines)

    lines.append(f"총 수입: {format_amount(summary.total_income)}")
    lines.append(f"총 지출: {format_amount(summary.total_expense)}")
    lines.append(f"잔액: {format_amount(summary.balance)}")

    if summary.budget_amount is not None and summary.budget_usage_pct is not None:
        lines.append(
            f"예산: {format_amount(summary.budget_amount)} "
            f"(사용률 {summary.budget_usage_pct:.1f}%)"
        )
        if summary.is_over_budget:
            lines.append(
                f"[경고] 예산을 초과했습니다! (초과 금액: {format_amount(summary.over_amount)})"
            )

    lines.append("")
    if summary.top_categories:
        lines.append(f"지출 TOP {len(summary.top_categories)}")
        for rank, (cat, amount) in enumerate(summary.top_categories, start=1):
            lines.append(f"{rank}) {cat} {format_amount(amount)}")
    else:
        lines.append("지출 내역 없음")

    return "\n".join(lines)


def format_categories(categories: Sequence[str]) -> str:
    """Format registered categories list."""
    if not categories:
        return "등록된 카테고리가 없습니다."
    return "\n".join(f"- {name}" for name in categories)


def format_budgets(budgets: Sequence[Budget]) -> str:
    """Format configured monthly budgets table."""
    if not budgets:
        return "설정된 월별 예산이 없습니다."
    headers = ("월", "예산 금액")
    rows = [(b.month, format_amount(b.amount)) for b in budgets]
    return format_table(headers, rows, right_align_cols={1})


def format_recurring_rules(rules: Sequence[RecurringRule]) -> str:
    """Format registered recurring rules table."""
    if not rules:
        return "등록된 반복 내역이 없습니다."
    headers = ("ID", "매월 일자", "타입", "카테고리", "금액", "메모", "태그", "적용된 월")
    rows = [
        (
            r.id,
            f"{r.day}일",
            r.type,
            r.category,
            format_amount(r.amount),
            r.memo,
            ",".join(r.tags),
            ",".join(r.applied_months) if r.applied_months else "-",
        )
        for r in rules
    ]
    return format_table(headers, rows, right_align_cols={4})
