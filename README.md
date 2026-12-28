# claude-conversation-logger

Keeps a complete local record of Claude Code sessions on Windows, for every project, without per-project setup.

| Part | What it does |
| --- | --- |
| `cc_archive.py` | Background worker. Every 15 s it copies new session data to `~/.claude/cc-archive`, even if a session crashed or never finished. |
| `claude-conversation-logger.js` | `Stop` hook. Writes one Markdown file per turn. |
| `cc_term_record.py` | Optional. Records the screen of interactive sessions. With `deploy.ps1 -RecordByDefault`, `claude` in PowerShell is recorded automatically; elsewhere use `claude-rec`. |

Session records are uploaded per project, see [Sync complete records](#sync-complete-records). Single files need a person's approval. One optional upload covers every project automatically: `SESSION_STATUS.md`, a table of anonymous codes, times and counts for all sessions, with no names, paths or conversation text.

## Install

Needs Python 3.11+, Node.js and, for uploads, the GitHub CLI. No admin rights.

```powershell
./install.ps1   # adds the Stop hook if it is missing
./deploy.ps1    # installs the worker and two scheduled tasks; add -RecordByDefault for screen recording
```

For screen recording, first run: `python -m venv ~/.claude/cc-archive/venv; ~/.claude/cc-archive/venv/Scripts/pip install pywinpty`

## Use

```powershell
$a = "$env:USERPROFILE\.claude\cc-archive\bin\cc_archive.py"
python $a health                          # exit code 0 = healthy
python $a search "text"
python $a show SESSION_ID
python $a pending                         # files waiting for review
python $a approve NAME --reviewer YOU     # the worker uploads it and checks the remote copy
```

To turn uploads on, create `~/.claude/cc-archive/sync_target.json`:

```json
{"repo": "OWNER/PRIVATE-REPO", "dir": "cc-status", "branch": "main", "status_index": true}
```

List names that must never be uploaded in `~/.claude/cc-archive/restricted_terms.txt`, one per line. Approval is refused until that file exists.

## Read on GitHub

For every project with automatic sync:

- `LATEST.md`: the newest turn, with the complete final reply. Always the same address.
- `INDEX.md`: all sessions with links that do not change.
- `LIVE.md`: what is running now, and the measured delay.
- `../computers/CODE-starts.md`: starts of the logger on a computer, and whether a Windows sign-in started it.
- `CODE/session-0001.md`: the complete conversation of a session. Long ones continue in `session-0002.md`.

`python tools/coverage.py out.json` compares every session that may be uploaded with a fresh clone of the repository.

## Several computers

Every computer reports its version and health to `COMPUTERS.md` in the private repository. Computers appear as codes; `python $a health` shows the code of the computer you are on.

On the first computer keep the configuration above. On every other Windows computer:

1. Clone this repository and run `install.ps1` and `deploy.ps1`.
2. Copy `restricted_terms.txt` from the first computer by an approved way. Without it nothing with session content is released.
3. Create `sync_target.json` as above, and add `"primary": false`, so that the status page of the first computer is not overwritten. `"label": "laptop 2"` is optional and is shown on GitHub.
4. Do not copy `sync_projects.json`. Without it only anonymous status is uploaded; approve projects per computer.
5. If an older hook uploads conversations by itself, remove its entries from `~/.claude/settings.json` (keep a copy of the file). With `"legacy_dir": "logs"` on the first computer, `COMPUTERS.md` shows when an old hook last wrote.
6. Check that the computer appears in `COMPUTERS.md` with health OK.

To update a computer: `git pull`, then `deploy.ps1`. `COMPUTERS.md` marks computers with an older version. The worker and the scheduled tasks support Windows only.

## Sync complete records

List projects in `~/.claude/cc-archive/sync_projects.json`. Projects that are not listed stay on this computer.

```json
{"projects": [{"path": "C:/work/my-project", "name": "my-project", "mode": "review",
               "authorized_by": "", "authorization_ref": "", "valid_until": ""}]}
```

| Mode | What happens |
| --- | --- |
| `review` | Records are prepared locally. `review NAME` lists them, `approve-project NAME --reviewer YOU` uploads them as they are now. Later changes need a new approval. |
| `auto` | New records are uploaded without asking, within about a minute, also while Claude Code is still working. Needs all three authorization fields; after `valid_until` it falls back to `review`. |

To write down an approval that a person has given (`--path` again for a project that was moved):

```
python $a projects
python $a grant my-project --path C:/work/my-project --by "WHO" --ref "WHERE IT IS WRITTEN" --until 2027-03-01
python $a revoke my-project
```

`projects` writes `projects.json` (local only): every recorded session per folder, and what would hold it. `grant` binds the approval to the repository in `sync_target.json` and to at most 92 days. After it, new, open, continued and old sessions of the project follow by themselves; Claude Code is not restarted. An approval never overrides the content rules:

| Local file | Effect |
| --- | --- |
| `restricted_terms.txt` | A session with one of these names is held. Names written with `\uXXXX` or `%XX` are found too. |
| `review_words.txt` (optional) | A session with one of these words is held until a person has looked and the approval names the word (`--reviewed-word`). |
| `harmless_words.txt` (optional) | Exact words that contain the letters of a restricted name by chance, such as a public domain. They are no mention. |
| `own_names.txt` (optional) | Names of your own organisation. Only these can be replaced with `[NAME]`, and only if the approval says so (`--mask-name`). Such a record is marked as de-identified and is never counted as a full record. |

The names of the computer itself (home and OneDrive folder, login, own address, computer name) are always replaced and hold nothing.

Each session gets a `progress.md` page and its full text. Passwords, tokens, keys and personal data are masked. A session is held back completely if it contains a restricted name or worked outside the project folder. The masks find known patterns only, so read a project's records once before switching it to `auto`.

`verify-project NAME` compares every uploaded file with GitHub and prints its commit URL.

Status pages are in `~/.claude/cc-archive/status`: health, sync, session index and alerts.

The archive contains everything shown to or typed by you, including any secret that appeared in a session. Keep it out of synced folders.

To start one session without screen recording: `$env:CC_NO_RECORD = 1`. To turn recording off, delete the marked line in `$PROFILE`.

More: [REQUIREMENTS](REQUIREMENTS_TRACEABILITY_MATRIX.md), [ARCHITECTURE](ARCHITECTURE.md), [ROOT_CAUSE_ANALYSIS](ROOT_CAUSE_ANALYSIS.md), [TEST_REPORT](TEST_REPORT.md), [RECOVERY_GUIDE](RECOVERY_GUIDE.md), [CHANGELOG](CHANGELOG.md)
