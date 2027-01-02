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
The scope is `drive.file`, which Google grants per OAuth client, not per tool:
`list`, `--overwrite`, and `mkdir` lookups see the files created or opened through
the client in `credentials.json`. That includes files other tools made with the
same client, such as Slides decks. Files you made in the Drive UI stay hidden, so
`--folder NAME` won't find a folder created there; pass its ID with `--folder-id`. Use a token file separate from
Gmail's; a token without the Drive scope is refused rather than overwritten.

## Sharing

The default role is `reader`. `--anyone` creates a `type: anyone` permission and
accepts only `reader` or `commenter`. `--email` accepts `writer` when asked and
sends Drive's notification email unless `--no-notify` is given (also on
`upload --share EMAIL`).

## Publishing from generators

`slides generate`, `sheets generate` and `diagrams render` accept
`--publish google [--folder-id ID | --update FILE_ID] [--publish-dry-run] [--profile NAME]`,
implemented in `drive/publish.py`. Slides and sheets are converted to Google formats; diagrams are not.
- The local file is always written first. If the upload fails it stays in place and the command exits non-zero: 5 for transport/API errors, otherwise the error's own code (e.g. 2 for a rejected `--update`).
- `--publish-dry-run` prints a `would-upload` line and makes no API calls.
- `--folder-id`, `--update`, `--profile` and `--publish-dry-run` without `--publish` exit 2, as do `--update` with `--folder-id` and an empty ID.
- `--update` replaces the file in place and refuses a MIME-type mismatch with the existing file.

## Batch uploads

If a file in a multi-file `upload` fails, the batch stops. Rows for files already
uploaded are printed, followed by an `action: error` row (path and message), and the
exit code is non-zero. Re-run with only the remaining files.
