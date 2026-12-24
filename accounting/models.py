from django.db import models
from decimal import Decimal, ROUND_HALF_UP
from django.core.exceptions import ValidationError
from django.db import models, transaction
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.utils import timezone

def quantize_money(value) -> Decimal:
        dec = Decimal(str(value))
        return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Account(models.Model):
    ACCOUNT_TYPES = [
        ("asset", "Asset"),
        ("liability", "Liability"),
        ("equity", "Equity"),
        ("revenue", "Revenue"),
        ("expense", "Expense"),
    ]
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="accounts",
    )
        
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=30)
    account_type = models.CharField(max_length=20, choices=ACCOUNT_TYPES)
    balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "code"],
                name="unique_account_code_per_owner",
            )
        ]
def __str__(self) -> str:
        return f"{self.code} - {self.name} ({self.balance})"


class JournalEntry(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="journal_entries",
    )
    date = models.DateField()
    reference = models.CharField(max_length=80, blank=True, default="")
    description = models.CharField(max_length=255)
    debit_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="debit_entries"
    )
    credit_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="credit_entries"
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self) -> None:
        if self.debit_account_id and self.credit_account_id:
            if self.debit_account_id == self.credit_account_id:
                raise ValidationError("Debit account and credit account cannot be the same.")
        if self.amount is not None and quantize_money(self.amount) <= Decimal("0.00"):
            raise ValidationError("Amount must be greater than zero.")

    def save(self, *args, **kwargs) -> None:
        self.full_clean()
        amt = quantize_money(self.amount)
        self.amount = amt

        with transaction.atomic():
            is_new = self.pk is None
            old_amount = Decimal("0.00")
            old_debit_id = None
            old_credit_id = None

            if not is_new:
                old = JournalEntry.objects.select_for_update().get(pk=self.pk)
                old_amount = quantize_money(old.amount)
                old_debit_id = old.debit_account_id
                old_credit_id = old.credit_account_id

            account_ids = {self.debit_account_id, self.credit_account_id}
            if old_debit_id:
                account_ids.add(old_debit_id)
            if old_credit_id:
                account_ids.add(old_credit_id)

            accounts = {
                acc.pk: acc
                for acc in Account.objects.select_for_update().filter(pk__in=account_ids)
            }

            if not is_new and old_debit_id and old_credit_id:
                accounts[old_debit_id].balance = quantize_money(
                    accounts[old_debit_id].balance - old_amount
                )
                accounts[old_credit_id].balance = quantize_money(
                    accounts[old_credit_id].balance + old_amount
                )

            accounts[self.debit_account_id].balance = quantize_money(
                accounts[self.debit_account_id].balance + amt
            )
            accounts[self.credit_account_id].balance = quantize_money(
                accounts[self.credit_account_id].balance - amt
            )

            for acc in accounts.values():
                acc.save(update_fields=["balance"])

            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        amt = quantize_money(self.amount)
        with transaction.atomic():
            accounts = {
                acc.pk: acc
                for acc in Account.objects.select_for_update().filter(
                    pk__in=[self.debit_account_id, self.credit_account_id]
                )
            }
            if self.debit_account_id in accounts:
                accounts[self.debit_account_id].balance = quantize_money(
                    accounts[self.debit_account_id].balance - amt
                )
                accounts[self.debit_account_id].save(update_fields=["balance"])
            if self.credit_account_id in accounts:
                accounts[self.credit_account_id].balance = quantize_money(
                    accounts[self.credit_account_id].balance + amt
                )
                accounts[self.credit_account_id].save(update_fields=["balance"])
            return super().delete(*args, **kwargs)

    def __str__(self) -> str:
        return f"Entry #{self.pk}: {self.amount} ({self.date})"
    
