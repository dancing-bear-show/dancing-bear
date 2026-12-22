---
applyTo: "**/*.md,**/README"
---
# Documentation review concerns

Source of truth: `concerns/{docs,patterns}.md`. The guide wins on disagreement. Bullets marked (repo rule) come from CLAUDE.md, not a guide.

- README and docs flag/command examples must exist in the CLI today; stale flags and deprecated paths are findings (`readme-flag-stale`, `cli-example-uses-deprecated-path`).
- A new domain needs a README (`domain-missing-readme`). A new user-facing command also needs a test for the CLI surface (repo rule).
- Percentages and counts need an inline citation or link; otherwise rephrase qualitatively (`unsourced-quantitative-claim`).
- Docstrings and comments must match the implementation after a behavior change (`stale-prose-after-behavior-change`). PR title and description must match the final diff (`pr-desc-title-mismatch`).
- Diagrams name real symbols and the real data flow.
- Template variables are not dropped. Heading levels do not skip in `concerns/`, `.llm/` and `.claude/` markdown (`heading-hierarchy-skip`).
- Product names use official capitalization; lowercase CLI identifiers and import paths are correct, so do not flag them.
- Local rule: do not flag missing docstrings on internal functions.
