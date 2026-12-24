from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from .models import Account, Invoice, JournalEntry, Payment


class RegisterForm(UserCreationForm):
    organization_name = forms.CharField(
        max_length=150,
        label="اسم الشركة أو المكتب المحاسبي",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    email = forms.EmailField(
        required=False,
        label="البريد الإلكتروني (اختياري)",
        widget=forms.EmailInput(attrs={"class": "form-control"}),
    )

    class Meta:
        model = User
        fields = ["username", "organization_name", "email"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name in ("username", "password", "password2"):
            if field_name in self.fields:
                self.fields[field_name].widget.attrs.update({"class": "form-control"})


class JournalEntryForm(forms.ModelForm):
    class Meta:
        model = JournalEntry
        fields = ["date", "reference", "description", "debit_account", "credit_account", "amount"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "reference": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.TextInput(attrs={"class": "form-control"}),
            "debit_account": forms.Select(attrs={"class": "form-select"}),
            "credit_account": forms.Select(attrs={"class": "form-select"}),
            "amount": forms.NumberInput(attrs={"step": "0.01", "class": "form-control"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            qs = Account.objects.filter(owner=user).order_by("code")
            self.fields["debit_account"].queryset = qs
            self.fields["credit_account"].queryset = qs


class InvoiceForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = ["invoice_number", "customer_name", "issue_date", "subtotal", "tax_rate"]
        widgets = {
            "invoice_number": forms.TextInput(attrs={"class": "form-control"}),
            "customer_name": forms.TextInput(attrs={"class": "form-control"}),
            "issue_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "subtotal": forms.NumberInput(attrs={"step": "0.01", "class": "form-control"}),
            "tax_rate": forms.NumberInput(attrs={"step": "0.01", "class": "form-control"}),
        }


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["invoice", "payment_date", "amount", "note"]
        widgets = {
            "invoice": forms.Select(attrs={"class": "form-select"}),
            "payment_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "amount": forms.NumberInput(attrs={"step": "0.01", "class": "form-control"}),
            "note": forms.TextInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["invoice"].queryset = Invoice.objects.filter(owner=user).order_by("-id")
class QuickAccountForm(forms.ModelForm):
    class Meta:
        model = Account
        fields = ["code", "name", "account_type"]
        labels = {
            "code": "رمز الحساب (Code)",
            "name": "اسم الحساب",
            "account_type": "نوع الحساب",
        }
        widgets = {
            "code": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "مثال: 102 أو 502",
                }
            ),
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "مثال: البنك أو مصاريف تسويق",
                }
            ),
            "account_type": forms.Select(attrs={"class": "form-select"}),
        }            