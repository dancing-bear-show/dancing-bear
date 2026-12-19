Resume Assistant — Patterns

Repo Path
- `cd resume`

Profile Overlay + Nested Outputs
- Use `--profile <prefix>` to apply overlays. Search order (first hit wins):
  1. `<config-home>/resume/profiles/<prefix>/` (honours `DANCING_BEAR_CONFIG_HOME` / `XDG_CONFIG_HOME`)
  2. CWD `config/profiles/<prefix>/` (backward compat)
  3. Packaged `src/resume/config/profiles/<prefix>/` (e.g. `sample`)
- Outputs go to `<data-home>/resume/<prefix>/` (e.g., `data.json`, `resume.docx`, `structure.json`).

One-Page Render (compact)
- `python -m resume render --data out/<prefix>/data.json --template config/template.onepage.yaml --profile <prefix> --structure-from out/<prefix>/structure.json --out out/<prefix>/resume.onepage.docx`

Alignment + Tailored Render (example)
- Align: `python -m resume align --data out/example_user/data.json --job config/job.rbc.yaml --out out/example_user/alignment.rbc.json --tailored out/example_user/tailored.rbc.json --profile example_user`
- Render with filters: `python -m resume render --data out/example_user/data.json --template config/template.onepage.yaml --profile example_user --structure-from out/example_user/structure.json --filter-skills-alignment out/example_user/alignment.rbc.json --filter-exp-alignment out/example_user/alignment.rbc.json --min-priority 0.9 --out out/example_user/resume.rbc.onepage.docx`

Experience Export
- `python -m resume experience export --data out/<prefix>/data.json --out config/experience.<prefix>.yaml --max-bullets 8 --profile <prefix>`

Style Profile
- Build: `python -m resume style build --corpus-dir corpus --profile <prefix>` → writes `out/<prefix>/style.json`
- Use: add `--style-profile out/<prefix>/style.json` to render/summarize.

Tidy
- Archive/delete: `python -m resume files tidy --dir _out --prefix <prefix> --suffixes .json,.docx --keep 3`
- Purge temp: `python -m resume files tidy --dir _out --purge-temp`
