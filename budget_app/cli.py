"""Command-line interface, option normalization, and interactive prompts.

Entry target of __main__.py; delegates business work to service.py and rendering to formatter.py.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Callable, NoReturn, Optional, Sequence, TypeVar

from budget_app.decorators import (
    configure_logging,
    format_error_lines,
    handle_cli_errors,
    shutdown_logging,
)
from budget_app.exceptions import BudgetAppError, ConflictError, ValidationError
from budget_app.formatter import (
    format_amount,
    format_budgets,
    format_categories,
    format_monthly_summary,
    format_recurring_rules,
    format_transactions_table,
)
from budget_app.models import (
    parse_tags,
    validate_category_name,
    validate_date,
    validate_day_of_month,
    validate_month,
    validate_positive_amount,
    validate_transaction_type,
)
from budget_app.service import BudgetService
from budget_app.storage import StorageManager

T = TypeVar("T")

LONG_OPTION_NAMES = frozenset(
    {
        "help",
        "data-dir",
        "limit",
        "from",
        "to",
        "category",
        "type",
        "q",
        "tag",
        "month",
        "top",
        "amount",
        "id",
        "date",
        "memo",
        "tags",
        "out",
        "name",
        "replace-with",
        "out-dir",
        "day",
        "verbose",
    }
)


class _ValidationAbortExit(Exception):
    """Internal control-flow exception after a validation error hits EOF on retry."""

    def __init__(self, exit_code: int = 1) -> None:
        super().__init__()
        self.exit_code = exit_code


class BudgetArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass emitting consistent [오류]/[힌트] messages without tracebacks."""

    def error(self, message: str) -> NoReturn:
        print(
            format_error_lines(
                f"명령어 인자가 올바르지 않습니다: {message}",
                f"사용법을 확인하려면 '{self.prog} -help'를 실행하세요.",
            ),
            file=sys.stderr,
        )
        raise SystemExit(2)


def normalize_argv(argv: Sequence[str]) -> list[str]:
    """Normalize single-dash long flags (-limit, -help, etc.) to -- flags for argparse."""
    normalized: list[str] = []
    after_double_dash = False
    for arg in argv:
        if after_double_dash:
            normalized.append(arg)
            continue
        if arg == "--":
            after_double_dash = True
            normalized.append(arg)
            continue
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 1:
            body = arg[1:]
            key, sep, rest = body.partition("=")
            if key in LONG_OPTION_NAMES:
                normalized.append(f"--{key}{sep}{rest}")
                continue
        normalized.append(arg)
    return normalized


def _prompt_validated(
    prompt_text: str,
    validator: Callable[[str], T],
    *,
    input_fn: Callable[[str], str] = input,
) -> T:
    """Prompt until validation succeeds; re-prompt on error or abort cleanly on EOF."""
    had_error = False
    while True:
        try:
            raw = input_fn(prompt_text)
        except EOFError as exc:
            if had_error:
                raise _ValidationAbortExit(1) from exc
            raise
        try:
            return validator(raw)
        except BudgetAppError as exc:
            had_error = True
            print(format_error_lines(exc.message, exc.hint), file=sys.stderr)


def _prompt_optional(
    prompt_text: str,
    *,
    input_fn: Callable[[str], str] = input,
) -> str:
    """Read optional text input; treat empty line gracefully."""
    return input_fn(prompt_text).strip()


