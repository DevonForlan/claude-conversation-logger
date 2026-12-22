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
- [ ] 60-minute stability run

Open:

- [ ] Automatic start after signing in to Windows: configured, needs one sign-out
- [ ] Screen recording in a new VS Code terminal: configured, not tried
- [ ] ChatGPT opens the test records: needs the owner's ChatGPT account
- [ ] Automatic sync of real projects: needs authorization under company policy
- [ ] Restricted diagnostics task: paused by the owner

Every requirement with its evidence: [REQUIREMENTS_TRACEABILITY_MATRIX](REQUIREMENTS_TRACEABILITY_MATRIX.md)
