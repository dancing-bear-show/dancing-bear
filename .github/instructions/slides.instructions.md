---
applyTo: "src/slides/**,**/*.pptx"
---
# Slide deck YAML concerns

Source of truth: `concerns/slides-yaml.md`. The guide wins on disagreement.

Silent-drop failures are the main risk: the deck builds but content is missing.
- A bullet of an unsupported type is dropped silently. Check each bullet form against the supported set.
- `slides:` must be present, spelled exactly and a list; a misspelled key yields an empty deck.
- Bullet `level` must be an int, not a bool (YAML `yes`/`no` coerces). List-form bullets have fixed arity.
- `layout` must be in the valid-layouts list; reserved keys cannot be layout-map names.
- Table slides need headers.
- A template must come from `template_path:` in the YAML or `--template` on the command line.
- `mermaid` needs an external binary. Theme colors must be MSO names.
- Informational, flag only if it contradicts intent: plain strings that look like URLs are auto-linked; `image` plus `mermaid` has a precedence order; dates are coerced to strings.
