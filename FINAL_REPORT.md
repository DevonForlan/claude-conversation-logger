# Final report

Local recording is complete and needs no setup per project. Complete records reach GitHub automatically, tested end to end with a synthetic project. Real projects are not switched to automatic sync, because company policy requires review and authorization first.

The stability run has not reached 60 minutes without a break yet: the computer went to sleep after 41 and 46 minutes. No record was lost. Results: [TEST_REPORT](TEST_REPORT.md). Each requirement: [REQUIREMENTS_TRACEABILITY_MATRIX](REQUIREMENTS_TRACEABILITY_MATRIX.md).

## What changed

- Before: a Stop hook wrote shortened logs and hid its errors.
- Now: a supervised worker keeps full copies, reports its health, recovers by itself and uploads what is allowed.

## Limits

- New text is archived within about 60 seconds. GitHub follows within about 5 more minutes.
- Nothing is archived or uploaded while the computer sleeps. The worker catches up within about a minute after it wakes.
- If the worker is killed, the watchdog restarts it within 5 minutes.
- Output of a command killed before it finished is not in the transcript. It is in the screen recording if it was shown.
- Claude Code folds long output on screen. The transcript archive has the full text.
- Windows already open cannot be recorded afterwards. From cmd or Git Bash, start `claude-rec`.
- Screen recordings and hidden model reasoning are never uploaded.
- Masking finds known patterns only.
- Phase, blockers and next actions come from the task list of the session. Without a task list they are empty.
- Not tested: signing in to Windows, a real usage limit. Partly tested: recording inside VS Code, reading through ChatGPT.
