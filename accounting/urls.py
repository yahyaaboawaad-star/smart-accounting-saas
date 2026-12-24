from django.contrib.auth import views as auth_views
from django.urls import path
from . import views

app_name = "accounting"

urlpatterns = [
    path("register/", views.register_view, name="register"),
    path("login/", auth_views.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", views.dashboard, name="dashboard"),
    path("invoices/", views.invoices_view, name="invoices"),
    path("reconciliation/", views.reconciliation_view, name="reconciliation"),
    path("subscription/", views.subscription_view, name="subscription"),
    path("export/entries/csv/", views.export_entries_csv, name="export_entries_csv"),
    path("reports/", views.reports_view, name="reports"),
    path("reports/export/xlsx/", views.export_trial_balance_xlsx, name="export_trial_balance_xlsx"),
    path("audit-logs/", views.audit_logs_view, name="audit_logs"),
]
