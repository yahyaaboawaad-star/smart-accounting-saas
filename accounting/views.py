from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from .ai_advisor import summarize_ledger_health
from .forms import InvoiceForm, JournalEntryForm, PaymentForm, RegisterForm
from .models import Invoice, JournalEntry, WorkspaceSubscription,AuditLog,quantize_money
from django.db import transaction
from django.http import HttpResponse
import io
import openpyxl
import csv
import time
from django.http import HttpResponse
from .services import (
    build_general_ledger,
    check_subscription_and_quota,
    build_trial_balance,
    consume_workspace_quota,
    detect_duplicate_entries,
    parse_reconciliation_csv,
    parse_reconciliation_xlsx,
    post_invoice_journal_entry,
    post_payment_journal_entry,
    provision_new_workspace,
    reconcile_transactions,
    total_ledger_balance_diff,
    record_audit_log,
    
)
from .forms import (
    InvoiceForm,
    JournalEntryForm,
    PaymentForm,
    QuickAccountForm,
    RegisterForm,
)

def register_view(request):
    if request.user.is_authenticated:
        return redirect("accounting:dashboard")

    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            user = form.save()
            org_name = form.cleaned_data.get("organization_name", "")
            provision_new_workspace(user, org_name)
            login(request, user)
            messages.success(request, "تم إنشاء حسابك وتفعيل التجربة المجانية لمدة 14 يوماً (100 عملية).")
            return redirect("accounting:dashboard")
    else:
        form = RegisterForm()

    return render(request, "register.html", {"form": form})


@login_required
@login_required
def dashboard(request):
    form = JournalEntryForm(user=request.user)
    account_form = QuickAccountForm()

    if request.method == "POST":
        form_type = request.POST.get("form_type", "entry")

        if form_type == "account":
            account_form = QuickAccountForm(request.POST)
            if account_form.is_valid():
                try:
                    acc = account_form.save(commit=False)
                    acc.owner = request.user
                    acc.save()
                    messages.success(request, "تمت إضافة الحساب الجديد بنجاح.")
                    return redirect("accounting:dashboard")
                except ValidationError as exc:
                    messages.error(request, str(exc))
        else:
            form = JournalEntryForm(request.POST, user=request.user)
            if form.is_valid():
                try:
                    entry = form.save(commit=False)
                    entry.owner = request.user

                    recent_duplicate = JournalEntry.objects.filter(
                        owner=request.user,
                        debit_account=entry.debit_account,
                        credit_account=entry.credit_account,
                        amount=entry.amount,
                        description=entry.description,
                        date=entry.date,
                    ).order_by("-id").first()

                    # منع التكرار المباشر لنفس القيد إذا كان آخر قيد مطابقاً تماماً
                    latest_entry = JournalEntry.objects.filter(owner=request.user).order_by("-id").first()
                    if latest_entry and (
                        latest_entry.debit_account_id == entry.debit_account_id
                        and latest_entry.credit_account_id == entry.credit_account_id
                        and latest_entry.amount == entry.amount
                        and latest_entry.description == entry.description
                        and latest_entry.date == entry.date
                    ):
                        messages.warning(
                            request,
                            "يبدو أن هذا القيد مطابق تماماً لآخر قيد تم حفظه، لذلك تم منع تكراره تلقائياً."
                        )
                        return redirect("accounting:dashboard")

                    consume_workspace_quota(request.user, units=1)
                    entry.save()
                    messages.success(request, "تم حفظ القيد وتحديث دفتر الأستاذ بنجاح.")
                    return redirect("accounting:dashboard")
                except ValidationError as exc:
                    messages.error(request, str(exc))

    entries = (
        JournalEntry.objects.filter(owner=request.user)
        .select_related("debit_account", "credit_account")
        .order_by("-date", "-id")[:20]
    )
    duplicates = detect_duplicate_entries(user=request.user)
    net_diff = str(total_ledger_balance_diff(user=request.user))
    ai_advice = summarize_ledger_health(duplicates, net_diff)
    subscription = (
        WorkspaceSubscription.objects.filter(owner=request.user)
        .order_by("-id")
        .first()
    )

    context = {
        "form": form,
        "account_form": account_form,
        "entries": entries,
        "duplicates": duplicates,
        "ai_advice": ai_advice,
        "subscription": subscription,
    }
    return render(request, "dashboard.html", context)


