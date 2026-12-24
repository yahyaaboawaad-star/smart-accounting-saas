from datetime import date
from decimal import Decimal
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from .models import Account, Invoice, JournalEntry, Payment, WorkspaceSubscription
from .services import detect_duplicate_entries, provision_new_workspace, reconcile_transactions
class LedgerTests(TestCase):
    def setUp(self) -> None:
        self.cash = Account.objects.create(
            name="Cash", code="101", account_type="asset"
        )
        self.revenue = Account.objects.create(
            name="Sales", code="401", account_type="revenue"
        )

    def test_entry_updates_balances_and_delete_reverses(self) -> None:
        entry = JournalEntry.objects.create(
            date=date(2026, 11, 21),
            reference="INV-001",
            description="Cash sale",
            debit_account=self.cash,
            credit_account=self.revenue,
            amount=Decimal("250.50"),
        )
        self.cash.refresh_from_db()
        self.revenue.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("250.50"))
        self.assertEqual(self.revenue.balance, Decimal("-250.50"))

        entry.delete()
        self.cash.refresh_from_db()
        self.revenue.refresh_from_db()
        self.assertEqual(self.cash.balance, Decimal("0.00"))
        self.assertEqual(self.revenue.balance, Decimal("0.00"))

    def test_reject_same_account_and_detect_duplicates(self) -> None:
        with self.assertRaises(ValidationError):
            JournalEntry.objects.create(
                date=date(2026, 11, 21),
                description="Invalid same account",
                debit_account=self.cash,
                credit_account=self.cash,
                amount=Decimal("100.00"),
            )

        JournalEntry.objects.create(
            date=date(2026, 11, 21),
            description="Sale A",
            debit_account=self.cash,
            credit_account=self.revenue,
            amount=Decimal("120.00"),
        )
        JournalEntry.objects.create(
            date=date(2026, 11, 21),
            description="Sale B",
            debit_account=self.cash,
            credit_account=self.revenue,
            amount=Decimal("120.00"),
        )
        dups = detect_duplicate_entries()
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["count"], 2)
class InvoiceAndPaymentTests(TestCase):
    def test_invoice_tax_and_partial_to_full_payment(self) -> None:
        inv = Invoice.objects.create(
            invoice_number="INV-100",
            customer_name="Client A",
            issue_date=date(2026, 11, 21),
            subtotal=Decimal("1000.00"),
            tax_rate=Decimal("15.00"),
        )
        self.assertEqual(inv.tax_amount, Decimal("150.00"))
        self.assertEqual(inv.total_amount, Decimal("1150.00"))
        self.assertEqual(inv.status, "unpaid")

        Payment.objects.create(
            invoice=inv,
            payment_date=date(2026, 11, 21),
            amount=Decimal("400.00"),
            note="First installment",
        )
        inv.refresh_from_db()
        self.assertEqual(inv.status, "partial")
        self.assertEqual(inv.balance_due(), Decimal("750.00"))

        Payment.objects.create(
            invoice=inv,
            payment_date=date(2026, 11, 21),
            amount=Decimal("750.00"),
            note="Final payment",
        )
        inv.refresh_from_db()
        self.assertEqual(inv.status, "paid")
        self.assertEqual(inv.balance_due(), Decimal("0.00"))
class ReconciliationTests(TestCase):
    def test_reconcile_matched_and_mismatched_items(self) -> None:
        expected = [
            {"reference": "INV-100", "amount": Decimal("1150.00")},
            {"reference": "INV-101", "amount": Decimal("500.00")},
            {"reference": "INV-102", "amount": Decimal("300.00")},
        ]
        statement = [
            {"reference": "INV-100", "amount": Decimal("1150.00")},
            {"reference": "INV-101", "amount": Decimal("450.00")},
            {"reference": "BANK-FEE-1", "amount": Decimal("25.00")},
        ]
        report = reconcile_transactions(expected, statement)
        self.assertEqual(len(report["matched"]), 1)
        self.assertEqual(len(report["mismatched"]), 3)
        self.assertEqual(report["total_discrepancy"], Decimal("375.00"))
        


