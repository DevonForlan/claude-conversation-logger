# Architecture

```
Claude Code -> ~/.claude/projects/*.jsonl -> worker (60 s) -> raw/ + md/ + status/
                                                 ^
                      watchdog task (5 min) -----+  restarts it if the heartbeat is old

outbox/pending -> a person approves -> outbox/approved -> worker -> GitHub -> read back -> outbox/synced
```

- **The worker polls transcripts instead of relying on hooks.** `Stop` does not run after a user interrupt, API errors raise `StopFailure` instead, and behaviour on a crash or closed window is not documented.
- **The raw copy is the record.** Anthropic documents the transcript format as internal and changeable, so the byte copy stays correct even if the Markdown rendering needs an update.
- **It outlives the source.** Claude Code deletes transcripts after 30 days by default; the archive does not.
- **Checkpoints** are in SQLite. Data is written at the checkpoint position, so a crash cannot duplicate or lose lines. A rewritten transcript starts a new `.gen2` file.
- **One worker** at a time, held by an operating-system lock that Windows releases if the process dies.
- **Retries** double from 60 s up to one hour and survive restarts. Every failure is a line in `errors.jsonl`.
- **Uploads** use the GitHub contents API, one file per commit. GitHub rejects a write based on an old version, and the worker retries with the current one. A file counts as synced only after the remote bytes match. Approval is tied to the file's SHA-256.

- **The status index** covers every project without setup. It is rebuilt from counters, uploaded at most every 10 minutes and only when something changed. `status/SESSION_INDEX.md` shows locally which code is which session.

## What each layer records

| | Transcript archive | `claude-rec` |
| --- | --- | --- |
| Prompts, replies, tool calls and results, timestamps | yes | as drawn on screen |
| Subagents, background tasks, large tool output files | yes | only what is shown |
| Output of a command that was killed before finishing | no | if it was shown |
| Permission and trust prompts, banners, progress text | no | yes |
| Sessions covered | all | only those started with `claude-rec` |

Claude Code has no supported way to record its screen from outside, and an already open window cannot be recorded afterwards. The wrapper is opt-in because replacing the `claude` command could stop Claude Code from starting. Hidden model reasoning is left out of the Markdown.
