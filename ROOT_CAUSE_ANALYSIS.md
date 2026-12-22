# Root cause analysis

1. **Sync stopped because the project folder moved.** The approved-folder list used exact paths. After the desktop moved into a cloud-synced folder, no project matched, so sessions were treated as unclassified and kept in a local staging area. This is a deliberate safety rule, but nothing reported it. Evidence: routing log entries `PENDING / UNROUTED`, and no sync errors at the time.
2. **Windows file-swap failures lost hook events.** `os.replace` raised `PermissionError` 17 times when another process held the target. It now retries.
3. **The Stop hook hid failures.** `main().catch(() => process.exit(0))` dropped the error. It now writes to `errors.jsonl`.
4. **The Stop hook shortened data** to 160 and 200 characters. Removed.
5. **Everything depended on hooks,** so an unfinished session was only partly recorded. The worker no longer needs them.
6. **Logs were written into project folders,** some of which are cloud-synced. They now go to `~/.claude/cc-archive`.

Not the cause: GitHub sign-in, hook registration, the Claude Code version.
