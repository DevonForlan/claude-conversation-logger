# claude-conversation-logger

A Claude Code `Stop` hook that keeps a running Markdown log of each conversation turn, written into the project you're working in — not buried in a global history file.

## Features

- Registers globally once, then logs every project's Claude Code sessions automatically — no per-project setup
- Each turn gets its own file at `<project>/.claude/conversation-logs/<date>_<session-id>_turn<NNN>.md`, right next to the code it's about — no single file grows without bound across a long session
- Only ever reads the new turn each time (never re-renders the whole transcript), so it stays cheap even in long sessions
- Records what the user asked, what Claude said, and a one-line summary of each tool call/result — `thinking` blocks are intentionally excluded
- Fails silently: a logging hook should never be able to break your session, so any error just results in that turn not being logged

## Requirements

- Node.js on PATH
- Claude Code CLI

## Install

```powershell
git clone https://github.com/<your-username>/claude-conversation-logger.git
cd claude-conversation-logger
./install.ps1
```

This copies `claude-conversation-logger.js` to `~/.claude/hooks/` and adds a `Stop` hook entry to `~/.claude/settings.json`. It merges into your existing settings — any other hooks or settings you already have are left untouched.

**Tip:** add `.claude/conversation-logs/` to each project's `.gitignore` so the logs don't get committed alongside your code.

## How it works

- Claude Code sets `CLAUDE_PROJECT_DIR` in the hook process's environment to the active project's root — the script uses that, and only that, to decide where to write. If it's unset, it does nothing rather than guess or fall back to a global location.
- On each `Stop` event it reads the session's transcript file (`transcript_path` from the hook's stdin JSON), diffs it against how much it already logged for that session (tracked in `.claude/conversation-logs/.state/<session-id>.json`), and writes just the new turn to a fresh file — never appends to a previous one.
- Tool calls are summarized as `ToolName({...truncated input...})`, tool results as a truncated one-liner — enough to reconstruct what happened without bloating the log.

## Uninstall

1. Remove the `Stop` hook entry pointing at `claude-conversation-logger.js` from `~/.claude/settings.json`
2. Delete `~/.claude/hooks/claude-conversation-logger.js`
3. Optionally delete the `.claude/conversation-logs/` folder from any projects you no longer want logs in
