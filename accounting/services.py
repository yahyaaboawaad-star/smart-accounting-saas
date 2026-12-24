import csv
import io
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.db import models, transaction
from django.db.models import Count
from django.utils import timezone
from .models import Account, JournalEntry, WorkspaceSubscription,AuditLog,quantize_money
from django.core.exceptions import ValidationError
def detect_duplicate_entries(user=None) -> list[dict]:
    """Find entries sharing the same date and rounded amount per user."""
    qs = JournalEntry.objects.all()
    if user is not None:
        qs = qs.filter(owner=user)

    duplicates = (
        qs.values("date", "amount")
        .annotate(entry_count=Count("id"))
        .filter(entry_count__gt=1)
        .order_by("-date")
    )
    results = []
    for row in duplicates:
        results.append(
            {
                "date": str(row["date"]),
                "amount": str(quantize_money(row["amount"])),
                "count": row["entry_count"],
            }
        )
    return results


def total_ledger_balance_diff(user=None) -> Decimal:
    """Verify sum of account balances across ledger for a user (or all if user is None)."""
    qs = Account.objects.all()
    if user is not None:
        qs = qs.filter(owner=user)

    total = Decimal("0.00")
    for acc in qs:
        total += quantize_money(acc.balance)
    return quantize_money(total)
def reconcile_transactions(expected_items: list[dict], statement_items: list[dict]) -> dict:
    """
    Match expected items (e.g. invoices/entries) against statement items by reference & exact Decimal amount.
    Each item dict: {"reference": str, "amount": Decimal/str/int/float}
    """
    expected_map: dict[str, Decimal] = {}
    for item in expected_items:
        ref = str(item.get("reference", "")).strip()
        amt = quantize_money(item.get("amount", "0.00"))
        if ref:
            expected_map[ref] = quantize_money(expected_map.get(ref, Decimal("0.00")) + amt)

    statement_map: dict[str, Decimal] = {}
    for item in statement_items:
        ref = str(item.get("reference", "")).strip()
        amt = quantize_money(item.get("amount", "0.00"))
        if ref:
            statement_map[ref] = quantize_money(statement_map.get(ref, Decimal("0.00")) + amt)

    all_refs = sorted(set(expected_map.keys()) | set(statement_map.keys()))
    matched = []
    mismatched = []
    total_discrepancy = Decimal("0.00")

    for ref in all_refs:
        exp_val = quantize_money(expected_map.get(ref, Decimal("0.00")))
        stmt_val = quantize_money(statement_map.get(ref, Decimal("0.00")))
        diff = quantize_money(exp_val - stmt_val)
        if diff == Decimal("0.00"):
            matched.append({"reference": ref, "amount": exp_val})
        else:
            mismatched.append(
                {
                    "reference": ref,
                    "expected": exp_val,
                    "statement": stmt_val,
                    "difference": diff,
                }
            )
            total_discrepancy = quantize_money(total_discrepancy + abs(diff))

    return {
        "matched": matched,
        "mismatched": mismatched,
        "total_discrepancy": total_discrepancy,
    }


