from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Account, Invoice, JournalEntry, Payment, WorkspaceSubscription

User = get_user_model()


class StressAndEdgeCaseTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="stress_user_a", password="StrongPass#2026")
        self.user_b = User.objects.create_user(username="stress_user_b", password="StrongPass#2026")

        self.sub_a = WorkspaceSubscription.objects.create(
            owner=self.user_a,
            organization_name="Stress Org A",
            plan="starter",
            status="trial",
            monthly_quota=100,
            used_this_month=0,
        )
        self.sub_b = WorkspaceSubscription.objects.create(
            owner=self.user_b,
            organization_name="Stress Org B",
            plan="starter",
            status="trial",
            monthly_quota=100,
            used_this_month=0,
        )

        self.acc_cash = Account.objects.create(
            owner=self.user_a, code="101", name="Cash", account_type="asset"
        )
        self.acc_rev = Account.objects.create(
            owner=self.user_a, code="401", name="Revenue", account_type="revenue"
        )

    def test_negative_and_zero_journal_entry_rejected(self):
        self.client.force_login(self.user_a)
        initial_count = JournalEntry.objects.count()
        initial_used = WorkspaceSubscription.objects.get(pk=self.sub_a.pk).used_this_month

        for bad_amount in ["-100.00", "0.00", "-0.01", "abc"]:
            resp = self.client.post(
                reverse("accounting:dashboard"),
                {
                    "form_type": "entry",
                    "date": "2026-11-22",
                    "reference": "BAD-ENTRY",
                    "description": "Invalid entry test",
                    "debit_account": self.acc_cash.pk,
                    "credit_account": self.acc_rev.pk,
                    "amount": bad_amount,
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(JournalEntry.objects.count(), initial_count)

        self.assertEqual(
            WorkspaceSubscription.objects.get(pk=self.sub_a.pk).used_this_month,
            initial_used,
        )

    def test_negative_invoice_or_tax_rejected(self):
        self.client.force_login(self.user_a)
        initial_invoices = Invoice.objects.count()

        for subtotal, tax_rate in [("-200.00", "16.00"), ("100.00", "-10.00")]:
            resp = self.client.post(
                reverse("accounting:invoices"),
                {
                    "form_type": "invoice",
                    "invoice_number": f"INV-BAD-{subtotal}-{tax_rate}",
                    "customer_name": "Bad Client",
                    "issue_date": "2026-11-22",
                    "subtotal": subtotal,
                    "tax_rate": tax_rate,
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(Invoice.objects.count(), initial_invoices)

    def test_overpayment_rejected(self):
        self.client.force_login(self.user_a)
        inv = Invoice.objects.create(
            owner=self.user_a,
            invoice_number="INV-LIMIT-1",
            customer_name="Client Limit",
            issue_date="2026-11-22",
            subtotal=Decimal("100.00"),
            tax_rate=Decimal("0.00"),
        )
        initial_payments = Payment.objects.filter(invoice=inv).count()
        resp = self.client.post(
            reverse("accounting:invoices"),
            {
                "form_type": "payment",
                "invoice": inv.pk,
                "payment_date": "2026-11-22",
                "amount": "250.00",
                "note": "Exceeds total",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Payment.objects.filter(invoice=inv).count(), initial_payments)

    def test_quota_exhaustion_blocks_new_entry(self):
        self.client.force_login(self.user_a)
        self.sub_a.monthly_quota = 1
        self.sub_a.used_this_month = 1
        self.sub_a.save()

        count_before = JournalEntry.objects.count()
        self.client.post(
            reverse("accounting:dashboard"),
            {
                "form_type": "entry",
                "date": "2026-11-22",
                "reference": "QUOTA-STOP",
                "description": "Blocked when quota full",
                "debit_account": self.acc_cash.pk,
                "credit_account": self.acc_rev.pk,
                "amount": "50.00",
            },
        )
        self.assertEqual(JournalEntry.objects.count(), count_before)

    def test_multi_tenant_isolation(self):
        JournalEntry.objects.create(
            owner=self.user_a,
            date="2026-11-22",
            reference="ISOLATED-A-999",
            description="Private entry for Org A",
            debit_account=self.acc_cash,
            credit_account=self.acc_rev,
            amount=Decimal("300.00"),
        )
        self.client.force_login(self.user_b)
        resp = self.client.get(reverse("accounting:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "ISOLATED-A-999")