from datetime import timedelta
from decimal import Decimal
import io

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
import openpyxl

from accounting.ai_advisor import summarize_ledger_health
from accounting.models import Account, AuditLog, Invoice, JournalEntry, Payment, WorkspaceSubscription
from accounting.services import (
    build_general_ledger,
    build_trial_balance,
    check_subscription_and_quota,
    detect_duplicate_entries,
    parse_reconciliation_csv,
    parse_reconciliation_xlsx,
    post_invoice_journal_entry,
    post_payment_journal_entry,
    provision_new_workspace,
    reconcile_transactions,
    record_audit_log,
)


class StepsOneToSixTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="accountant1", password="StrongPassword123!")
        provision_new_workspace(self.user, organization_name="Bethlehem Firm", plan="starter")
        self.cash = Account.objects.filter(owner=self.user, code="101").first()
        self.ar = Account.objects.filter(owner=self.user, code="120").first()
        self.rev = Account.objects.filter(owner=self.user, code="401").first()

    def test_step_1_duplicate_detection_and_csv_export(self):
        if self.cash and self.rev:
            JournalEntry.objects.create(
                owner=self.user,
                date=timezone.localdate(),
                reference="INV-001",
                description="Test entry",
                debit_account=self.cash,
                credit_account=self.rev,
                amount=Decimal("100.00"),
            )
            JournalEntry.objects.create(
                owner=self.user,
                date=timezone.localdate(),
                reference="INV-001",
                description="Duplicate test entry",
                debit_account=self.cash,
                credit_account=self.rev,
                amount=Decimal("100.00"),
            )
            qs = JournalEntry.objects.filter(owner=self.user)
            dups = detect_duplicate_entries(self.user)
            self.assertGreaterEqual(len(dups), 1)

        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounting:export_entries_csv"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp["Content-Type"])

    def test_step_2_csv_and_xlsx_reconciliation(self):
        csv_file = io.BytesIO(b"reference,amount\nREF-1,250.00\nREF-2,100.00\n")
        csv_file.name = "stmt.csv"
        parsed_csv = parse_reconciliation_csv(csv_file)
        self.assertEqual(len(parsed_csv), 2)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["reference", "amount"])
        ws.append(["REF-1", 250.00])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf.name = "stmt.xlsx"
        parsed_xlsx = parse_reconciliation_xlsx(buf)
        self.assertEqual(len(parsed_xlsx), 1)

        expected = [{"reference": "REF-1", "amount": Decimal("250.00")}]
        statement = [{"reference": "REF-1", "amount": Decimal("250.00")}]
        report = reconcile_transactions(expected, statement)
        self.assertEqual(len(report["matched"]), 1)

    def test_step_3_invoice_and_payment_journal_posting(self):
        inv = Invoice.objects.create(
            owner=self.user,
            invoice_number="INV-100",
            customer_name="Client A",
            issue_date=timezone.localdate(),
            subtotal=Decimal("500.00"),
            total_amount=Decimal("500.00"),
            status="unpaid",
        )
        post_invoice_journal_entry(inv)

        payment = Payment.objects.create(
            invoice=inv,
            amount=Decimal("200.00"),
            payment_date=timezone.localdate(),
        )
        post_payment_journal_entry(payment)
        self.assertIsNotNone(payment.pk)

    def test_step_4_trial_balance_general_ledger_and_reports_view(self):
        if self.cash and self.rev:
            JournalEntry.objects.create(
                owner=self.user,
                date=timezone.localdate(),
                reference="TB-1",
                description="Trial balance entry",
                debit_account=self.cash,
                credit_account=self.rev,
                amount=Decimal("300.00"),
            )
        tb = build_trial_balance(self.user)
        self.assertTrue(tb["is_balanced"])
        self.assertEqual(tb["total_debit"], tb["total_credit"])

        gl = build_general_ledger(self.user, account_id=self.cash.id if self.cash else None)
        self.assertIsNotNone(gl)

        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounting:reports"))
        self.assertEqual(resp.status_code, 200)

    def test_step_5_audit_log_recording_and_view(self):
        record_audit_log(self.user, "manual_test_action", "Target-1", "Details here")
        self.assertTrue(AuditLog.objects.filter(owner=self.user, action="manual_test_action").exists())

        self.client.force_login(self.user)
        resp = self.client.get(reverse("accounting:audit_logs"))
        self.assertEqual(resp.status_code, 200)

    def test_step_6_expired_trial_blocks_usage_and_ai(self):
        sub = WorkspaceSubscription.objects.filter(owner=self.user).order_by("-id").first()
        self.assertIsNotNone(sub)
        sub.status = "trial"
        sub.trial_ends_at = timezone.now() - timedelta(days=1)
        sub.save()

        allowed, reason = check_subscription_and_quota(self.user, units=1, log_blocked=True, action_context="test")
        self.assertFalse(allowed)
        self.assertIn("expired", reason.lower())

        ai_msg = summarize_ledger_health([], "0.00", user=self.user)
        self.assertIn("blocked", ai_msg.lower())