# Phone

## Overview

Local-only CLI for iOS/iPadOS Home Screen layout exports, plan scaffolds, folder merges, and mobileconfig profile building and installation.

## Architecture

```mermaid
---
title: Phone Layout Pipeline
---
flowchart TB
    cli["./bin/phone"]
    app["CLIApp\ncli/main.py"]
    export_dev["export-device\ncfgutil → YAML\ncmd_export_device()"]
    merge["merge-folders\nlayout_merge.py\nclassify.py"]
    plan_yaml["out/ios.plan.merged.yaml"]
    profile_build["profile build\nbuild_mobileconfig()\nprofile.py"]
    mobileconfig["out/ios.merged.mobileconfig"]
    install["cfgutil install-profile\n(Code 625 = tap Install on device)"]
    device["iOS Device"]
    reorg["reorg\ncmd_reorg()\ncli/cmd_merge.py"]

    cli --> app
    app --> export_dev
    app --> reorg
    reorg --> export_dev
    export_dev --> merge
    merge --> plan_yaml
    plan_yaml --> profile_build
    profile_build --> mobileconfig
    mobileconfig --> install
    install --> device
```

`reorg` is a one-shot wrapper for the full pipeline: export-device → merge-folders → profile build → install. Each stage can also be run independently.

## Repeatable Reorg (recommended)

One-shot command to reorganize your iPhone Home Screen — export, merge folders, build profile, and copy to device.

The target device is resolved in this order:
1. `--udid <UDID>` or `$IOS_DEVICE_UDID` — explicit, wins.
2. `--device-label <label>` — looked up in `[ios_devices]` in credentials.ini; if given but not found → error.
3. `[ios_devices] default = <label>` in credentials.ini — the configured default.
4. No configuration → cfgutil auto-detects the single attached device.

Configure your device once in `~/.config/credentials.ini`:

```ini
[ios_devices]
default = bcsphone            # which label reorg targets when no flag is passed
bcsphone = 00008150-000578D421D8401C
ipadbiggest = 00008132-001645323C05001C
```

```bash
# Full reorg — uses [ios_devices] default from credentials.ini
./bin/phone reorg

# Target a non-default device by label
./bin/phone reorg --device-label ipadbiggest

# Plan only, from an existing export (no device, no build, no install)
./bin/phone reorg --dry-run

# Build the profile but do not copy it to the device
./bin/phone reorg --no-install

# Install an already-built profile (skip export/merge/build)
./bin/phone reorg --install-only
./bin/phone reorg --install-only --profile-path out/ios.merged.mobileconfig

# Or step by step:
./bin/phone export-device --out out/ios.IconState.yaml
./bin/phone merge-folders --layout out/ios.IconState.yaml --plan out/ios.plan.merged.yaml
./bin/phone profile build --plan out/ios.plan.merged.yaml --layout out/ios.IconState.yaml --folder-page-size 9 --out out/ios.merged.mobileconfig
cfgutil install-profile out/ios.merged.mobileconfig   # then tap Install on the device
```

### `--install-only` mode

Use `--install-only` to copy an already-built profile to the device without re-running the
export/merge/build stages. Requires the profile to exist (default: `out/ios.merged.mobileconfig`;
override with `--profile`). The same fail-fast UDID resolution and Code 625 handling apply.

`--install-only` and `--no-install` are mutually exclusive.

### Code 625 is success

`cfgutil install-profile` reports "User interaction on the device is required" (Code 625) on macOS 26 — the process exits non-zero (1), and `reorg` detects this phrase and treats it as success. **This is the expected, correct outcome.** It means the profile was copied to the device and is waiting for you to tap Install.

After the reorg reports the profile was copied:
1. On your iPhone: Settings → General → VPN & Device Management
2. Tap the pending profile → Install

**Silent install via cfgutil `-C`/`-K` is permanently broken on macOS 26** (Apple removed `SecKeyCreateFromData`). The copy-then-tap flow is the only supported path.

### merge-folders behavior

`merge-folders` preserves your existing folder taxonomy:
- Dock: unchanged
- Page 1: all apps stay as loose pins
- Loose apps on pages >= 2: filed into best-fit existing folder (override, category, then learned from existing members: same bundle-id vendor prefix, then category majority; else `Misc`)
- Apps in dump folders (default: `Other`): redistributed into best-fit existing folder
- All other existing folders: contents preserved exactly
- Conservation invariant: every app in the input appears exactly once in the output

### Restore the current layout

`plan --faithful` converts an export into a plan that reproduces it exactly (dock, pins, folders, per-page apps/folders; duplicate folder names get ` (N)`):

