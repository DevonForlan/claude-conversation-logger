# Requirements traceability matrix

2026-12-27. Implementation status: IMPLEMENTED, PARTIALLY_IMPLEMENTED or NOT_IMPLEMENTED. Test status: VERIFIED (evidence exists), PARTIAL (tested in part, the rest is named), NOT_TESTED or BLOCKED.

55 requirements: 50 VERIFIED, 2 PARTIAL, 0 NOT_TESTED, 3 BLOCKED.

## 1. Root cause and compatibility

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R01 | Cause of the repeated failures confirmed with evidence | IMPLEMENTED | VERIFIED | ROOT_CAUSE_ANALYSIS.md | - | - |
| R02 | Hook events, transcript format and crash behaviour checked against official documentation | IMPLEMENTED | VERIFIED | ROOT_CAUSE_ANALYSIS.md, ARCHITECTURE.md | Check again after Claude Code updates; the transcript format is internal | - |

## 2. Complete local record

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R03 | Prompts, replies, tool calls and parameters, stdout, stderr, exit codes, times | IMPLEMENTED | VERIFIED | TEST_REPORT 01-06 | - | - |
| R04 | No fixed-length truncation | IMPLEMENTED | VERIFIED | TEST_REPORT 02, 04 | - | - |
| R05 | Background tasks, including raw output Claude never read | IMPLEMENTED | VERIFIED | TEST_REPORT 07, 41; test_background_output_is_archived_while_it_grows | Output deleted within 15 s of being written can be missed; the result is still in the transcript | - |
| R06 | Subagents | IMPLEMENTED | VERIFIED | TEST_REPORT 08 | - | - |
| R07 | Task list and task state | IMPLEMENTED | VERIFIED | TEST_REPORT 25 | - | - |
| R08 | Compaction, API errors and usage limits | IMPLEMENTED | VERIFIED | Real cases in the local records: 60 usage limit errors, 5 other API errors, 25 compactions, all archived. TEST_REPORT 35 | - | - |
| R09 | Session resumed, restarted or killed | IMPLEMENTED | VERIFIED | TEST_REPORT 15, 16 | - | - |
| R10 | New projects need no setup | IMPLEMENTED | VERIFIED | TEST_REPORT 23 | - | - |
| R11 | History backfilled without loss | IMPLEMENTED | VERIFIED | TEST_REPORT 18 | - | - |
| R12 | Dependencies between tasks | IMPLEMENTED | VERIFIED | TEST_REPORT 29 | - | - |

## 3. Terminal capture

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R13 | Recording starts by itself for new sessions started from PowerShell | IMPLEMENTED | VERIFIED | TEST_REPORT 24a | Started from cmd or Git Bash: use claude-rec | - |
| R14 | Windows Terminal | IMPLEMENTED | VERIFIED | TEST_REPORT 24b | - | - |
| R15 | Large output, stderr, screen updates, Chinese input | IMPLEMENTED | VERIFIED | TEST_REPORT 24c | - | - |
| R16 | Long command, background task and subagent on screen | IMPLEMENTED | VERIFIED | TEST_REPORT 24d | - | - |
| R17 | Window closed or process killed | IMPLEMENTED | VERIFIED | TEST_REPORT 24b, 24d | - | - |
| R18 | VS Code terminal | IMPLEMENTED | VERIFIED | TEST_REPORT 24e, 40: real VS Code terminal, recorder started by itself, synced automatically in the approved project | - | - |
| R19 | Every line of long tool output on screen | NOT_IMPLEMENTED | BLOCKED | - | - | Claude Code folds long output on screen; the transcript archive has the full text |
| R20 | Recording a window that is already open | NOT_IMPLEMENTED | BLOCKED | - | - | Not supported by Windows or Claude Code; the transcript is still archived |

## 4. Hooks and error handling

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R21 | Global hooks kept, not registered twice, other hooks untouched | IMPLEMENTED | VERIFIED | Settings compared with the backup | - | - |
| R22 | Logger errors are recorded and never stop Claude Code | IMPLEMENTED | VERIFIED | Hook test; test_retry_after_failures | - | - |

## 5. Sync to GitHub

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R23 | Separate worker with stored queue, retries, growing delays and one-instance lock | IMPLEMENTED | VERIFIED | TEST_REPORT 11-13, 26 | - | - |
| R24 | Complete non-sensitive records sync automatically for authorized projects | IMPLEMENTED | VERIFIED | TEST_REPORT 25, synthetic project | - | - |
| R25 | Automatic sync of real projects | IMPLEMENTED | BLOCKED | sync_projects.json; review mode works today | Add authorized_by, authorization_ref and valid_until per project | Company policy requires review and authorization before conversation content leaves the company |
| R26 | Changes only: finished parts are not uploaded again | IMPLEMENTED | VERIFIED | test_authorized_project_syncs_everything_incrementally | - | - |
| R27 | No duplicates | IMPLEMENTED | VERIFIED | TEST_REPORT 26 | - | - |
| R28 | Counted as synced only after the remote bytes match | IMPLEMENTED | VERIFIED | TEST_REPORT 21 | - | - |
| R29 | Several sessions and projects do not overwrite each other | IMPLEMENTED | VERIFIED | TEST_REPORT 26d | - | - |
| R30 | Anonymous status of every session | IMPLEMENTED | VERIFIED | TEST_REPORT 23 | - | - |
| R31 | ChatGPT can read the test records | IMPLEMENTED | VERIFIED | Owner's report of 2026-12-23: ChatGPT quoted LAT-T7L-1 to LAT-T7L-3 from [this record](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/be2740/output-b8w74je8i-0001.md); the lines match the file. TEST_REPORT 34 | - | - |

