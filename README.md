# Smart Accounting SaaS (WIP)

Work-in-progress Python/Django accounting backend and automation starter focused on ledger validation, CSV/Excel cleaning, and AI-assisted advisory modules.

## Current Status
- Core repository structure transferred and audited for security (no hardcoded API keys).
- Active development: refining data ingestion, duplicate-entry checks, and reporting endpoints.

## Planned Scope
- CSV/Excel statement normalization and reconciliation helpers
- Django / DRF APIs for invoices, balances, and audit trails
- Optional AI advisor module (requires user-supplied API keys; not production-ready)

## Setup (Local)
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
Notes
Sample/synthetic data only. Do not upload real client financial records without proper access controls and compliance review.
