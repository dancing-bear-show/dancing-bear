# Resume Assistant

## Overview

CLI to extract and summarize resume data from LinkedIn profiles and existing resumes, and render a tailored DOCX from a YAML template. Formatting targets compact, one-page output. Header and bullet rendering are abstracted for consistent, tunable styling.

## Architecture

### CLI Dispatch

```mermaid
---
title: Resume CLI Commands
---
flowchart LR
    cli["./bin/assistant resume\n(python3 -m resume)"]
    app["CLIApp\ncli/main.py"]
    extract["extract"]
    summarize["summarize"]
    render["render"]
    align["align"]
    structure["structure"]
    candidate["candidate-init"]
    stylebuild["style build"]
    experience["experience export"]
    files["files tidy"]

    cli --> app
    app --> extract
    app --> summarize
    app --> render
    app --> align
    app --> structure
    app --> candidate
    app --> stylebuild
    app --> experience
    app --> files
```

### Pipeline (extract → align → filter → render)

```mermaid
---
title: Resume Processing Pipeline
---
flowchart TB
    src["Sources\n(LinkedIn txt, resume docx/pdf/txt)"]
    extract["extract\nparse_linkedin_text / parse_resume_text\nparse_resume_docx / parse_resume_pdf\nmerge_profiles()"]
    data["data.json\n(Resume dataclass\nschema.py)"]
    overlays["overlays.py\napply_profile_overlays()\nconfig/profiles/<prefix>/"]
    align["align\nalign_candidate_to_job()\nbuild_tailored_candidate()\naligner.py + keyword_matcher.py"]
    job["job.yaml\njob.py build_keyword_spec()"]
    alignment_json["alignment.json\ntailored.json"]
    filterpipeline["FilterPipeline\npipeline.py\nResume in, Resume out\n(dict-domain interior)\n.with_profile_overlays()\n.with_skill_filter()\n.with_experience_filter()\n.with_priority_filter()"]
    summarize["summarize\nbuild_summary()\nsummarizer.py"]
    render["render\nwrite_resume_docx()\ndocx_writer.py\ndocx_sections.py\ndocx_sidebar.py"]
    template["template.yaml\n(sections, page config)"]
    structure["structure\ninfer_structure_from_docx()\nstructure.py"]
    ref_docx["reference.docx\n(optional)"]
    out_docx["out/<prefix>/resume.docx"]
    out_summary["out/<prefix>/summary.md"]

    src --> extract
    extract --> data
    data --> overlays
    overlays --> filterpipeline
    job --> align
    data --> align
    align --> alignment_json
    alignment_json --> filterpipeline
    filterpipeline --> summarize
    filterpipeline --> render
    template --> render
    ref_docx --> structure
    structure --> render
    summarize --> out_summary
    render --> out_docx
```

## Quick Start
- Show help: `./bin/assistant resume -h` or `python3 -m resume -h`
- Make targets:
  - `make venv` — create `.venv`
  - `make deps` — install optional deps (python-docx, pyyaml, pdfminer.six)
- `make test` — run unit tests
  - `make sample-docx` — build a sample DOCX from examples
  - `make clean` — remove caches, `*.pyc`, `.DS_Store`, `~$*.docx` locks, and `out/`
  - `make purge-temp` — remove only `~$*.docx` locks and `.DS_Store`
  - `make distclean` — also remove `out/` (generated artifacts; may include personal data)
  - `make deepclean` — `distclean` + remove `.venv`
- Output naming: add `--profile <prefix>` to auto-write into `out/<prefix>/<kind>.<ext>` (default profile: `sample`)

Testing
- Run from repo root: `make test`
- Or: `PYTHONPATH="$PWD/src" python3 -m unittest discover -s tests`

Source Normalization
- Move transcript files into `_data/sources/` with clear names:
  - `./src/resume/bin/normalize-sources --prefix sample --root .`
  - Produces names like: `_data/sources/sample.transcript.official.2020-05.pdf`

Commands
- `extract` — Parse LinkedIn and resume sources into unified YAML/JSON
  - Example: `python3 -m resume extract --linkedin linkedin.txt --resume resume.txt --out out/data.json`
