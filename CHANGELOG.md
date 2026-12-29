# Changelog

## 2026-12-29.6
- A count of 0, for example a subagent without tool calls, is shown.

## 2026-12-29.5
- Only the new end of a growing session is searched and masked. In a session of 7 MB one more line took 17 s. The text is cut before a heading line, and only if no masked thing can cross the cut. Compared with the whole text at once: 362 real records and thousands of random texts with broken keys, tags and names, identical.
- Gap closed, found by that comparison: a listed name written with escapes was missed if the places with escapes, put side by side, looked like one injected text.

## 2026-12-29.4
- GitHub ends a single write request after about 10 s (HTTP 499). Seen on a slow line with round trips of 350 ms. The upload then changes to three short requests at once, for 10 minutes, instead of failing again and again.

## 2026-12-29.3
- An upload needs two requests, one that writes and one that reads every file back, instead of three to eight. On a slow network each request costs seconds. A lost answer while reading back is asked again without a new commit.

## 2026-12-29.2
- A new line in a session with hundreds of output files is prepared much faster: one search of the task folder instead of one per file.

## 2026-12-29.1
- Wrong hold removed: the own home folder is also recognised when a shell has eaten its backslashes (`C:Usersname...`) or in percent form. A real session had been stopped by it. Names of other accounts and every listed name still hold.
- `LATEST.md` and `INDEX.md` say when the upload of the newest session is stopped, why, and since when. Before, the old text stayed there and looked current.
- New in the record: "Referenced file" and "Loaded file" lines, time, tokens and tool calls of subagents, hits and time of searches, the title of the window, the permission mode.
- A small upload is one request (GraphQL `createCommitOnBranch`) instead of three, so uploads can be more frequent. Looks for new events every 10 s, uploads at most every 15 to 20 s. Unchanged files cost almost nothing.

## 2026-12-28.8
- The status page travels in the same upload as the records. `LIVE.md` links the main files and the folder instead of hundreds of files.

## 2026-12-28.7
- Faster with a real, busy session: fewer and parallel GitHub calls per upload, status pages only when no text is waiting, one file query per round. Before: median 50 s, 95% within 98 s.

## 2026-12-28.6
- The delay counts only what happened after the approval of a project. Older records are a backfill.
- The comparison tool accepts that a progress bar is shown as separate lines.

## 2026-12-28.5
- The check after an upload also works for a session with more than 1000 files (limit of the GitHub contents API; a real session already has 764).
- The scheduled task runs with normal priority. Windows gives such tasks a low one, which slowed uploads while the computer was busy.
- The worker reports that it is alive during long work too, not only at the end of a cycle.

## 2026-12-28.4
- The newest turn and the conversation itself are uploaded before the files of subagents and tools. A real session has more than 700 of those.

## 2026-12-28.3
- Three more key formats are masked.
- `tools/coverage.py` knows de-identified records and reports them apart from full ones.

## 2026-12-28.2
- Big sessions: only files that changed are checked again. A real session with 850 files needed 32 s for every new line, now 5 s; synthetic tests had never been that big.
- The newest session is prepared first, and old records get at most 20 s per cycle, so that a new approval does not delay a running session.
- New optional list `harmless_words.txt`: exact words that contain the letters of a restricted name by chance.

## 2026-12-28.1
- Fewer wrong holds: login, own address, OneDrive folder and name of the computer are replaced instead of holding a session; three or four letters by chance inside encoded data are no mention.
- Closed a gap: restricted names written with `\uXXXX` or `%XX` were not found.
- New optional lists `review_words.txt` and `own_names.txt`; de-identified records are marked and counted apart from full records.
- New commands `projects`, `grant` and `revoke`. An approval is bound to its destination and to at most 92 days.

## 2026-12-27.3
- The delay no longer counts hidden reasoning. It is never uploaded, and Claude Code saves it late with the time at which it began (seen: 48 s), so it looked like a slow upload.

## 2026-12-27.2
- Every start of the worker is written to `computers/CODE-starts.md` with the time of the Windows sign-in and what started it. The next normal sign-in proves the automatic start without a separate test.
- Every hour all uploaded files are compared with GitHub again. A file changed there is uploaded again; a file removed there is only counted, because a person may have removed it on purpose.

## 2026-12-27.1
- Fixed: a message sent while Claude was still working was missing in the readable record (Claude Code stores it as an attachment). Old records were rendered again.
- Fixed: notices of background tasks were shown and counted as prompts of the user. Context that Claude Code adds for the model only is no longer uploaded.
- New `LATEST.md` per project: the newest turn with its complete final reply under one address. New `INDEX.md`: every session with stable links. New `latest.md` per session, with the state of the turn.
- Every entry has the first 8 characters of its id in the heading. New `tools/coverage.py` compares all sessions that may be uploaded with a fresh clone, entry by entry, and checks that excluded sessions are not on GitHub.
- `SESSION_STATUS.md` counts how much of everything recorded is completely on GitHub, separately from engineering progress.
- Running sessions are uploaded before old records that are uploaded again.
- Turn time and hook results are shown; before, these entries were empty.

## 2026-12-27
- Fixed: `SESSION_STATUS.md` said "project not approved" for up to about two minutes for a new session of an approved project. It now says "not yet" until the first upload is confirmed.
- Fixed: `LIVE.md` showed an empty delay after a first upload. The page is written once more after the last upload, with the measured delay.

## 2026-12-24
- New `COMPUTERS.md`: version, program checksum and health of every computer, and the last upload of an old hook. Two computers can share one repository.
- `SESSION_STATUS.md` shows the upload scope and the end of the approval for every project.
- Fixed: separate output files often lacked the last lines of a command, because Claude Code deletes the file when the command ends. The lines are now added from the result in the transcript, or a note says that they may be missing.
- Fixed: false alarm of the watchdog right after the computer woke up.

## 2026-12-23
- Tests: the worker started by the watchdog test is also stopped when Python runs in a virtual environment.
- Near real-time sync: the worker looks every 15 s and uploads all changes in one commit every 30 s, also during an unfinished turn. Before, each file was uploaded at most every 5 minutes.
- New `LIVE.md` per project; progress pages show running calls, background tasks and the time of their last output.
- The delay from event to readable on GitHub is measured for every entry. New `tools/latency.py` measures it from outside.
- The status index says why a session has no full record on GitHub.
- Fixed: a session was held if a random call id contained a short restricted name by chance. Only ids in the exact format of the API are skipped.
- Fixed: a background task that was still running was shown as "no call running"; a session without content was shown as held.
- An outage is retried every 30 s instead of with growing waits.
- Progress pages show dependencies, blocked and next tasks, the phase if given, and failed tool calls.
- The worker writes one line of health data per cycle to `status/metrics.csv`.
- Fixed: `deploy.ps1` left an old worker running if the watchdog had started it. It now also waits until the new worker reports.

## 2026-12-22
- Added the archive worker, watchdog, health check, session index and reviewed outbox.
- Added an automatic, anonymous session status index.
- Added sync of complete session records per project, with review and authorized automatic modes, masking and progress pages.
- Added terminal recording, automatic for PowerShell with `-RecordByDefault`.
- Background command output is archived even if Claude never read it.
- The watchdog restarts a missing worker at once instead of waiting for an old heartbeat.
- Fixed: repeated request entries were counted as extra tools and tasks; an empty new file could not be uploaded.
- Stop hook: complete tool input and output, errors logged, atomic writes, logs moved from `<project>/.claude/conversation-logs` to `~/.claude/cc-archive/turns`.
- `install.ps1` recognises an existing hook in either format and no longer adds it twice.