def build_parser() -> BudgetArgumentParser:
    """Construct the CLI parser and all subcommands."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir",
        dest="data_dir",
        default=argparse.SUPPRESS,
        help="데이터 저장 디렉토리 경로 (기본값: ./data)",
    )
    common.add_argument(
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS,
        help="실행 디버그 로그 출력",
    )

    parser = BudgetArgumentParser(
        prog="python -m budget_app",
        description="콘솔 가계부 프로그램 (JSONL 스트리밍 저장 / CSV 입출력)",
        epilog="옵션은 -option 또는 --option 표기를 모두 지원합니다 (예: -help, -limit, --limit).",
    )
    parser.add_argument(
        "--data-dir",
        dest="data_dir",
        default="data",
        help="데이터 저장 디렉토리 경로 (기본값: ./data)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        default=False,
        help="실행 디버그 로그 출력",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    # add
    p_add = subparsers.add_parser(
        "add",
        parents=[common],
        help="대화형 입력으로 새 거래 내역 추가",
        description="대화형 입력으로 날짜, 타입, 카테고리, 금액, 메모, 태그를 입력받아 저장합니다.",
    )
    p_add.set_defaults(handler=_cmd_add)

    # list
    p_list = subparsers.add_parser(
        "list",
        parents=[common],
        help="최신순 거래 목록 조회 (스트리밍 처리)",
        description="저장 파일을 스트리밍으로 읽어 최신순 거래 내역을 출력합니다.",
    )
    p_list.add_argument(
        "--limit",
        type=int,
        default=20,
        help="최대 출력 건수 (기본값: 20)",
    )
    p_list.set_defaults(handler=_cmd_list)

    # search
    p_search = subparsers.add_parser(
        "search",
        parents=[common],
        help="조건 기반 거래 검색 (최신순, 스트리밍 처리)",
        description="기간, 카테고리, 타입, 메모 키워드, 태그 조건으로 거래를 검색합니다.",
    )
    p_search.add_argument("--from", dest="date_from", help="시작 날짜 (YYYY-MM-DD)")
    p_search.add_argument("--to", dest="date_to", help="종료 날짜 (YYYY-MM-DD)")
    p_search.add_argument("--category", help="카테고리명")
    p_search.add_argument("--type", dest="tx_type", help="거래 타입 (income/expense)")
    p_search.add_argument("--q", dest="query", help="메모 키워드 (대소문자 무시 부분 일치)")
    p_search.add_argument("--tag", help="태그 이름")
    p_search.add_argument("--limit", type=int, default=None, help="최대 출력 건수")
    p_search.set_defaults(handler=_cmd_search)

    # summary
    p_summary = subparsers.add_parser(
        "summary",
        parents=[common],
        help="월별 수입/지출/잔액 및 카테고리 TOP N 요약",
        description="지정한 월의 수입/지출/잔액, 예산 사용률, 카테고리별 지출 TOP N을 출력합니다.",
    )
    p_summary.add_argument("--month", required=True, help="요약 대상 월 (YYYY-MM)")
    p_summary.add_argument(
        "--top",
        type=int,
        default=5,
        help="지출 상위 카테고리 개수 (기본값: 5)",
    )
    p_summary.set_defaults(handler=_cmd_summary)

    # budget
    p_budget = subparsers.add_parser(
        "budget",
        parents=[common],
        help="월별 예산 설정 및 조회",
        description="월별 예산을 설정하거나 등록된 예산을 조회합니다.",
    )
    budget_sub = p_budget.add_subparsers(dest="budget_action", metavar="<action>")

    p_budget_set = budget_sub.add_parser(
        "set",
        parents=[common],
        help="월별 예산 금액 설정",
        description="특정 월(YYYY-MM)의 지출 예산을 저장합니다.",
    )
    p_budget_set.add_argument("--month", required=True, help="대상 월 (YYYY-MM)")
    p_budget_set.add_argument("--amount", required=True, help="예산 금액 (양의 정수)")
    p_budget_set.set_defaults(handler=_cmd_budget_set)

    p_budget_list = budget_sub.add_parser(
        "list",
        parents=[common],
        help="설정된 예산 목록 조회",
    )
    p_budget_list.set_defaults(handler=_cmd_budget_list)

    p_budget_show = budget_sub.add_parser(
        "show",
        parents=[common],
        help="특정 월 예산 조회",
    )
    p_budget_show.add_argument("--month", required=True, help="조회 대상 월 (YYYY-MM)")
    p_budget_show.set_defaults(handler=_cmd_budget_show)

    p_budget.set_defaults(handler=lambda _svc, _args: _print_subparser_help(p_budget), is_help_only=True)

    # category
    p_category = subparsers.add_parser(
        "category",
        parents=[common],
        help="카테고리 추가/목록/삭제 관리",
        description="거래에 사용할 카테고리를 추가, 조회, 삭제합니다.",
    )
    cat_sub = p_category.add_subparsers(dest="category_action", metavar="<action>")

    p_cat_add = cat_sub.add_parser(
        "add",
        parents=[common],
        help="새 카테고리 추가",
    )
    p_cat_add.add_argument("name_pos", nargs="?", help="카테고리명 (생략 시 대화형 입력)")
    p_cat_add.add_argument("--name", dest="name_opt", help="카테고리명")
    p_cat_add.set_defaults(handler=_cmd_category_add)

    p_cat_list = cat_sub.add_parser(
        "list",
        parents=[common],
        help="등록된 카테고리 목록 출력",
    )
    p_cat_list.set_defaults(handler=_cmd_category_list)

    p_cat_remove = cat_sub.add_parser(
        "remove",
        parents=[common],
        help="카테고리 삭제 (사용 중인 경우 --replace-with로 대체)",
    )
    p_cat_remove.add_argument("name_pos", nargs="?", help="삭제할 카테고리명 (생략 시 대화형 입력)")
    p_cat_remove.add_argument("--name", dest="name_opt", help="삭제할 카테고리명")
    p_cat_remove.add_argument(
        "--replace-with",
        dest="replace_with",
        help="기존 내역을 이동할 대체 카테고리명",
    )
    p_cat_remove.set_defaults(handler=_cmd_category_remove)

    p_category.set_defaults(handler=lambda _svc, _args: _print_subparser_help(p_category), is_help_only=True)

    # update (option-based)
    p_update = subparsers.add_parser(
        "update",
        parents=[common],
        help="거래 ID 기준 옵션 기반 수정",
        description="지정한 ID의 거래에서 원하는 필드만 옵션으로 수정합니다.",
    )
    p_update.add_argument("--id", required=True, dest="tx_id", help="수정할 거래 ID")
    p_update.add_argument("--date", help="새 날짜 (YYYY-MM-DD)")
    p_update.add_argument("--type", dest="tx_type", help="새 타입 (income/expense)")
    p_update.add_argument("--category", help="새 카테고리")
    p_update.add_argument("--amount", help="새 금액 (양의 정수)")
    p_update.add_argument("--memo", help="새 메모")
    p_update.add_argument("--tags", help="새 태그 (쉼표 구분)")
    p_update.set_defaults(handler=_cmd_update)

    # delete
    p_delete = subparsers.add_parser(
        "delete",
        parents=[common],
        help="거래 ID 기준 삭제",
        description="지정한 ID의 거래 내역을 원자적으로 삭제합니다.",
    )
    p_delete.add_argument("--id", required=True, dest="tx_id", help="삭제할 거래 ID")
    p_delete.set_defaults(handler=_cmd_delete)

    # import
    p_import = subparsers.add_parser(
        "import",
        parents=[common],
        help="CSV 파일에서 거래 내역 일괄 가져오기",
        description="UTF-8 CSV 파일(date,type,category,amount,memo,tags)을 읽어 거래를 일괄 등록합니다.",
    )
    p_import.add_argument("--from", required=True, dest="csv_path", help="입력 CSV 파일 경로")
    p_import.set_defaults(handler=_cmd_import)

    # export
    p_export = subparsers.add_parser(
        "export",
        parents=[common],
        help="조건에 맞는 거래 내역을 CSV 파일로 내보내기",
        description="--month 또는 --from/--to 조건으로 필터링한 거래를 UTF-8 CSV로 저장합니다.",
    )
    p_export.add_argument("--out", required=True, dest="out_path", help="출력 CSV 파일 경로")
    p_export.add_argument("--month", help="대상 월 (YYYY-MM)")
    p_export.add_argument("--from", dest="date_from", help="시작 날짜 (YYYY-MM-DD)")
    p_export.add_argument("--to", dest="date_to", help="종료 날짜 (YYYY-MM-DD)")
    p_export.set_defaults(handler=_cmd_export)

    # backup (bonus)
    p_backup = subparsers.add_parser(
        "backup",
        parents=[common],
        help="[보너스] 데이터 파일 타임스탬프 백업 생성",
        description="현재 데이터 파일들을 타임스탬프 백업 폴더로 복사합니다.",
    )
    p_backup.add_argument(
        "--out-dir",
        dest="out_dir",
        default=None,
        help="백업을 저장할 상위 폴더 (기본값: <data-dir>/backups)",
    )
    p_backup.set_defaults(handler=_cmd_backup)

    # recurring (bonus)
    p_recurring = subparsers.add_parser(
        "recurring",
        parents=[common],
        help="[보너스] 반복 거래 규칙 관리 및 월별 자동 반영",
        description="월급/월세 같은 반복 내역을 등록하고 특정 월에 일괄 생성합니다.",
    )
    rec_sub = p_recurring.add_subparsers(dest="recurring_action", metavar="<action>")

    p_rec_add = rec_sub.add_parser(
        "add",
        parents=[common],
        help="반복 내역 등록 (옵션 생략 시 대화형 입력)",
    )
    p_rec_add.add_argument("--type", dest="tx_type", help="거래 타입 (income/expense)")
    p_rec_add.add_argument("--day", help="매월 반복 일자 (1~31)")
    p_rec_add.add_argument("--category", help="카테고리")
    p_rec_add.add_argument("--amount", help="금액 (양의 정수)")
    p_rec_add.add_argument("--memo", help="메모")
    p_rec_add.add_argument("--tags", help="태그 (쉼표 구분)")
    p_rec_add.set_defaults(handler=_cmd_recurring_add)

    p_rec_list = rec_sub.add_parser(
        "list",
        parents=[common],
        help="등록된 반복 내역 목록 조회",
    )
    p_rec_list.set_defaults(handler=_cmd_recurring_list)

    p_rec_remove = rec_sub.add_parser(
        "remove",
        parents=[common],
        help="반복 내역 삭제",
    )
    p_rec_remove.add_argument("--id", required=True, dest="rec_id", help="삭제할 반복 내역 ID")
    p_rec_remove.set_defaults(handler=_cmd_recurring_remove)

    p_rec_apply = rec_sub.add_parser(
        "apply",
        parents=[common],
        help="특정 월에 반복 내역 일괄 생성",
    )
    p_rec_apply.add_argument("--month", required=True, help="반영 대상 월 (YYYY-MM)")
    p_rec_apply.set_defaults(handler=_cmd_recurring_apply)

    p_recurring.set_defaults(handler=lambda _svc, _args: _print_subparser_help(p_recurring), is_help_only=True)

    return parser


def _print_subparser_help(subparser: argparse.ArgumentParser) -> int:
    subparser.print_help()
    return 0


def _cmd_add(service: BudgetService, _args: argparse.Namespace) -> int:
    if not service.list_categories():
        raise ConflictError(
            "등록된 카테고리가 없습니다.",
            hint="'python -m budget_app category add' 명령으로 카테고리를 먼저 추가하세요.",
        )

    date_val = _prompt_validated("날짜(YYYY-MM-DD): ", validate_date)
    type_val = _prompt_validated("타입(income/expense): ", validate_transaction_type)
    cat_val = _prompt_validated("카테고리: ", service.ensure_category_registered)
    amount_val = _prompt_validated("금액(양수): ", validate_positive_amount)
    memo_val = _prompt_optional("메모(선택): ")
    tags_raw = _prompt_optional("태그(쉼표로 구분, 없으면 엔터): ")
    tags_val = parse_tags(tags_raw)

    tx = service.add_transaction(
        date=date_val,
        tx_type=type_val,
        category=cat_val,
        amount=amount_val,
        memo=memo_val,
        tags=tags_val,
    )
    print(f"[저장 완료] id={tx.id}")
    return 0


def _cmd_list(service: BudgetService, args: argparse.Namespace) -> int:
    transactions = service.list_transactions(limit=args.limit)
    print(format_transactions_table(transactions))
    return 0


def _cmd_search(service: BudgetService, args: argparse.Namespace) -> int:
    transactions = service.search_transactions(
        date_from=args.date_from,
        date_to=args.date_to,
        category=args.category,
        tx_type=args.tx_type,
        query=args.query,
        tag=args.tag,
        limit=args.limit,
    )
    print(format_transactions_table(transactions))
    return 0


def _cmd_summary(service: BudgetService, args: argparse.Namespace) -> int:
    summary = service.summarize_month(month=args.month, top=args.top)
    print(format_monthly_summary(summary))
    return 0


def _cmd_budget_set(service: BudgetService, args: argparse.Namespace) -> int:
    budget = service.set_budget(month=args.month, amount=args.amount)
    print(f"[저장 완료] {budget.month} 예산 {format_amount(budget.amount)}")
    return 0


def _cmd_budget_list(service: BudgetService, _args: argparse.Namespace) -> int:
    budgets = service.list_budgets()
    print(format_budgets(budgets))
    return 0


def _cmd_budget_show(service: BudgetService, args: argparse.Namespace) -> int:
    budget = service.get_budget(args.month)
    if budget is None:
        print(f"{validate_month(args.month)} 예산이 설정되어 있지 않습니다.")
    else:
        print(f"{budget.month} 예산: {format_amount(budget.amount)}")
    return 0


def _cmd_category_add(service: BudgetService, args: argparse.Namespace) -> int:
    provided_name = args.name_opt if args.name_opt is not None else args.name_pos
    if provided_name is not None:
        category = service.add_category(provided_name)
    else:
        name = _prompt_validated("카테고리명: ", validate_category_name)
        category = service.add_category(name)
    print(f"[저장 완료] category={category.name}")
    return 0


def _cmd_category_list(service: BudgetService, _args: argparse.Namespace) -> int:
    print(format_categories(service.list_categories()))
    return 0


def _cmd_category_remove(service: BudgetService, args: argparse.Namespace) -> int:
    provided_name = args.name_opt if args.name_opt is not None else args.name_pos
    interactive = provided_name is None
    if interactive:
        target_name = _prompt_validated("삭제할 카테고리명: ", validate_category_name)
    else:
        target_name = validate_category_name(provided_name)

    replace_with = args.replace_with
    if replace_with is None and interactive:
        usage = service.get_category_usage_count(target_name)
        if usage > 0:
            print(
                f"카테고리 '{target_name}'은(는) 현재 {usage}건의 내역에서 사용 중입니다."
            )
            try:
                candidate = _prompt_optional("대체할 카테고리명(취소하려면 엔터): ")
            except EOFError:
                candidate = ""
            if candidate:
                replace_with = candidate

    removed_name, migrated = service.remove_category(
        target_name,
        replace_with=replace_with,
    )
    if migrated > 0:
        print(
            f"[삭제 완료] category={removed_name} (기존 {migrated}건을 '{replace_with}'(으)로 이동)"
        )
    else:
        print(f"[삭제 완료] category={removed_name}")
    return 0


def _cmd_update(service: BudgetService, args: argparse.Namespace) -> int:
    tx = service.update_transaction(
        args.tx_id,
        date=args.date,
        tx_type=args.tx_type,
        category=args.category,
        amount=args.amount,
        memo=args.memo,
        tags=args.tags,
    )
    print(f"[수정 완료] id={tx.id}")
    return 0


def _cmd_delete(service: BudgetService, args: argparse.Namespace) -> int:
    deleted = service.delete_transaction(args.tx_id)
    print(f"[삭제 완료] id={deleted.id}")
    return 0


def _cmd_import(service: BudgetService, args: argparse.Namespace) -> int:
    imported, warnings = service.import_csv(args.csv_path)
    for warning in warnings:
        print(warning, file=sys.stderr)
    print(f"[완료] imported={imported}, skipped={len(warnings)}")
    return 0


def _cmd_export(service: BudgetService, args: argparse.Namespace) -> int:
    count = service.export_csv(
        args.out_path,
        month=args.month,
        date_from=args.date_from,
        date_to=args.date_to,
    )
    print(f"[완료] {args.out_path} ({count} records)")
    return 0


def _cmd_backup(service: BudgetService, args: argparse.Namespace) -> int:
    backup_dir = service.create_backup(out_dir=args.out_dir)
    print(f"[백업 완료] {backup_dir}")
    return 0


def _cmd_recurring_add(service: BudgetService, args: argparse.Namespace) -> int:
    if not service.list_categories():
        raise ConflictError(
            "등록된 카테고리가 없습니다.",
            hint="'python -m budget_app category add' 명령으로 카테고리를 먼저 추가하세요.",
        )

    tx_type = (
        validate_transaction_type(args.tx_type)
        if args.tx_type is not None
        else _prompt_validated("타입(income/expense): ", validate_transaction_type)
    )
    day = (
        validate_day_of_month(args.day)
        if args.day is not None
        else _prompt_validated("매월 일자(1~31): ", validate_day_of_month)
    )
    category = (
        service.ensure_category_registered(args.category)
        if args.category is not None
        else _prompt_validated("카테고리: ", service.ensure_category_registered)
    )
    amount = (
        validate_positive_amount(args.amount)
        if args.amount is not None
        else _prompt_validated("금액(양수): ", validate_positive_amount)
    )
    memo = (
        args.memo.strip()
        if args.memo is not None
        else _prompt_optional("메모(선택): ")
    )
    tags_raw = (
        args.tags
        if args.tags is not None
        else _prompt_optional("태그(쉼표로 구분, 없으면 엔터): ")
    )

    rule = service.add_recurring_rule(
        tx_type=tx_type,
        day=day,
        category=category,
        amount=amount,
        memo=memo,
        tags=parse_tags(tags_raw),
    )
    print(f"[저장 완료] id={rule.id}")
    return 0


def _cmd_recurring_list(service: BudgetService, _args: argparse.Namespace) -> int:
    print(format_recurring_rules(service.list_recurring_rules()))
    return 0


def _cmd_recurring_remove(service: BudgetService, args: argparse.Namespace) -> int:
    removed_id = service.remove_recurring_rule(args.rec_id)
    print(f"[삭제 완료] id={removed_id}")
    return 0


def _cmd_recurring_apply(service: BudgetService, args: argparse.Namespace) -> int:
    created, skipped = service.apply_recurring_rules(args.month)
    print(
        f"[완료] {validate_month(args.month)} 반복 내역 반영: "
        f"created={len(created)}, already_applied={skipped}"
    )
    return 0


@handle_cli_errors
def run_cli(argv: Optional[Sequence[str]] = None) -> int:
    """Parse arguments, initialize storage, and execute the selected command."""
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    normalized_argv = normalize_argv(raw_argv)

    try:
        args = parser.parse_args(normalized_argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
        return code

    if not getattr(args, "command", None):
        parser.print_help()
        return 0

    data_dir = Path(args.data_dir)
    storage = StorageManager(data_dir=data_dir)
    service = BudgetService(storage=storage)

    if getattr(args, "is_help_only", False):
        return args.handler(service, args)

    created_files = service.initialize()
    log_path = str(data_dir / "budget_app.log")
    configure_logging(log_file=log_path, verbose=bool(args.verbose))

    try:
        if created_files:
            print(
                f"[초기화] 기본 저장 파일을 생성했습니다 ({data_dir}): {', '.join(created_files)}"
            )

        handler: Callable[[BudgetService, argparse.Namespace], int] = args.handler
        return handler(service, args)
    except _ValidationAbortExit as exc:
        return exc.exit_code
    finally:
        shutdown_logging()
