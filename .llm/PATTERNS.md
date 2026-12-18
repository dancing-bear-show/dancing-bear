LLM Agent Code Patterns
Copy-paste templates aligned to current architecture

Project Goal (Reminder)
- Unified CLIs to manage Gmail/Outlook labels, filters, signatures, rules.
- One human‑editable YAML source of truth with safe plan→apply flows.
- Persisted, profile‑based credentials for repeatable operations.

Use Existing Commands First
```
# Prefer wrappers over python -m
./bin/mail --help
./bin/calendar --help

# Token-efficient schemas (hand-authored capsule)
./bin/mail --agentic --agentic-format yaml --agentic-compact
./bin/llm agentic --stdout

# Auto-derived schema from live parser (json = machine-readable, never drifts from --help)
./bin/mail --agentic --agentic-format json
./bin/mail --agentic --agentic-format json --agentic-compact
./bin/mail --agentic --agentic-format json --agentic-domain labels
# Works for all 25 apps. `./bin/llm inventory --stdout` prints the exact
# invocation for each, since ./bin/<app> is wrong for three:
#   apple-music -> ./bin/apple-music-assistant
#   qlty        -> ./bin/qlty-assistant
#   resume      -> ./bin/assistant resume
```

Agentic Shortcuts (LLM CLI)
```
# Compact agentic capsule to stdout
./bin/llm agentic --stdout

# Generate domain map (CLI tree + flows)
./bin/llm domain-map --stdout

# Ensure core .llm files exist (and generate AGENTIC schemas)
./bin/llm derive-all --out-dir .llm --include-generated

# Familiarization capsules
./bin/llm familiar --stdout
./bin/llm familiar --verbose

# Flows (curated workflows)
./bin/llm flows --list
./bin/llm flows --id gmail_filters_plan_apply_verify --format md
./bin/llm flows --tags mail,gmail

# Staleness/Dependencies for prioritization
./bin/llm stale --with-status --limit 10
./bin/llm deps --by combined --order desc --limit 10
./bin/llm check --fail-on-stale
```

Familiarization: Reading Order
```
1) .llm/CONTEXT.md, README.md  (domain map: `./bin/llm domain-map --stdout`)
2) bin/mail → src/mail/__main__.py
3) src/mail/dsl.py, src/mail/config_resolver.py, src/mail/utils/filters.py
4) src/mail/providers/*.py, src/mail/gmail_api.py, src/core/outlook/
5) tests/test_cli.py, tests/test_cli_filters.py, tests/test_workflows*.py
```

Familiarization: Ripgrep Quick Searches (exclude heavy dirs)
```
rg -n "(def main\(|argparse|click)" src/mail/ bin/ \
  -g '!{.venv,.git,.cache,_disasm,out,_out,maker,backups}/**'

rg -n "filters (plan|sync|export)|labels (plan|sync|export)" src/mail/ bin/ \
  -g '!{.venv,.git,.cache,_disasm,out,_out,maker,backups}/**'

rg -n "filters_unified.yaml|derive|audit|optimize" src/mail/ README.md \
  -g '!{.venv,.git,.cache,_disasm,out,_out,maker,backups}/**'
```

Familiarization: Large YAML/JSON Policy
```
- Only open large YAML/JSON when auditing derived vs canonical.
- Canonical: ~/.config/dancing-bear/filters_unified.yaml (outside checkout; config/filters_unified.example.yaml is the tracked template)
- Derived/ephemeral: outputs under ~/.local/share/dancing-bear/ (legacy: out/**), backups/**, exports (open only for audits)
```

CLI Entry Pattern
```
# bin/mail (short name, preferred)
./bin/mail labels export --out labels.yaml
./bin/mail filters export --out filters.yaml
```

Schedule Planning/Apply
```
# bin/schedule (plan then apply; apply requires --apply)
# Default output: ~/.local/share/dancing-bear/schedule/ (via core/paths.py)
# Override with --out-dir or $DANCING_BEAR_DATA_HOME
./bin/schedule plan --source schedules/classes.csv --out /tmp/schedule.plan.yaml
./bin/schedule apply --plan /tmp/schedule.plan.yaml --dry-run
./bin/schedule apply --plan /tmp/schedule.plan.yaml --apply --calendar "Your Family"
```

Profile-Based Credentials
```
# ~/.config/credentials.ini (preferred)
# Preferred: ~/.config/credentials.ini
[mail.gmail_personal]
credentials = /Users/you/.config/google_credentials.gmail_personal.json
token = /Users/you/.config/token.gmail_personal.json

[mail.outlook_personal]
outlook_client_id = <YOUR_APP_ID>
tenant = consumers
outlook_token = /Users/you/.config/outlook_token.json
```

