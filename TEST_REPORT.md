# Test report

2026-12-22, Windows 11, Claude Code 2.1.355. "Isolated" = `python -m unittest discover tests` (18 tests, temporary folders, simulated GitHub). "Live" = real synthetic sessions with the deployed worker.

| ID | Test | Result | Evidence |
| --- | --- | --- | --- |
| 01 | Normal conversation | PASS | Live |
| 02 | Long prompt | PASS | Isolated, 120,000 characters intact |
| 03 | Long-running command | PASS | Live, 45 s; the call is on disk while it runs, its output only once it ends |
| 04 | Large stdout | PASS | Live 108,894 bytes; isolated 500,000 |
| 05 | stderr | PASS | Live (Claude Code may merge it into the result text); isolated |
| 06 | Failed command and exit code | PASS | Live, exit code 7 |
| 07 | Background task | PASS | Live |
| 08 | Subagent | PASS | Live, separate transcript archived |
| 09 | Several sessions at once | PASS | Live 4; isolated 9 |
| 10 | Several projects at once | PASS | Live 3; isolated 3 |
| 11 | Network down | PASS | Isolated |
| 12 | Push rejected or corrupted | PASS | Isolated |
| 13 | Worker killed | PASS | Isolated, and live through the scheduled watchdog |
| 14 | Session ends normally | PASS | Live |
| 15 | Session killed | PASS | Live; prompt and tool call kept, output of the unfinished command is not in the transcript |
| 16 | Session resumed in a new process | PASS | Live |
| 17 | Starts after Windows sign-in | NOT TESTED | Would have closed the user's work; the trigger is registered |
| 18 | History backfill | PASS | Live, 521 of 521 files identical |
| 19 | No duplicates | PASS | Isolated |
| 20 | Sensitive-text filter | PASS | Isolated, 8 kinds of text |
| 21 | Remote check | PASS | Live, session status commit read back and compared; approved files use the same upload code but were only tested with the simulated GitHub |
| 22 | Restricted project progress | PASS | Counts and codes only, read back from GitHub |

The filter finds known patterns. It does not replace the human review.
