from __future__ import annotations

from core.meta_base import AppMeta

META = AppMeta(
    app_id="whatsapp",
    purpose="Local WhatsApp ChatStorage search, threads, export, attachments, summarize",
    display_name="WhatsApp",
    example_cmd="./bin/whatsapp search --contains school --limit 20",
)
