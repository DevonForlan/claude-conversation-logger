# Architecture

```
Claude Code -> ~/.claude/projects/*.jsonl -> worker (15 s) -> raw/ + md/ + status/
                                                 ^
                      watchdog task (5 min) -----+  restarts it if it is gone

sync_projects.json -> masked records -> review or auto -> GitHub -> read back
outbox/pending -> a person approves -> outbox/approved -> worker -> GitHub -> read back -> outbox/synced
```

- **The worker polls transcripts instead of relying on hooks.** `Stop` does not run after a user interrupt, API errors raise `StopFailure` instead, and behaviour on a crash or closed window is not documented.
- **The raw copy is the record.** Anthropic documents the transcript format as internal and changeable, so the byte copy stays correct even if the Markdown rendering needs an update.
- **It outlives the source.** Claude Code deletes transcripts after 30 days by default; the archive does not.
- **Checkpoints** are in SQLite. Data is written at the checkpoint position, so a crash cannot duplicate or lose lines. A rewritten transcript starts a new `.gen2` file.
- **One worker** at a time, held by an operating-system lock that Windows releases if the process dies.
- **Retries** survive restarts. Session records are retried every 30 s, so that an outage adds little delay; if GitHub asks to slow down, the wait doubles up to 15 minutes. Other uploads wait up to one hour. The 1st, 2nd, 4th, 8th ... failure is a line in `errors.jsonl`.
- **Session records** go up together, one commit for everything that changed, at most every 30 s and also in the middle of a turn. If someone else pushed in between, the commit is built again on top of theirs. A file counts as synced only after the branch was read back and the content hash matches.
- **Delay is measured, not assumed.** For every transcript entry the worker stores its time stamp, commit time and read-back time. `health` and `metrics.csv` show median, 95% and longest delay of the last hour. `tools/latency.py` measures the same from outside.
- **LIVE.md** is the entry page of a project: every session, whether a call or background task is still running and since when, and a direct link to every file. The last line of an output file that is still being written is left out until it is complete, because half a secret would not be recognised. Approval is tied to the file's SHA-256.

- **Long records** are split at 200 KB. Finished parts never change, so only the last part and `progress.md` are uploaded again. Restricted names are searched before masking, so a mask cannot hide one.
- **Measurements**: every cycle adds one line to `status/metrics.csv`. A gap means the computer or the worker was not running.
- **The status index** covers every project without setup. It is rebuilt from counters, uploaded at most every 2 minutes and only when something changed. It also says why a session has no full record on GitHub. `status/SESSION_INDEX.md` shows locally which code is which session. A second table gives the upload scope of every project and when its approval ends.
- **Several computers**: each one writes only its own file `computers/CODE.json` (version, checksum of the program, health, counters) and rebuilds `COMPUTERS.md` from all of them, every 15 minutes or 2 minutes after a change. A computer cannot report that it is off, so the page shows the age of each report.

## What each layer records

| | Transcript archive | Screen recording |
| --- | --- | --- |
| Prompts, replies, tool calls and results, timestamps | yes | as drawn on screen |
| Subagents, background tasks, large tool output files | yes | only what is shown |
| Output of a command that was killed before finishing | no | if it was shown |
| Every line of long output | yes | no, Claude Code folds it on screen |
| Permission and trust prompts, banners, progress text | no | yes |
| Sessions covered | all | started from PowerShell, or with `claude-rec` |

Claude Code has no supported way to record its screen from outside, and an already open window cannot be recorded afterwards. In PowerShell, `claude` is an alias to a small native launcher. A PowerShell function would swallow the `--` argument. If there is no terminal or recording cannot start, Claude Code runs without it. Recordings stay on this computer and are never uploaded. Hidden model reasoning is left out of the Markdown.