@transaction.atomic
def provision_new_workspace(
    user,
    organization_name: str = "",
    plan: str = "starter",
) -> WorkspaceSubscription | None:
    """Provision or update a workspace subscription and default accounts safely."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None

    normalized_plan = (plan or "starter").strip().lower()
    if normalized_plan not in ("starter", "agency"):
        normalized_plan = "starter"

    quota_by_plan = {
        "starter": 100,
        "agency": 500,
    }
    target_quota = quota_by_plan[normalized_plan]
    clean_org = (organization_name or f"{user.username} Workspace").strip()[:120]

    with transaction.atomic():
        sub = (
            WorkspaceSubscription.objects.select_for_update()
            .filter(owner=user)
            .order_by("-id")
            .first()
        )
        if sub is None:
            sub = WorkspaceSubscription.objects.create(
                owner=user,
                organization_name=clean_org,
                plan=normalized_plan,
                status="trial",
                monthly_quota=target_quota,
                used_this_month=0,
            )
        else:
            if organization_name and organization_name.strip():
                sub.organization_name = clean_org
            sub.plan = normalized_plan
            if not sub.status:
                sub.status = "trial"
            sub.monthly_quota = target_quota
            sub.save()

        default_accounts = [
            ("101", "Cash", "asset"),
            ("120", "Accounts Receivable", "asset"),
            ("401", "Sales Revenue", "revenue"),
        ]
        for code, name, acc_type in default_accounts:
            exists = Account.objects.filter(owner=user, code=code).exists()
            if not exists:
                Account.objects.create(
                    owner=user,
                    code=code,
                    name=name,
                    account_type=acc_type,
                    balance=Decimal("0.00"),
                )

    return sub
@transaction.atomic
def consume_workspace_quota(user, units: int = 1) -> WorkspaceSubscription:
    if units <= 0:
        raise ValueError("Quota units must be positive.")

    sub = (
        WorkspaceSubscription.objects.select_for_update()
        .filter(owner=user)
        .order_by("-id")
        .first()
    )
    if sub is None:
        raise ValidationError("No active workspace subscription found for this user.")

    if not sub.can_consume(units):
        raise ValidationError(
            "Trial expired or monthly operation quota (100 operations) exceeded."
        )

    sub.used_this_month = int(sub.used_this_month) + int(units)
    sub.save(update_fields=["used_this_month"])
    return sub


def parse_reconciliation_csv(uploaded_file) -> list[dict]:
    """Parse CSV rows into [{'reference': str, 'amount': Decimal}, ...]."""
    if uploaded_file is None:
        return []

    raw_bytes = uploaded_file.read()
    if not raw_bytes:
        return []

    text = raw_bytes.decode("utf-8-sig", errors="replace")
    sample = text[:1024]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(text), dialect)
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return []

    items: list[dict] = []
    first_cells = [c.strip().lower() for c in rows[0]]
    ref_idx = 0
    amt_idx = 1
    start_row = 0

    if "reference" in first_cells and "amount" in first_cells:
        ref_idx = first_cells.index("reference")
        amt_idx = first_cells.index("amount")
        start_row = 1

    for row in rows[start_row:]:
        if len(row) <= max(ref_idx, amt_idx):
            continue
        ref = row[ref_idx].strip()
        raw_amt = row[amt_idx].strip().replace(",", "")
        if not ref or not raw_amt:
            continue
        try:
            amt = quantize_money(Decimal(raw_amt))
        except InvalidOperation:
            continue
        items.append({"reference": ref, "amount": amt})

    return items

def parse_reconciliation_xlsx(uploaded_file) -> list[dict]:
    """Parse .xlsx rows into [{'reference': str, 'amount': Decimal}, ...]."""
    if uploaded_file is None:
        return []

    try:
        import openpyxl
    except ImportError:
        return []

    try:
        if hasattr(uploaded_file, "seek"):
            uploaded_file.seek(0)
        wb = openpyxl.load_workbook(uploaded_file, data_only=True)
        ws = wb.active
    except Exception:
        return []

    rows = []
    for r in ws.iter_rows(values_only=True):
        if r and any(cell is not None and str(cell).strip() != "" for cell in r):
            rows.append(["" if cell is None else str(cell).strip() for cell in r])

    if not rows:
        return []

    items: list[dict] = []
    first_cells = [c.strip().lower() for c in rows[0]]
    ref_idx = 0
    amt_idx = 1
    start_row = 0

    if "reference" in first_cells and "amount" in first_cells:
        ref_idx = first_cells.index("reference")
        amt_idx = first_cells.index("amount")
        start_row = 1

    for row in rows[start_row:]:
        if len(row) <= max(ref_idx, amt_idx):
            continue
        ref = row[ref_idx].strip()
        raw_amt = row[amt_idx].strip().replace(",", "")
        if not ref or not raw_amt:
            continue
        try:
            amt = quantize_money(Decimal(raw_amt))
        except InvalidOperation:
            continue
        items.append({"reference": ref, "amount": amt})

    return items


@transaction.atomic
def post_invoice_journal_entry(invoice) -> JournalEntry | None:
    """Create a linked journal entry for an invoice if not already posted."""
    if invoice is None or invoice.owner_id is None:
        return None

    amount = quantize_money(invoice.total_amount or Decimal("0.00"))
    if amount <= Decimal("0.00"):
        return None

    ref_code = f"INV-{invoice.invoice_number}".strip()
    if JournalEntry.objects.filter(owner_id=invoice.owner_id, reference=ref_code).exists():
        return None

    debit_acc = (
        Account.objects.filter(owner_id=invoice.owner_id, code="120").first()
        or Account.objects.filter(owner_id=invoice.owner_id, account_type="asset").first()
    )
    credit_acc = (
        Account.objects.filter(owner_id=invoice.owner_id, code="401").first()
        or Account.objects.filter(owner_id=invoice.owner_id, account_type="revenue").first()
    )

    if not debit_acc or not credit_acc or debit_acc.pk == credit_acc.pk:
        return None

    entry = JournalEntry(
        owner=invoice.owner,
        date=invoice.issue_date,
        reference=ref_code,
        description=f"Auto invoice entry ({invoice.invoice_number}) - {invoice.customer_name}",
        debit_account=debit_acc,
        credit_account=credit_acc,
        amount=amount,
    )
    entry.save()
    return entry


@transaction.atomic
def post_payment_journal_entry(payment) -> JournalEntry | None:
    """Create a linked journal entry for a payment if not already posted."""
    if payment is None or payment.invoice_id is None:
        return None

    invoice = payment.invoice
    if invoice.owner_id is None:
        return None

    amount = quantize_money(payment.amount or Decimal("0.00"))
    if amount <= Decimal("0.00"):
        return None

    ref_code = f"PAY-{invoice.invoice_number}-{payment.pk or 'NEW'}".strip()
    if JournalEntry.objects.filter(owner_id=invoice.owner_id, reference=ref_code).exists():
        return None

    debit_acc = (
        Account.objects.filter(owner_id=invoice.owner_id, code="101").first()
        or Account.objects.filter(owner_id=invoice.owner_id, account_type="asset").first()
    )
    credit_acc = (
        Account.objects.filter(owner_id=invoice.owner_id, code="120").first()
        or Account.objects.filter(owner_id=invoice.owner_id, account_type="asset").first()
    )

    if not debit_acc or not credit_acc or debit_acc.pk == credit_acc.pk:
        return None

    entry = JournalEntry(
        owner=invoice.owner,
        date=payment.payment_date,
        reference=ref_code,
        description=f"Auto payment entry for {invoice.invoice_number}",
        debit_account=debit_acc,
        credit_account=credit_acc,
        amount=amount,
    )
    entry.save()
    return entry
def build_trial_balance(user) -> dict:
    """Build trial balance rows per account and verify debit == credit totals."""
    accounts = list(Account.objects.filter(owner=user).order_by("code", "id"))
    entries = list(
        JournalEntry.objects.filter(owner=user)
        .select_related("debit_account", "credit_account")
        .order_by("date", "id")
    )

    debit_totals: dict[int, Decimal] = {}
    credit_totals: dict[int, Decimal] = {}
    for acc in accounts:
        debit_totals[acc.id] = Decimal("0.00")
        credit_totals[acc.id] = Decimal("0.00")

    for entry in entries:
        amt = quantize_money(entry.amount or Decimal("0.00"))
        if entry.debit_account_id in debit_totals:
            debit_totals[entry.debit_account_id] = quantize_money(
                debit_totals[entry.debit_account_id] + amt
            )
        if entry.credit_account_id in credit_totals:
            credit_totals[entry.credit_account_id] = quantize_money(
                credit_totals[entry.credit_account_id] + amt
            )

    rows = []
    total_debit = Decimal("0.00")
    total_credit = Decimal("0.00")
    for acc in accounts:
        d_amt = quantize_money(debit_totals.get(acc.id, Decimal("0.00")))
        c_amt = quantize_money(credit_totals.get(acc.id, Decimal("0.00")))
        bal = quantize_money(acc.balance or Decimal("0.00"))
        total_debit = quantize_money(total_debit + d_amt)
        total_credit = quantize_money(total_credit + c_amt)
        rows.append(
            {
                "id": acc.id,
                "code": acc.code,
                "name": acc.name,
                "account_type": acc.account_type,
                "debit_total": d_amt,
                "credit_total": c_amt,
                "balance": bal,
            }
        )

    is_balanced = total_debit == total_credit
    return {
        "rows": rows,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "is_balanced": is_balanced,
    }


def build_general_ledger(user, account_id: int | None = None) -> dict:
    """Build general ledger movement rows for a selected account."""
    accounts = list(Account.objects.filter(owner=user).order_by("code", "id"))
    selected_account = None
    if account_id:
        for acc in accounts:
            if acc.id == account_id:
                selected_account = acc
                break
    if selected_account is None and accounts:
        selected_account = accounts[0]

    ledger_rows = []
    running_balance = Decimal("0.00")

    if selected_account is not None:
        entries = list(
            JournalEntry.objects.filter(owner=user)
            .filter(
                models.Q(debit_account_id=selected_account.id)
                | models.Q(credit_account_id=selected_account.id)
            )
            .select_related("debit_account", "credit_account")
            .order_by("date", "id")
        )
        for entry in entries:
            amt = quantize_money(entry.amount or Decimal("0.00"))
            d_amt = amt if entry.debit_account_id == selected_account.id else Decimal("0.00")
            c_amt = amt if entry.credit_account_id == selected_account.id else Decimal("0.00")
            running_balance = quantize_money(running_balance + (d_amt - c_amt))
            ledger_rows.append(
                {
                    "date": entry.date,
                    "reference": entry.reference,
                    "description": entry.description,
                    "debit": d_amt,
                    "credit": c_amt,
                    "running_balance": running_balance,
                }
            )

    return {
        "accounts": accounts,
        "selected_account": selected_account,
        "ledger_rows": ledger_rows,
        "ending_balance": quantize_money(running_balance),
    }
def record_audit_log(user, action: str, target: str = "", details: str = "") -> None:
    """Safely record an audit log entry without breaking primary workflows."""
    if user is None or not getattr(user, "is_authenticated", False):
        return
    try:
        AuditLog.objects.create(
            owner=user,
            action=str(action or "")[:80],
            target=str(target or "")[:120],
            details=str(details or ""),
        )
    except Exception:
        return
def check_subscription_and_quota(
    user,
    units: int = 1,
    log_blocked: bool = True,
    action_context: str = "",
) -> tuple[bool, str]:
    """Verify active subscription or valid trial and available monthly quota."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False, "Authentication required."

    sub = (
        WorkspaceSubscription.objects.filter(owner=user)
        .order_by("-id")
        .first()
    )
    if sub is None:
        msg = "No workspace subscription found. Please start a trial or subscribe."
        if log_blocked:
            record_audit_log(user, "access_blocked", action_context or "workspace", msg)
        return False, msg

    if sub.status == "suspended":
        msg = "Subscription is suspended."
        if log_blocked:
            record_audit_log(user, "access_blocked", action_context or sub.organization_name, msg)
        return False, msg

    if sub.status != "active" and not sub.is_trial_valid():
        msg = "Trial period expired. Please activate an active paid subscription to continue."
        if log_blocked:
            record_audit_log(user, "trial_expired_blocked", action_context or sub.organization_name, msg)
        return False, msg

    if not sub.can_consume(int(units or 1)):
        msg = f"Monthly quota ({sub.monthly_quota}) exceeded. Upgrade your plan to continue."
        if log_blocked:
            record_audit_log(user, "quota_exceeded_blocked", action_context or sub.organization_name, msg)
        return False, msg

    return True, ""