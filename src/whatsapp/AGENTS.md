# WhatsApp Assistant Agent Notes

- Scope: helpers for the local macOS WhatsApp database (`ChatStorage.sqlite`): search, threads, export, attachments, summarize. The database is opened read-only; `export` and `attachments --apply` write files (under `output_dir('whatsapp')` or `--extract-to`).
- Entry point: `./bin/whatsapp` (module `whatsapp.__main__`).
- Profiles/tokens are **not** required. The only network call is `summarize`: its worker job posts the transcript to the Ollama host in `$QWEN_OLLAMA_HOST` (local by default, unchecked); `--no-llm` sends nothing.
- Primary workflow: `search` for strings/contacts, optionally restricting by sender or time window.
- `threads` lists chats; `export`, `attachments`, `summarize` take `--chat` and a UTC `--since`/`--until` window. Plan first: `export --dry-run`, `attachments --extract-to DIR` (add `--apply` to copy; json/yaml then print one `{attachments, extraction}` mapping, csv only the extraction rows), `summarize --dry-run`/`--no-llm`.
- `summaries/` and `exports/` under `output_dir('whatsapp')` are never pruned automatically (outside the worker purge scope); remove them by hand.
- LLM helpers: `./bin/llm --app whatsapp agentic --stdout`, `./bin/llm --app whatsapp domain-map --stdout`, `./bin/llm --app whatsapp derive-all --out-dir .llm --include-generated`.
