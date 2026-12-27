# Final report

Local recording is complete and needs no setup per project. Complete records reach GitHub automatically, tested end to end with a synthetic project. Real projects are not switched to automatic sync, because company policy requires review and authorization first.

Records are readable on GitHub while Claude Code is still working: in a 63-minute run all 3,352 events arrived, normally within 48 seconds. ChatGPT read one of these records on GitHub and quoted three lines of it (2026-12-23, reported by the owner; the lines match the file). The previous version also passed a 61-minute run. Earlier runs ended after 41 and 46 minutes because the computer went to sleep; no record was lost. Results: [TEST_REPORT](TEST_REPORT.md). Each requirement: [REQUIREMENTS_TRACEABILITY_MATRIX](REQUIREMENTS_TRACEABILITY_MATRIX.md).

## What changed

- Before: a Stop hook wrote shortened logs and hid its errors.
- Now: a supervised worker keeps full copies, reports its health, recovers by itself and uploads what is allowed.

## Limits

- New text is archived within about 15 seconds and is normally readable on GitHub within 60 seconds. An outage adds its own length: with the final version the longest delay was 61 s when the worker was down for 15 s, and 74 s when GitHub was unreachable for 30 s.
- A reply that is still being typed and the result of a running command are not on disk yet, so they cannot be uploaded. The page says what is still running.
- A restricted name holds a session from the moment it appears. In automatic mode, earlier parts of that session may already be uploaded, so only projects without client content may be automatic.
- Nothing is archived or uploaded while the computer sleeps. The worker catches up within about a minute after it wakes.
- If the worker is killed, the watchdog restarts it within 5 minutes.
- Output of a command killed before it finished is not in the transcript. It is in the screen recording if it was shown.
- Claude Code folds long output on screen. The transcript archive has the full text.
- Windows already open cannot be recorded afterwards. From cmd or Git Bash, start `claude-rec`.
- Screen recordings and hidden model reasoning are never uploaded.
- Masking finds known patterns only.
- Phase, blockers and next actions come from the task list of the session. Without a task list they are empty.
- Not tested: signing in to Windows. A session typed in VS Code inside the approved test project synced by itself and was read by ChatGPT (2026-12-27).
