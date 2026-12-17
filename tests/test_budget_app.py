"""Unit and CLI integration tests for budget_app."""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

from budget_app.cli import normalize_argv, run_cli
from budget_app.decorators import handle_cli_errors, validate_args, validate_date_range
from budget_app.exceptions import ConflictError, NotFoundError, StorageError, ValidationError
from budget_app.formatter import display_width, format_transactions_table
from budget_app.models import validate_date, validate_positive_amount
from budget_app.service import BudgetService, filter_transactions
from budget_app.storage import StorageManager, iter_jsonl

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_subprocess(args: list[str], stdin_text: str = "") -> subprocess.CompletedProcess[str]:
    """Execute `python -m budget_app ...` in a clean subprocess with UTF-8 pipes."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "budget_app", *args],
        cwd=str(PROJECT_ROOT),
        input=stdin_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        check=False,
    )


class StreamingAndStorageTests(unittest.TestCase):
    """Verify generator streaming, multi-file initialization, and corruption handling."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.storage = StorageManager(self.data_dir)
        self.service = BudgetService(self.storage)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_initializes_multiple_storage_files_and_default_categories(self) -> None:
        created = self.service.initialize()
        self.assertEqual(
            set(created),
            {"transactions.jsonl", "categories.jsonl", "budgets.jsonl", "recurring.jsonl"},
        )
        self.assertTrue((self.data_dir / "transactions.jsonl").is_file())
        self.assertTrue((self.data_dir / "categories.jsonl").is_file())
        self.assertTrue((self.data_dir / "budgets.jsonl").is_file())
        self.assertTrue((self.data_dir / "recurring.jsonl").is_file())
        cats = self.service.list_categories()
        self.assertIn("food", cats)
        self.assertIn("transport", cats)
        self.assertIn("rent", cats)

        # Second init creates nothing new
        self.assertEqual(self.service.initialize(), [])

    def test_generators_stream_lazily_using_yield(self) -> None:
        self.service.initialize()
        self.service.add_transaction(
            date="2024-01-10",
            tx_type="expense",
            category="food",
            amount=10000,
            memo="lunch",
            tags=["meal"],
        )
        raw_gen = iter_jsonl(self.storage.transactions_path)
        self.assertIsInstance(raw_gen, types.GeneratorType)

        tx_gen = self.storage.transactions.iter_all()
        self.assertIsInstance(tx_gen, types.GeneratorType)

        filtered_gen = filter_transactions(tx_gen, tx_type="expense")
        self.assertIsInstance(filtered_gen, types.GeneratorType)
        items = list(filtered_gen)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].memo, "lunch")

    def test_corrupt_jsonl_raises_storage_error_with_hint(self) -> None:
        self.service.initialize()
        self.storage.transactions_path.write_text("{broken json\n", encoding="utf-8")
        with self.assertRaises(StorageError) as ctx:
            self.service.list_transactions()
        self.assertIn("transactions.jsonl:1", ctx.exception.message)
        self.assertIsNotNone(ctx.exception.hint)

    def test_empty_categories_blocks_add(self) -> None:
        self.service.initialize()
        self.storage.categories_path.write_text("", encoding="utf-8")
        with self.assertRaises(ConflictError):
            self.service.add_transaction(
                date="2024-01-10",
                tx_type="expense",
                category="food",
                amount=5000,
            )