- `summarize` — Build a concise summary from unified data
  - Example: `python3 -m resume summarize --data out/data.json --seed 'keywords=Python Kubernetes AWS' --out out/summary.md`
  - With profile overlays: add `--profile <prefix>` to overlay profile data (plus grouped skills and experience). Search order: `<config-home>/resume/profiles/<prefix>/`, then CWD `config/profiles/<prefix>/`, then the packaged config. Legacy `config/profile.<prefix>.yaml` is still supported.
- `render` — Render a `.docx` using a YAML/JSON template (optionally mimic a reference resume's structure)
  - **Note:** `--template` is required to render resume sections (Summary, Skills, Experience, Education). Without it, only the header (name, headline, contact) is rendered.
  - Example: `python3 -m resume render --data out/data.json --template config/template.example.yaml --seed 'keywords=Python AWS' --out out/jane_doe.docx`
  - Mimic structure: add `--structure-from reference.docx` to align section order and headings.
  - With profile prefix (writes to `out/<prefix>/`): `python3 -m resume render --data out/sample/data.json --template config/template.example.yaml --profile sample`
  - Priority cutoff (dynamic sizing): add `--min-priority 0.8` to keep only items with `priority >= 0.8` across Skills/Technologies, summary lists, and experience roles/bullets.
  - Reuse saved structure automatically: when `--profile <prefix>` is set and `out/<prefix>/structure.(json|yaml)` exists, render will apply it unless `--structure-from` is provided. Fallback to legacy `out/<prefix>.structure.*` is supported.
  - Alignment-based filtering (optional): provide `--filter-skills-alignment align.json` and/or `--filter-exp-alignment align.json` (optionally with `--filter-*-job job.yaml`) to filter Skills/Experience to matched keywords from an alignment report.
  - Example alignment (align + render, priority-trim):
    - `python3 -m resume align --data out/sample/data.json --job config/job.example.yaml --out out/sample/alignment.example.json --tailored out/sample/tailored.example.json --profile sample`
    - `python3 -m resume render --data out/sample/data.json --template config/template.onepage.yaml --profile sample --structure-from out/sample/structure.json --filter-skills-alignment out/sample/alignment.example.json --filter-exp-alignment out/sample/alignment.example.json --min-priority 0.9 --out out/sample/resume.example.onepage.docx`
- `structure` — Infer section order and headings from a reference `.docx`
  - Example: `python3 -m resume structure --source reference.docx --out out/structure.yaml`
- `align` — Align candidate data to a job posting and produce a tailored dataset
  - Example: `python3 -m resume align --data out/data.json --job config/job.yaml --out out/alignment.json --tailored out/tailored.json`
  - With profile overlays: add `--profile <prefix>` to align using the overlaid candidate (profile + grouped skills + canonical experience).
 - LLM capsules (agentic/domain-map/familiar/policies): `./bin/llm --app resume agentic --stdout`, `./bin/llm --app resume domain-map --stdout`, and `./bin/llm --app resume derive-all --out-dir .llm --include-generated --stdout`.
- `candidate-init` — Generate a candidate skills YAML from unified data for curation
  - Example: `python3 -m resume candidate-init --data out/data.json --out config/candidate.yaml --include-experience --max-bullets 3`
  - With profile overlays: add `--profile <prefix>` to seed from overlaid data.
- `experience` — Tools for job history summaries
  - Export summary: `python3 -m resume experience export --data out/<prefix>/data.json --out config/experience.<prefix>.yaml`
  - Or parse from resume: `python3 -m resume experience export --resume ~/Downloads/your_resume.docx --out config/experience.<prefix>.yaml`

Template (YAML)
- **Required for sections:** The `--template` flag must point to a YAML/JSON file defining which sections to render. Without it, only the header is output.
- Minimal example (keys are canonical; titles are display text):
```yaml
sections:
  - key: summary
    title: Professional Summary
  - key: skills
    title: Core Skills
  - key: experience
    title: Experience
    max_items: 5
  - key: education
    title: Education
```
- Available section keys: `summary`, `skills`, `technologies`, `experience`, `education`, `interests`, `presentations`, `projects`, `languages`, `coursework`, `certifications`

Contact fields
- Top-level or under `contact`: `email`, `phone`, `location`, `website`, `linkedin`, `github`, plus an optional `links` list. Example:
```
name: Jane Doe
headline: Senior SRE
email: jane@example.com
phone: "+15551234567"
location: Austin, TX
website: https://janedoe.dev
linkedin: https://www.linkedin.com/in/janedoe
github: https://github.com/janedoe
links:
  - https://cal.com/janedoe
  - https://speakerdeck.com/janedoe
# Alternatively, nest under `contact:`
contact:
  email: jane@example.com
  phone: "+15551234567"
  location: Austin, TX
  website: https://janedoe.dev
  linkedin: https://www.linkedin.com/in/janedoe
  github: https://github.com/janedoe
  links: [https://cal.com/janedoe]
```
These appear on the subtitle line as `email | phone | location | website | linkedin | github | links…` with URLs shown without scheme (`https://`), `www.`, or trailing slash.

Notes
- Keep outputs separate from source content.
- Avoid committing personal data beyond what is necessary for examples.
- Optional deps:
  - `python-docx` for `.docx` read/write.
  - `pyyaml` for YAML I/O.
  - `pdfminer.six` for `.pdf` text extraction.
  - PDF resume rendering planned for future releases.

Modern Template
- Use `config/template.modern.yaml` for a streamlined, modern layout emphasizing profile, core skills, and quantified experience.
- Render: `python3 -m resume render --data out/<prefix>/data.json --template config/template.modern.yaml --structure-from ~/Downloads/your_resume.docx --profile <prefix>`

Abilities + One‑Page Templates
- Abilities: `config/template.abilities.yaml` (descriptive Skills/Technologies, compact bullets, identical job/education headers)
- One‑Page: `config/template.onepage.yaml` (limits roles/bullets, smaller fonts/margins to fit one page)
- Dates Right: `config/template.dates-right.yaml` (dark-friendly without Technical Stack; right-aligned abbreviated role dates, hanging bullets)

Current State (Formatting + Features)
- Headers
  - Jobs and Education use the same header line abstraction: `Title at Company — [Location] — (Start – End)` and `Degree at Institution — (Start – End)`.
  - Title/Company (Degree/Institution) are bold + colored; Location and Duration are visually distinct (brackets, smaller gray text).
- Bullets
  - Plain bullets (flush‑left, tight spacing) everywhere — one mechanism, so every bulleted line shares a left edge. The glyph is configurable via `page.bullets` or per‑section `bullets`; the mechanism is not.
  - Profile, Skills, Technologies, Experience bullets are aligned to section headings with zero indent.
- Skills/Technologies
  - Rendered as `NAME: description` when `show_desc: true` (configurable `desc_separator`, default `": "`).
  - Group titles (e.g., Platform) are bold and can use background shading via `group_title_bg`; text color uses `group_title_color` or auto‑contrasts against the background.
- Experience
  - Per‑recency bullet controls (most recent first): recent N roles show up to X bullets; prior roles up to Y bullets.
  - Identical header formatting to Education.
- Technologies Section
  - Dedicated section added; pulls from `data.technologies` or the `Technology/Technologies/Tooling` skills group; supports `NAME: description`.
- Metadata
  - Document metadata includes job locations and contact info for searchability; category lists unique locations.
- Page Defaults
  - `page.header_level`: default section heading level.
  - `page.bullets`: `{ glyph: "•" }` with per‑section override. Only `glyph` is honoured.

Template Keys (high‑value)
- Global (page)
  - `header_level`: 1 (default heading level)
  - `bullets.glyph`: e.g., `"•"` — the only bullet key the renderer reads
  - `bullets.style` / `plain_bullets`: **inert.** Still accepted so existing
    templates keep loading, but they select nothing. Bullets are always
    flush‑left paragraphs carrying a literal glyph; Word's `List Bullet`
    style is no longer used anywhere. The layout previously mixed three
    bullet mechanisms whose indents came from different systems and so
    could not be aligned with each other; they were unified into one.
    If you had `style: plain`, that is now the only behaviour — drop the
    key. If you had `style: list`, the glyph is now literal; use `glyph`
    to change it.
  - `margins_in`, `body_pt`, `h1_pt`, `title_pt`, `h1_color`, `h1_bg` (auto‑contrasts heading text if `h1_color` omitted)
- Experience / Education
  - `item_color`, `location_color`, `duration_color`
  - `location_brackets`, `duration_brackets`, `meta_pt`
  - `recent_roles_count`, `recent_max_bullets`, `prior_max_bullets`
  - Experience only (all default to the current behaviour; see `config/template.dates-right.yaml`):
    - `header_layout`: `inline` (default, `Title at Company — [Location] — (Dates)`) or `dates_right` (`Title, Company<TAB>Dates`, dates right-aligned to the text edge, no location, no brackets)
    - `abbreviate_months`: `false` (default); `true` turns `November 2020` into `Nov 2020` in the role dates (other text is untouched)
    - `bullet_hanging_indent`: `false` (default); `true` gives role bullets a hanging indent so wrapped lines align with the text after the glyph
    - `role_space_before_pt`: `0` (default); points of space before each role header after the first
- Skills / Technologies
  - `bullets` (glyph only — `style` and `plain_bullets` are accepted but inert; the standard layout has one bullet mechanism)
  - `show_desc`, `desc_separator`, `group_title_color`
  - `separator`: joins items into one inline paragraph, and only on the
    skills/technologies collapsed path — that is, when `bullets` is falsy.
    With `bullets: true` (what every shipped template sets) it has no effect.
    It is never read for the simple list sections (interests, teaching,
    presentations, certifications, coursework): those always render one bullet
    per item, and a `bullets: false` there is ignored with a warning.
  - `group_title_bg`: shaded background behind group titles; when set, text color auto‑contrasts if `group_title_color` is omitted
  - `priority`/`usefulness` (float 0–1): optional; used with `--min-priority` to include only higher‑importance items

- Optional sections
  - `interests` (Personal Interests): list of strings or dicts `{ text, priority? }`; add to template with `key: interests` and `bullets: true`.
    - Overlay from profile (`interests:` list) or `config/interests.<profile>.yaml`.
  - `presentations` (Public Presentations): list of strings or dicts `{ title?, event?, year?, link?, priority? }`; add to template with `key: presentations`.
    - Overlay from profile (`presentations:` list) or `config/presentations.<profile>.yaml`.
  - `projects` (Notable Projects): list of dicts `{ name, desc?, bullets?, tech?, link?, priority? }`; add to template with `key: projects`.
    - `bullets` may be `list[str]` or `list[{ text, priority? }]` — same coercion as experience bullets.
    - Rendered per project: bold name line (with hyperlink when `link` is set), optional `desc` paragraph, optional bullets (keyword-bolded), optional italic `Tech: ...` line.
    - Overlay from profile (`projects:` list) or `config/projects.<profile>.yaml`.
  - `languages` (Languages): list of strings or dicts `{ name?/language?, level?/proficiency?, priority? }`; add to template with `key: languages`.
    - Overlay from profile or `config/languages.<profile>.yaml`.
  - `coursework` (Selected Coursework): list of strings or dicts `{ name?/course?, desc?, priority? }`; add to template with `key: coursework`.
    - Overlay from profile or `config/coursework.<profile>.yaml`.

Priority‑Based Sizing (optional)
- Add `priority` (or `usefulness`) to any of the following and filter at render time with `--min-priority <cutoff>`:
  - Skills groups: each item may specify `priority: 0.0–1.0`
  - Technologies: each item (string or dict) may specify priority
  - Summary: if provided as a list, items may specify priority; strings default to 1.0
  - Experience: roles can include `priority`; bullets can be strings or dicts with `text/line/name` and an optional `priority`
- Example:
```
skills_groups:
  - title: Technology
    items:
      - name: OpenTelemetry (OTel)
        desc: standards‑based telemetry
        priority: 1.0
      - name: Jira/Atlassian tooling
        desc: workflows and integrations
        priority: 0.6

summary:
  - { text: "Drive SLO adoption", priority: 1.0 }
  - { text: "Automate with Python CLIs", priority: 0.8 }

experience:
  - title: Senior SRE
    company: ExampleCo
    priority: 0.9
    bullets:
      - { text: "Cut MTTR 30% via runbooks", priority: 0.9 }
      - "Built Terraform modules"
```
- Compact render (keep higher‑priority only):
  - `python3 -m resume render --data out/data.json --template config/template.example.yaml --min-priority 0.8 --out out/jane_doe.compact.docx`

Overlays + Filtering
- Overlays (auto‑applied with `--profile <prefix>`) — profile directory search order:
  1. `<config-home>/resume/profiles/<prefix>/` (honours `DANCING_BEAR_CONFIG_HOME` / `XDG_CONFIG_HOME`)
  2. CWD `config/profiles/<prefix>/` (backward compat for existing scripts)
  3. Packaged `src/resume/config/profiles/<prefix>/` (e.g. `sample`, always found)
  - Files within: `profile.yaml` (name/email/phone/location), `skills_groups.yaml` (grouped skills; supports `name` + `desc`), `experience.yaml` (canonical job history list), optional `interests.yaml`, `presentations.yaml`, `projects.yaml`, `languages.yaml`, `coursework.yaml`
  - Legacy flat naming under CWD `config/` (e.g., `profile.<prefix>.yaml`) is still checked as a secondary source.
  - An unrecognised profile name (no directory found and no legacy files) emits a warning on stderr and continues with the base data; it does not exit non-zero unless the base data is also missing.
- Targeted scope (optional):
  - `--filter-skills-alignment` and `--filter-exp-alignment` filter to matched keywords from an alignment JSON; `--filter-*-job` supplies synonyms.

Tidy + Make Targets
- `make tidy-data` / `make tidy-out` — archive/delete older artifacts; `--purge-temp` removes `~$*.docx`, `.DS_Store`.
- `make tidy-temp` — purge only temp/lock files in `_data/` and `out/` using the CLI (`files tidy --purge-temp`).
- `make exp-export` — export `config/experience.$(TIDY_PREFIX).yaml` from `out/$(TIDY_PREFIX)/data.json`.

Tests
- Run local tests for this module only to avoid namespace collisions with parent repos:
  - `python -m unittest discover -s ./tests -p 'test_*.py' -v`

Examples
- Template: `config/template.example.yaml`
- Sample inputs: `examples/linkedin.sample.txt`, `examples/resume.sample.txt`

Profiles & Outputs
- Private profiles live under `<config-home>/resume/profiles/<prefix>/` (resolved per `DANCING_BEAR_CONFIG_HOME` / `XDG_CONFIG_HOME`). The CWD `config/profiles/<prefix>/` path is searched second for backward compat; the packaged `src/resume/config/profiles/<prefix>/` is the third fallback (always found for `sample`).
- A profile directory may contain: `profile.yaml`, `skills_groups.yaml`, `experience.yaml`, `interests.yaml`, `presentations.yaml`, `projects.yaml`, `languages.yaml`, `coursework.yaml`, `structure.yaml`.
- Sample profile lives under `config/profiles/sample/` (packaged); keep private overlays outside the checkout under `<config-home>/resume/profiles/<prefix>/`.
- Outputs are nested by profile in `out/<prefix>/` with conventional names: `data.json`, `summary.md`, `resume.docx`, `structure.json`, `alignment.json`, `style.json`.
- Default profile is `sample`; override with `--profile <prefix>`.

Pipeline Pattern
- `FilterPipeline` in `pipeline.py` provides chainable transforms; filter exceptions propagate naturally (no swallowing).
- `FilterPipeline` takes a `Resume` and returns a `Resume`, converting at its own edges (`to_dict()` in, `Resume.from_dict()` out). Its interior — `overlays.py`, `skills_filter.py`, `experience_filter.py`, `priority.py` — is a **permanent dict domain**, not an unfinished migration: those modules rebuild data with dict spreads and fresh literals that have no safe dataclass equivalent. The round trip is exact, so the conversion changes no output.
- `KeywordMatchResult` (renamed from `MatchResult`) is the canonical match dataclass in `keyword_normalize.py`; `MatchResult` alias retained in `keyword_matcher.py`.
- Output routes through `OutputWriter`; `CLIError` used at all error boundaries.

Internals
- Overlays: `resume/overlays.py` centralizes profile/grouped-skills/experience overlays.
- Priority filtering: `resume/priority.py` applies `--min-priority` cutoff across known lists.
- Build sample DOCX: `make sample-docx` (outputs `out/sample/data.json` and `out/sample/resume.docx`)
- Export experience summary: `make exp-export` (writes `config/experience.$(TIDY_PREFIX).yaml`)

PII Handling
- Use `_data/` (gitignored) for any personal artifacts:
  - Extract to `_data/`: `python3 -m resume extract --resume ~/Downloads/your_resume.docx --out _data/candidate.json`
  - Curate skills YAML: `python3 -m resume candidate-init --data _data/candidate.json --out _data/candidate.yaml --include-experience`
  - Align: `python3 -m resume align --data _data/candidate.yaml --job config/job.yaml --out _data/alignment.json --tailored _data/tailored.json`
  - Render: `python3 -m resume render --data _data/tailored.json --template config/template.example.yaml --structure-from ~/Downloads/your_resume.docx --out _data/your_name.tailored.docx`
- Keep `out/` gitignored for generated artifacts. Use `out/` for curated outputs you want to keep (tracked at repo root policy).
- LinkedIn profiles: real captures go in `_data/profiles/<name>/linkedin.yaml`. Only the redacted `config/linkedin.example.yaml` is committed.
- Two separate rules ignore `_data/`: `src/resume/.gitignore` line 2 (`_data/`, covers the whole tree) and a redundant entry in the root `.gitignore`. Verify with `git check-ignore -v <path>` rather than reading either file alone — the root `.gitignore` has a narrower `profiles_private/` entry that can be misread as the only coverage.
- Do NOT put real profiles in `config/profiles/<name>/`: root `.gitignore` line 107 ignores `config/profiles/*`, so `git add` skips them **silently** unless you pass `-f`. Files there look committed but are not.

LinkedIn Profile Tracking
- Record what a LinkedIn profile says **today** in a YAML following `config/linkedin.example.yaml`, so it can be diffed against the resume.
- Reviewed by `concerns/resume-copy.md` (`linkedin-surface-over-limit`, `linkedin-resume-drift`); copy standards live in `.claude/RESUME_WRITING_GUIDE.md`.
- Track live state, not aspirational copy — drift is only detectable if the file matches the live profile. After editing LinkedIn, update the YAML to match.
- LinkedIn blocks unauthenticated fetches, so captures are usually partial. Tag unreadable fields `unverified` rather than guessing; the drift concern suppresses those and reports only observed differences.

Workflow (skills-first → job → tailored)
- Build skills input:
  - Extract baseline: `python3 -m resume extract --resume ~/Downloads/your_resume.docx --out out/candidate.json`
  - Generate skills YAML: `python3 -m resume candidate-init --data out/candidate.json --out config/candidate.yaml --include-experience`
  - Manually curate `config/candidate.yaml` (focus on keywords; avoid prose)
- Provide a job posting YAML (see example under Job Posting YAML), save as `config/job.yaml`
- Align and tailor:
  - `python3 -m resume align --data config/candidate.yaml --job config/job.yaml --out out/alignment.json --tailored out/tailored.json --max-bullets 4`
- Render tailored DOCX:
  - `python3 -m resume render --data out/tailored.json --template config/template.example.yaml --structure-from ~/Downloads/your_resume.docx --out out/your_name.tailored.docx`

Job Posting YAML
- Minimal example to drive alignment and tailoring:
```
title: Senior SRE
company: ExampleCo
keywords:
  required:
    - skill: Kubernetes
      weight: 3
    - skill: AWS
      weight: 3
  preferred:
    - skill: Grafana
      weight: 2
  soft_skills:
    - Communication
    - Collaboration
  tech_skills:
    - Python
    - Docker
  technologies:
    - EKS
  nice_to_have:
    - skill: Terraform
      weight: 1
  synonyms:
    Kubernetes: [k8s, EKS]
```
- Use `align` to generate an alignment report (matched/missing keywords, experience scores) and an optional `tailored` candidate dataset pruned to matched keywords/bullets.
- Feed `tailored.json` into `render` to produce a keyword-focused DOCX.
Style Corpus
- Put public-safe writing samples in `corpus/`; put personal/private samples under `_data/corpus/`.
- Build a style profile JSON:
  - `python3 -m resume style build --corpus-dir corpus --profile sample`
- Use with summarize/render to bias keyword selection:
  - `python3 -m resume summarize --data out/sample/data.json --style-profile out/sample/style.json --profile sample`
  - `python3 -m resume render --data out/sample/data.json --style-profile out/sample/style.json --template config/template.example.yaml --structure-from ~/Downloads/your_resume.docx --profile sample`
