# Recovery guide

- **Is it working?** `python $a health`, or read `status/HEALTH_STATUS.md` and `status/ALERTS.md`.
- **Restart the worker:** `Start-ScheduledTask ClaudeArchiveWorker`
- **Rebuild the index:** stop both tasks, rename `state.db`, start the worker. Files whose source still exists are copied again. Keep the old `raw` folder if sources have been deleted.
- **An upload keeps failing:** see `errors.jsonl`. After a sign-in problem run `gh auth login`; the worker retries by itself.
- **Undo the Stop hook change:** restore `claude-conversation-logger.js.bak` in `~/.claude/hooks`.
- **Uninstall:** `Unregister-ScheduledTask ClaudeArchiveWorker, ClaudeArchiveWatchdog`, then remove the Stop hook entry from `settings.json`. The archive folder stays until you delete it.
- **Disk use:** nothing is deleted automatically.