class Invoice(models.Model):
    STATUS_CHOICES = [
        ("unpaid", "Unpaid"),
        ("partial", "Partially Paid"),
        ("paid", "Paid"),
    ]
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="invoices",
    )
    invoice_number = models.CharField(max_length=50)

    invoice_number = models.CharField(max_length=50)
    customer_name = models.CharField(max_length=150)
    issue_date = models.DateField()
    subtotal = models.DecimalField(max_digits=14, decimal_places=2)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    paid_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default="unpaid")

    def recalculate_totals(self) -> None:
        sub = quantize_money(self.subtotal)
        rate = Decimal(str(self.tax_rate))
        if sub < Decimal("0.00") or rate < Decimal("0.00"):
            raise ValidationError("Subtotal and tax rate must be non-negative.")
        tax = quantize_money(sub * (rate / Decimal("100.00")))
        total = quantize_money(sub + tax)
        paid = quantize_money(self.paid_amount)
        if paid > total:
            raise ValidationError("Paid amount cannot exceed invoice total.")

        self.subtotal = sub
        self.tax_amount = tax
        self.total_amount = total
        self.paid_amount = paid

        if paid == Decimal("0.00"):
            self.status = "unpaid"
        elif paid < total:
            self.status = "partial"
        else:
            self.status = "paid"

    def save(self, *args, **kwargs) -> None:
        self.recalculate_totals()
        super().save(*args, **kwargs)

    def balance_due(self) -> Decimal:
        return quantize_money(self.total_amount - self.paid_amount)

    def __str__(self) -> str:
        return f"{self.invoice_number} - {self.customer_name} ({self.status})"
class Meta:
        unique_together = ("owner", "invoice_number")


class Payment(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="payments")
    payment_date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    note = models.CharField(max_length=255, blank=True, default="")

    def clean(self) -> None:
        if self.amount is not None and quantize_money(self.amount) <= Decimal("0.00"):
            raise ValidationError("Payment amount must be greater than zero.")

    def save(self, *args, **kwargs) -> None:
        self.full_clean()
        amt = quantize_money(self.amount)
        self.amount = amt
        with transaction.atomic():
            inv = Invoice.objects.select_for_update().get(pk=self.invoice_id)
            new_paid = quantize_money(inv.paid_amount + amt)
            if new_paid > quantize_money(inv.total_amount):
                raise ValidationError("Payment exceeds remaining invoice balance.")
            super().save(*args, **kwargs)
            inv.paid_amount = new_paid
            inv.save()

    def __str__(self) -> str:
        return f"Payment {self.amount} on {self.invoice.invoice_number}"
class WorkspaceSubscription(models.Model):
    PLAN_CHOICES = [
        ("starter", "Starter"),
        ("agency", "Agency"),
    ]
    STATUS_CHOICES = [
        ("trial", "Trial"),
        ("active", "Active"),
        ("suspended", "Suspended"),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="subscriptions",
    )
    organization_name = models.CharField(max_length=150)
    plan = models.CharField(max_length=20, choices=PLAN_CHOICES, default="starter")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="trial")
    monthly_quota = models.PositiveIntegerField(default=100)
    used_this_month = models.PositiveIntegerField(default=0)
    trial_ends_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs) -> None:
        if self.status == "trial" and self.trial_ends_at is None:
            self.trial_ends_at = timezone.now() + timedelta(days=14)
        super().save(*args, **kwargs)

    def is_trial_valid(self) -> bool:
        if self.status == "active":
            return True
        if self.status != "trial":
            return False
        if self.trial_ends_at and timezone.now() > self.trial_ends_at:
            return False
        return True

    def remaining_quota(self) -> int:
        rem = int(self.monthly_quota) - int(self.used_this_month)
        return rem if rem > 0 else 0

    def can_consume(self, units: int = 1) -> bool:
        if not self.is_trial_valid():
            return False
        return self.remaining_quota() >= int(units)

    def __str__(self) -> str:
        return f"{self.organization_name} ({self.plan} - {self.status})"
class AuditLog(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(max_length=80)
    target = models.CharField(max_length=120, blank=True, default="")
    details = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} ({self.target})"