Lazy Imports for Optional Deps
```
def export_labels(...):
    import yaml  # lazy, optional
    from googleapiclient.discovery import build  # lazy
    ...
```

YAML IO Wrapper
```
def read_yaml(path):
    import yaml
    with open(path, 'r') as f:
        return yaml.safe_load(f) or {}

def write_yaml(path, data):
    import yaml
    with open(path, 'w') as f:
        yaml.safe_dump(data, f, sort_keys=False)
```

Provider Capability Gate
```python
from core.cli_errors import UsageError

# capabilities() returns set[str] (mail/providers/base.py:130) — test membership.
# Do NOT use .get("x"); that raises AttributeError on a set.
if "signatures" not in provider.capabilities():
    raise UsageError("Signatures not supported by this provider")
```

Pipeline Result Unwrap Pattern
```python
# Use unwrap() instead of assert for safe payload extraction
# Provides clear error messages when result is unexpectedly None

# Bad: assert can be stripped in optimized builds, cryptic errors
def produce(self, envelope):
    assert envelope.result is not None
    payload = envelope.result  # type: ignore

# Good: unwrap() raises with context, works in all builds
def produce(self, envelope):
    payload = envelope.unwrap()  # raises ValueError if None

# Implementation (core/pipeline.py):
class ResultEnvelope:
    def unwrap(self) -> T:
        """Extract payload or raise ValueError with context."""
        if self.result is None:
            raise ValueError(f"Cannot unwrap: {self.error or 'result is None'}")
        return self.result
```

SafeProcessor Pattern (Automatic Error Handling)
```python
# Modern pattern: SafeProcessor handles errors automatically
# Use this for new pipelines
# Migrated domains (Dec 2024):
#   - mail/config_cli (11 pipelines), mail/messages_cli (2), mail/accounts (9)
#   - calendars (19 pipelines: Gmail + Outlook)
#   - desk (3), phone (12), wifi (1), schedule (4)

from core.pipeline import SafeProcessor, BaseProducer, RequestConsumer
from dataclasses import dataclass
from typing import Any, Dict, Optional

# 1. Define request/result types
@dataclass
class CacheStatsRequest:
    cache_path: str

@dataclass
class CacheStatsResult:
    path: str
    files: int
    size_bytes: int

# 2. Use RequestConsumer type alias (no boilerplate consumer class needed)
CacheStatsRequestConsumer = RequestConsumer[CacheStatsRequest]

# 3. Processor: extend SafeProcessor, implement _process_safe()
class CacheStatsProcessor(SafeProcessor[CacheStatsRequest, CacheStatsResult]):
    def _process_safe(self, payload: CacheStatsRequest) -> CacheStatsResult:
        # No try/except needed - SafeProcessor handles errors automatically
        # Just return the result directly, raise exceptions for errors
        from pathlib import Path
        root = Path(payload.cache_path)
        total = 0
        files = 0
        for p in root.rglob("*"):
            if p.is_file():
                files += 1
                total += p.stat().st_size
        return CacheStatsResult(path=str(root), files=files, size_bytes=total)

# 4. Producer: extend BaseProducer, implement _produce_success()
class CacheStatsProducer(BaseProducer):
    def _produce_success(self, payload: CacheStatsResult,
                        diagnostics: Optional[Dict[str, Any]]) -> None:
        # Only handles success case - BaseProducer prints errors automatically
        print(f"Cache: {payload.path} files={payload.files} size={payload.size_bytes} bytes")

# 5. Wire in commands (example)
def run_cache_stats(args):
    request = CacheStatsRequest(cache_path=args.cache)
    envelope = CacheStatsProcessor().process(RequestConsumer(request).consume())
    CacheStatsProducer().produce(envelope)
    return 0 if envelope.ok() else 1
```