class ServiceFeatureTests(unittest.TestCase):
    """Test CRUD, search, summary, budget, category migration, CSV I/O, and bonus features."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.storage = StorageManager(self.data_dir)
        self.service = BudgetService(self.storage)
        self.service.initialize()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_add_list_newest_first_update_and_delete(self) -> None:
        t1 = self.service.add_transaction(
            date="2024-01-10", tx_type="expense", category="transport", amount=20000
        )
        t2 = self.service.add_transaction(
            date="2024-01-15", tx_type="expense", category="food", amount=15000, memo="점심", tags="meal,lunch"
        )
        t3 = self.service.add_transaction(
            date="2024-01-14", tx_type="income", category="salary", amount=3000000
        )
        t4 = self.service.add_transaction(
            date="2024-01-15", tx_type="expense", category="food", amount=5000, memo="커피"
        )

        top2 = self.service.list_transactions(limit=2)
        self.assertEqual([t.id for t in top2], [t4.id, t2.id])

        all_tx = self.service.list_transactions(limit=10)
        self.assertEqual([t.id for t in all_tx], [t4.id, t2.id, t3.id, t1.id])

        # Update partial fields and clear tags with empty string
        updated = self.service.update_transaction(
            t2.id,
            amount=18000,
            memo="점심 회식",
            tags="",
        )
        self.assertEqual(updated.amount, 18000)
        self.assertEqual(updated.memo, "점심 회식")
        self.assertEqual(updated.tags, [])
        self.assertEqual(updated.date, "2024-01-15")

        # Non-existent ID errors
        with self.assertRaises(NotFoundError):
            self.service.update_transaction("TX-999999", amount=1000)
        with self.assertRaises(NotFoundError):
            self.service.delete_transaction("TX-999999")

        # Delete
        deleted = self.service.delete_transaction(t1.id)
        self.assertEqual(deleted.id, t1.id)
        remaining_ids = [t.id for t in self.service.list_transactions(limit=10)]
        self.assertEqual(remaining_ids, [t4.id, t2.id, t3.id])

    def test_search_filters_and_date_validation(self) -> None:
        self.service.add_transaction(
            date="2024-01-05", tx_type="expense", category="food", amount=12000, memo="Kimchi Lunch", tags=["meal", "korean"]
        )
        self.service.add_transaction(
            date="2024-01-20", tx_type="expense", category="food", amount=8000, memo="Afternoon Coffee", tags=["cafe"]
        )
        self.service.add_transaction(
            date="2024-02-01", tx_type="income", category="salary", amount=3000000, memo="Monthly pay", tags=["work"]
        )

        res = self.service.search_transactions(
            date_from="2024-01-01",
            date_to="2024-01-31",
            category="food",
            tx_type="expense",
            query="lunch",
            tag="meal",
        )
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].amount, 12000)

        with self.assertRaises(ValidationError):
            self.service.search_transactions(date_from="2024-02-01", date_to="2024-01-01")

    def test_summary_and_budget_overrun_warning(self) -> None:
        self.service.add_transaction(date="2024-01-02", tx_type="income", category="salary", amount=3000000)
        self.service.add_transaction(date="2024-01-05", tx_type="expense", category="rent", amount=400000)
        self.service.add_transaction(date="2024-01-10", tx_type="expense", category="food", amount=120000)
        self.service.add_transaction(date="2024-01-12", tx_type="expense", category="transport", amount=50000)
        self.service.set_budget("2024-01", 500000)

        summary = self.service.summarize_month("2024-01", top=2)
        self.assertEqual(summary.total_income, 3000000)
        self.assertEqual(summary.total_expense, 570000)
        self.assertEqual(summary.balance, 2430000)
        self.assertEqual(summary.top_categories, [("rent", 400000), ("food", 120000)])
        self.assertEqual(summary.budget_amount, 500000)
        self.assertAlmostEqual(summary.budget_usage_pct or 0.0, 114.0, places=1)
        self.assertTrue(summary.is_over_budget)
        self.assertEqual(summary.over_amount, 70000)

        empty_summary = self.service.summarize_month("2025-12", top=3)
        self.assertEqual(empty_summary.record_count, 0)

    def test_category_add_remove_conflict_and_replace_migration(self) -> None:
        self.service.add_category("coffee")
        with self.assertRaises(ConflictError):
            self.service.add_category("coffee")

        tx = self.service.add_transaction(
            date="2024-01-15", tx_type="expense", category="coffee", amount=4500
        )

        # Removal blocked while in use
        with self.assertRaises(ConflictError):
            self.service.remove_category("coffee")

        # Removal succeeds with replacement migration
        removed, migrated = self.service.remove_category("coffee", replace_with="food")
        self.assertEqual(removed, "coffee")
        self.assertEqual(migrated, 1)
        self.assertNotIn("coffee", self.service.list_categories())

        updated_tx = self.storage.transactions.find_by_id(tx.id)
        self.assertIsNotNone(updated_tx)
        assert updated_tx is not None
        self.assertEqual(updated_tx.category, "food")

    def test_csv_import_and_export_roundtrip_and_skip_invalid(self) -> None:
        csv_in = Path(self.tmp.name) / "import.csv"
        csv_in.write_text(
            "\ufeff"  # UTF-8 BOM
            "date,type,category,amount,memo,tags\n"
            "2024-01-10,expense,food,15000,점심,\"meal,lunch\"\n"
            "2024-01-11,income,salary,3000000,월급,work\n"
            "2024-13-40,expense,food,5000,잘못된날짜,\n"
            "2024-01-12,expense,unknown_cat,5000,없는카테고리,\n"
            "2024-01-13,expense,food,-100,음수금액,\n",
            encoding="utf-8",
        )
        imported, warnings = self.service.import_csv(csv_in)
        self.assertEqual(imported, 2)
        self.assertEqual(len(warnings), 3)

        # Export requires condition
        csv_out = Path(self.tmp.name) / "export.csv"
        with self.assertRaises(ValidationError):
            self.service.export_csv(csv_out)

        count = self.service.export_csv(csv_out, month="2024-01")
        self.assertEqual(count, 2)
        with csv_out.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 2)
        self.assertEqual(list(rows[0].keys()), ["date", "type", "category", "amount", "memo", "tags"])
        self.assertEqual(rows[0]["tags"], "meal,lunch")

    def test_backup_and_recurring_bonus_features(self) -> None:
        self.service.add_transaction(date="2024-01-10", tx_type="expense", category="food", amount=9000)
        backup_dir = self.service.create_backup()
        self.assertTrue((backup_dir / "transactions.jsonl").is_file())
        self.assertTrue((backup_dir / "categories.jsonl").is_file())
        self.assertTrue((backup_dir / "budgets.jsonl").is_file())

        self.service.add_recurring_rule(
            tx_type="expense",
            day=31,
            category="rent",
            amount=500000,
            memo="월세",
            tags=["fixed"],
        )
        # Leap-year February clamps day 31 -> 2024-02-29
        created, skipped = self.service.apply_recurring_rules("2024-02")
        self.assertEqual(len(created), 1)
        self.assertEqual(skipped, 0)
        self.assertEqual(created[0].date, "2024-02-29")

        # Re-applying the same month skips already applied rule
        created2, skipped2 = self.service.apply_recurring_rules("2024-02")
        self.assertEqual(len(created2), 0)
        self.assertEqual(skipped2, 1)

    def test_import_rejects_missing_file_or_missing_columns(self) -> None:
        with self.assertRaises(NotFoundError):
            self.service.import_csv(Path(self.tmp.name) / "nonexistent.csv")

        bad_csv = Path(self.tmp.name) / "bad_header.csv"
        bad_csv.write_text("date,type,amount\n2024-01-01,expense,1000\n", encoding="utf-8")
        with self.assertRaises(ValidationError):
            self.service.import_csv(bad_csv)

    def test_export_supports_from_to_date_range_and_rejects_mixed_filters(self) -> None:
        self.service.add_transaction(date="2024-01-05", tx_type="expense", category="food", amount=5000)
        self.service.add_transaction(date="2024-01-20", tx_type="expense", category="food", amount=8000)
        self.service.add_transaction(date="2024-02-01", tx_type="expense", category="food", amount=9000)

        out_csv = Path(self.tmp.name) / "range.csv"
        with self.assertRaises(ValidationError):
            self.service.export_csv(out_csv, month="2024-01", date_from="2024-01-01")

        count = self.service.export_csv(out_csv, date_from="2024-01-01", date_to="2024-01-31")
        self.assertEqual(count, 2)

    def test_streaming_works_across_thousands_of_records(self) -> None:
        from budget_app.models import Transaction

        bulk = [
            Transaction(
                id=f"TX-{idx:06d}",
                type="expense" if idx % 2 else "income",
                date=f"2024-01-{(idx % 28) + 1:02d}",
                amount=1000 + idx,
                category="food" if idx % 2 else "salary",
                memo=f"item-{idx}",
            )
            for idx in range(1, 2001)
        ]
        self.storage.transactions.append_batch_atomic(bulk)

        top3 = self.service.list_transactions(limit=3)
        self.assertEqual(len(top3), 3)
        self.assertEqual(top3[0].date, "2024-01-28")

        summary = self.service.summarize_month("2024-01", top=2)
        self.assertEqual(summary.record_count, 2000)


class CliAndDecoratorTests(unittest.TestCase):
    """Test CLI option normalization, -help, interactive prompts, exit codes, and formatting."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "cli_data"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_normalize_argv_supports_single_and_double_dashes(self) -> None:
        self.assertEqual(normalize_argv(["list", "-limit", "3"]), ["list", "--limit", "3"])
        self.assertEqual(
            normalize_argv(["search", "-from=2024-01-01", "-to", "2024-01-31", "-q", "밥"]),
            ["search", "--from=2024-01-01", "--to", "2024-01-31", "--q", "밥"],
        )
        self.assertEqual(normalize_argv(["budget", "set", "-amount", "-500"]), ["budget", "set", "--amount", "-500"])
        self.assertEqual(normalize_argv(["add", "-help"]), ["add", "--help"])

    def test_help_flag_works_on_root_and_every_command(self) -> None:
        commands = [
            ["-help"],
            ["--help"],
            ["add", "-help"],
            ["list", "-help"],
            ["search", "-help"],
            ["summary", "-help"],
            ["budget", "-help"],
            ["budget", "set", "-help"],
            ["category", "-help"],
            ["category", "add", "-help"],
            ["update", "-help"],
            ["delete", "-help"],
            ["import", "-help"],
            ["export", "-help"],
            ["backup", "-help"],
            ["recurring", "-help"],
        ]
        for cmd in commands:
            buf = io.StringIO()
            old_stdout = sys.stdout
            try:
                sys.stdout = buf
                code = run_cli(cmd)
            finally:
                sys.stdout = old_stdout
            self.assertEqual(code, 0, msg=f"Failed help for {cmd}")
            self.assertIn("usage:", buf.getvalue().lower(), msg=f"No usage in {cmd}")

    def test_subprocess_e2e_workflow_and_no_tracebacks(self) -> None:
        dd = str(self.data_dir)

        # 1. Invalid date on interactive add -> non-zero, no Traceback, [오류] + [힌트]
        bad_add = run_subprocess(["-data-dir", dd, "add"], stdin_text="2024-13-40\n")
        self.assertNotEqual(bad_add.returncode, 0)
        self.assertIn("[오류]", bad_add.stderr)
        self.assertIn("[힌트]", bad_add.stderr)
        self.assertNotIn("Traceback", bad_add.stderr)
        self.assertNotIn("Traceback", bad_add.stdout)

        # 2. Interactive add with retry after invalid date
        good_add = run_subprocess(
            ["add", "--data-dir", dd],
            stdin_text="2024-13-40\n2024-01-15\nexpense\nfood\n15000\n점심\nmeal\n",
        )
        self.assertEqual(good_add.returncode, 0, msg=good_add.stderr)
        self.assertIn("[저장 완료] id=TX-000001", good_add.stdout)

        # 3. Interactive category add & list
        cat_add = run_subprocess(["category", "add", "-data-dir", dd], stdin_text="snack\n")
        self.assertEqual(cat_add.returncode, 0, msg=cat_add.stderr)
        self.assertIn("[저장 완료] category=snack", cat_add.stdout)

        cat_list = run_subprocess(["category", "list", "-data-dir", dd])
        self.assertEqual(cat_list.returncode, 0)
        self.assertIn("- snack", cat_list.stdout)

        # 4. Budget set & summary (both -month/-top and --month/--top)
        b_set = run_subprocess(
            ["budget", "set", "-month", "2024-01", "-amount", "10000", "-data-dir", dd]
        )
        self.assertEqual(b_set.returncode, 0, msg=b_set.stderr)
        self.assertIn("[저장 완료] 2024-01 예산 10,000원", b_set.stdout)

        summary = run_subprocess(
            ["summary", "-month", "2024-01", "-top", "3", "-data-dir", dd]
        )
        self.assertEqual(summary.returncode, 0, msg=summary.stderr)
        self.assertIn("총 지출: 15,000원", summary.stdout)
        self.assertIn("사용률 150.0%", summary.stdout)
        self.assertIn("[경고]", summary.stdout)
        self.assertIn("1) food 15,000원", summary.stdout)

        # 5. Summary on empty month prints 데이터 없음
        empty_sum = run_subprocess(["summary", "--month", "2024-12", "--data-dir", dd])
        self.assertEqual(empty_sum.returncode, 0)
        self.assertIn("데이터 없음", empty_sum.stdout)

        # 6. List, search, update, delete
        listed = run_subprocess(["list", "-limit", "3", "-data-dir", dd])
        self.assertEqual(listed.returncode, 0)
        self.assertIn("TX-000001", listed.stdout)

        updated = run_subprocess(
            ["update", "-id", "TX-000001", "-amount", "12000", "-memo", "김밥", "-data-dir", dd]
        )
        self.assertEqual(updated.returncode, 0, msg=updated.stderr)
        self.assertIn("[수정 완료] id=TX-000001", updated.stdout)

        searched = run_subprocess(["search", "-q", "김밥", "-tag", "meal", "-data-dir", dd])
        self.assertEqual(searched.returncode, 0)
        self.assertIn("12,000원", searched.stdout)

        # Missing delete ID fails cleanly without traceback
        bad_del = run_subprocess(["delete", "--id", "TX-999999", "--data-dir", dd])
        self.assertNotEqual(bad_del.returncode, 0)
        self.assertIn("없는 데이터", bad_del.stderr)
        self.assertNotIn("Traceback", bad_del.stderr)

        # 7. Export & import
        export_csv = Path(self.tmp.name) / "out.csv"
        exp = run_subprocess(
            ["export", "--out", str(export_csv), "-month", "2024-01", "-data-dir", dd]
        )
        self.assertEqual(exp.returncode, 0, msg=exp.stderr)
        self.assertIn("(1 records)", exp.stdout)

        imp = run_subprocess(["import", "-from", str(export_csv), "-data-dir", dd])
        self.assertEqual(imp.returncode, 0, msg=imp.stderr)
        self.assertIn("imported=1, skipped=0", imp.stdout)

        # 8. Delete existing transaction
        good_del = run_subprocess(["delete", "-id", "TX-000001", "-data-dir", dd])
        self.assertEqual(good_del.returncode, 0)
        self.assertIn("[삭제 완료] id=TX-000001", good_del.stdout)

        # 9. Verify category remove blocked while in use (TX-000002 came from import) & works with --replace-with
        blocked_rem = run_subprocess(["category", "remove", "food", "-data-dir", dd])
        self.assertNotEqual(blocked_rem.returncode, 0)
        self.assertIn("사용 중", blocked_rem.stderr)

        migrated_rem = run_subprocess(
            ["category", "remove", "food", "-replace-with", "snack", "-data-dir", dd]
        )
        self.assertEqual(migrated_rem.returncode, 0, msg=migrated_rem.stderr)
        self.assertIn("snack", migrated_rem.stdout)

        # 10. Verify bonus CLI commands: backup and recurring
        backup_res = run_subprocess(["backup", "-data-dir", dd])
        self.assertEqual(backup_res.returncode, 0, msg=backup_res.stderr)
        self.assertIn("[백업 완료]", backup_res.stdout)

        rec_add = run_subprocess(
            [
                "recurring",
                "add",
                "-type",
                "expense",
                "-day",
                "25",
                "-category",
                "rent",
                "-amount",
                "500000",
                "-memo",
                "월세",
                "-tags",
                "fixed",
                "-data-dir",
                dd,
            ]
        )
        self.assertEqual(rec_add.returncode, 0, msg=rec_add.stderr)
        self.assertIn("[저장 완료] id=REC-000001", rec_add.stdout)

        rec_apply = run_subprocess(["recurring", "apply", "-month", "2024-03", "-data-dir", dd])
        self.assertEqual(rec_apply.returncode, 0, msg=rec_apply.stderr)
        self.assertIn("created=1", rec_apply.stdout)

        rec_list = run_subprocess(["recurring", "list", "-data-dir", dd])
        self.assertEqual(rec_list.returncode, 0)
        self.assertIn("REC-000001", rec_list.stdout)

        rec_rm = run_subprocess(["recurring", "remove", "-id", "REC-000001", "-data-dir", dd])
        self.assertEqual(rec_rm.returncode, 0)
        self.assertIn("[삭제 완료] id=REC-000001", rec_rm.stdout)

        # 11. Verify execution log and timing decorators wrote to budget_app.log
        log_text = (self.data_dir / "budget_app.log").read_text(encoding="utf-8")
        self.assertIn("START", log_text)
        self.assertIn("TIMING", log_text)
        self.assertIn("SUCCESS", log_text)

    def test_decorator_hides_unexpected_exception_traceback(self) -> None:
        @handle_cli_errors
        def broken() -> int:
            raise RuntimeError("boom")

        err_buf = io.StringIO()
        old_stderr = sys.stderr
        try:
            sys.stderr = err_buf
            code = broken()
        finally:
            sys.stderr = old_stderr
        self.assertEqual(code, 1)
        self.assertIn("[오류]", err_buf.getvalue())
        self.assertNotIn("Traceback", err_buf.getvalue())

    def test_validation_decorators_normalize_and_guard_inputs(self) -> None:
        @validate_args(
            date_from=validate_date,
            date_to=validate_date,
            amount=validate_positive_amount,
        )
        @validate_date_range("date_from", "date_to")
        def sample_op(
            date_from: str | None = None,
            date_to: str | None = None,
            amount: int | None = None,
        ) -> tuple[str | None, str | None, int | None]:
            return (date_from, date_to, amount)

        self.assertEqual(sample_op.__name__, "sample_op")
        self.assertEqual(
            sample_op(date_from=" 2024-01-01 ", date_to=" 2024-01-31 ", amount="15,000"),
            ("2024-01-01", "2024-01-31", 15000),
        )
        self.assertEqual(sample_op(), (None, None, None))
        with self.assertRaises(ValidationError):
            sample_op(date_from="2024-02-01", date_to="2024-01-01")
        with self.assertRaises(ValidationError):
            sample_op(amount="0")

    def test_unicode_table_alignment_handles_korean_width(self) -> None:
        self.assertEqual(display_width("점심"), 4)
        self.assertEqual(display_width("food"), 4)
        storage = StorageManager(self.data_dir)
        svc = BudgetService(storage)
        svc.initialize()
        tx1 = svc.add_transaction(
            date="2024-01-15", tx_type="expense", category="food", amount=15000, memo="점심", tags=["meal"]
        )
        tx2 = svc.add_transaction(
            date="2024-01-14", tx_type="income", category="salary", amount=3000000, memo="abc", tags=[]
        )
        table = format_transactions_table([tx1, tx2])
        lines = table.splitlines()
        self.assertEqual(len(lines), 4)
        # All lines share identical visual display width
        widths = {display_width(line) for line in lines}
        self.assertEqual(len(widths), 1)


if __name__ == "__main__":
    unittest.main()
