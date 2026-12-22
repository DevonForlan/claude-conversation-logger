#!/usr/bin/env node
'use strict';
const fs = require('fs');
const os = require('os');
const path = require('path');

// Global Stop hook: this file is shared across every project, so it must
// never guess a project root from its own location. The ONLY source of
// truth is CLAUDE_PROJECT_DIR, which Claude Code sets to the active
// project's root for the hook's spawned process. If it's missing, there is
// no project context to log against — do nothing and exit clean. Never
// fall back to writing under this file's own directory (~/.claude).
const PROJECT_ROOT = process.env.CLAUDE_PROJECT_DIR;

// Logs hold complete tool output, so they are kept out of the project folder:
// that folder may be inside OneDrive or a git repository.
const ROOT = process.env.CC_ARCHIVE_ROOT || path.join(os.homedir(), '.claude', 'cc-archive');
const ERROR_LOG = path.join(ROOT, 'errors.jsonl');
let currentSession = '';

// A failure must not disturb the session, but it must leave a trace.
function logError(err) {
  try {
    fs.mkdirSync(ROOT, { recursive: true });
    fs.appendFileSync(ERROR_LOG, JSON.stringify({
      timestamp: new Date().toISOString(), component: 'stop-hook', session_id: currentSession,
      error_type: (err && err.name) || 'Error', error_message: String((err && err.message) || err).slice(0, 500),
      retry_count: 0, recovery_status: 'next_stop_retries_from_checkpoint',
    }) + '\n');
  } catch (e) { process.stderr.write('conversation logger: ' + e.message + '\n'); }
}

// Write to a temporary file first so a killed process never leaves half a file.
function writeAtomic(file, text) {
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, text);
  fs.renameSync(tmp, file);
}

const REAL_MESSAGE_TYPES = new Set(['user', 'assistant']);

function readStdin() {
  return new Promise((resolve) => {
    let raw = '';
    let settled = false;
    // Safety net: if stdin never closes, don't hang until the hook timeout
    // silently kills us. Resolve with whatever we have and move on. This
    // timer MUST be cleared once 'end' fires — an unref'd pending timer
    // keeps Node alive, so without clearing it every run would wait out
    // the full 4s even after finishing all real work in milliseconds.
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      resolve(raw);
    }, 4000);
    process.stdin.on('data', (chunk) => { raw += chunk; });
    process.stdin.on('end', () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(raw);
    });
  });
}

function toolResultText(content) {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content.map((b) => {
      if (b && typeof b.text === 'string') return b.text;
      if (b && b.type === 'tool_reference' && b.tool_name) return `[tool_reference:${b.tool_name}]`;
      return b && b.type ? `[${b.type}]` : '';
    }).join('\n');
  }
  return content === undefined ? '' : JSON.stringify(content);
}