Old-Style vs SafeProcessor Migration
```python
# OLD: Manual error handling (before migration)
class OldProcessor(Processor[Request, ResultEnvelope[Result]]):
    def process(self, payload: Request) -> ResultEnvelope[Result]:
        try:
            # ... do work ...
            return ResultEnvelope(status="success", payload=Result(...))
        except Exception as e:
            return ResultEnvelope(status="error", diagnostics={"message": str(e)})

class OldProducer(Producer[ResultEnvelope[Result]]):
    def produce(self, result: ResultEnvelope[Result]) -> None:
        if not result.ok():
            print(f"Error: {(result.diagnostics or {}).get('message', 'Failed')}")
            return
        p = result.unwrap()
        print(f"Success: {p.value}")

# NEW: Automatic error handling (after migration)
class NewProcessor(SafeProcessor[Request, Result]):
    def _process_safe(self, payload: Request) -> Result:
        # No try/except - SafeProcessor wraps this automatically
        # Just raise exceptions for errors
        return Result(...)

class NewProducer(BaseProducer):
    def _produce_success(self, payload: Result, diagnostics: Optional[Dict[str, Any]]) -> None:
        # Only success path - BaseProducer handles errors
        print(f"Success: {payload.value}")
```

Plan/Apply Flow (Safe by Default)
```
# Always: plan → dry-run → apply
# Mail filters
./bin/mail filters plan --config filters.yaml
./bin/mail filters sync --config filters.yaml --dry-run
./bin/mail filters sync --config filters.yaml

# Mail labels
./bin/mail labels plan --config labels.yaml
./bin/mail labels sync --config labels.yaml --dry-run
./bin/mail labels sync --config labels.yaml

# Outlook rules
./bin/mail outlook rules.plan --config filters.outlook.yaml
./bin/mail outlook rules.sync --config filters.outlook.yaml --dry-run
```

Minimal Test (unittest)
```
import unittest, subprocess

class TestCLI(unittest.TestCase):
    def test_help(self):
        out = subprocess.check_output(["./bin/mail", "--help"], text=True)
        self.assertIn("labels", out)

if __name__ == "__main__":
    unittest.main()
```

Code Quality (qlty)
```bash
# Check a specific file for issues
~/.qlty/bin/qlty check path/to/file.py

# Check entire module
~/.qlty/bin/qlty check schedule/

# Common issue types:
# - ruff:E402 - imports not at top of file (fix: move docstring before imports)
# - python:S3776 - cognitive complexity too high (fix: extract helper functions)
# - bandit:B110 - try-except-pass (requires # nosec B110 comment)
# - bandit:B112 - try-except-continue (requires # nosec B112 comment)

# Extract metrics for a file
~/.qlty/bin/qlty metrics path/to/file.py

# Show all available linters
~/.qlty/bin/qlty plugins

# Fix auto-fixable issues
~/.qlty/bin/qlty check --fix path/to/file.py
```

Qlty Wrapper (./bin/qlty-assistant)
```bash
# Merged check + smells scan; defaults to --all, not changed-files-only
./bin/qlty-assistant scan
./bin/qlty-assistant scan --format json          # also: text (default), md
./bin/qlty-assistant scan --check-only           # also: --smells-only, --changed

# Group findings by rule with tier + remediation strategy
./bin/qlty-assistant triage --format json

# Rule strategy table; --counts adds live finding counts (runs a scan)
./bin/qlty-assistant rules --counts

# Guard against an implausibly empty scan being read as a clean repo
./bin/qlty-assistant scan --expect-min 10
```

Security Comment Patterns (Bandit Suppressions)
```python
# Use # nosec (not # noqa) for Bandit security warnings
# Always include an explanation of why the exception is intentional

# Bad: no comment, will trigger Bandit warning
try:
    risky_operation()
except Exception:
    pass

# Bad: wrong suppression format (noqa is for ruff/flake8, not Bandit)
try:
    risky_operation()
except Exception:  # noqa: B110
    pass

# Good: nosec with clear explanation
try:
    cache.write(data)
except Exception:  # nosec B110 - non-fatal cache write
    pass

# Good: try-except-continue with explanation
for item in items:
    try:
        process(item)
    except Exception:  # nosec B112 - skip malformed entries silently
        continue

# Common patterns:
# - nosec B110 - try-except-pass (non-critical failure, logging failure, best-effort operation)
# - nosec B112 - try-except-continue (skip malformed/unreadable items in loops)
# - nosec B603 - subprocess without shell=True (trusted input)
# - nosec B607 - subprocess with partial path (known safe command)
```