@login_required
def invoices_view(request):
    invoice_form = InvoiceForm()
    payment_form = PaymentForm(user=request.user)
    
    allowed, reason = check_subscription_and_quota(
    request.user, units=1, log_blocked=True, action_context="invoice_or_payment"
)
    if not allowed:
        messages.error(request, reason)
        return redirect("accounting:invoices")

    if request.method == "POST":
        form_type = request.POST.get("form_type")
        if form_type == "invoice":
            invoice_form = InvoiceForm(request.POST)
            if invoice_form.is_valid():
               try:
                 with transaction.atomic():
                        consume_workspace_quota(request.user, units=1)
                        inv = invoice_form.save(commit=False)
                        inv.owner = request.user
                        inv.save()
                        post_invoice_journal_entry(inv)
                        record_audit_log(
    request.user,
    action="invoice_created",
    target=f"Invoice {inv.invoice_number}",
    details=f"Customer: {inv.customer_name}, Total: {inv.total_amount}",
)
                 messages.success(request, "تم إنشاء الفاتورة وتوليد قيدها المحاسبي بنجاح.")
                 return redirect("accounting:invoices")
               except ValidationError as exc:
                messages.error(request, str(exc))
                messages.error(request, str(exc))
        elif form_type == "payment":
            payment_form = PaymentForm(request.POST, user=request.user)
            if payment_form.is_valid():
                try:
                    payment = payment_form.save(commit=False)
                    if payment.invoice.owner != request.user:
                        messages.error(request, "غير مسموح بتسجيل دفعة على فاتورة لا تخص حسابك.")
                    else:
                            with transaction.atomic():
                                consume_workspace_quota(request.user, units=1)
                                payment.save()
                                post_payment_journal_entry(payment)
                                record_audit_log(
    request.user,
    action="payment_recorded",
    target=f"Invoice {payment.invoice.invoice_number}",
    details=f"Amount: {payment.amount}, Status: {payment.invoice.status}",
)
                            messages.success(request, "تم تسجيل الدفعة وتحديث حالة الفاتورة والقيد المحاسبي.")
                            return redirect("accounting:invoices")
                except ValidationError as exc:
                    messages.error(request, str(exc))
            else:
                messages.error(request, "تعذّر تسجيل الدفعة؛ تأكد من اختيار فاتورة صالحة ضمن حسابك.")

    invoices = Invoice.objects.filter(owner=request.user).order_by("-issue_date", "-id")
    return render(
        request,
        "invoices.html",
        {
            "invoice_form": invoice_form,
            "payment_form": payment_form,
            "invoices": invoices,
        },
    )


def _parse_lines(raw_text: str) -> list[dict]:
    items = []
    for line in (raw_text or "").splitlines():
        cleaned = line.strip()
        if not cleaned or ":" not in cleaned:
            continue
        ref, raw_amt = cleaned.split(":", 1)
        try:
            amt = quantize_money(Decimal(raw_amt.strip()))
        except InvalidOperation:
            continue
        items.append({"reference": ref.strip(), "amount": amt})
    return items


@login_required
def reconciliation_view(request):
    expected_text = ""
    statement_text = ""
    report = None
    allowed, reason = check_subscription_and_quota(
    request.user, units=1, log_blocked=True, action_context="reconciliation"
)
    if not allowed:
       messages.error(request, reason)
       return redirect("accounting:reconciliation")

    if request.method == "POST":
        expected_text = request.POST.get("expected_text", "")
        statement_text = request.POST.get("statement_text", "")
        uploaded_csv = request.FILES.get("statement_csv")

        expected_items = _parse_lines(expected_text)
        statement_items = _parse_lines(statement_text)
        if uploaded_csv is not None:
            file_name = (uploaded_csv.name or "").lower()
            if file_name.endswith(".xlsx"):
                file_items = parse_reconciliation_xlsx(uploaded_csv)
            else:
                file_items = parse_reconciliation_csv(uploaded_csv)
            statement_items.extend(file_items)

        try:
            consume_workspace_quota(request.user, units=1)
            report = reconcile_transactions(expected_items, statement_items)
            record_audit_log(
    request.user,
    action="reconciliation_run",
    target="Reconciliation",
    details=f"Matched: {len(report.get('matched', []))}, Mismatched: {len(report.get('mismatched', []))}",
)
        except ValidationError as exc:
            messages.error(request, str(exc))

    return render(
        request,
        "reconciliation.html",
        {
            "expected_text": expected_text,
            "statement_text": statement_text,
            "report": report,
        },
    )
    