## 6. Data protection

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R32 | Per-project levels: not listed, review, auto | IMPLEMENTED | VERIFIED | test_review_mode_and_expired_authorization_wait | - | - |
| R33 | Passwords, tokens, keys, cookies, personal data masked | IMPLEMENTED | VERIFIED | TEST_REPORT 20 | Pattern-based, so unknown formats can pass; review a project before switching it to auto | - |
| R34 | Client names or work outside the project hold the whole session | IMPLEMENTED | VERIFIED | TEST_REPORT 20 | Keep restricted_terms.txt up to date | - |

## 7. Health and stability

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R35 | Watchdog restarts a dead worker | IMPLEMENTED | VERIFIED | TEST_REPORT 13, 27 | - | - |
| R36 | Health and sync status, alerts | IMPLEMENTED | VERIFIED | HEALTH_STATUS.md, SYNC_STATUS.md | Alerts are written to a file; there is no pop-up | - |
| R37 | 60 minutes without a break | IMPLEMENTED | VERIFIED | TEST_REPORT 27, 31e, STABILITY_60MIN_A.csv, STABILITY_60MIN_B.csv | - | - |
| R38 | Recovery after network, login and push failures | IMPLEMENTED | VERIFIED | TEST_REPORT 26 | - | - |
| R39 | Resumes after being idle or asleep | IMPLEMENTED | VERIFIED | TEST_REPORT 28 | - | - |
| R40 | Starts after signing in to Windows | IMPLEMENTED | PARTIAL | Logon trigger registered; start by the same task and by the watchdog tested; the sign-in itself not (TEST_REPORT 17, checked again on 2026-12-27) | Sign out and in once, then run health | Would close the work in progress |

## 8. Progress index

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R41 | Start, current task, percentage, completed, running and pending tasks, last activity | IMPLEMENTED | VERIFIED | progress.md in the test records | - | - |
| R42 | Failed calls, blocked tasks, phase, next actions | IMPLEMENTED | VERIFIED | TEST_REPORT 29 | Phase appears only if the task list contains one | - |

## 9. Documents and paused work

| ID | Requirement | Implementation | Test | Evidence | Remaining work | Blocker |
| --- | --- | --- | --- | --- | --- | --- |
| R43 | Requested documents | IMPLEMENTED | VERIFIED | This repository | - | - |
| R44 | Restricted diagnostics task: local record and anonymous status | IMPLEMENTED | VERIFIED | TEST_REPORT 22 | - | - |
| R45 | Restricted diagnostics task: anonymised progress document on GitHub | IMPLEMENTED | VERIFIED | cc-status/progress in the private repository, requested by the owner | - | - |
| R49 | Records are readable on GitHub within 60 s while Claude Code is still working | IMPLEMENTED | VERIFIED | TEST_REPORT 31 | - | - |
| R50 | Delay measured per event: median, 95%, longest, lost | IMPLEMENTED | VERIFIED | TEST_REPORT 31, tools/latency.py | - | - |
| R51 | Unfinished commands and background tasks shown as running, with last output time | IMPLEMENTED | VERIFIED | TEST_REPORT 32 | - | - |
| R52 | Status page says why a session has no full record | IMPLEMENTED | VERIFIED | TEST_REPORT 48; test_index_says_why_there_is_no_detail | - | - |
| R53 | Separate output files include the end of the output | IMPLEMENTED | VERIFIED | TEST_REPORT 41, 45 | - | - |
| R54 | Version and health of several computers | IMPLEMENTED | PARTIAL | TEST_REPORT 46: one real computer, two in the isolated test | Install on the second computer | Access to that computer |
| R55 | Upload scope of every project is visible | IMPLEMENTED | VERIFIED | TEST_REPORT 47 | - | - |
| R46 | Remote conflict: two writers at once | IMPLEMENTED | VERIFIED | TEST_REPORT 26d: 2 real HTTP 409 answers, both recovered | - | - |
| R47 | Health is measured continuously | IMPLEMENTED | VERIFIED | status/metrics.csv, one line per cycle | - | - |
| R48 | An update replaces every running worker | IMPLEMENTED | VERIFIED | TEST_REPORT 30 | - | - |