```bash
./bin/phone plan --layout out/ios.IconState.yaml --faithful --out out/ios.plan.restore.yaml
./bin/phone profile build --plan out/ios.plan.restore.yaml --layout out/ios.IconState.yaml --folder-page-size 9 --out out/ios.restore.mobileconfig
```

Without `--faithful`, `plan` stays a scaffold (empty folders, apps under `unassigned`).

On install failure other than Code 625, `reorg` prints the tail of cfgutil output and likely causes (device locked; pending profile in Settings).

---

- Local-only CLI for iOS/iPadOS layout exports, plan scaffolds, manifests, and identity verification.
- Entry point: `./bin/phone` (includes `export-device`, `iconmap`, `plan`, `checklist`, `manifest`, `identity`, etc.; `export` is deprecated).
- Icon map helper: `./bin/ios-iconmap-refresh` (cfgutil JSON + YAML export).
- LLM helpers:
  - `./bin/llm --app phone agentic --stdout`
  - `./bin/llm --app phone domain-map --stdout`
  - `./bin/llm --app phone derive-all --out-dir .llm --include-generated`

## Full Profile Sync Workflow

End-to-end workflow for syncing device layout and creating/installing profiles:

```bash
# 1. Export current layout from device
./bin/phone export-device --device-label bcsphone --out out/ios.IconState.yaml

# 2. (Optional) Refresh icon map for raw JSON
./bin/ios-iconmap-refresh --device-label bcsphone

# 3. Create/update plan YAML from layout
#    Edit out/ios.plan.yaml to organize apps into folders and pages

# 4. Build the mobileconfig profile
./bin/phone profile build \
    --plan out/ios.plan.yaml \
    --layout out/ios.IconState.yaml \
    --out out/ios.mobileconfig

# 5. Install profile to device (requires on-device tap to approve)
./bin/ios-install-profile \
    --profile out/ios.mobileconfig \
    --device-label bcsphone

# 6. Verify the layout was applied
./bin/ios-verify-layout --device-label bcsphone
```

Key points:
- Step 5 returns Code 625 (user interaction required) - tap "Install" on device, then re-run
- Use `--use-configurator-identity` flag if supervision identity issues occur
- Missing apps are skipped; install via Configurator UI first

## Repeatable Home Screen Org Flow (single-page, category folders)

1) **Export/inspect layout**
   - Live (cfgutil): `./bin/ios-verify-layout --device-label <label>` or `--udid <UDID>`
   - From device (YAML): `./bin/phone export-device --out out/ios.IconState.yaml`
   - Raw icon map (JSON): `./bin/phone iconmap --out out/ios.iconmap.json`

2) **Build profile** (spec-aligned, single page)
   - Example (latest profile used): `out/homescreen.spec.mobileconfig`
   - Procedural build: `./bin/phone profile build --plan <plan.yaml> --layout <export.yaml> --all-apps-folder-name "All Apps" --all-apps-folder-page 2 --out out/ios.mobileconfig`
   - With signing: `./bin/phone profile build --plan <plan.yaml> --out out/ios.mobileconfig --sign-p12 /path/to/cert.p12 --sign-pass <password>`
   - Current canned layout: dock = Mail/Safari; root apps on page 1: Settings, Calculator, Camera, Clock, Find My, Calendar, Messages, Photos, Edge, YouTube, YouTube Kids; folders on page 1: Home Freeform, Socials, News, Financials, Retail, Media, Utilities.

3) **Install apps**
   - Configurator UI: select device → Add → Apps → choose missing apps (Edge/YouTube/etc.).
   - CLI requires IPAs: `/Applications/Apple\\ Configurator.app/Contents/MacOS/cfgutil --ecid <ECID> install-app /path/to/app.ipa`.
   - Without IPAs, use the UI “Add → Apps” route.

4) **Install layout profile** (manual approval still required)
   - `./bin/ios-install-profile --profile out/homescreen.spec.mobileconfig --udid <UDID> --no-prompt`
   - Tap Install on the device if prompted.

5) **Verify layout**
   - `./bin/ios-verify-layout --device-label <label>` (or `--udid <UDID>`) to confirm dock/page 1.

### Naming and archival (bcsphone)
- Canonical profile filename: `out/bcsphone_snap2.layout.mobileconfig` (keeps Outlook in dock and curated Page 1).
- Regeneration keeps the filename stable and auto-archives the prior copy to `out/archive/bcsphone_snap2.layout.<YYYYMMDDHHMMSS>.mobileconfig` to avoid name sprawl. Use `./bin/phone-profile-refresh --name bcsphone_snap2` (defaults: plan `out/ios.plan.yaml`, layout `out/ios.IconState.yaml`, all-apps folder “Apple Extras”).
- The current layout summary + apply/verify steps live in `out/bcsphone_layout.md` for quick reference.

