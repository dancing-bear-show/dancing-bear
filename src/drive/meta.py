from __future__ import annotations

from core.meta_base import AppMeta

META = AppMeta(
    app_id="drive",
    purpose="Upload, organize, and share files on Google Drive (no conversion by default)",
    display_name="Drive",
    example_cmd="./bin/drive upload resume.pdf --folder Resumes --share anyone --dry-run",
)