// Use a fence longer than any run of backticks inside the text.
function fenced(text) {
  const longest = (String(text).match(/`+/g) || []).reduce((n, m) => Math.max(n, m.length), 2);
  const f = '`'.repeat(longest + 1);
  return `${f}\n${text}\n${f}`;
}

// Walk the new transcript entries for one turn and split them into plain
// user text, plain assistant text, and a flat list of tool-action summaries.
// Thinking blocks are intentionally dropped — we only keep what the user
// actually asked and what Claude actually said/did.
function extractTurn(entries) {
  const userTexts = [];
  const assistantTexts = [];
  const toolActions = [];
  let lastTimestamp = null;

  for (const entry of entries) {
    if (!entry || entry.isSidechain || !REAL_MESSAGE_TYPES.has(entry.type)) continue;
    const msg = entry.message;
    if (!msg) continue;
    if (entry.timestamp) lastTimestamp = entry.timestamp;

    const blocks = Array.isArray(msg.content)
      ? msg.content
      : (typeof msg.content === 'string' ? [{ type: 'text', text: msg.content }] : []);

    for (const b of blocks) {
      if (!b || !b.type) continue;
      if (entry.type === 'user' && b.type === 'text' && b.text) {
        userTexts.push(b.text);
      } else if (entry.type === 'user' && b.type === 'tool_result') {
        toolActions.push(`Result${b.is_error ? ' (error)' : ''}:\n${fenced(toolResultText(b.content))}`);
      } else if (entry.type === 'assistant' && b.type === 'text' && b.text) {
        assistantTexts.push(b.text);
      } else if (entry.type === 'assistant' && b.type === 'tool_use') {
        toolActions.push(`${b.name}:\n${fenced(JSON.stringify(b.input || {}, null, 1))}`);
      }
      // 'thinking' blocks: intentionally skipped, never logged.
    }
  }

  return { userTexts, assistantTexts, toolActions, lastTimestamp };
}

function renderTurnMarkdown(turnNumber, timestamp, turn) {
  const lines = [];
  lines.push(`## Turn ${turnNumber} — ${timestamp}`);
  lines.push('');
  if (turn.userTexts.length) {
    lines.push('**User:**');
    lines.push('');
    lines.push(turn.userTexts.join('\n\n'));
    lines.push('');
  }
  if (turn.assistantTexts.length) {
    lines.push('**Claude:**');
    lines.push('');
    lines.push(turn.assistantTexts.join('\n\n'));
    lines.push('');
  }
  if (turn.toolActions.length) {
    lines.push('**Tool actions:**');
    lines.push('');
    for (const t of turn.toolActions) lines.push(t, '');
    lines.push('');
  }
  lines.push('---');
  lines.push('');
  return lines.join('\n');
}

async function main() {
  // Hard requirement: no project context, no logging, no fallback location.
  if (!PROJECT_ROOT) return;

  const raw = await readStdin();

  let input = {};
  input = JSON.parse(raw);

  const transcriptPath = input.transcript_path || input.transcriptPath;
  const sessionId = input.session_id || input.sessionId || 'unknown-session';
  currentSession = sessionId;
  if (!transcriptPath || !fs.existsSync(transcriptPath)) throw new Error('transcript not found');

  const project = path.basename(path.dirname(transcriptPath));
  const LOG_DIR = path.join(ROOT, 'turns', project);
  const STATE_DIR = path.join(LOG_DIR, '.state');

  const content = fs.readFileSync(transcriptPath, 'utf8');
  // Ignore an unfinished last line; the next Stop picks it up.
  const rawLines = content.slice(0, content.lastIndexOf('\n') + 1).split('\n').filter((l) => l.length > 0);

  fs.mkdirSync(STATE_DIR, { recursive: true });
  const stateFile = path.join(STATE_DIR, sessionId + '.json');
  let state = null;
  if (fs.existsSync(stateFile)) {
    try { state = JSON.parse(fs.readFileSync(stateFile, 'utf8')); } catch (e) { state = null; }
  }
  if (!state) {
    state = { lastIndex: 0, turn: 0 };
  }

  // Only ever parse what's new since the last Stop event for this session —
  // JSON.parse-ing lines we've already processed gets expensive as a long
  // session's transcript grows, so slice the raw lines BEFORE parsing.
  const newRawLines = rawLines.slice(state.lastIndex);
  if (newRawLines.length === 0) return;

  const newEntries = newRawLines.map((l) => { try { return JSON.parse(l); } catch (e) { return null; } });
  const turn = extractTurn(newEntries);
  state.lastIndex = rawLines.length;

  // A turn can be all tool activity with no new user/assistant text (e.g. a
  // Stop that fires mid-flight). Still worth recording the tool actions, but
  // skip entirely if there's truly nothing to show.
  if (!turn.userTexts.length && !turn.assistantTexts.length && !turn.toolActions.length) {
    writeAtomic(stateFile, JSON.stringify(state));
    return;
  }

  state.turn += 1;
  const timestamp = turn.lastTimestamp || new Date().toISOString();
  const dateStr = new Date().toISOString().slice(0, 10);
  const turnLabel = String(state.turn).padStart(3, '0');
  // One file per turn instead of appending to a single ever-growing session
  // file — keeps each log small and lets old turns be cleaned up individually.
  const logFilePath = path.join(LOG_DIR, `${dateStr}_${sessionId}_turn${turnLabel}.md`);

  fs.mkdirSync(LOG_DIR, { recursive: true });

  const header = [
    `Session: ${sessionId}`,
    `Project: ${PROJECT_ROOT}`,
    '',
    '',
  ].join('\n');
  // The checkpoint moves only after the log file is safely on disk.
  writeAtomic(logFilePath, header + renderTurnMarkdown(state.turn, timestamp, turn));
  writeAtomic(stateFile, JSON.stringify(state));
}

main().catch((err) => {
  // A logging hook must never break the session, so the exit code stays 0.
  logError(err);
  process.exit(0);
});