Dataclass Field Consolidation
```python
# Consolidate repeated field pairs into semantic value objects
# Benefits: clearer intent, reduced duplication, easier refactoring

# Bad: repeated field pairs across multiple dataclasses
@dataclass
class EventParams:
    subject: str
    calendar_id: Optional[str] = None
    calendar_name: Optional[str] = None
    no_reminder: bool = False
    reminder_minutes: Optional[int] = None

@dataclass
class UpdateParams:
    event_id: str
    calendar_id: Optional[str] = None
    calendar_name: Optional[str] = None

# Good: consolidated with semantic value objects
@dataclass
class CalendarRef:
    """Calendar identifier - either by ID or name."""
    calendar_id: Optional[str] = None
    calendar_name: Optional[str] = None

@dataclass
class ReminderSettings:
    """Reminder configuration for events."""
    no_reminder: bool = False
    reminder_minutes: Optional[int] = None

@dataclass
class EventParams:
    subject: str
    calendar_ref: Optional[CalendarRef] = None
    reminder: Optional[ReminderSettings] = None

    # Legacy field support for backwards compatibility
    calendar_id: Optional[str] = None
    calendar_name: Optional[str] = None
    no_reminder: bool = False
    reminder_minutes: Optional[int] = None

    def __post_init__(self):
        """Convert legacy fields to new structure if needed."""
        if self.calendar_ref is None and (self.calendar_id or self.calendar_name):
            self.calendar_ref = CalendarRef(
                calendar_id=self.calendar_id,
                calendar_name=self.calendar_name
            )
        if self.reminder is None and (self.no_reminder or self.reminder_minutes):
            self.reminder = ReminderSettings(
                no_reminder=self.no_reminder,
                reminder_minutes=self.reminder_minutes
            )

# Existing consolidated models (core/outlook/models.py):
# - CalendarRef: replaces calendar_id/calendar_name pairs
# - DateRange: replaces start_iso/end_iso pairs
# - ReminderSettings: replaces no_reminder/reminder_minutes pairs

# New consolidated models (mail/models.py):
# - LabelMapping: replaces id_to_name/name_to_id dictionary pairs
```

Constants Abstraction
```python
# Extract constants into module-level or dedicated files for:
# - Maintainability: single source of truth, easy to update
# - Testability: constants can be imported and verified
# - Reduced complexity: moves magic values out of function bodies

# Bad: constants buried in functions
def process_file(path):
    TEMP_PREFIXES = ("~$", ".~", "._")  # buried, hard to find
    DS_STORE = ".DS_Store"
    ...

# Good: module-level constants
TEMP_PREFIXES = ("~$", ".~", "._")
DS_STORE = ".DS_Store"
TEMP_PATTERNS = (*TEMP_PREFIXES, DS_STORE)

def process_file(path):
    ...

# Better for large constant sets: dedicated constants file
# module/constants.py
TEMP_PREFIXES = ("~$", ".~", "._")
SECTION_PATTERNS = {...}
DEFAULT_CONFIG = {...}

# module/processor.py
from .constants import TEMP_PREFIXES, SECTION_PATTERNS
```

Phone/iOS Patterns
```
# Export → Plan → Checklist → Profile
# (replace out/ with a path of your choice — out/ does not exist in the repo;
#  use ~/.local/share/dancing-bear/phone/ or a temp dir)
./bin/phone export-device --out out/ios.IconState.yaml
./bin/phone plan --layout out/ios.IconState.yaml --out out/ios.plan.yaml
./bin/phone checklist --plan out/ios.plan.yaml --layout out/ios.IconState.yaml
./bin/phone profile build --plan out/ios.plan.yaml --out out/ios.mobileconfig

# Analyze and prune unused apps
./bin/phone analyze --layout out/ios.IconState.yaml
./bin/phone unused --layout out/ios.IconState.yaml --limit 50
./bin/phone prune --layout out/ios.IconState.yaml --mode offload
```

Calendar Patterns
```
# Outlook calendar operations
./bin/calendar --profile outlook_personal outlook verify-from-config --config out/plan.yaml
./bin/calendar --profile outlook_personal outlook add-from-config --config out/plan.yaml
./bin/calendar --profile outlook_personal outlook update-locations --config out/plan.yaml

# Dedup series
./bin/calendar --profile outlook_personal outlook dedup --calendar "Family" \
  --from 2025-01-01 --to 2025-12-31 --prefer-delete-nonstandard --keep-newest
```

WiFi Patterns
```
# Diagnostics
./bin/wifi diagnose
```

PDF Form Fill Patterns (core/pdf_forms.py, needs `[pdf]` extra)
```python
import fitz  # PyMuPDF
from core.pdf_forms import fill_text_fields, set_checkbox

doc = fitz.open(template)
fill_text_fields(doc, {"<field_name>": "value"}, sizes=spec_sizes)  # names are template-specific; KeyError if one matches no widget
set_checkbox(doc, "2.member_another_plan", "Yes")  # on-state, not label: confirm against a render
doc.save(out_path)
# sizes (prefix -> pt) come from the form spec, not a built-in table; `./bin/forms` builds from a spec
```