class SubscriptionQuotaTests(TestCase):
    def test_trial_quota_limits_abuse(self) -> None:
        sub = WorkspaceSubscription.objects.create(
            organization_name="Agency X",
            plan="agency",
            status="trial",
            monthly_quota=100,
            used_this_month=95,
        )
        self.assertTrue(sub.can_consume(5))
        self.assertFalse(sub.can_consume(6))
        self.assertEqual(sub.remaining_quota(), 5)
        
class MultiPageViewsTests(TestCase):
    def setUp(self) -> None:
        self.user_a = User.objects.create_user(username="user_a", password="StrongPassword123!")
        provision_new_workspace(self.user_a, "Agency A")

        self.user_b = User.objects.create_user(username="user_b", password="StrongPassword123!")
        provision_new_workspace(self.user_b, "Agency B")
        Invoice.objects.create(
            owner=self.user_b,
            invoice_number="INV-B-1",
            customer_name="Client B",
            issue_date="2026-11-21",
            subtotal="100.00",
            tax_rate="15.00",
        )

    def test_all_main_pages_return_200_when_logged_in(self) -> None:
        self.client.force_login(self.user_a)
        for url_name in [
            "accounting:dashboard",
            "accounting:invoices",
            "accounting:reconciliation",
            "accounting:subscription",
        ]:
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)

    def test_user_data_isolation_on_invoices(self) -> None:
        self.client.force_login(self.user_a)
        resp = self.client.get(reverse("accounting:invoices"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "INV-B-1")
    def test_payment_exceeding_due_balance_is_rejected(self) -> None:
        acc_cash = Account.objects.create(
            owner=self.user_a, name="Cash A", code="101", account_type="asset"
        )
        inv = Invoice.objects.create(
            owner=self.user_a,
            invoice_number="INV-A-10",
            customer_name="Client A",
            issue_date=date(2026, 11, 21),
            subtotal=Decimal("200.00"),
            tax_rate=Decimal("0.00"),
        )
        with self.assertRaises(ValidationError):
            Payment.objects.create(
                invoice=inv,
                payment_date=date(2026, 11, 21),
                amount=Decimal("250.00"),
                note="Overpayment attempt",
            )

    def test_register_provisions_14_day_trial_and_default_accounts(self) -> None:
        resp = self.client.post(
            reverse("accounting:register"),
            data={
                "username": "new_agency_user",
                "organization_name": "New Marketing Agency",
                "email": "agency@example.com",
                "password1": "StrongPassword123!",
                "password2": "StrongPassword123!",
            },
        )
        self.assertEqual(resp.status_code, 302)
        created_user = User.objects.get(username="new_agency_user")
        sub = WorkspaceSubscription.objects.get(owner=created_user)
        self.assertEqual(sub.status, "trial")
        self.assertEqual(sub.monthly_quota, 100)
        self.assertEqual(sub.used_this_month, 0)
        self.assertIsNotNone(sub.trial_ends_at)
        self.assertEqual(Account.objects.filter(owner=created_user).count(), 4)

    def test_cross_tenant_payment_post_is_blocked(self) -> None:
        user_b_inv = Invoice.objects.get(owner=self.user_b, invoice_number="INV-B-1")
        self.client.force_login(self.user_a)
        resp = self.client.post(
            reverse("accounting:invoices"),
            data={
                "form_type": "payment",
                "invoice": user_b_inv.pk,
                "payment_date": "2026-11-21",
                "amount": "50.00",
                "note": "Unauthorized cross-tenant payment",
            },
        )
        self.assertEqual(resp.status_code, 200)
        user_b_inv.refresh_from_db()
        self.assertEqual(user_b_inv.paid_amount, Decimal("0.00"))
        self.assertEqual(user_b_inv.status, "unpaid")

    def test_duplicate_detection_is_isolated_per_user(self) -> None:
        acc_cash_b = Account.objects.get(owner=self.user_b, code="101")
        acc_rev_b = Account.objects.get(owner=self.user_b, code="401")
        JournalEntry.objects.create(
            owner=self.user_b,
            date=date(2026, 11, 21),
            reference="B-1",
            description="Dup 1",
            debit_account=acc_cash_b,
            credit_account=acc_rev_b,
            amount=Decimal("300.00"),
        )
        JournalEntry.objects.create(
            owner=self.user_b,
            date=date(2026, 11, 21),
            reference="B-2",
            description="Dup 2",
            debit_account=acc_cash_b,
            credit_account=acc_rev_b,
            amount=Decimal("300.00"),
        )
        self.assertEqual(len(detect_duplicate_entries(user=self.user_b)), 1)
        self.assertEqual(len(detect_duplicate_entries(user=self.user_a)), 0)    
    def test_negative_and_zero_amounts_are_rejected(self) -> None:
        acc_cash = Account.objects.create(
            owner=self.user_a, name="Cash Neg", code="109", account_type="asset"
        )
        acc_rev = Account.objects.create(
            owner=self.user_a, name="Rev Neg", code="409", account_type="revenue"
        )
        for bad_amt in [Decimal("0.00"), Decimal("-50.00")]:
            with self.assertRaises(ValidationError):
                JournalEntry.objects.create(
                    owner=self.user_a,
                    date=date(2026, 11, 21),
                    reference="BAD-AMT",
                    description="Invalid amount",
                    debit_account=acc_cash,
                    credit_account=acc_rev,
                    amount=bad_amt,
                )

    def test_quota_consumption_and_blocking_on_dashboard_post(self) -> None:
        self.client.force_login(self.user_a)
        sub = WorkspaceSubscription.objects.get(owner=self.user_a)
        sub.monthly_quota = 2
        sub.used_this_month = 0
        sub.save(update_fields=["monthly_quota", "used_this_month"])

        cash_acc = Account.objects.get(owner=self.user_a, code="101")
        rev_acc = Account.objects.get(owner=self.user_a, code="401")
        url = reverse("accounting:dashboard")

        # العملية 1: تنجح وتخصم 1
        r1 = self.client.post(
            url,
            data={
                "date": "2026-11-21",
                "reference": "Q-1",
                "description": "Entry 1",
                "debit_account": cash_acc.pk,
                "credit_account": rev_acc.pk,
                "amount": "10.00",
            },
        )
        self.assertEqual(r1.status_code, 302)
        sub.refresh_from_db()
        self.assertEqual(sub.used_this_month, 1)

        # العملية 2: تنجح وتصل إلى الحد (2/2)
        r2 = self.client.post(
            url,
            data={
                "date": "2026-11-21",
                "reference": "Q-2",
                "description": "Entry 2",
                "debit_account": cash_acc.pk,
                "credit_account": rev_acc.pk,
                "amount": "20.00",
            },
        )
        self.assertEqual(r2.status_code, 302)
        sub.refresh_from_db()
        self.assertEqual(sub.used_this_month, 2)

        # العملية 3: يجب أن تُرفض ولا تُخصم ولا يُنشأ قيد ثالث
        r3 = self.client.post(
            url,
            data={
                "date": "2026-11-21",
                "reference": "Q-3-BLOCKED",
                "description": "Entry 3 over quota",
                "debit_account": cash_acc.pk,
                "credit_account": rev_acc.pk,
                "amount": "30.00",
            },
        )
        self.assertEqual(r3.status_code, 200)
        sub.refresh_from_db()
        self.assertEqual(sub.used_this_month, 2)
        self.assertFalse(JournalEntry.objects.filter(owner=self.user_a, reference="Q-3-BLOCKED").exists())

    def test_reconciliation_csv_upload_flow(self) -> None:
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.user_a)
        csv_content = b"reference,amount\nINV-500,250.00\nINV-501,100.00\n"
        csv_file = SimpleUploadedFile("statement.csv", csv_content, content_type="text/csv")

        resp = self.client.post(
            reverse("accounting:reconciliation"),
            data={
                "expected_text": "INV-500: 250.00\nINV-501: 120.00",
                "statement_text": "",
                "statement_csv": csv_file,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Reconciliation Result")
        self.assertContains(resp, "INV-501")    