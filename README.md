# claude-conversation-logger

Keeps a complete local record of Claude Code sessions on Windows, for every project, without per-project setup.

| Part | What it does |
| --- | --- |
| `cc_archive.py` | Background worker. Every 60 s it copies new session data to `~/.claude/cc-archive`, even if a session crashed or never finished. |
| `claude-conversation-logger.js` | `Stop` hook. Writes one Markdown file per turn. |
| `cc_term_record.py` | Optional. `claude-rec` runs Claude Code in a recorded terminal. |

Files are uploaded only after a person approves that exact content. One optional upload is automatic: `SESSION_STATUS.md`, a table of anonymous codes, times and counts for all sessions, with no names, paths or conversation text.

## Install

Needs Python 3.11+, Node.js and, for uploads, the GitHub CLI. No admin rights.

```powershell
./install.ps1   # adds the Stop hook if it is missing
./deploy.ps1    # installs the worker and two scheduled tasks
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

Status pages are in `~/.claude/cc-archive/status`: health, sync, session index and alerts.

The archive contains everything shown to or typed by you, including any secret that appeared in a session. Keep it out of synced folders.

More: [ARCHITECTURE](ARCHITECTURE.md), [ROOT_CAUSE_ANALYSIS](ROOT_CAUSE_ANALYSIS.md), [TEST_REPORT](TEST_REPORT.md), [RECOVERY_GUIDE](RECOVERY_GUIDE.md), [CHANGELOG](CHANGELOG.md)
