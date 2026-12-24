from django.contrib import admin
from django.contrib import admin
from .models import Account, JournalEntry


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "account_type", "balance")
    search_fields = ("code", "name")
    list_filter = ("account_type",)


@admin.register(JournalEntry)
class JournalEntryAdmin(admin.ModelAdmin):
    list_display = ("id", "date", "reference", "debit_account", "credit_account", "amount")
    list_filter = ("date",)
    search_fields = ("reference", "description")
