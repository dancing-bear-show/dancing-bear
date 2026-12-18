from __future__ import annotations

from core.meta_base import AppMeta

META = AppMeta(
    app_id="forms",
    purpose="Inspect, validate and fill AcroForm PDFs from YAML specs",
    display_name="Forms",
    bin_name="./bin/forms",
    example_cmd="./bin/forms preflight spec.yaml --strict",
)
