---
applyTo: "src/phone/**,**/ios.iconlayout.json,out/ios*"
---
# iOS layout concerns

Source of truth: `concerns/phone-layout.md`. The guide wins on disagreement.

- Push a layout with `./bin/ios-push-layout --layout out/ios.iconlayout.json` (it runs `cfgutil set-icon-layout --force`), never `cfgutil install-profile`.
- Layout JSON uses the `set-icon-layout` shape (`["Folder", [page1 apps], [page2 apps]]`), not a flat list or the mobileconfig plist format.
- Validate before any push, with zero errors, against a fresh device export, not a stale one: `./bin/phone validate-layout --layout out/ios.iconlayout.json --device-layout out/ios.iconmap.current.json`.
- Every device app must be placed. No dock app inside a folder.
- Do not re-import the `.p12` on every run.
- Mutating commands preview first and need explicit opt-in (`patterns.md` `plan-apply-safety`).
