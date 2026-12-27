# Test report

2026-12-22 to 27, Windows 11, Claude Code 2.1.355 to 2.1.358. "Isolated" = `python -m unittest discover tests` (42 tests, temporary folders, simulated GitHub). "Live" = real synthetic sessions with the deployed worker.

| ID | Test | Result | Evidence |
| --- | --- | --- | --- |
| 01 | Normal conversation | PASS | Live |
| 02 | Long prompt | PASS | Isolated, 120,000 characters intact |
| 03 | Long-running command | PASS | Live, 45 s; the call is on disk while it runs, its output only once it ends |
| 04 | Large stdout | PASS | Live 108,894 bytes; isolated 500,000 |
| 05 | stderr | PASS | Live (Claude Code may merge it into the result text); isolated |
| 06 | Failed command and exit code | PASS | Live, exit code 7 |
| 07 | Background task | PASS | Live; raw output file also archived |
| 08 | Subagent | PASS | Live, separate transcript archived |
| 09 | Several sessions at once | PASS | Live 4; isolated 9 |
| 10 | Several projects at once | PASS | Live 3; isolated 3 |
| 11 | Network down | PASS | Isolated; real GitHub, see 26a |
| 12 | Push rejected or corrupted | PASS | Isolated; real GitHub, see 26b and 26c |
| 13 | Worker killed | PASS | Isolated, and live through the scheduled watchdog |
| 14 | Session ends normally | PASS | Live |
| 15 | Session killed | PASS | Live; prompt and tool call kept, output of the unfinished command is not in the transcript |
| 16 | Session resumed in a new process | PASS | Live |
| 17 | Starts after Windows sign-in | NOT TESTED | Checked again on 2026-12-27: the last sign-in is still the one of 2026-12-22 14:26, before the installation. The trigger is registered and enabled. The Windows event log has no sign-in start (event 119) of the logger's tasks yet; this event will be the evidence |
| 18 | History backfill | PASS | Live, 521 of 521 files identical |
| 19 | No duplicates | PASS | Isolated; real GitHub, see 26 |
| 20 | Sensitive-text filter | PASS | Isolated: secrets and personal data masked; restricted names and work outside the project hold the session |
| 21 | Remote check | PASS | Real GitHub. Absent before approval, identical after: [approved file](https://github.com/DevonForlan/claude-conversation-logs/commit/31cf849689f39059db1d60d4857c4a4ff4e405ec), [approved session](https://github.com/DevonForlan/claude-conversation-logs/commit/d3ceb3e667f280284e82dd3f4196e0d3b364a76d) |
| 22 | Restricted project progress | PASS | Counts and codes only, read back from GitHub |
| 23 | New project without setup | PASS | Live: a new folder appeared in the GitHub status index by itself |
| 24a | Recording starts by itself in PowerShell | PASS | Live. `--`, piped input and exit codes also reach Claude unchanged |
| 24b | Windows Terminal, window closed abruptly | PASS | Live; recorded up to the close, text version made by the worker |
| 24c | Heavy output, stderr, screen updates, Chinese input | PASS | Synthetic program: 60,000 of 60,000 lines |
| 24d | 20 s command, stderr, background task, subagent; killed during a command | PASS | Live |
| 24e | VS Code terminal | PASS | Live, session c403df, started by the owner in VS Code on 2026-12-23 at 17:00. The recorder started by itself (process chain: Code.exe, PowerShell, recorder, claude) and recorded prompt, command output and reply. The archived transcript is byte for byte identical |
| 25 | Automatic sync of complete records | PASS | Real GitHub, synthetic project: [conversation](https://github.com/DevonForlan/claude-conversation-logs/commit/f05daf50970edb30c14d08a409e9615cd89bd68e), [12,000 lines of output](https://github.com/DevonForlan/claude-conversation-logs/commit/d751e8a921d956284ad6221d7ce581860efeb782), [subagent](https://github.com/DevonForlan/claude-conversation-logs/commit/fdfbd856b7efc3025d4fb926810dacccfc9103c5), [background task](https://github.com/DevonForlan/claude-conversation-logs/commit/e28435a540de9ca741c749b4825eb716df6220e6), [tasks](https://github.com/DevonForlan/claude-conversation-logs/commit/0a2c932ae471e6446d1ab206afd2721cab76ff64) |
| 26a | Network down, then back | PASS | Real GitHub: [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/b01a3016b8189c0c778c09bf9d698e31c3c9e0ee) |
| 26b | Login fails, then works | PASS | Real GitHub: [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/2c4a162ac939ac8be53f570e6e866e4d2aaf5e20) |
| 26c | Push rejected, then accepted, same worker process | PASS | Real GitHub: [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/44ceb6f0994635cea3b35278f6307e4a59eba4d3) |
| 26d | 6 sessions in 3 projects, worker killed after 2 of 12 uploads | PASS | Real GitHub, including 2 real write conflicts (HTTP 409) that were retried: [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/dda4e54c2d2b1f3ce96f3acce8fd1c7d00eb3647) |
| 27 | 60 minutes without a break | PASS | Fourth run, 2026-12-23 10:14 to 11:15, previous version: 61 minutes, 59 checks, largest gap 72 s, never a file behind, damaged or failing: [STABILITY_60MIN_A.csv](STABILITY_60MIN_A.csv). Before that two runs of 41 and 46 minutes, then the computer went to sleep (idle; lid closed). Nothing failed to upload. At most 2 files were behind, while a deliberately killed worker was down for 4 minutes; 0 missing at the end. All 4,600 lines of the 5 sessions in run 2 were found in a fresh clone. CPU 1.6 % on average, memory 10-37 MB. A third run was stopped after one minute because the computer was low on memory. Data of runs 1-3: [STABILITY.csv](STABILITY.csv) |
| 28 | Idle and sleep | PASS | Live: sessions after 15 and 25 idle minutes were synced; after 35 minutes asleep the next [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/f2661961a769) came 6 s after waking |
| 29 | Progress page: dependencies, blocked and next tasks, failed calls | PASS | Isolated and live, [commit](https://github.com/DevonForlan/claude-conversation-logs/commit/e3776d58d5577bb31844882b1d964f5118da505d) |
| 30 | Update while a worker restarted by the watchdog is running | PASS | Failed first: the old version kept running. Fixed in `deploy.ps1`, which now waits for the new worker |
| 31a | Readable on GitHub during an unfinished turn; three writers at once | PASS | 67 events, median 29 s, 95% within 46 s, longest 52 s, 0 lost |
| 31b | Worker killed for 15 s | PASS | 67 events, longest 47 s, 0 lost |
| 31c | GitHub unreachable for 30 s (simulated) | PASS | 0 lost, longest 77 s including the outage. First try took 119 s; retries were made faster |
| 31d | Three rounds in one session, 9,000 lines, two more sessions | PASS | Longest 52 s; all 9,000 lines found in a fresh clone |
| 31e | 60 minutes of continuous events with the installed version | PASS | Second attempt, 12:22 to 13:25: 63 minutes, 64 checks, largest gap 73 s, never a file behind or failing ([STABILITY_60MIN_B.csv](STABILITY_60MIN_B.csv)). 3,352 of 3,352 events on GitHub, no duplicates, 204 of 204 files identical. Event to commit: median 19 s, longest 35 s. Event to readable, three samples: median 28 s, 95% within 41 s, longest 48 s. The first attempt (11:16) failed: one of the sessions was held completely, 215 of 2,063 events, see 33 |
| 32 | Running command and background task shown as running | PASS | Failed first: a background task was shown as "no call running". Fixed and repeated |
| 33 | A random call id must not count as a restricted name | PASS | Found by the first 60-minute run. After the fix the 215 missing events arrived; real mentions still hold the session (test_random_call_id_is_not_a_mention) |
| 34 | ChatGPT reads a record on GitHub | PASS | Reported by the owner on 2026-12-23: ChatGPT opened [output-b8w74je8i-0001.md](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/be2740/output-b8w74je8i-0001.md) and quoted LAT-T7L-1, LAT-T7L-2 and LAT-T7L-3. Compared with the file on GitHub (blob aed664c6266f): identical |
| 35 | Real usage limits, API errors and compactions | PASS | Checked in the existing local records, nothing provoked: 60 of 60 usage limit errors, 5 of 5 other API errors and 25 of 25 compactions are in the archive with the same bytes and appear in the readable copy |
| 36a | Final version: worker killed for 15 s | PASS | Real GitHub, 67 measurements of 37 events, 0 lost, median 28 s, 95% within 55 s, longest 61 s |
| 36b | Final version: GitHub unreachable for 30 s (simulated) | PASS | Same events, 0 lost, median 38 s, 95% within 68 s, longest 74 s including the outage |
| 36c | Final version: installed worker killed, restarted by the scheduled watchdog | PASS | New worker reported 30 s after the kill, which was 24 s before the next watchdog run. In the worst case it takes 5 minutes. Health OK afterwards |
| 37 | Tests leave no worker behind | PASS | Failed first: with the Python of a virtual environment one test worker kept running (temporary data only). Fixed in the test; 6 repeats with two Pythons and the full suite left none |
| 38 | Session c403df has no full record on GitHub | PASS | As designed: its project is not approved for upload. Local capture was complete. Replayed locally as if it had run in the test project, with uploads switched off: the filter releases it, so the missing approval is the only cause |
| 39 | Automatic sync in the approved test project, nothing pushed by hand | PASS | 2026-12-23 17:06, [session 8408e5](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/8408e5/session-0001.md): 33 measurements of 18 events, 0 lost, median 30 s, longest 41 s. The first lines were readable about 30 s before the running command ended |
| 40 | A session typed in VS Code syncs automatically | PASS | 2026-12-27 15:58, [session 159014](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/159014/session-0001.md), typed by the owner in VS Code. The owner reports that ChatGPT read the prompt, the PowerShell command, the tool call, the output LOGGER-VSCODE-TEST-20261227 and the reply on GitHub. Checked on the computer: the transcript is byte for byte identical, both files on GitHub equal the local ones, the screen recording contains the marker. 6 of 6 events arrived, nothing was pushed by hand. Delay until read back from GitHub: 21 s for the reply, 28 s for the prompt. The 13 s in the owner's report end at the time printed on LIVE.md, which is written before the upload |
| 41 | Last lines of separate output files | PASS | Failed first: 97 of 115 comparable output files on this computer ended early, because Claude Code deletes the file when a command ends. The conversation file always had the full result. Now the missing lines are added from that result, or a note says that they may be missing. Checked on the real records of the test project: 7 completed, 2 with a note (nothing had been read before the command ended), 57 unchanged. The corrected files reached GitHub on 2026-12-24, 8 s after the approval was renewed |
| 42 | Expired approval stops uploads | PASS | Live, 2026-12-24: the approval of the test project ended the day before. 9 corrected files were prepared and wait for a person, none was uploaded |
| 43 | No false alarm after sleep | PASS | Failed first: the watchdog reported an old heartbeat 3 times on 2026-12-24 right after waking. It now gives the worker one cycle. The new test fails with the old version. After 13.7 hours of sleep everything was archived, nothing behind |
| 44 | Two new sessions, captured and synced without help | PASS | Real GitHub, installed version, 2026-12-24 14:30: [9e940c](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/9e940c/session-0001.md) and [b6a4ce](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/b6a4ce/session-0001.md). 87 measurements of 47 events, 0 lost. Conversation: median 27 s, longest 44 s. Output files: median 34 s, longest 55 s. Transcripts byte for byte identical on the computer |
| 45 | End of the output on GitHub | PASS | Same sessions: all 40 lines followed in the separate files arrived (3 of 15 were missing the day before). [Foreground](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/9e940c/output-b9utjj36k-0001.md) ends with LAT-W1-99, [second](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/b6a4ce/output-bffdpdq13-0001.md) with LAT-W2-399, [background](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/b6a4ce/output-bhvef7x13-0001.md) with LAT-W2-99 and the exit code |
| 46 | Several computers | PARTIAL | Isolated: two computers do not overwrite each other, an old version and a silent computer are marked, a restricted label is refused. Live: one computer reports in [COMPUTERS.md](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/COMPUTERS.md). Not tried with a second real computer |
| 47 | Upload scope per project | PASS | Isolated and live: [SESSION_STATUS.md](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/SESSION_STATUS.md), second table. One project is automatic, two need a person, all others are status only |
| 48 | Status of a new session of an approved project | PASS | Failed first: for 2 min 16 s SESSION_STATUS.md said "project not approved" for session 159014, although its project is approved, because the page was written before the session had been assigned to its project. The upload was not affected. Now the records go first and the page says "not yet" until the first upload is confirmed. The new test fails with the old version. LIVE.md also showed an empty delay after a first upload; it now says so and adds the delay once the session is quiet. Live with the installed version: [session 9f51fc](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/logger-e2e/9f51fc/session-0001.md), 6 of 6 events, longest 39 s |

Tests 31, 36a and 36b used real sessions and real GitHub, measured by `tools/latency.py`. Direct links to every record, with event, disk, commit and read-back time: [live-sync-test-records.md](https://github.com/DevonForlan/claude-conversation-logs/blob/main/cc-status/progress/live-sync-test-records.md).

In test 26 every record was on GitHub exactly once afterwards and every file was identical. The first live run found three faults that the simulation had missed; they are in the changelog.

The filter finds known patterns. It does not replace the human review.
