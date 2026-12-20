Architecture State
Canonical reference for the current provider-based architecture

Provider Abstraction
- Base provider abstraction present; Gmail and Outlook paths implemented where applicable
- Profile-aware credentials via `~/.config/credentials.ini`
- Outlook device-code auth: `outlook auth.device-code` then `outlook auth.poll`
- YAML read/write helpers centralized in `core.yamlio`; optional JSON cache helpers available

Remaining (targeted)
- Migrate any direct `yaml.safe_*` calls to `yamlio` helpers in non-export paths
- Ensure capability gating for features not supported by a provider (e.g., Outlook signatures)
- Consider aligning Outlook rules caching with JSON cache helpers for parity

Planned Domains (not yet built — build workflows exist, source packages do not)
- `src/forms/`: spec-driven AcroForm fill/validate CLI (the `forms` app, 25th); build workflow `workflows/code/forms-domain-build.yaml` (supersedes the earlier pdffill plan)
- `src/claims/`: Sun Life EHC/HSA claim form automation; build workflow `workflows/code/claims-domain-build.yaml`
- `src/receipts/`: receipt parsing and EHC routing; build workflow `workflows/code/receipts-domain-build.yaml`
Note: `src/core/pdf_forms.py` already ships AcroForm helpers (per-field font sizing from caller-supplied `sizes`, `set_text_field`, `fill_text_fields`, `set_checkbox`); `[pdf]` extra in `pyproject.toml` pulls in PyMuPDF and pdfplumber. The `forms` domain builds on top of that foundation (sizes come from a form spec); other planned domains do too.

Completed Migrations
- `personal_core/` → `core/`: all imports use `core.*`; no shims
- CLI rename: `-assistant` suffix dropped; short wrappers (`mail`, `calendar`, etc.) in place; legacy aliases retained
- `bin/` wrappers: config-driven via `bin/_wrappers.yaml`; regenerate with `make bin-wrappers`
- SafeProcessor/BaseProducer/RequestConsumer: all domains migrated (mail, calendars, desk, phone, schedule, wifi, whatsapp, maker); resume uses custom FilterPipeline
- CI/CD: `.github/workflows/ci.yml` on push/PR (qlty + tests + coverage)
- Pipeline migration complete; `PIPELINE_MIGRATION.md` removed
- chat_summarize job type: local Ollama-backed WhatsApp chat summary handler (reference payload, content-free result) registered in `worker.handlers.REGISTRY`; enqueue via `./bin/whatsapp summarize`
- qwen_patch job type: local Ollama-backed code-patch handler registered in `worker.handlers.REGISTRY`; enqueue via `./bin/qwen patch`

Testing
- Keep tests lightweight; add only for new CLI surfaces or helpers touched
