# Changelog

## 2026-12-23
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
