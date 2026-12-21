---
applyTo: "src/resume/config/**,src/resume/examples/**,**/linkedin*.yaml,**/linkedin*.yml"
---
# Resume and profile copy concerns

Source of truth: `concerns/resume-copy.md`. The guide wins on disagreement. These are content files, not workflows. Check content fields only (`bullets`, `summary`, `headline`, `skills`); do not flag structural keys or rendering config.

- Bullets open with a strong finite verb: past tense on ended roles, present tense is fine for `end: Present`. No "Responsible for", "Helped", "Assisted", "Worked on" openers (`resume-bullet-weak-opener`).
- No first-person pronouns in bullets. LinkedIn About is exempt and should use first person.
- Bullets are at most 28 words (`resume-bullet-too-long`). Terminal periods must be consistent with the profile's convention (`resume-bullet-terminal-period`).
- In roles with 3+ bullets, at least half carry a metric (`resume-bullet-unquantified`). For a figure that changed or conflicts with another figure in the profile, ask the author to confirm it; do not assert it is false (`resume-unverifiable-metric`).
- Flag verb repetition and templated bullets only at 3+ bullets sharing an opener or template; literal work verbs such as "Migrated" are exempt (`resume-verb-repetition`, `resume-bullet-template-repetition`).
- No banned phrases or hedged impact. Technology names and date formats stay consistent across entries.
- LinkedIn surfaces respect character limits and must not drift from the resume.
- Local rule: fixtures and examples are never seeded from real profile data.
