# Changelog

## 2026-12-22
- Added the archive worker, watchdog, health check, session index and reviewed outbox.
- Added an automatic, anonymous session status index.
- Added opt-in terminal recording.
- Stop hook: complete tool input and output, errors logged, atomic writes, logs moved from `<project>/.claude/conversation-logs` to `~/.claude/cc-archive/turns`.
- `install.ps1` recognises an existing hook in either format and no longer adds it twice.