## Current canonical layouts

- `out/homescreen.spec.mobileconfig` — single-page layout (dock Safari/Netflix/YouTube Kids/Photos; roots include Mail/Edge/YouTube/Zoom/Azure Authenticator; Games on page 1; other folders on page 2). Used for primary iPad.
- `out/ipadBiggest.layout.mobileconfig` — generated from the latest `ipadBiggest` snapshot (dock Safari/YouTube Kids/Photos/Netflix; Page 1 roots: Settings/Calculator/Camera/Clock/Find My/Calendar/Messages/Mail/Edge/YouTube/Zoom/Azure Authenticator; Page 1 folder: Games; Page 2 folders: Home Freeform, Socials, News, Financials, Retail, Media, Google, Microsoft, AI, Security, Travel, Utilities; loose on page 2: Ring, SwiftKey).
- `out/bcsphone.layout.mobileconfig` — latest managed iPhone layout (dock Phone/Edge/WhatsApp/Slack `com.tinyspeck.chatlyio`; Page 1 roots: Settings/Mail/Maps/Calculator/Contacts/Calendar/Messages/Camera/Clock/Safari/Azure Authenticator/LinkedIn/Photos/Zoom/Hearthstone/Duolingo; Page 2: Social (Slack), Media, Games, News, Apple Apps; Page 3: Finance/Travel/Home; Page 4: Google/Microsoft (Copilot/Lens/Teams/Office mobile)/Adobe (incl. Account Access); Page 5: AI/Security/Retail).

## Device labels (credentials.ini)

Labels and UDIDs live in `~/.config/credentials.ini` under `[ios_devices]`. The `default` key sets which label `reorg` targets when no flag is passed.

```ini
[ios_devices]
default = bcsphone
bcsphone = 00008150-000578D421D8401C
ipadBiggest = 00008132-001645323C05001C
```

- `bcsphone` → UDID `00008150-000578D421D8401C` (iPhone; managed layout above). Default reorg target.
- `ipadBiggest` → UDID `00008132-001645323C05001C` (iPad 16,5). Used by `--device-label ipadBiggest` for verify/install commands.

## CLI helpers recap

- Apply profile: `./bin/ios-install-profile --profile <file> --device-label <label> --no-prompt` (tap Install on-device).
- Verify layout: `./bin/ios-verify-layout --device-label <label>`.
- Build profile procedurally: `./bin/phone profile build --plan <plan.yaml> --layout <export.yaml> [--all-apps-folder-*] --out <file>`.

Notes:
- cfgutil requires on-device approval (Code 625) for profile installs; treat that prompt as expected and rerun after tapping Install on the device.
- App installs still require Configurator UI “Add → Apps” or local IPAs.

Notes:
- cfgutil cannot pull App Store apps; you must add them via Configurator UI or local IPAs.
- Profiles place apps only if installed; missing apps are skipped until added.
- Helpers: `bin/ios-install-profile` (profile push) and `bin/ios-verify-layout` (layout snapshot).

## Plan YAML structure

The plan YAML supports explicit page control with the `pages` key:

```yaml
dock:
- com.app.one
- com.app.two
pins:              # Apps listed here are placed as loose apps (not in folders)
- com.apple.mobilesafari
- com.apple.Preferences
pages:             # Explicit page layout control
  1:
    apps:          # Loose apps on page 1
    - com.apple.mobilesafari
    - com.apple.Preferences
    folders: []    # No folders on page 1
  2:
    apps: []       # No loose apps on page 2
    folders:       # Folders start on page 2
    - Social
    - Finance
    - Travel
folders:           # Folder contents
  Social:
  - com.burbn.instagram
  - com.twitter.twitter
  Finance:
  - com.chase
  - com.venmo
```

## Pipeline Pattern
- Commands route through `SafeProcessor`/`BaseProducer` — see `core/pipeline.py`.
- `ExportProcessor._process_safe()` lets exceptions propagate naturally to the outer `SafeProcessor` wrapper.
- `LayoutLoadError` subclasses `CLIError`; `UnusedProducer` injects `OutputWriter`.

## Profile signing

Profile signing authenticates the profile source (different from supervision identity used for silent MDM install).

```bash
# Sign with password on command line
./bin/phone profile build --plan out/ios.plan.yaml --out out/ios.mobileconfig \
    --sign-p12 /path/to/cert.p12 --sign-pass mypassword

# Or use environment variable for password
export IOS_SIGN_PASS=mypassword
./bin/phone profile build --plan out/ios.plan.yaml --out out/ios.mobileconfig \
    --sign-p12 /path/to/cert.p12
```

Note: Signing requires a valid code signing certificate (.p12). Self-signed certificates will show as "unverified" on device but still work.
