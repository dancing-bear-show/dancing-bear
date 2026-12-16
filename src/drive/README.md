# Drive CLI

Upload, organize, and share files on Google Drive. Uploads keep the original
format; conversion to a Google format is opt-in.

```
./bin/drive upload resume.pdf resume.docx --folder Resumes --dry-run
./bin/drive upload resume.pdf --folder Resumes --overwrite    # same file id and link
./bin/drive upload notes.docx --convert docs
./bin/drive upload resume.pdf --share anyone                  # view-only link
./bin/drive mkdir Resumes [--parent-id ID]                    # idempotent
./bin/drive share FILE_ID --anyone                            # or --email E [--role reader]
./bin/drive list [--folder-id ID] [--limit 20]
```

Every command prints rows (`--format json|table|csv|yaml`, default json). `--dry-run`
on `upload`, `mkdir`, and `share` prints the plan and makes no API calls.

## Auth

Add a profile to `~/.config/credentials.ini`, then pass `--profile NAME`:

```ini
[drive.personal]
credentials = /path/to/google_credentials.json
token = /path/to/drive_token.json
```

The first run opens a browser consent screen and writes the token (mode 0600).
The scope is `drive.file`, so only files this app creates are visible: `list`,
`--overwrite`, and `mkdir` lookups see only those. Use a token file separate from
Gmail's; a token without the Drive scope is refused rather than overwritten.

## Sharing

The default role is `reader`. `--anyone` creates a `type: anyone` permission and
accepts only `reader` or `commenter`. `--email` accepts `writer` when asked and
sends Drive's notification email.