@login_required
def subscription_view(request):
    subscriptions = WorkspaceSubscription.objects.filter(owner=request.user).order_by("-id")
    if request.method == "POST":
        if subscriptions.exists():
            messages.error(
                request,
                "لديك مساحة عمل مسجلة مسبقاً. لتفعيل أو ترقية الاشتراك بعد الفترة التجريبية يرجى التواصل لتفعيل الباقة.",
            )
            return redirect("accounting:subscription")

        org = (request.POST.get("organization_name") or "").strip()
        plan = request.POST.get("plan") or "starter"
        if org:
            WorkspaceSubscription.objects.create(
                owner=request.user,
                organization_name=org,
                plan=plan if plan in ("starter", "agency") else "starter",
                status="trial",
                monthly_quota=100,
                used_this_month=0,
            )
            record_audit_log(
    request.user,
    action="workspace_created",
    target=org,
    details=f"Plan: {plan}",
)
            messages.success(request, "تم إنشاء مساحة العمل وتفعيل الفترة التجريبية (14 يوماً).")
            return redirect("accounting:subscription")
        messages.error(request, "يرجى إدخال اسم جهة صحيح.")

    return render(request, "subscription.html", {"subscriptions": subscriptions})
@login_required
def export_entries_csv(request):
    now = time.time()
    last_export_at = request.session.get("last_ledger_csv_export_at", 0)
    if now - last_export_at < 5:
        messages.warning(request, "تم تصدير ملف CSV للتو. انتظر بضع ثوانٍ قبل التصدير مرة أخرى.")
        return redirect("accounting:dashboard")

    request.session["last_ledger_csv_export_at"] = now

    entries = (
        JournalEntry.objects.filter(owner=request.user)
        .select_related("debit_account", "credit_account")
        .order_by("-date", "-id")
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="journal_entries.csv"'
    # UTF-8 BOM لضمان فتح الحروف العربية بشكل سليم في Excel
    response.write("\ufeff")

    writer = csv.writer(response)
    writer.writerow(["ID", "Date", "Reference", "Description", "Debit Account", "Credit Account", "Amount"])

    for item in entries:
        writer.writerow([
            item.id,
            item.date,
            getattr(item, "reference", ""),
            item.description,
            str(item.debit_account),
            str(item.credit_account),
            str(item.amount),
        ])

    return response


@login_required
def reports_view(request):
    account_id_raw = request.GET.get("account", "").strip()
    selected_account_id = int(account_id_raw) if account_id_raw.isdigit() else None

    trial_balance = build_trial_balance(request.user)
    general_ledger = build_general_ledger(request.user, account_id=selected_account_id)

    context = {
        "trial_balance": trial_balance,
        "general_ledger": general_ledger,
    }
    return render(request, "reports.html", context)


@login_required
def export_trial_balance_xlsx(request):
    try:
        import openpyxl
    except ImportError:
        messages.error(request, "مكتبة openpyxl غير مثبتة لتصدير ملف Excel.")
        return redirect("accounting:reports")

    trial_balance = build_trial_balance(request.user)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Trial Balance"
    ws.append(["Code", "Account Name", "Type", "Debit Total", "Credit Total", "Balance"])

    for r in trial_balance["rows"]:
        ws.append(
            [
                r["code"],
                r["name"],
                r["account_type"],
                float(r["debit_total"]),
                float(r["credit_total"]),
                float(r["balance"]),
            ]
        )

    ws.append(
        [
            "",
            "TOTAL",
            "",
            float(trial_balance["total_debit"]),
            float(trial_balance["total_credit"]),
            "",
        ]
    )

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="trial_balance.xlsx"'
    return response
@login_required
def audit_logs_view(request):
    logs = AuditLog.objects.filter(owner=request.user).order_by("-created_at", "-id")[:200]
    return render(request, "audit_logs.html", {"logs": logs})
@login_required
def audit_logs_view(request):
    logs = AuditLog.objects.filter(owner=request.user).order_by("-created_at", "-id")[:200]
    sub = WorkspaceSubscription.objects.filter(owner=request.user).order_by("-id").first()

    if sub is not None:
        used = int(sub.used_this_month or 0)
        quota = int(sub.monthly_quota or 0)
        remaining = max(quota - quota, quota - used)
        trial_valid = sub.is_trial_valid()
        subscription_stats = {
            "has_subscription": True,
            "organization_name": sub.organization_name,
            "plan": sub.plan,
            "status": sub.status,
            "used_this_month": used,
            "monthly_quota": quota,
            "remaining_quota": remaining,
            "trial_valid": trial_valid,
            "trial_ends_at": sub.trial_ends_at,
        }
    else:
        subscription_stats = {
            "has_subscription": False,
            "organization_name": None,
            "plan": None,
            "status": "none",
            "used_this_month": 0,
            "monthly_quota": 0,
            "remaining_quota": 0,
            "trial_valid": False,
            "trial_ends_at": None,
        }

    return render(
        request,
        "audit_logs.html",
        {
            "logs": logs,
            "subscription_stats": subscription_stats,
        },
    )