from __future__ import annotations

from core.meta_base import AppMeta

META = AppMeta(
    app_id="claims",
    purpose="Reconcile insurance receipts against claim statements; track caps",
    display_name="Claims",
    bin_name="./bin/claims",
    example_cmd="./bin/claims reconcile --format json",
)
