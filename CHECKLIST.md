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

Open:

- [ ] Automatic start after signing in to Windows: configured, needs one sign-out
- [ ] Screen recording inside VS Code: works with its start command, not tried in VS Code itself
- [ ] ChatGPT quotes a test record: reported by the owner, no evidence kept yet
- [ ] Automatic sync of real projects: needs authorization under company policy
- [x] Restricted diagnostics task: anonymised progress page on GitHub

Every requirement with its evidence: [REQUIREMENTS_TRACEABILITY_MATRIX](REQUIREMENTS_TRACEABILITY_MATRIX.md)
