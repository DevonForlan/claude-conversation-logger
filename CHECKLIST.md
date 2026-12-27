# Checklist

Done and tested:

- [x] Root cause confirmed with evidence
- [x] Complete local records without truncation, also for background tasks and subagents
- [x] New projects and sessions are recorded without setup
- [x] History backfilled and compared byte for byte
- [x] Errors are logged; worker, retries, watchdog and health check run without Claude Code
- [x] Screen recording starts by itself for sessions started from PowerShell
- [x] Complete records sync automatically for an authorized project (synthetic project, real GitHub)
- [x] Records of other projects wait for one approval command
- [x] Secrets masked; sessions that mention restricted names are held
- [x] Recovery on real GitHub: network, login, rejected push, killed worker
- [x] Several sessions and projects at once, no duplicates
- [x] Anonymous status of all sessions on GitHub
- [x] 60-minute stability run
- [x] Readable on GitHub within 60 s while Claude Code is still working
- [x] ChatGPT read a [test record](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/be2740/output-b8w74je8i-0001.md) on GitHub and quoted three lines of it
- [x] Screen recording inside VS Code starts by itself (session c403df)
- [x] Automatic sync measured again in the [test project](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/8408e5/session-0001.md)
- [x] Separate output files include the last lines of a command, or say that lines may be missing
- [x] Uploads stop when the approval of a project ends (seen live on 2026-12-24)
- [x] New sessions synced by themselves, including the end of the output (2026-12-24)
- [x] Version and health per computer, upload scope per project
- [x] Killed worker and outage repeated with the final version
- [x] Real usage limits, API errors and compactions are archived completely
- [x] VS Code session in the approved test project synced automatically; ChatGPT read it ([159014](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/159014/session-0001.md), 2026-12-27)
- [x] Status page no longer calls a new session of an approved project "not approved"

Open:

- [ ] Automatic start after signing in to Windows: configured, needs one sign-out (not done yet on 2026-12-27)
- [ ] Second computer: replace the old hook, which uploads without the filter of this logger, and install this version
- [ ] Automatic sync of real projects: needs authorization under company policy
- [x] Restricted diagnostics task: anonymised progress page on GitHub

Every requirement with its evidence: [REQUIREMENTS_TRACEABILITY_MATRIX](REQUIREMENTS_TRACEABILITY_MATRIX.md)
