#!/usr/bin/env python3
"""Local, lossless archive of Claude Code sessions, run by a background worker that does not depend on hooks.

Why polling: hooks do not run when a session is killed, runs out of quota mid-turn or never reaches Stop. The session
transcripts under ~/.claude/projects are written continuously by Claude Code itself, so the worker copies those.

  raw/       byte copy of every transcript, subagent transcript and stored tool result (never truncated, never pruned)
  md/        readable rendering of the same data (hidden model reasoning is left out)
  status/    HEALTH_STATUS.md, SYNC_STATUS.md, SESSION_INDEX.md, health.json, ALERTS.md
  outbox/    files that may leave this computer: pending/ -> (a person approves) -> approved/ -> synced/

Files leave this computer only after a person approved that exact content (the approval is tied to its SHA-256).
The automatic uploads are SESSION_STATUS.md and COMPUTERS.md: anonymous codes, versions, times and counts in a fixed layout, never
any text from a session. They are off unless sync_target.json contains "status_index": true.

Complete session records can be synced per project (sync_projects.json). Default is "review": one command approves everything
staged so far. "auto" needs a recorded authorization with an expiry date, otherwise the project falls back to review.

Commands: worker | once | watchdog | health | show SID | search TEXT | pending | approve NAME --reviewer WHO
          review PROJECT | approve-project PROJECT --reviewer WHO | verify-project PROJECT
"""
import tempfile
import argparse, base64, datetime as dt, hashlib, json, os, platform, re, shutil, sqlite3, subprocess, sys, time
from pathlib import Path

HOME = Path.home()
ROOT = Path(os.environ.get("CC_ARCHIVE_ROOT") or HOME / ".claude" / "cc-archive")
SRC = Path(os.environ.get("CC_ARCHIVE_SRC") or HOME / ".claude" / "projects")
TASKS = Path(os.environ.get("CC_ARCHIVE_TASKS") or Path(tempfile.gettempdir()) / "claude")    # raw output of background commands
VERSION = "2026.12.29.6"                                  # raise with every release; COMPUTERS.md compares computers by it
FORMAT = 15                                               # raise when rendering, counting or staging rules change: everything is made again from raw/
SETTINGS = Path(os.environ.get("CC_ARCHIVE_SETTINGS") or HOME / ".claude" / "settings.json")
INTERVAL = float(os.environ.get("CC_ARCHIVE_INTERVAL") or 10)
FULL_EVERY = min(60.0, INTERVAL * 6)                      # health check, status pages, recordings
STALE_S = max(180.0, INTERVAL * 3)
ACTIVE_S = 15 * 60
INDEX_EVERY = float(os.environ.get("CC_ARCHIVE_INDEX_EVERY") or 120)
INDEX_DAYS = 14
COMPUTER_EVERY = float(os.environ.get("CC_ARCHIVE_COMPUTER_EVERY") or 900)
DETAIL_EVERY = float(os.environ.get("CC_ARCHIVE_DETAIL_EVERY") or 20)    # one commit for all changes; GitHub allows about 500 writes an hour, one small commit is one write
PART = 200_000                                            # bytes; only the last part of a session is uploaded again
MAX_FILES, MAX_BYTES = int(os.environ.get("CC_ARCHIVE_MAX_FILES") or 100), 4_000_000                      # per commit
SMALL = int(os.environ.get("CC_ARCHIVE_SMALL") or 300_000)    # bytes; up to this size a commit is one single request
FINISH_S = float(os.environ.get("CC_ARCHIVE_FINISH_S") or 600)
AUDIT_EVERY = float(os.environ.get("CC_ARCHIVE_AUDIT_EVERY") or 3600)
STAGE_S = float(os.environ.get("CC_ARCHIVE_STAGE_S") or 20)      # preparing old records may take this long per cycle
INDEX_NAME = "SESSION_STATUS.md"
MAX_BACKOFF = 3600
TAIL = 4096
NOWIN = 0x08000000 if os.name == "nt" else 0
RAW, MD, STATUS, OUTBOX = ROOT / "raw", ROOT / "md", ROOT / "status", ROOT / "outbox"
ERRORS, BEAT = ROOT / "errors.jsonl", ROOT / "heartbeat.json"


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def log_error(component, ex, session="", retry=0, recovery="will_retry"):
    rec = {"timestamp": now(), "component": component, "session_id": session, "error_type": type(ex).__name__,
           "error_message": str(ex)[:500], "retry_count": retry, "recovery_status": recovery}
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(ERRORS, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def replace_retry(tmp, dst, tries=8):
    """os.replace fails with PermissionError on Windows while a scanner or reader holds the target open."""
    for i in range(tries):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * 2 ** i)


def write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    replace_retry(tmp, path)


class SingleInstance:
    """OS-level lock: released by Windows even if the process is killed, so it can never go stale."""

    def __init__(self, name):
        self.path = ROOT / name
        self.f = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(self.path, "a+b")
        try:
            self.f.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.f.close()
            self.f = None
            return False

    def release(self):
        if self.f:
            self.f.close()
            self.f = None


def db():
    ROOT.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(ROOT / "state.db", timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
      PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS files(rel TEXT PRIMARY KEY, size INT, mtime INT, off INT DEFAULT 0, gen INT DEFAULT 1,
        tail TEXT DEFAULT '', md_off INT DEFAULT 0, at TEXT);
      CREATE TABLE IF NOT EXISTS fails(key TEXT PRIMARY KEY, n INT, next_at REAL, last TEXT);
      CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, project TEXT, started TEXT, last TEXT, prompts INT DEFAULT 0,
        tools INT DEFAULT 0, tool_errors INT DEFAULT 0, api_errors INT DEFAULT 0, compactions INT DEFAULT 0,
        subagents INT DEFAULT 0, tasks TEXT DEFAULT '{}');
      CREATE TABLE IF NOT EXISTS outbox(name TEXT PRIMARY KEY, sha TEXT, reviewer TEXT, approved_at TEXT, state TEXT,
        commit_sha TEXT, verified_at TEXT);
      CREATE TABLE IF NOT EXISTS staged(sid TEXT PRIMARY KEY, project TEXT, mark TEXT, state TEXT, redactions INT, at TEXT);
      CREATE TABLE IF NOT EXISTS detail(path TEXT PRIMARY KEY, sid TEXT, project TEXT, sha TEXT, approved_sha TEXT DEFAULT '',
        reviewer TEXT DEFAULT '', synced_sha TEXT DEFAULT '', commit_sha TEXT DEFAULT '', verified_at TEXT DEFAULT '', bytes INT);
      CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, sid TEXT, project TEXT, ts REAL, seen_at REAL, committed_at REAL, synced_at REAL, commit_sha TEXT);
      CREATE INDEX IF NOT EXISTS events_sid ON events(sid, synced_at);
      CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
    """)
    return c


def get(c, key, default=""):
    r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def put(c, key, value):
    c.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, str(value)))


def epoch(iso):
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


# ---------------------------------------------------------------- retry bookkeeping (survives restarts)
def due(c, key):
    r = c.execute("SELECT next_at FROM fails WHERE key=?", (key,)).fetchone()
    return not r or r["next_at"] <= time.time()


def failed(c, key, component, ex, session="", longest=MAX_BACKOFF):
    r = c.execute("SELECT n FROM fails WHERE key=?", (key,)).fetchone()
    n = (r["n"] if r else 0) + 1
    c.execute("INSERT OR REPLACE INTO fails VALUES(?,?,?,?)",
              (key, n, time.time() + min(longest, INTERVAL * 2 ** min(n - 1, 10)), f"{type(ex).__name__}: {ex}"[:300]))
    c.commit()
    if n & (n - 1) == 0:                                  # 1st, 2nd, 4th, 8th ... failure; a long outage must not fill the log
        log_error(component, ex, session, n)


def succeeded(c, key, component, session=""):
    r = c.execute("SELECT n FROM fails WHERE key=?", (key,)).fetchone()
    if r:
        c.execute("DELETE FROM fails WHERE key=?", (key,))
        log_error(component, RuntimeError("recovered after earlier failures"), session, r["n"], "recovered")


# ---------------------------------------------------------------- rendering
def _text(content):
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if isinstance(b, dict):
            out.append(b.get("text") or (f"[{b.get('type')}]" if b.get("type") != "text" else ""))
    return "\n".join(out)


def _fence(s):
    s = str(s)
    f = "`" * max(3, max((len(m) for m in re.findall(r"`+", s)), default=0) + 1)
    return f"{f}\n{s}\n{f}\n"


def origin(e):
    o = e.get("origin") or (e.get("attachment") or {}).get("origin")
    return (o.get("kind") if isinstance(o, dict) else o) or "human"


def prompt_text(e):
    """What a person typed, or None. A message sent while Claude is working is stored as an attachment, not as a user entry."""
    a = e.get("attachment") or {}
    if e.get("type") == "attachment" and a.get("type") == "queued_command" and not a.get("isMeta") and origin(e) == "human":
        return _text(a.get("prompt"))
    if e.get("type") != "user" or e.get("isMeta") or e.get("isCompactSummary") or origin(e) != "human":
        return None
    content = (e.get("message") or {}).get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else [b for b in content or [] if isinstance(b, dict)]
    if any(b.get("type") == "tool_result" for b in blocks) or not blocks:
        return None
    text = _text(blocks)
    return None if text.startswith("<local-command-") else text


def only_thinking(e):
    """Hidden reasoning is never shown or uploaded. Claude Code also saves it late, with the time at which it began, so it must not count as a delay."""
    content = (e.get("message") or {}).get("content")
    return e.get("type") == "assistant" and isinstance(content, list) and all(isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking") for b in content)


def heading(e):
    """Title of a text entry that is not a reply. Text that Claude Code adds for the model only is not shown (None)."""
    if e.get("isCompactSummary"):
        return "### Summary made by a compaction"
    if e.get("isMeta") and origin(e) == "human":
        return None
    if origin(e) != "human":
        return f"#### Notice: {re.sub('[^a-z-]', '', origin(e))}"
    return "### User" if prompt_text(e) is not None else "#### Local command output"


# Numbers that the screen shows at the end of a call: time, tokens and calls of a subagent, hits of a search, size of a page
NUMBERS = ("totalDurationMs", "totalTokens", "totalToolUseCount", "durationMs", "durationSeconds", "searchCount", "code", "bytes", "numFiles", "numLines", "numMatches", "truncated", "timedOut")
PATHS = {"compact_file_reference": "Referenced file", "nested_memory": "Loaded file"}


def render(e):
    """Every heading ends with the first 8 characters of the entry's id, so that both sides can be compared entry by entry."""
    ts, kind, out = e.get("timestamp", ""), e.get("type"), []
    if e.get("uuid"):
        ts += " · id " + str(e["uuid"])[:8]
    msg = e.get("message") or {}
    content = msg.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
    if kind == "user":
        for b in blocks:
            if b.get("type") == "text":
                title = heading(e)
                out.append(f"{title} · {ts}\n\n{b.get('text', '')}\n" if title else f"#### Context added by Claude Code, not shown to the user · {ts}\n\n(kept in the local copy only)\n")
            elif b.get("type") in ("image", "document"):
                out.append(f"#### Attached {b['type']} · {ts}\n\n(kept in the local copy only)\n")
            elif b.get("type") == "tool_result":
                r = e.get("toolUseResult")
                out.append(f"#### Tool result{' (error)' if b.get('is_error') else ''} · {ts} · {b.get('tool_use_id', '')}\n")
                if isinstance(r, dict) and ("stdout" in r or "stderr" in r):
                    out.append("stdout:\n" + _fence(r.get("stdout", "")))
                    if r.get("stderr"):
                        out.append("stderr:\n" + _fence(r["stderr"]))
                    extra = {k: v for k, v in r.items() if k not in ("stdout", "stderr") and v not in (None, "", False)}
                    if extra:
                        out.append("details: " + json.dumps(extra, ensure_ascii=False) + "\n")
                else:
                    out.append(_fence(_text(b.get("content"))))
                    extra = {k: r[k] for k in NUMBERS if r.get(k) is not None and r[k] is not False} if isinstance(r, dict) else {}
                    if extra:
                        out.append("details: " + json.dumps(extra) + "\n")
    elif kind == "assistant":
        for b in blocks:
            if b.get("type") == "text":
                out.append(f"### Claude · {ts}\n\n{b.get('text', '')}\n")
            elif b.get("type") == "tool_use":
                out.append(f"#### Tool call: {b.get('name')} · {ts} · {b.get('id', '')}\n\n"
                           + _fence(json.dumps(b.get("input"), ensure_ascii=False, indent=1)))
    elif kind == "system":
        text = str(e.get("content") or "")
        if e.get("subtype") == "turn_duration":
            text = f"Turn ended after {(e.get('durationMs') or 0) / 1000:.1f} s"
        elif e.get("subtype") == "stop_hook_summary":
            text = f"{e.get('hookCount', 0)} hooks ran at the end of the turn, {len(e.get('hookErrors') or [])} errors"
        out.append(f"#### {'Recap shown by Claude Code' if e.get('subtype') == 'away_summary' else 'System: ' + str(e.get('subtype', ''))} · {ts}\n\n{text}\n")
    elif kind == "attachment":
        a = e.get("attachment") or {}
        if a.get("type") == "queued_command" and (not a.get("isMeta") or origin(e) != "human"):
            title = "### User (sent while Claude was working)" if prompt_text(e) is not None else heading(e)
            out.append(f"{title} · {ts}\n\n{_text(a.get('prompt'))}\n")
        elif a.get("type") == "file":
            out.append(f"#### File attached by the user · {ts}\n\n{a.get('displayPath') or a.get('filename', '')}\n")
        elif a.get("type") in PATHS:
            out.append(f"#### {PATHS[a['type']]} · {ts}\n\n{a.get('displayPath') or a.get('filename') or a.get('path', '')}\n")
        elif a.get("type") == "task_status":
            out.append(f"#### Background task · {ts}\n\n{a.get('description', '')}: {a.get('status', '')}\n")
    return "\n".join(out) + ("\n" if out else "")


def index(c, sid, project, entries):
    s = c.execute("SELECT * FROM sessions WHERE sid=?", (sid,)).fetchone()
    s = dict(s) if s else dict(sid=sid, project=project, started="", last="", prompts=0, tools=0, tool_errors=0,
                               api_errors=0, compactions=0, subagents=0, tasks="{}")
    tasks = json.loads(s["tasks"])
    for e in entries:
        ts = e.get("timestamp") or ""
        if ts:
            s["started"], s["last"] = s["started"] or ts, max(s["last"], ts)
        if e.get("cwd"):
            s["project"] = Path(e["cwd"]).name if s["project"] == project else s["project"]
        s["api_errors"] += bool(e.get("isApiErrorMessage"))
        s["compactions"] += e.get("subtype") == "compact_boundary"
        s["prompts"] += prompt_text(e) is not None
        if e.get("type") not in ("user", "assistant"):     # "api-request-blob" entries repeat messages already counted
            continue
        content = (e.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                s["tool_errors"] += bool(b.get("is_error"))
            elif b.get("type") == "tool_use":
                s["tools"] += 1
                i = b.get("input") or {}
                s["subagents"] += b.get("name") in ("Agent", "Task")
                if b.get("name") == "TodoWrite":
                    tasks = {str(n): t.get("status", "") for n, t in enumerate(i.get("todos") or [])}
                elif b.get("name") == "TaskCreate":
                    tasks[str(len(tasks) + 1)] = "pending"
                elif b.get("name") == "TaskUpdate" and i.get("taskId") and i.get("status"):
                    tasks[str(i["taskId"])] = i["status"]
    s["tasks"] = json.dumps(tasks)
    c.execute(f"INSERT OR REPLACE INTO sessions({','.join(s)}) VALUES({','.join('?' * len(s))})", tuple(s.values()))


# ---------------------------------------------------------------- archiving
def _tail_hash(f, off):
    f.seek(max(0, off - TAIL))
    return hashlib.sha256(f.read(min(off, TAIL))).hexdigest()


def _gen_path(base, rel, gen, suffix=None):
    p = base / rel
    if suffix:
        p = p.with_suffix(suffix)
    return p if gen == 1 else p.with_name(f"{p.stem}.gen{gen}{p.suffix}")


def _append_at(path, off, data):
    """Write at the checkpoint, not at the end: a crash between write and commit is overwritten with the same bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "r+b" if path.exists() else "w+b") as f:
        f.truncate(off)
        f.seek(off)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def parse(data):
    entries = []
    for line in data.split(b"\n"):
        try:
            e = json.loads(line) if line.strip() else None
            if isinstance(e, dict):
                entries.append(e)
        except ValueError:
            entries.append({"type": "system", "subtype": "unparsed_line", "content": "see raw copy"})
    return entries


def archive_file(c, src, rel):
    st = src.stat()
    row = c.execute("SELECT * FROM files WHERE rel=?", (rel,)).fetchone()
    if row and row["size"] == st.st_size and row["mtime"] == st.st_mtime_ns:
        return False
    off, gen, tail, md_off = (row["off"], row["gen"], row["tail"], row["md_off"]) if row else (0, 1, "", 0)
    if src.suffix != ".jsonl":
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if row and digest != tail:
            old = _gen_path(RAW, rel, gen)
            if not (old.exists() and data.startswith(old.read_bytes())):   # only grown: the new copy contains the old one
                gen += 1
        if not row or digest != tail:
            write_atomic(_gen_path(RAW, rel, gen), data)
        off, tail = len(data), digest
    else:
        with open(src, "rb") as f:
            if off and (st.st_size < off or _tail_hash(f, off) != tail):
                off, md_off, gen = 0, 0, gen + 1          # rewritten: keep the old copy, start a new generation
            f.seek(off)
            chunk = f.read()
            chunk = chunk[:chunk.rfind(b"\n") + 1]        # an unfinished last line is picked up next time
            if chunk:
                entries = parse(chunk)
                _append_at(_gen_path(RAW, rel, gen), off, chunk)
                md = "".join(render(e) for e in entries).encode("utf-8", "replace")
                _append_at(_gen_path(MD, rel, gen, ".md"), md_off, md)
                md_off += len(md)
                off += len(chunk)
                tail = _tail_hash(f, off)
                parts = Path(rel).parts
                if len(parts) == 2:
                    if gen > (row["gen"] if row else 1):
                        c.execute("DELETE FROM sessions WHERE sid=?", (src.stem,))
                    index(c, src.stem, parts[0], entries)
    c.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,?,?)",
              (rel, st.st_size, st.st_mtime_ns, off, gen, tail, md_off, now()))
    return True


ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b[()][0-9A-Z]|\x1b[@-_78=>]")


def cast_to_text(path):
    """Readable version of a terminal recording. Cursor moves are dropped, so redrawn lines can appear more than once."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        next(f, None)
        for ln in f:
            try:
                e = json.loads(ln)
            except ValueError:                            # last line cut off when the window was closed
                continue
            if e[1] == "o":
                out.append(e[2])
    write_atomic(Path(path).with_suffix(".txt"), ANSI.sub("", "".join(out)))


def finish_recordings(c):
    for p in (ROOT / "terminal").glob("*.cast"):
        t, m, key = p.with_suffix(".txt"), p.stat().st_mtime, "cast:" + p.name
        if time.time() - m > FINISH_S and (not t.exists() or t.stat().st_mtime < m) and due(c, key):
            try:
                cast_to_text(p)
                succeeded(c, key, "terminal")
                c.commit()
            except Exception as ex:
                failed(c, key, "terminal", ex)


def sources(c):
    for src in SRC.rglob("*"):
        yield src, src.relative_to(SRC).as_posix()
    home = {Path(r["rel"]).stem: Path(r["rel"]).parts[0] for r in c.execute("SELECT rel FROM files WHERE rel LIKE '%.jsonl'").fetchall()
            if len(Path(r["rel"]).parts) == 2}
    for src in TASKS.glob("*/*/tasks/*.output"):
        sid = src.parent.parent.name
        if sid in home and not src.is_symlink():
            try:
                st = src.stat()
            except FileNotFoundError:
                continue
            if st.st_size < 50_000_000 or time.time() - st.st_mtime > 600:       # very large output is copied when it is finished
                yield src, f"{home[sid]}/{sid}/tasks/{src.name}"


def reindex(c):
    """Render and count everything again from the archived raw copies after the rules changed."""
    if c.execute("PRAGMA user_version").fetchone()[0] >= FORMAT:
        return
    c.execute("DELETE FROM sessions")
    for f in c.execute("SELECT * FROM files WHERE rel LIKE '%.jsonl'").fetchall():
        parts = Path(f["rel"]).parts
        for g in range(1, f["gen"] + 1):
            raw = _gen_path(RAW, f["rel"], g)
            entries = parse(raw.read_bytes()) if raw.exists() else []
            md = "".join(render(e) for e in entries).encode("utf-8", "replace")
            write_atomic(_gen_path(MD, f["rel"], g, ".md"), md)
        c.execute("UPDATE files SET md_off=? WHERE rel=?", (len(md), f["rel"]))
        if len(parts) == 2:
            index(c, Path(f["rel"]).stem, parts[0], entries)
        write_atomic(BEAT, json.dumps({"t": time.time(), "pid": os.getpid(), "at": now(), "changed": 0, "errors": 0}))      # this can take minutes
    c.execute(f"PRAGMA user_version={FORMAT}")
    c.commit()


def scan(c):
    changed = errors = 0
    known = {r["rel"]: (r["size"], r["mtime"]) for r in c.execute("SELECT rel, size, mtime FROM files")}
    failing = {r["key"] for r in c.execute("SELECT key FROM fails")}
    for src, rel in sources(c):
        key = "file:" + rel
        try:
            if rel in known and key not in failing:       # almost every file, every time
                st = src.stat()
                if known[rel] == (st.st_size, st.st_mtime_ns):
                    continue
            if not src.is_file() or "/memory/" in f"/{rel}" or not due(c, key):
                continue
            if archive_file(c, src, rel):
                changed += 1
            succeeded(c, key, "archive", Path(rel).stem)
            c.commit()
        except FileNotFoundError:
            c.rollback()
        except Exception as ex:
            c.rollback()
            errors += 1
            failed(c, key, "archive", ex, Path(rel).stem)
    return changed, errors


# ---------------------------------------------------------------- reviewed outbox -> GitHub
SECRET = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-\S{10,}|phc_[A-Za-z0-9]{30,}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{30,}"
                    r"|-----BEGIN [A-Z ]*PRIVATE KEY|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{5,}"
                    r"|(?i:\b(?:password|passwd|pwd|secret|token|api[_-]?key|cookie|jsessionid)\b\s*[:=]\s*[^\s<]{6,})")
PERSONAL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b|\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)(?:\.\d{1,3}){2,3}\b"
                      r"|(?i:[a-z]:[\\/]+users[\\/]+[\w.\-]+)|\b[A-Z][12]\d{8}\b|\b09\d{2}-?\d{3}-?\d{3}\b")


def restricted_terms():
    p = ROOT / "restricted_terms.txt"
    if not p.exists():
        return None
    return [t.strip().lower() for t in p.read_text(encoding="utf-8").splitlines() if t.strip() and not t.strip().startswith("#")]


def _words(name):
    p = ROOT / name
    return [t.strip().lower() for t in p.read_text(encoding="utf-8").splitlines() if t.strip() and not t.strip().startswith("#")] if p.exists() else []


def violations(text):
    out = [f"secret-like text on line {text[:m.start()].count(chr(10)) + 1}" for m in SECRET.finditer(text)]
    out += [f"personal or internal identifier on line {text[:m.start()].count(chr(10)) + 1}" for m in PERSONAL.finditer(text)]
    terms = restricted_terms()
    if terms is None:
        return out + ["restricted_terms.txt is missing, refusing to approve"]
    return out + ["restricted client term" for t in mentions(text, terms)]


def approve(c, name, reviewer):
    p = OUTBOX / "pending" / name
    if Path(name).name != name or not p.is_file():
        raise SystemExit("no such pending file")
    data = p.read_bytes()
    bad = violations(data.decode("utf-8"))
    if bad:
        raise SystemExit("not approved:\n  " + "\n  ".join(sorted(set(bad))))
    write_atomic(OUTBOX / "approved" / name, data)
    c.execute("INSERT OR REPLACE INTO outbox VALUES(?,?,?,?,?,?,?)",
              (name, hashlib.sha256(data).hexdigest(), reviewer, now(), "approved", "", ""))
    c.commit()
    p.unlink()
    print("approved; the worker uploads it on its next cycle")


def gh_api(*args, body=None):
    exe = os.environ.get("CC_ARCHIVE_GH") or shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    cmd = [sys.executable, exe] if exe.endswith(".py") else [exe]
    r = subprocess.run([*cmd, "api", *args, *(["--input", "-"] if body else [])], input=json.dumps(body) if body else None,
                       capture_output=True, text=True, encoding="utf-8", timeout=45, creationflags=NOWIN)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return json.loads(r.stdout or "{}")


def upload(t, name, data):
    """Create or update one file, then read that commit back. Returns the commit only if the remote bytes match."""
    url = f"repos/{t['repo']}/contents/{t['dir']}/{name}"
    try:
        cur = gh_api(f"{url}?ref={t['branch']}")
    except RuntimeError as ex:
        if "404" not in str(ex):
            raise
        cur = {}
    if cur and base64.b64decode(cur.get("content", "")) == data:
        return gh_api(f"repos/{t['repo']}/commits?path={t['dir']}/{name}&per_page=1&sha={t['branch']}")[0]["sha"]
    body = {"message": f"status: {name}", "branch": t["branch"], "content": base64.b64encode(data).decode()}
    if cur.get("sha"):
        body["sha"] = cur["sha"]                          # GitHub rejects the write if someone else changed the file
    commit = gh_api("-X", "PUT", url, body=body)["commit"]["sha"]
    if base64.b64decode(gh_api(f"{url}?ref={commit}")["content"]) != data:
        raise RuntimeError("remote content does not match after upload")
    return commit


COMMIT = """mutation($i: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $i) { commit { oid committedDate } } }"""


_SLOW = {}                                                # until when the single request is not used, because GitHub ended it


def is_small(items):
    return sum(map(len, items.values())) <= SMALL and time.time() > _SLOW.get("until", 0)


def commit_small(t, want, head):
    """One request instead of three (tree, commit, branch), so uploads can be more frequent below GitHub's limit of writes."""
    r = gh_api("graphql", body={"query": COMMIT, "variables": {"i": {
        "branch": {"repositoryNameWithOwner": t["repo"], "branchName": t["branch"]}, "expectedHeadOid": head, "message": {"headline": f"live: {len(want)} files"},
        "fileChanges": {"additions": [{"path": n, "contents": base64.b64encode(d).decode()} for n, d in want.items()]}}}})["data"]["createCommitOnBranch"]["commit"]
    return {"sha": r["oid"], "committer": {"date": r["committedDate"]}}


def commit_big(t, want, head, base):
    repo = f"repos/{t['repo']}"
    tree = gh_api("-X", "POST", f"{repo}/git/trees", body={"base_tree": base["tree"]["sha"], "tree": [
        {"path": n, "mode": "100644", "type": "blob", "content": d.decode("utf-8")} for n, d in want.items()]})["sha"]
    if tree == base["tree"]["sha"]:                       # already there, for example after a crash before the checkpoint
        return base
    commit = gh_api("-X", "POST", f"{repo}/git/commits", body={"message": f"live: {len(want)} files", "tree": tree, "parents": [head]})
    gh_api("-X", "PATCH", f"{repo}/git/refs/heads/{t['branch']}", body={"sha": commit["sha"], "force": False})
    return commit


def read_back(t, names):
    """Blob hash of every file on the branch as it is now, and the newest commit. One request, however many folders there are."""
    owner, name = t["repo"].split("/")
    ask = "query($o: String!, $n: String!, $b: String!" + "".join(f", $f{i}: String!" for i in range(len(names))) + ") { repository(owner: $o, name: $n) { ref(qualifiedName: $b) { target { oid } } " \
        + " ".join(f"f{i}: object(expression: $f{i}) {{ oid }}" for i in range(len(names))) + " } }"
    r = gh_api("graphql", body={"query": ask, "variables": {"o": owner, "n": name, "b": f"refs/heads/{t['branch']}", **{f"f{i}": f"{t['branch']}:{x}" for i, x in enumerate(names)}}})["data"]["repository"]
    return {x: (r.get(f"f{i}") or {}).get("oid") for i, x in enumerate(names)}, r["ref"]["target"]["oid"]


_HEAD = {}                                                # newest commit seen on each branch; if it is out of date GitHub refuses and it is read again


def push_batch(t, items):
    """All files in one commit, on top of whatever is on the branch now. Returns commit and commit time after reading the
    branch back: every file must have the expected content there."""
    repo, want, at = f"repos/{t['repo']}", {f"{t['dir']}/{n}": d for n, d in items.items()}, (t["repo"], t["branch"])
    for attempt in range(4):
        head, small = _HEAD.pop(at, None), is_small(items)
        if not head or not small:
            newest = gh_api(f"{repo}/branches/{t['branch']}")["commit"]
            head = newest["sha"]
        try:
            commit = commit_small(t, want, head) if small else commit_big(t, want, head, {"sha": head, **newest["commit"]})
            break
        except RuntimeError as ex:                        # someone else pushed in between: build on their commit
            if small and re.search(r"HTTP (499|50\d)|timeout|EOF|reset", str(ex), re.I):
                _SLOW["until"] = time.time() + 600        # GitHub allows 10 s for it; on a slow line the three short requests get through.
                continue                                  # If the commit was made after all, the other way finds nothing to do
            if attempt == 3 or not re.search(r"fast.forward|HTTP 409|HTTP 422|expected branch to point", str(ex), re.I):
                raise
    blob = lambda d: hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest()
    for attempt in range(3):
        try:
            there, head = read_back(t, sorted(want))
        except RuntimeError:                              # the commit is there; only the answer was lost
            if attempt == 2:
                raise
            continue
        if all(there[n] == blob(d) for n, d in want.items()):
            _HEAD[at] = head
            return commit["sha"], epoch(commit["committer"]["date"])
        time.sleep(1)
    raise RuntimeError("remote content does not match after upload")


def code(kind, value):
    """Anonymous but stable. The salt stays on this computer; SESSION_INDEX.md shows which code is which."""
    p = ROOT / "salt"
    if not p.exists():
        write_atomic(p, os.urandom(32).hex())
    return hashlib.sha256(f"{p.read_text()}|{kind}|{value}".encode("utf-8")).hexdigest()[:6]


def session_row(s):
    try:
        last = dt.datetime.fromisoformat(s["last"].replace("Z", "+00:00")).timestamp()
    except ValueError:
        last = 0
    t = [x for x in json.loads(s["tasks"]).values() if x != "deleted"]
    n = lambda k: int(s[k] or 0)
    return last, [dt.datetime.fromtimestamp(last, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if last else "",
                  "active" if time.time() - last < ACTIVE_S else "idle", n("prompts"), n("tools"), n("tool_errors"),
                  n("api_errors"), n("compactions"), n("subagents"), f"{t.count('completed')}/{len(t)}" if t else ""]


COLS = "Last activity (UTC) | State | Prompts | Tools | Tool errors | API errors | Compactions | Subagents | Tasks done"


def in_project(p, folder):
    """Claude Code names a session's folder after the path. Staging checks the working folders exactly."""
    enc = re.sub(r"[^A-Za-z0-9]", "-", p["path"].replace("\\", "/").rstrip("/")).lower()
    return folder.lower() == enc or folder.lower().startswith(enc + "-")


def owners(c, projects):
    """Project of every session, also of a new one that has not been staged yet."""
    out = {}
    for r in c.execute("SELECT rel FROM files WHERE rel LIKE '%.jsonl'"):
        parts = Path(r["rel"]).parts
        if len(parts) == 2:
            out.update({Path(parts[1]).stem: p["name"] for p in projects if in_project(p, parts[0])})
    out.update({r["sid"]: r["project"] for r in c.execute("SELECT sid, project FROM staged")})
    return out


def detail_state(c, sid, modes, owner):
    """Fixed texts only, so that a reader can tell a policy decision from a fault."""
    r = c.execute("SELECT * FROM staged WHERE sid=?", (sid,)).fetchone()
    if owner not in modes:
        return "no: project not approved for upload"
    if not r:
        return "not yet: new session, is being prepared"
    if r["state"].startswith("waiting"):
        return "not yet: nothing recorded"
    if r["state"] != "staged":
        return "no: held for review, may contain restricted content"
    auto = modes[owner] == "auto"
    if not auto and c.execute("SELECT 1 FROM detail WHERE sid=? AND approved_sha<>sha", (sid,)).fetchone():
        return "waiting for a person's approval"
    if not c.execute("SELECT 1 FROM detail WHERE sid=? AND synced_sha<>''", (sid,)).fetchone():
        return "not yet: first upload has not finished"
    return ("yes: automatic" if auto else "yes: approved") + (", de-identified, not a full record" if int(get(c, "names:" + sid, "0")) else "")


def coverage(c, projects):
    """How much of everything recorded on this computer is completely on GitHub. Counts of all sessions, not only of the last days."""
    modes, own, n, folders = {p["name"]: p["mode"] for p in projects}, owners(c, projects), dict.fromkeys(COVER, 0), {}
    states = {r["sid"]: r["state"] for r in c.execute("SELECT sid, state FROM staged")}
    files = {r["sid"]: (r["n"], r["same"]) for r in c.execute("SELECT sid, COUNT(*) n, SUM(sha=synced_sha) same FROM detail GROUP BY sid")}
    for s in c.execute("SELECT sid, project, prompts FROM sessions").fetchall():
        mode, state, (all_, same) = modes.get(own.get(s["sid"])), states.get(s["sid"], ""), files.get(s["sid"], (0, 0))
        k = "none" if not mode else "held" if state.startswith("held") else "empty" if state.startswith("waiting") else \
            "part" if all_ and all_ == same and int(get(c, "names:" + s["sid"], "0")) else "full" if all_ and all_ == same else "open" if mode == "auto" else "person"
        n[k] += 1
        folders.setdefault(s["project"], set()).add(k)
    total, fit, seen = sum(n.values()), n["full"] + n["part"] + n["open"], json.loads(get(c, "audit", "{}"))
    share = lambda a, b: f"{a} of {b} ({100 * a / b:.0f}%)" if b else "none"
    return ["## Coverage", "", "All sessions recorded on this computer. \"Full\" = every file of the session was read back from GitHub and is identical to the released local version (secrets masked).", "",
            f"- Full record on GitHub, of all recorded sessions: {share(n['full'], total)}", f"- Full record on GitHub, of the sessions that may be uploaded: {share(n['full'], fit)}",
            f"- Projects (working folders) with at least one full record: {share(sum('full' in v for v in folders.values()), len(folders))}",
            *([f"- Checked again on GitHub at {seen['at']} (every {AUDIT_EVERY / 60:g} minutes while awake): {seen['same']} files identical, {seen['repaired']} changed there and uploaded again, {seen['removed']} removed there by someone and not uploaded again"] if seen else []), "",
            "| Sessions | Number |", "| --- | --- |", *[f"| {COVER[k]} | {v} |" for k, v in n.items()]]


COVER = {"full": "Full record on GitHub, verified", "part": "De-identified record on GitHub, verified; not a full record", "open": "May be uploaded, newest part not verified yet", "empty": "Nothing said in it yet",
         "person": "Project needs a person's approval of the content", "held": "Held: restricted name, word to look at, or work outside the project; stays on this computer",
         "none": "Project not approved for upload; stays on this computer, only anonymous status"}


def index_file(c, t):
    """The status page if a new one is due: its name, content and digest. Fixed layout, numbers and codes only.
    Nothing here is copied from a session's text, names or paths."""
    key = "sync:" + INDEX_NAME
    prev = c.execute("SELECT * FROM outbox WHERE name=?", (INDEX_NAME,)).fetchone()
    if not t.get("status_index") or not due(c, key):
        return
    if prev and time.time() - dt.datetime.fromisoformat(prev["verified_at"]).timestamp() < INDEX_EVERY:
        return
    rows, projects, per = [], {p["name"]: p for p in sync_projects()}, {}
    modes = {n: p["mode"] for n, p in projects.items()}
    belongs, states = owners(c, projects.values()), {r["sid"]: r["state"] for r in c.execute("SELECT sid, state FROM staged")}
    for s in c.execute("SELECT * FROM sessions ORDER BY last DESC"):
        last, cells = session_row(s)
        if last > time.time() - INDEX_DAYS * 86400:
            rows.append("| " + " | ".join(map(str, [code("s", s["sid"]), code("p", s["project"]), *cells, detail_state(c, s["sid"], modes, belongs.get(s["sid"]))])) + " |")
            name, state = belongs.get(s["sid"], ""), states.get(s["sid"], "")
            x = per.setdefault(code("p", s["project"]), {"names": set(), "n": 0, "held": 0})
            x["names"] |= {name} & set(projects)
            x["n"] += 1
            x["held"] += state.startswith("held")
    today, scope = dt.date.today().isoformat(), []
    for k, x in sorted(per.items()):
        p = projects[min(x["names"])] if x["names"] else None
        what = "status only (not approved)" if not p else "complete records, automatic" if p["mode"] == "auto" else "complete records, only after a person approves them"
        until = p["until"] if p else ""
        scope.append(f"| {k} | {what} | {until + (' (ended)' if until and until < today else '') if p else ''} | {x['n']} | {x['held']} |")
    cover = coverage(c, projects.values())
    digest = hashlib.sha256("\n".join(rows + scope + cover).encode()).hexdigest()
    if prev and prev["sha"] == digest:
        return
    body = "\n".join(["# Claude Code session status", "", f"Generated {now()}. Sessions of the last {INDEX_DAYS} days on one computer. "
                      "Codes are anonymous; no names, paths or conversation text.", "",
                      f"| Session | Project | {COLS} | Full record on GitHub |", "|" + " --- |" * 12, *rows, "", "## Upload scope per project", "", "Status = the table above. Held = a restricted name was found or the session left its project.", "",
                      "| Project | What is uploaded | Approval ends | Sessions | Held |", "|" + " --- |" * 5, *scope, "", *cover, ""])
    return INDEX_NAME if t.get("primary", True) else f"computers/{computer()}-sessions.md", body.encode("utf-8"), digest


def index_done(c, digest, commit):
    c.execute("INSERT OR REPLACE INTO outbox VALUES(?,?,?,?,?,?,?)", (INDEX_NAME, digest, "", "", "index", commit, now()))
    succeeded(c, "sync:" + INDEX_NAME, "status-index")


def publish_index(c, t):
    page = index_file(c, t)
    if not page:
        return
    try:
        index_done(c, page[2], upload(t, page[0], page[1]))
        c.commit()
    except Exception as ex:
        failed(c, "sync:" + INDEX_NAME, "status-index", ex)


def computer():
    return code("c", platform.node())


def file_version(p):
    return hashlib.sha256(Path(p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:8] if Path(p).exists() else ""


def publish_computer(c, h):
    """Version and health of this computer, and one page for all computers. Every computer writes only its own file, and builds the
    page from the files of all. Codes, numbers and fixed texts only; a name appears only if sync_target.json gives one ("label")."""
    cfg, key = ROOT / "sync_target.json", "computer"
    t = json.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {}
    label = t.get("label", "")
    if not t.get("status_index") or not due(c, key):
        return
    try:
        if label and (not re.fullmatch(r"[A-Za-z0-9 ._-]{1,30}", label) or violations(label)):
            raise ValueError("sync_target.json: the label may not be used")
        me = {"code": computer(), "label": label, "version": VERSION, "program": file_version(__file__), "system": f"{platform.system()} {platform.release()}",
              "ok": h["ok"], "behind": len(h["not_archived"]), "damaged": len(h["bad_copies"]), "failing": len(h["retrying"]), "held": h["detail"]["held_sessions"],
              "files": h["files"], "hooks": len(h["hooks"]["present"]), "old_hook": file_version(SETTINGS.parent / "hooks" / "cc_global_log.py"),
              "auto_projects": len({p["name"] for p in sync_projects() if p["mode"] == "auto"})}
        same, since = json.dumps({k: v for k, v in me.items() if k != "files"}, sort_keys=True), time.time() - float(get(c, "computer_at", 0))
        if since < (COMPUTER_EVERY if same == get(c, "computer_was", "") else INDEX_EVERY):
            return
        me["reported"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
        base, all_ = f"repos/{t['repo']}/contents/{t['dir']}/computers", {me["code"]: me}
        try:
            listed = gh_api(f"{base}?ref={t['branch']}")
        except RuntimeError as ex:
            if "404" not in str(ex):
                raise
            listed = []
        for f in listed:
            m = re.search(r"/([0-9a-f]{6})\.json$", f["path"])
            if m and m[1] not in all_:
                x = json.loads(base64.b64decode(gh_api(f"{base}/{m[1]}.json?ref={t['branch']}")["content"]))
                all_[m[1]] = {**dict.fromkeys(me, ""), "reported": "2000-01-01 00:00", **x}      # other versions may report other fields
        order = lambda v: [int(x) for x in re.findall(r"\d+", str(v))]
        newest = max((x["version"] for x in all_.values()), key=order)
        out = ["# Computers with the logger", "", f"- Generated: {me['reported']} UTC by {me['code']}. Every computer reports at least every {COMPUTER_EVERY / 60:g} minutes while it is awake.",
               "- An old report means that the computer is asleep, off or offline, or that its logger does not run.", f"- Newest version reported: {newest}", "",
               "| Computer | Name | System | Version | Program | Health | Last report (UTC) | Behind | Damaged | Failing | Held sessions | Hooks | Old hook file | Automatic projects |", "|" + " --- |" * 14]
        for k, x in sorted(all_.items()):
            state = "OK" if x["ok"] else "NEEDS ATTENTION"
            fresh = dt.datetime.strptime(x["reported"], "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc).timestamp() > time.time() - 3 * COMPUTER_EVERY - 60
            out.append("| " + " | ".join(str(y).replace("|", "/") for y in [k, x["label"] or "-", x["system"], x["version"] + ("" if x["version"] == newest else " (update needed)"), x["program"],
                       state if fresh else f"no recent report (was {state})", x["reported"], x["behind"], x["damaged"], x["failing"], x["held"], x["hooks"], x["old_hook"] or "none", x["auto_projects"]]) + " |")
        if t.get("legacy_dir"):                           # an older logger that writes to the same repository by itself
            last = gh_api(f"repos/{t['repo']}/commits?path={t['legacy_dir']}&per_page=1&sha={t['branch']}")
            out += ["", "## Computers that still use the old hook", "", f"- Last upload by an old hook: {last[0]['commit']['committer']['date'] if last else 'never'}",
                    "- The old hook reports no computer, version or health, and does not use the filter of this logger. It has to be replaced on that computer."]
        push_batch(t, {f"computers/{me['code']}.json": (json.dumps(me, indent=1) + "\n").encode(), "COMPUTERS.md": ("\n".join(out) + "\n").encode()})
        put(c, "computer_at", time.time())
        put(c, "computer_was", same)
        succeeded(c, key, "computer")
        c.commit()
    except Exception as ex:
        c.rollback()
        failed(c, key, "computer", ex, longest=600)


# ---------------------------------------------------------------- evidence that the worker starts after a Windows sign-in
def signed_in_at():
    """Time of the last sign-in of this Windows session. Waking up and unlocking do not change it."""
    try:
        import ctypes
        from ctypes import wintypes as w

        class Info(ctypes.Structure):
            _fields_ = [("State", ctypes.c_int), ("SessionId", w.DWORD), ("traffic", w.DWORD * 6), ("station", w.WCHAR * 32), ("domain", w.WCHAR * 17),
                        ("user", w.WCHAR * 21), ("connect", ctypes.c_longlong), ("disconnect", ctypes.c_longlong), ("input", ctypes.c_longlong), ("logon", ctypes.c_longlong), ("now", ctypes.c_longlong)]
        buf, n, api = ctypes.POINTER(Info)(), w.DWORD(), ctypes.WinDLL("wtsapi32")
        if not api.WTSQuerySessionInformationW(None, w.DWORD(0xFFFFFFFF), 24, ctypes.byref(buf), ctypes.byref(n)):
            return 0.0
        t = buf.contents.logon / 1e7 - 11644473600
        api.WTSFreeMemory(buf)
        return max(t, 0.0)
    except Exception:
        return 0.0


def started_by_sign_in(since):
    """Windows writes event 119 only when the sign-in trigger of a task has fired. A start by hand or by the watchdog has other events."""
    q = f"*[System[(EventID=119) and TimeCreated[timediff(@SystemTime) <= {int((time.time() - since) * 1000)}]] and EventData[Data[@Name='TaskName']='\\ClaudeArchiveWorker']]"
    r = subprocess.run(["wevtutil", "qe", "Microsoft-Windows-TaskScheduler/Operational", "/q:" + q, "/c:1", "/rd:true", "/f:xml"], capture_output=True, timeout=30, creationflags=NOWIN)
    return r.returncode == 0 and b"<Event" in r.stdout


def note_start(c):
    """One row per start of the worker, so that the next normal sign-in proves itself without anyone checking."""
    if os.name != "nt" or os.environ.get("CC_ARCHIVE_SRC"):       # not for tests
        return
    began, sign = time.time(), signed_in_at()
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq claude.exe", "/NH", "/FO", "CSV"], capture_output=True, timeout=30, creationflags=NOWIN)
    rows = json.loads(get(c, "starts", "[]"))
    rows.append({"signin": sign, "start": began, "trigger": started_by_sign_in(began - 180), "claude": r.stdout.lower().count(b'"claude.exe"'), "version": VERSION})
    put(c, "starts", json.dumps(rows[-20:]))
    c.commit()


def starts_page(rows):
    utc = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if t else "unknown"
    good = [x for x in rows if x["trigger"] and 0 <= x["start"] - x["signin"] <= 300]
    out = ["# Starts of the logger on this computer", "", f"- Start after a Windows sign-in: **{'VERIFIED, ' + utc(good[-1]['start']) + ' UTC' if good else 'not observed yet'}**",
           "- It counts only if the Windows event log shows that the sign-in trigger started the task, within 5 minutes after the sign-in.",
           "- This page was read back from GitHub by the worker of the last row.", "",
           "| Signed in (UTC) | Logger started (UTC) | Seconds later | Started by | Claude Code programs open then | Version |", "|" + " --- |" * 6]
    out += [f"| {utc(x['signin'])} | {utc(x['start'])} | {x['start'] - x['signin']:.0f} | {'sign-in' if x['trigger'] else 'watchdog, installation or by hand'} | {x['claude']} | {x['version']} |" for x in reversed(rows)]
    return ("\n".join(out) + "\n").encode()


def publish_starts(c, t):
    rows, key = get(c, "starts", "[]"), "starts"
    if not t.get("status_index") or rows in ("[]", get(c, "starts_sent")) or not due(c, key):
        return
    try:
        push_batch(t, {f"computers/{computer()}-starts.md": starts_page(json.loads(rows))})
        put(c, "starts_sent", rows)
        succeeded(c, key, "starts")
        c.commit()
    except Exception as ex:
        c.rollback()
        failed(c, key, "starts", ex, longest=600)


def audit(c, t):
    """Look again at everything uploaded. A file that was changed on GitHub is uploaded again. A file that was removed there stays
    removed, because a person may have done it on purpose; it is only counted."""
    key = "audit"
    names = [r[0] for r in c.execute("SELECT DISTINCT project FROM detail WHERE synced_sha<>''")]
    if not names or time.time() - float(get(c, "audit_at", 0)) < AUDIT_EVERY or not due(c, key):
        return
    try:
        blob, n = (lambda d: hashlib.sha1(b"blob %d\0" % len(d) + d).hexdigest()), {"same": 0, "repaired": 0, "removed": 0}
        for name in names:
            tree = gh_api(f"repos/{t['repo']}/git/trees/{t['branch']}:{t['dir']}%2F{name}?recursive=1")
            if tree.get("truncated"):
                raise RuntimeError("list of files is too long for one request")
            there = {f"{name}/{f['path']}": f["sha"] for f in tree["tree"]}
            for d in c.execute("SELECT path, sha FROM detail WHERE project=? AND sha=synced_sha", (name,)).fetchall():
                data = (OUTBOX / "detail" / d["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != d["sha"]:
                    continue
                k = "removed" if d["path"] not in there else "same" if there[d["path"]] == blob(data) else "repaired"
                n[k] += 1
                if k == "repaired":
                    c.execute("UPDATE detail SET synced_sha='' WHERE path=?", (d["path"],))
        put(c, "audit", json.dumps({"at": now()[:16].replace("T", " "), **n}))
        put(c, "audit_at", time.time())
        succeeded(c, key, "audit")
        c.commit()
    except Exception as ex:
        c.rollback()
        failed(c, key, "audit", ex, longest=600)


def sync(c):
    """False = new text is waiting for the next upload."""
    cfg = ROOT / "sync_target.json"
    if not cfg.exists():
        return True
    t = json.loads(cfg.read_text(encoding="utf-8"))
    audit(c, t)
    calm = sync_detail(c, t)
    if calm:                                              # status pages take 10 s; they must not stand in the way of a conversation
        publish_starts(c, t)
        publish_index(c, t)                               # after the records, so that it can name their state
    for row in c.execute("SELECT * FROM outbox WHERE state='approved'").fetchall():
        name, key, f = row["name"], "sync:" + row["name"], OUTBOX / "approved" / row["name"]
        if not due(c, key):
            continue
        try:
            data = f.read_bytes()
            if hashlib.sha256(data).hexdigest() != row["sha"] or violations(data.decode("utf-8")):
                raise RuntimeError("content differs from what was approved; approve it again")
            commit = upload(t, name, data)
            c.execute("UPDATE outbox SET state='synced', commit_sha=?, verified_at=? WHERE name=?", (commit, now(), name))
            c.commit()
            (OUTBOX / "synced").mkdir(parents=True, exist_ok=True)
            replace_retry(f, OUTBOX / "synced" / name)
            succeeded(c, key, "sync")
            c.commit()
        except Exception as ex:
            failed(c, key, "sync", ex)
    return calm


# ---------------------------------------------------------------- complete session records, per project
KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
MORE_SECRETS = re.compile(r"(?i)\bbearer\s+[\w.~+/=-]{12,}|://[^\s/:@]+:[^\s/@]+@"
                          r"|\"(?:[\w-]*(?:password|passwd|secret|token|api[_-]?key|cookie|credential)[\w-]*)\"\s*:\s*\"[^\"]{4,}\"")
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>\s*", re.S)


_USER = re.escape(HOME.name)
_SEP = r"(?:[\\/]|%5C|%2F)"                               # a shell can also eat the backslashes: C:Usersname...
HOME_PATH = re.compile(rf"(?i)(?:[a-z]:|/[a-z])?[\\/]+users[\\/]+{_USER}(?![\w.-])|(?<![A-Za-z0-9])[a-z](?::|%3A){_SEP}+users{_SEP}+{_USER}(?![\w.-])|(?<![A-Za-z0-9])[a-z]:[\\/]*users{_USER}(?![\d._-])|[a-z]--users-{re.escape(re.sub(r'[^A-Za-z0-9]', '-', HOME.name))}(?![A-Za-z0-9])")


_ORG = [re.escape(d.name) for d in HOME.glob("OneDrive - *")]     # the organisation's name is part of this folder's name
_ORG += [re.escape(re.sub(r"[^A-Za-z0-9]", "-", d.name)) for d in HOME.glob("OneDrive - *")]
ORG_FOLDER = re.compile(rf"(?i)(?<![A-Za-z0-9])(?:{'|'.join(_ORG) or '(?!)'})(?![A-Za-z0-9.])")
_MAIL = [re.escape(d.name[len("OneDrive - "):]) for d in HOME.glob("OneDrive - *.*")]
OWN_MAIL = re.compile(rf"(?i)(?<![\w.+-]){_USER}@(?:{'|'.join(_MAIL) or '(?!)'})(?![\w-]|\.\w)")
OWN_LOGIN = re.compile(rf"(?i)(?<![\w.-]){re.escape(os.environ.get('USERDOMAIN', '')) or '(?!)'}[\\/]+{_USER}(?![\w.-])")
OWN_PC = re.compile(rf"(?i)(?<![A-Za-z0-9-]){re.escape(os.environ.get('COMPUTERNAME', '')) or '(?!)'}(?![A-Za-z0-9-])")
ACCOUNT = re.compile(rf"(?i)(?<![A-Za-z0-9]){_USER}(?![A-Za-z0-9])")


def _computer(text):
    """Without the names of this computer: home folder, OneDrive folder, login, own address, computer.
    They say where the logger runs and nothing about the content. The same name in any other place is still a mention."""
    text = OWN_LOGIN.sub("user", OWN_MAIL.sub("[own address]", text))
    return OWN_PC.sub("this-computer", ACCOUNT.sub("user", ORG_FOLDER.sub("OneDrive", HOME_PATH.sub("~", text))))


def neutral(text):
    """Without the text injected by the tool itself and the names of this computer."""
    return _computer(REMINDER.sub("", text))


# Random ids made by the API. A short restricted name can turn up inside one by chance; everything else is searched.
CALL_ID = re.compile(r"(?<![A-Za-z0-9_])toolu_01[A-Za-z0-9]{22}(?![A-Za-z0-9])")


ESCAPES = re.compile(r"(?:\\+u[0-9a-fA-F]{4})+")
PERCENT = re.compile(r"(?:%[0-9A-Fa-f]{2})+")


def _decoded(text):
    """Every place with \\uXXXX or %XX escapes, resolved, so that a name cannot pass because a program wrote it in another form."""
    text = "\n".join(text[max(0, m.start() - 60):m.end() + 60] for rx in (ESCAPES, PERCENT) for m in rx.finditer(text))
    text = ESCAPES.sub(lambda m: "".join(chr(int(x, 16)) for x in re.findall(r"u([0-9a-fA-F]{4})", m[0])), text)
    return PERCENT.sub(lambda m: bytes.fromhex(m[0].replace("%", "")).decode("utf-8", "replace"), text)


def _chance(text, m):
    """Three or four letters inside a long run of encoded data, in a mix of cases that nobody writes. Everything else counts as a mention."""
    word = m[0]
    if len(word) > 4 or not word.isascii() or not word.isalpha() or word in (word.lower(), word.upper(), word.title()):
        return False
    left = re.search(r"[A-Za-z0-9+/]*\Z", text[max(0, m.start() - 200):m.start()])[0]
    right = re.match(r"[A-Za-z0-9+/]*", text[m.end():m.end() + 200])[0]
    run = left + right
    return len(run) >= 60 and len(left) and len(right) and all(re.search(x, run) for x in ("[a-z]", "[A-Z]", "[0-9]"))


def mentions(text, terms, plain=None):
    """Which of the terms the text contains, before masking, so masks hide nothing. `plain` = neutral(text), if it is known already."""
    text = CALL_ID.sub("", neutral(text) if plain is None else plain)
    if fine := _words("harmless_words.txt"):
        text = re.sub(rf"(?i)(?<![A-Za-z0-9])(?:{'|'.join(map(re.escape, fine))})(?![A-Za-z0-9])", "", text)
    views = [text, _computer(_decoded(text))]          # not neutral(): the places stand side by side here, two of them could look like one injected text
    return {t for t in terms for v in views if any(not _chance(v, m) for m in re.finditer(re.escape(t), v, re.I))}


def clean(text, plain=None):
    """Mask secrets and identifiers. Returns the text and the number of masks."""
    text, n = neutral(text) if plain is None else plain, 0
    for rx in (KEY_BLOCK, MORE_SECRETS, SECRET, PERSONAL):
        text, k = rx.subn("[REDACTED]", text)
        n += k
    return text, n


KEY_BEGIN, KEY_END = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")
OPEN_VALUE = re.compile(r"(?i)\"[\w-]*(?:password|passwd|secret|token|api[_-]?key|cookie|credential)[\w-]*\"\s*:\s*\"\Z")
CUT = 200_000


def _open(text, plain):
    """Could something that is masked begin in this text and end after it? These three are the only masks that can go beyond a line which begins with
    "### " or "#### ": injected text (removed with the line end after it), a private key, and a quoted value of a secret field. When in doubt the answer is yes."""
    last = lambda rx, x: max((m.start() for m in rx.finditer(x)), default=-1)
    if text.rfind("<system-reminder>") > text.rfind("</system-reminder>") or text.rstrip().endswith("</system-reminder>") or last(KEY_BEGIN, plain) > last(KEY_END, plain):
        return True
    rest = KEY_BLOCK.sub("[REDACTED]", plain)
    q = rest.rfind('"')
    return q >= 0 and bool(OPEN_VALUE.search(rest[max(0, q - 400):q + 1]))


def check_text(old, text, terms, words, hide):
    """Search and mask one file. A growing file is not done again from its beginning: finished pieces, cut before a heading line, are kept
    if nothing masked can cross the cut. The result is the same as for the whole text at once (tested against that)."""
    if old and old["text"] == text:
        return old

    def piece(t):
        v = neutral(t)
        found = mentions("", terms, v)
        safe, n = clean(t, v)
        safe, names = hide.subn("[NAME]", safe)
        return {"found": found, "words": mentions("", words, v), "left": bool(found and mentions("", terms, hide.sub("", v))), "safe": safe, "n": n, "names": names, "plain": v}
    done, cut, again = (old["done"], old["cut"], old["again"]) if old and old["cut"] and text.startswith(old["text"][:old["cut"]]) else ([], 0, CUT)
    tail = text[cut:]
    if len(tail) > again:
        b = len(tail)
        for _ in range(8):                                # an open end near the end: try a cut further up
            b = max(tail.rfind("\n### ", 0, b), tail.rfind("\n#### ", 0, b)) + 1
            if b <= 0:
                break
            one = piece(tail[:b])
            if not _open(tail[:b], one.pop("plain")):
                done, cut, tail = [*done, one], cut + b, tail[b:]
                break
            b //= 2
        again = len(tail) + CUT
    all_ = [*done, piece(tail)]
    return {"text": text, "done": done, "cut": cut, "again": again, "found": set().union(*(x["found"] for x in all_)), "words": set().union(*(x["words"] for x in all_)),
            "left": any(x["left"] for x in all_), "safe": ("".join(x["safe"] for x in all_), sum(x["n"] for x in all_), sum(x["names"] for x in all_))}


def sync_projects():
    try:
        items = json.loads((ROOT / "sync_projects.json").read_text(encoding="utf-8"))["projects"]
    except FileNotFoundError:
        return []
    try:
        target = json.loads((ROOT / "sync_target.json").read_text(encoding="utf-8")).get("repo", "")
    except (OSError, ValueError):
        target = ""
    out = []
    for p in items:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", p.get("name", "")) or not p.get("path"):
            raise ValueError("sync_projects.json: every project needs a path and a plain name")
        granted = p.get("mode") == "auto" and p.get("authorized_by") and p.get("authorization_ref") \
            and p.get("valid_until", "") >= dt.date.today().isoformat() and p.get("destination", target) == target
        out.append({"name": p["name"], "path": p["path"], "mode": "auto" if granted else "review",
                    "since": dt.datetime.fromisoformat(p["granted_at"]).timestamp() if p.get("granted_at") else 0,
                    "mask_names": sorted({x.lower() for x in p.get("mask_names", [])} & set(_words("own_names.txt"))), "reviewed_words": sorted(x.lower() for x in p.get("reviewed_words", [])),
                    "until": p.get("valid_until", "") if re.fullmatch(r"\d{4}-\d\d-\d\d", p.get("valid_until", "")) else ""})
    return out


def _approvals():
    f = ROOT / "sync_projects.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"projects": []}


def grant(a):
    """Write down an approval that a person has given. The worker reads it in its next cycle; open, continued and old sessions follow by themselves."""
    day = dt.date.fromisoformat(a.until or "0001-01-01")
    if not (a.arg and a.path and a.by and a.ref) or not dt.date.today() <= day <= dt.date.today() + dt.timedelta(days=92):
        raise SystemExit("usage: grant NAME --path FOLDER --by WHO --ref WHERE --until YYYY-MM-DD (at most 92 days ahead)")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", a.arg) or mentions(a.arg, restricted_terms() or [""]):
        raise SystemExit("the name is shown on GitHub: plain letters, no restricted name")
    if {x.lower() for x in a.mask_name} - set(_words("own_names.txt")):
        raise SystemExit("only names in own_names.txt can be masked; every other restricted name holds the session")
    if {_norm(x) for x in a.path} & {_norm(HOME), _norm(HOME / "Desktop"), _norm(HOME / "Downloads"), _norm(Path(HOME.anchor))} or not all(Path(x).is_absolute() for x in a.path):
        raise SystemExit("name the folder of one project")
    data, repo = _approvals(), json.loads((ROOT / "sync_target.json").read_text(encoding="utf-8"))["repo"]
    data["projects"] = [p for p in data["projects"] if _norm(p["path"]) not in {_norm(x) for x in a.path}]
    data["projects"] += [{"path": x.replace("\\", "/"), "name": a.arg, "mode": "auto", "authorized_by": a.by, "authorization_ref": a.ref, "valid_until": a.until, "destination": repo,
                          "granted_at": now(), "mask_names": a.mask_name, "reviewed_words": a.reviewed_word} for x in a.path]
    write_atomic(ROOT / "sync_projects.json", json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    print(f"{a.arg}: {len(a.path)} folder(s) approved until {a.until} for {repo}")


def revoke(name):
    data, n = _approvals(), 0
    for p in data["projects"]:
        if p["name"] == name:
            p.update(mode="revoked", revoked_at=now())
            n += 1
    write_atomic(ROOT / "sync_projects.json", json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    return n


def survey(c):
    """What would happen to every recorded session after an approval. Local only: it contains paths and names."""
    terms, words, own, out = restricted_terms() or [], _words("review_words.txt"), set(_words("own_names.txt")), {}
    for row in c.execute("SELECT rel FROM files WHERE rel LIKE '%.jsonl'").fetchall():
        parts = Path(row["rel"]).parts
        if len(parts) != 2:
            continue
        sid, cwd, found, seen, way = Path(row["rel"]).stem, "", set(), set(), set()
        for ln in (RAW / row["rel"]).open(encoding="utf-8", errors="replace"):
            e = json.loads(ln) if ln.startswith("{") and ('"cwd"' in ln) else {}
            cwd = cwd or e.get("cwd", "")
            way |= {e.get("entrypoint")} - {None}
        for f in c.execute("SELECT rel, gen FROM files WHERE rel=? OR rel LIKE ?", (row["rel"], f"{parts[0]}/{sid}/%")).fetchall():
            for g in range(1, f["gen"] + 1):
                p = _gen_path(MD, f["rel"], g, ".md") if f["rel"].endswith(".jsonl") else _gen_path(RAW, f["rel"], g)
                if p.suffix in (".md", ".txt", ".output"):
                    plain = neutral(p.read_text(encoding="utf-8", errors="replace"))
                    found |= mentions("", terms, plain)
                    seen |= mentions("", words, plain)
        s = c.execute("SELECT last, prompts FROM sessions WHERE sid=?", (sid,)).fetchone()
        out.setdefault(cwd, []).append({"session": code("s", sid), "last": s["last"] if s else "", "prompts": s["prompts"] if s else 0, "started_by": sorted(way),
                                        "other_names": sorted(found - own), "own_names": sorted(found & own), "words": sorted(seen)})
    return out


def _norm(p):
    return str(p).replace("\\", "/").rstrip("/").lower()


def _parts(name, text):
    """Split at line ends. Earlier parts do not change when the session grows, so only the last one is uploaded again."""
    out, buf, size = [], [], 0
    for ln in text.splitlines(keepends=True):
        pieces = [ln[i:i + PART // 4] for i in range(0, len(ln), PART // 4)]      # a very long line is cut; 4 bytes per character at most
        for x in pieces:
            n = len(x.encode("utf-8", "replace"))
            if buf and size + n > PART:
                out.append("".join(buf))
                buf, size = [], 0
            buf.append(x)
            size += n
    if buf or not out:
        out.append("".join(buf))
    return {f"{name}-{i:04d}.md": t for i, t in enumerate(out, 1)}


BG_START = re.compile(r"^Command running in background with ID: (\w+)|^Async agent launched[\s\S]*?agentId: (\w+)")
BG_END = re.compile(r"<task-id>(\w+)</task-id>|<task_id>(\w+)</task_id>\s*(?:<task_type>\w+</task_type>\s*)?<status>(?:completed|failed|killed|stopped)")


def _progress(s, entries, files, written):
    """Task list, counts, failed calls and the latest messages of one session on one page. Nothing here is estimated."""
    tasks, last, calls, failed, finished, background, ended = {}, {}, {}, [], set(), {}, set()
    new = lambda text, state="pending": {"text": text, "state": state, "after": set(), "phase": ""}
    for e in entries:
        content = (e.get("message") or {}).get("content")
        if e.get("type") in ("user", "queue-operation"):
            ended |= {a or b for a, b in BG_END.findall(_text(content or e.get("content")))}
        if prompt_text(e) is not None:
            last["user"] = prompt_text(e)
        if e.get("type") not in ("user", "assistant"):
            continue
        for b in content if isinstance(content, list) else []:
            if b.get("type") == "tool_result":
                finished.add(b.get("tool_use_id"))
                for m in BG_START.finditer(_text(b.get("content"))):
                    background[m[1] or m[2]] = calls.get(b.get("tool_use_id"), ("tool", (e.get("timestamp") or "")[:19].replace("T", " "), ""))
            if b.get("type") == "text" and e.get("type") == "assistant":
                last["assistant"] = b.get("text", "")
            elif b.get("type") == "tool_result" and b.get("is_error"):
                why = next((x.strip() for x in _text(b.get("content")).splitlines() if x.strip()), "")
                failed.append(f"- {(e.get('timestamp') or '')[:16].replace('T', ' ')} {calls.get(b.get('tool_use_id'), ('tool',))[0]}: {why[:200]}")
            elif b.get("type") == "tool_use":
                i, name = b.get("input") or {}, b.get("name")
                if name in ("TaskStop", "KillShell"):
                    ended.add(str(i.get("task_id") or i.get("shell_id")))
                calls[b.get("id")] = (name, (e.get("timestamp") or "")[:19].replace("T", " "), str(i.get("command") or i.get("description") or i.get("file_path") or ""))
                if name == "TodoWrite":
                    tasks = {str(n): new(x.get("content", ""), x.get("status", "pending")) for n, x in enumerate(i.get("todos") or [], 1)}
                elif name == "TaskCreate":
                    n = str(len(tasks) + 1)
                    tasks[n] = new(i.get("subject", ""))
                    tasks[n]["phase"] = str((i.get("metadata") or {}).get("phase", ""))
                elif name == "TaskUpdate" and i.get("taskId"):
                    n = str(i["taskId"])
                    t = tasks.setdefault(n, new(f"task {n}"))
                    t["state"], t["text"] = i.get("status") or t["state"], i.get("subject") or t["text"]
                    t["phase"] = str((i.get("metadata") or {}).get("phase", t["phase"]))
                    t["after"] |= {str(x) for x in i.get("addBlockedBy") or []}
                    for x in i.get("addBlocks") or []:
                        tasks.setdefault(str(x), new(f"task {x}"))["after"].add(n)
    tasks = {n: t for n, t in tasks.items() if t["state"] != "deleted"}
    short = lambda x: x if len(x) <= 20_000 else x[:20_000] + "\n\n(continues in the session files below)"
    _, cells = session_row(s)
    cells.pop(1)                                          # "active" depends on the clock, not on the record
    head = [k.strip() for k in COLS.split("|") if k.strip() != "State"]
    waits = lambda t: [x for x in sorted(t["after"]) if x in tasks and tasks[x]["state"] != "completed"]
    by = lambda want: [t for t in tasks.values() if t["state"] == want]
    done, running, pending = by("completed"), by("in_progress"), by("pending")
    blocked = [f"{t['text']} (waits for: {', '.join(tasks[x]['text'] for x in waits(t))})" for t in pending if waits(t)]
    text = lambda items: "; ".join(items) or "none"
    lines = ["# Progress", "", *[f"- {k}: {v}" for k, v in zip(head, cells)], f"- Session start (UTC): {s['started'][:16].replace('T', ' ')}"]
    newest = lambda kind, key: next((str(e[key]) for e in reversed(entries) if e.get("type") == kind and e.get(key)), "")
    lines += [f"- {k}: {v}" for k, v in (("Title shown in the window", newest("ai-title", "aiTitle")), ("Permission mode", newest("permission-mode", "permissionMode"))) if v]
    if tasks:
        phases = dict.fromkeys(t["phase"] for t in running if t["phase"])
        lines += [f"- Current phase: {text(phases) if phases else 'not given in the task list'}", f"- Current task: {text([t['text'] for t in running])}",
                  f"- Tasks: {len(done)} completed, {len(running)} running, {len(pending)} pending",
                  f"- Progress: {len(done)} of {len(tasks)} tasks ({round(100 * len(done) / len(tasks))}%)",
                  f"- Blocked: {text(blocked)}", f"- Next: {text([t['text'] for t in pending if not waits(t)])}"]
    else:
        lines.append("- Progress: no task list in this session")
    lines += ["", "## Tasks", ""]
    for n, t in tasks.items():
        after = f"; after {', '.join('#' + x for x in sorted(t['after']))}" if t["after"] else ""
        lines.append(f"- [{'x' if t['state'] == 'completed' else ' '}] #{n} {t['text']} ({t['state']}{after})")
    running_calls = [x for k, x in calls.items() if k not in finished]
    still = [(f"{x[0]} in the background", *x[1:], k) for k, x in background.items() if k not in ended]
    seen = lambda k: f"; output last written {written['output-' + k]} UTC" if "output-" + k in written else ""
    lines += ["", "## Running now", "", *([f"- {x[0]} since {x[1]} UTC{seen(x[3]) if len(x) > 3 else ''}: {' '.join(x[2].split())[:300]}" for x in [*running_calls, *still]]
                                          + ["", "No end recorded yet. A result appears here only after Claude Code has saved it; output written so far is in the output files below."]
                                          if running_calls or still else ["none"])]
    lines += ["", "## Failed tool calls", "", *(failed[-20:] or ["none"])]
    return "\n".join([*lines, "", "## Latest prompt", "", short(last.get("user", "")), "", "## Latest reply", "", short(last.get("assistant", "")), "",
                      "## Files", "", *[f"- {f}" + next((f" (last written {w} UTC)" for k, w in written.items() if f.startswith(k + "-0")), "") for f in files], ""]), \
        [f"{x[0]} since {x[1]} UTC" for x in [*running_calls, *still]]


UNUSED = "The newest turn is shorter and does not need this page. Everything is in the session files.\n"


def _latest(entries):
    """The newest turn on one page: what started it, everything Claude wrote in it and the final reply in full, never shortened."""
    begins = [i for i, e in enumerate(entries) if e.get("type") == "user" and (prompt_text(e) is not None or (heading(e) or "").startswith("#### Notice"))
              and not (prompt_text(e) or "").startswith("[Request interrupted")]
    local = lambda i, n: (prompt_text(entries[i]) or "").startswith("<command-") and not any(e.get("type") == "assistant" for e in entries[i:n])
    start = max((i for i, n in zip(begins, [*begins[1:], len(entries)]) if not local(i, n)), default=0)       # /recap and the like start no turn
    turn, said, results, calls, recap, state, stop = entries[start:], [], set(), 0, "", "Claude is still working", ""
    asked = [f"{(heading(e) or '### User').strip('# ')}, {e.get('timestamp', '')}:\n\n{prompt_text(e) if prompt_text(e) is not None else _text((e.get('message') or {}).get('content'))}\n"
             for i, e in enumerate(turn) if i == 0 or prompt_text(e) is not None]
    for e in turn:
        m = e.get("message") or {}
        blocks = [b for b in m.get("content") if isinstance(b, dict)] if isinstance(m.get("content"), list) else []
        if e.get("type") == "assistant":
            stop = m.get("stop_reason") or stop
            calls += sum(b.get("type") == "tool_use" for b in blocks)
            text = "\n\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            if text:
                said.append((e.get("timestamp", ""), str(e.get("uuid", ""))[:8], text))
                state = "ended with an error" if e.get("isApiErrorMessage") else "complete, this is the final reply" if stop in ("end_turn", "stop_sequence") else "Claude is still working"
            elif stop == "tool_use":
                state = "Claude is still working"
        elif e.get("type") == "user" and _text(m.get("content")).startswith("[Request interrupted"):
            state = "stopped by the user"
        elif e.get("subtype") in ("away_summary", "local_command"):
            recap = re.sub(r"</?local-command-\w+>", "", str(e.get("content") or "")).strip() or recap
    end = max((e.get("timestamp") or "" for e in turn), default="")
    out = ["# Latest turn", "", f"- State: {state}", f"- Started: {turn[0].get('timestamp', '') if turn else ''}", f"- Last event: {end}", f"- Tool calls in this turn: {calls}. Calls and results are in the session files.",
           "", "## Started by", "", *asked, *(["## Recap or command output shown afterwards", "", recap, ""] if recap else []), "## Final reply" if state.startswith("complete") else "## Newest text", "", *([f"{said[-1][0]} · id {said[-1][1]}", "", said[-1][2]] if said else ["(no text yet)"])]
    out += ["", "## Earlier texts of this turn", "", *[f"{t} · id {i}\n\n{x}\n" for t, i, x in said[:-1]]] if len(said) > 1 else []
    return "\n".join(out) + "\n", state


def _complete(text, written, results):
    """Claude Code deletes the output file of a foreground command when it ends, often before its last lines were read.
    The result in the transcript has them. Returns the completed text, or None if no result begins with what was read."""
    part = text.replace("\r\n", "\n").strip("\n").rstrip()
    match = [(t, r) for t, r in results if part and t >= written - 2 and r.startswith(part)]
    if not match:
        return None
    full = min(match)[1].rstrip()
    n = len(full[len(part):].strip("\n").splitlines())
    return full + "\n" + (f"\n[logger] The last {n} lines were added from the result of this command in the transcript.\n" if n else "")


PARTIAL = "> **De-identified, not a full record.** Names were replaced with [NAME], as the approval of this project allows.\n\n"


_KNOWN = {}                                               # parsed and checked files of the sessions staged last, so that a new line does not cost a whole big session


def _known(sid, rules):
    """Memory of one session. It is dropped when a rule changes, and only a few sessions are kept."""
    kept = _KNOWN.pop(sid, None)
    _KNOWN[sid] = kept if kept and kept["rules"] == rules else {"rules": rules, "raw": {}, "text": {}, "checked": {}, "full": {}}
    while len(_KNOWN) > 4:
        _KNOWN.pop(next(iter(_KNOWN)))
    return _KNOWN[sid]


def _facts(raw, sid, project):
    """What staging needs from one transcript file: its rows, measured events, tool results and background tasks."""
    rows, results, background = [json.loads(x) for x in raw.splitlines() if x.startswith(b"{")], [], set()
    events = [(e["uuid"], sid, project, epoch(e["timestamp"])) for e in rows
              if e.get("uuid") and e.get("timestamp") and (e.get("type") in ("user", "assistant", "system") or prompt_text(e) is not None) and not only_thinking(e)]
    for e in rows:
        blocks = (e.get("message") or {}).get("content") if e.get("type") == "user" and e.get("timestamp") else None
        for b in blocks if isinstance(blocks, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                text = _text(b.get("content")).replace("\r\n", "\n")
                background |= {m[1] or m[2] for m in BG_START.finditer(text)}
                results.append((epoch(e["timestamp"]), re.sub(r"\AExit code \d+\n", "", text).lstrip("\n")))
    return rows, events, results, background


def stage(c, p, until=float("inf")):
    """Prepare every changed session of a project, the newest first. After `until` the rest waits for the next cycle, so that old records never delay a running session."""
    terms, words = restricted_terms(), [w for w in _words("review_words.txt") if w not in p["reviewed_words"]]
    hide = re.compile("|".join(map(re.escape, sorted(p["mask_names"], key=len, reverse=True))) or r"(?!)", re.I)
    done, files = 0, {}
    for f in c.execute("SELECT * FROM files ORDER BY rel").fetchall():
        x = f["rel"].split("/")
        if len(x) > 2 or f["rel"].endswith(".jsonl"):
            files.setdefault((x[0], x[1].removesuffix(".jsonl") if len(x) == 2 else x[1]), []).append(f)
    for row in c.execute("SELECT rel FROM files WHERE rel LIKE '%.jsonl' ORDER BY mtime DESC").fetchall():
        parts = Path(row["rel"]).parts
        if len(parts) != 2 or not in_project(p, parts[0]):
            continue
        if done and time.time() > until:
            break
        sid = Path(row["rel"]).stem
        own = files[parts[0], sid]
        still = lambda f: f["rel"].endswith(".output") and time.time() - f["mtime"] / 1e9 < 60      # may still be growing
        mark = hashlib.sha256(json.dumps([[f["rel"], f["off"], f["gen"], still(f)] for f in own] + [p["path"], p["name"], terms, words, p["mask_names"], _words("harmless_words.txt"), FORMAT]).encode()).hexdigest()
        old = c.execute("SELECT * FROM staged WHERE sid=?", (sid,)).fetchone()
        if old and old["mark"] == mark:
            continue
        done += 1
        beat()                                            # a big session takes a while; that is no standstill
        known = _known(sid, [p["name"], terms, words, p["mask_names"], _words("harmless_words.txt")])
        entries, texts, events, written, results, outputs, background = [], {}, [], {}, [], {}, set()
        for f in own:
            rel = Path(f["rel"])
            for g in range(1, f["gen"] + 1):
                tag = f"-gen{g}" if g > 1 else ""
                if rel.suffix == ".jsonl":
                    version = (f["off"], f["gen"])
                    if known["raw"].get((rel, g), ("",))[0] != version:
                        rows, *facts = _facts(_gen_path(RAW, rel, g).read_bytes(), sid, p["name"])
                        known["raw"][rel, g] = version, rows if len(rel.parts) == 2 else [], facts
                        known["text"][rel, g] = _gen_path(MD, rel, g, ".md").read_text(encoding="utf-8")
                    _, rows, facts = known["raw"][rel, g]
                    entries += rows
                    events += [(*x, time.time()) for x in facts[0] if x[3] >= p.get("since", 0)]      # what is older than the approval is a backfill, no delay
                    results += facts[1]
                    background |= facts[2]
                    name = "session" if len(rel.parts) == 2 else rel.stem
                    texts[re.sub(r"[^\w-]", "_", name) + tag] = known["text"][rel, g]
                elif rel.suffix in (".txt", ".output"):
                    version = (f["off"], f["gen"], f["tail"])
                    if known["raw"].get((rel, g), ("",))[0] != version:
                        known["raw"][rel, g] = version, _gen_path(RAW, rel, g).read_text(encoding="utf-8", errors="replace")
                    text = known["raw"][rel, g][1]
                    if still(f):                          # a half-written last line could hide a secret from the masks
                        text = text[:text.rfind("\n") + 1]
                    name = "output-" + re.sub(r"[^\w-]", "_", rel.stem)
                    texts[name + tag] = text
                    if rel.suffix == ".output":
                        outputs[name + tag] = (rel.stem, f["mtime"] / 1e9)
                    written[name] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(f["mtime"] / 1e9))
        there = {x.stem for x in TASKS.glob(f"*/{sid}/tasks/*.output")} if outputs else set()      # one search, not one for every file
        for name, (task, at) in outputs.items():
            if task in background:                        # these files stay until Claude Code cleans up, so they are complete
                continue
            if (texts[name], at) not in known["full"]:
                full = _complete(texts[name], at, results)
                if full:                                  # later results never change it
                    known["full"][texts[name], at] = full
            full = known["full"].get((texts[name], at))
            if full:
                texts[name] = full
            elif task not in there:
                texts[name] += "\n[logger] Claude Code deleted this file when the command ended, so its last lines may be missing here. The full result is in the transcript.\n"
        dirs = {_norm(e["cwd"]) for e in entries if e.get("cwd")}
        root, state = _norm(p["path"]), "staged"
        if terms is None:
            state = "held: restricted_terms.txt is missing"
        elif not dirs:
            state = "waiting: nothing recorded yet"
        elif any(d != root and not d.startswith(root + "/") for d in dirs):
            state = "held: the session also worked outside this project"
        else:
            for name, text in texts.items():
                known["checked"][name] = check_text(known["checked"].get(name), text, terms, words, hide)
            seen = [known["checked"][name] for name in texts]
            found = set().union(*(x["found"] for x in seen))
            if found - set(p["mask_names"]):
                state = "held: contains a restricted term"
            elif any(x["left"] for x in seen):
                state = "held: a restricted term cannot be masked"         # for example written with escapes
            elif any(x["words"] for x in seen):
                state = "held: contains words that a person has to look at"
        n, names = 0, 0
        if state.startswith("held") and not (old and old["state"] == state):
            put(c, "live_late:" + p["name"], "1")         # the pages must say so soon
        if state == "staged":
            docs = {}

            def safe(text):
                text, k = clean(text)
                text, m = hide.subn("[NAME]", text)
                return text, k, m
            for name, text in texts.items():
                text, k, m = known["checked"][name]["safe"]
                n, names = n + k, names + m
                docs.update(_parts(name, text))
            page, running = _progress(c.execute("SELECT * FROM sessions WHERE sid=?", (sid,)).fetchone(), entries, sorted(docs), written)
            text = safe(page)[0]
            put(c, "running:" + sid, json.dumps([safe(x)[0] for x in running]))
            c.executemany("INSERT OR IGNORE INTO events(id,sid,project,ts,seen_at) VALUES(?,?,?,?,?)", events)
            docs["progress.md"] = text
            page, state_of_turn = _latest(entries)
            docs.update({k.replace("-0001", ""): v for k, v in _parts("latest", safe(page)[0]).items()})        # a very long reply continues in latest-0002.md
            for r in c.execute("SELECT path FROM detail WHERE sid=? AND path LIKE '%/latest-%'", (sid,)).fetchall():
                docs.setdefault(Path(r["path"]).name, UNUSED)      # left over from an earlier, longer turn
            first = next((prompt_text(e) for e in entries if prompt_text(e) is not None), "")
            put(c, "about:" + sid, json.dumps({"state": state_of_turn, "title": " ".join(safe(first)[0].split())[:90]}))
            put(c, "names:" + sid, names)
            before = {r["path"]: r["sha"] for r in c.execute("SELECT path, sha FROM detail WHERE sid=?", (sid,))}
            for name, text in docs.items():
                if names and text != UNUSED:
                    text = PARTIAL + text
                path, data = f"{p['name']}/{code('s', sid)}/{name}", text.encode("utf-8", "replace")
                if before.get(path) == hashlib.sha256(data).hexdigest() and (OUTBOX / "detail" / path).exists():
                    continue
                write_atomic(OUTBOX / "detail" / path, data)
                c.execute("INSERT INTO detail(path,sid,project,sha,bytes) VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET sha=excluded.sha, bytes=excluded.bytes",
                          (path, sid, p["name"], hashlib.sha256(data).hexdigest(), len(data)))
        c.execute("INSERT OR REPLACE INTO staged VALUES(?,?,?,?,?,?)", (sid, p["name"], mark, state, n, now()))
        c.commit()


RELEASABLE = "sha<>synced_sha AND sid IN (SELECT sid FROM staged WHERE state='staged')"


def latency(c, since, project=None):
    """Seconds from the time Claude Code gave an event until it was read back from GitHub."""
    since = max(since, float(get(c, "live_since", 0)))    # older records were uploaded late by an earlier version
    q, args = "SELECT ts, synced_at FROM events WHERE ts>=?", [since]
    if project:
        q, args = q + " AND project=?", [since, project]
    rows = c.execute(q, args).fetchall()
    v = sorted(r["synced_at"] - r["ts"] for r in rows if r["synced_at"])
    at = lambda f: round(v[min(len(v) - 1, int(f * len(v)))], 1) if v else ""
    return {"events": len(rows), "waiting": len(rows) - len(v), "p50_s": at(0.5), "p95_s": at(0.95), "max_s": at(1)}


def live_page(c, t, p):
    """Entry page of a project: state of every session and a direct link to every file."""
    link, l = f"https://github.com/{t['repo']}/blob/{t['branch']}/{t['dir']}", latency(c, time.time() - 3600, p["name"])
    delay = f"{l['events'] - l['waiting']} events, median {l['p50_s']} s, 95% within {l['p95_s']} s, longest {l['max_s']} s" if l["max_s"] != "" else "nothing measured yet"
    late = f"; {l['waiting']} more events are measured after this upload" if l["waiting"] else ""
    out = [f"# {p['name']}: live record", "", f"- Page written: {now()}. The upload ends some seconds later, so do not measure the delay with this time.", "- New events are looked for every "
           f"{INTERVAL:g} s and uploaded at most every {DETAIL_EVERY:g} s, also while Claude Code is still working.",
           f"- Last hour, time from event to readable here: {delay}{late}"]
    for h in c.execute("SELECT sid, state FROM staged WHERE project=? AND state LIKE 'held%' ORDER BY at DESC", (p["name"],)):
        out.append(f"- Not uploaded, waits for a person: session {code('s', h['sid'])}, {h['state'][6:]}")
    for s in c.execute("SELECT s.* FROM sessions s JOIN staged g ON g.sid=s.sid WHERE g.project=? AND g.state='staged' ORDER BY s.last DESC LIMIT 15", (p["name"],)):
        run, k = json.loads(get(c, "running:" + s["sid"], "[]")), code("s", s["sid"])
        files = [r["path"] for r in c.execute("SELECT path FROM detail WHERE sid=? ORDER BY path", (s["sid"],))]
        out += ["", f"## Session {k}", "", f"- Last turn: {json.loads(get(c, 'about:' + s['sid'], '{}')).get('state', '')}", f"- Last event: {s['last'][:19].replace('T', ' ')} UTC",
                f"- State: {'waiting for ' + ', '.join(run) if run else 'no call running'}", *[f"- {link}/{f}" for f in files if len(files) <= 40 or re.search(r"/(latest|session|progress)[^/]*$", f)],
                *([f"- {len(files)} files, all in the folder: {link.replace('/blob/', '/tree/')}/{p['name']}/{k}"] if len(files) > 40 else [])]
    return ("\n".join(out) + "\n").encode()


def index_page(c, t, p):
    """Every session of a project with stable links, so that an old conversation can be found without knowing its code."""
    link = f"https://github.com/{t['repo']}/blob/{t['branch']}/{t['dir']}/{p['name']}"
    out = [f"# {p['name']}: all sessions", "", "Newest first. The links stay the same when a session is continued.", "",
           "| Session | Started (UTC) | Last event (UTC) | Prompts | Tools | Last turn | First prompt | Read |", "|" + " --- |" * 8]
    for s in c.execute("SELECT s.*, g.state FROM sessions s JOIN staged g ON g.sid=s.sid WHERE g.project=? ORDER BY s.last DESC", (p["name"],)):
        k, a = code("s", s["sid"]), json.loads(get(c, "about:" + s["sid"], "{}"))
        if s["state"] != "staged":
            up = c.execute("SELECT MAX(verified_at) t FROM detail WHERE sid=? AND synced_sha<>''", (s["sid"],)).fetchone()["t"]
            out.append(f"| {k} | | | | | not uploaded{' after ' + up if up else ''}: {s['state'].replace('|', '/')} | | {f'[earlier part]({link}/{k}/session-0001.md)' if up else ''} |")
            continue
        when = lambda x: (x or "")[:19].replace("T", " ")
        title = re.sub(r"([|\\<>\[\]`*_#])", r"\\\1", a.get("title", ""))
        out.append(f"| {k} | {when(s['started'])} | {when(s['last'])} | {s['prompts']} | {s['tools']} | {a.get('state', '')} | {title} | [latest turn]({link}/{k}/latest.md), [everything]({link}/{k}/session-0001.md), [folder]({link.replace('/blob/', '/tree/')}/{k}) |")
    return ("\n".join(out) + "\n").encode()


def latest_page(c, t, p):
    """Always the newest turn of the project under one address."""
    h = c.execute("SELECT s.sid, g.state, g.at FROM sessions s JOIN staged g ON g.sid=s.sid WHERE g.project=? AND g.state NOT LIKE 'waiting%' ORDER BY s.last DESC", (p["name"],)).fetchone()
    if h and h["state"].startswith("held"):               # no old text here that looks like the newest one
        k, up = code("s", h["sid"]), c.execute("SELECT MAX(verified_at) t FROM detail WHERE sid=? AND synced_sha<>''", (h["sid"],)).fetchone()["t"]
        return "\n".join([f"Session {k}. [All sessions](INDEX.md), [live state](LIVE.md)", "", "# Latest turn", "", "- State: **not on GitHub, the upload of this session is stopped**",
                          f"- Reason: {h['state']}", f"- Last upload of this session: {up or 'none'}", *([f"- Uploaded before that: [session files]({k}/session-0001.md). Newer text is only on the computer."] if up else []), ""]).encode()
    s = c.execute("SELECT s.sid FROM sessions s JOIN staged g ON g.sid=s.sid WHERE g.project=? AND g.state='staged' ORDER BY s.last DESC", (p["name"],)).fetchone()
    k = code("s", s["sid"]) if s else ""
    f = OUTBOX / "detail" / p["name"] / k / "latest.md"
    more = [Path(r["path"]).name for r in c.execute("SELECT path FROM detail WHERE sid=? AND path LIKE '%/latest-%' ORDER BY path", (s["sid"],))] if s else []
    more = [x for x in more if (f.parent / x).read_text(encoding="utf-8") != UNUSED]
    cont = f"**This page is only the first part of a long turn. It continues in {', '.join(f'[{x}]({k}/{x})' for x in more)}.**\n\n" if more else ""
    return f"Session {k}. [All sessions](INDEX.md), [this session]({k}/session-0001.md), [live state](LIVE.md)\n\n{cont}".encode() + f.read_bytes() if s and f.exists() else None


def sync_detail(c, t):
    ready, projects, began = [], sync_projects(), time.time()
    if not get(c, "live_since"):
        put(c, "live_since", time.time())
    for p in projects:
        key = "stage:" + p["name"]
        if due(c, key):
            try:
                stage(c, p, began + STAGE_S)
                succeeded(c, key, "stage")
                c.commit()
            except Exception as ex:
                c.rollback()
                failed(c, key, "stage", ex, longest=120)
        ready += [(p, d) for d in c.execute(f"SELECT * FROM detail WHERE project=? AND {RELEASABLE} ORDER BY path", (p["name"],)).fetchall()
                  if p["mode"] == "auto" or d["approved_sha"] == d["sha"]]
    last = {r["sid"]: r["last"] or "" for r in c.execute("SELECT sid, last FROM sessions")}
    ready.sort(key=lambda x: not re.search(r"/(latest|session|progress)[^/]*$", x[1]["path"]))      # what a reader looks for, before hundreds of files of subagents
    ready.sort(key=lambda x: last.get(x[1]["sid"], ""), reverse=True)      # old records that are uploaded again must not delay a running session
    since = time.time() - float(get(c, "batch_at", 0))
    if since < DETAIL_EVERY - INTERVAL / 2:               # half a cycle early, or a hair's breadth costs a whole one
        return not ready or since > 120                   # status pages give way, but not for ever
    if not due(c, "batch"):
        return True
    items, rows, size, pages = {}, {}, 0, []
    for p, d in ready:
        if d["path"] in items or len(items) >= MAX_FILES or (items and size + d["bytes"] > MAX_BYTES):
            continue
        data = (OUTBOX / "detail" / d["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != d["sha"]:
            failed(c, "detail:" + d["path"], "detail", RuntimeError("staged file was changed; it will not be uploaded"), d["sid"])
            continue
        items[d["path"]], rows[d["path"]], size = data, d, size + len(data)
    for p in {p["name"]: p for p in projects if p["mode"] == "auto"}.values():
        sids = [r["sid"] for r in c.execute("SELECT sid FROM staged WHERE project=? AND state='staged'", (p["name"],))]
        busy = since > 120 and any(get(c, "running:" + x, "[]") != "[]" and epoch(c.execute("SELECT last FROM sessions WHERE sid=?", (x,)).fetchone()["last"]) > time.time() - 3600 for x in sids)
        late = since > 120 and get(c, "live_late:" + p["name"])            # one more time after the last upload, with its delay
        if busy or late or any(d["project"] == p["name"] for d in rows.values()):
            pages.append(p["name"])
            tail = "" if t.get("primary", True) else f"-{computer()}"
            for name, page in (("LIVE", live_page(c, t, p)), ("INDEX", index_page(c, t, p)), ("LATEST", latest_page(c, t, p))):
                if page:
                    items[f"{p['name']}/{name}{tail}.md"] = page
    if not items:
        return True
    status = index_file(c, t)                             # travels with the records, a separate upload would cost 10 s
    if status:
        items[status[0]] = status[1]
    put(c, "batch_at", time.time() + (0 if is_small(items) else DETAIL_EVERY * 0.75))      # a big commit is three writes
    beat()
    try:
        commit, committed = push_batch(t, items)
        for path, d in rows.items():
            c.execute("UPDATE detail SET synced_sha=?, commit_sha=?, verified_at=? WHERE path=?", (d["sha"], commit, now(), path))
            c.execute("DELETE FROM fails WHERE key=?", ("detail:" + path,))
        if status:
            index_done(c, status[2], commit)
        for name in pages:
            put(c, "live_late:" + name, "1" if any(d["project"] == name for d in rows.values()) else "")
        for sid in {d["sid"] for d in rows.values()}:
            if not c.execute("SELECT 1 FROM detail WHERE sid=? AND sha<>synced_sha", (sid,)).fetchone():
                c.execute("UPDATE events SET committed_at=?, synced_at=?, commit_sha=? WHERE sid=? AND synced_at IS NULL", (committed, time.time(), commit, sid))
        c.execute("DELETE FROM events WHERE ts<?", (time.time() - INDEX_DAYS * 86400,))
        succeeded(c, "batch", "batch")
        c.commit()
    except Exception as ex:
        c.rollback()
        limited = re.search(r"rate limit|HTTP 429|abuse", str(ex), re.I)      # GitHub asks to slow down; an outage needs quick retries
        failed(c, "batch", "batch", ex, longest=900 if limited else DETAIL_EVERY)
    return True


def verify_project(c, name):
    t = json.loads((ROOT / "sync_target.json").read_text(encoding="utf-8"))
    bad = 0
    for d in c.execute("SELECT * FROM detail WHERE project=? AND synced_sha<>'' ORDER BY path", (name,)).fetchall():
        remote = base64.b64decode(gh_api(f"repos/{t['repo']}/contents/{t['dir']}/{d['path']}?ref={t['branch']}")["content"])
        ok = hashlib.sha256(remote).hexdigest() == d["synced_sha"]
        bad += not ok
        print(f"{'same' if ok else 'DIFFERENT'} {len(remote)} {d['path']} https://github.com/{t['repo']}/commit/{d['commit_sha']}")
    return bad


# ---------------------------------------------------------------- health
def hook_state():
    try:
        s = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        found = {ev for ev, groups in (s.get("hooks") or {}).items() for g in groups for h in g.get("hooks", [])
                 if re.search(r"cc_global_log|claude-conversation-logger", h.get("command", ""))}
        return {"present": sorted(found), "disabled": bool(s.get("disableAllHooks"))}
    except Exception as ex:
        return {"present": [], "disabled": False, "error": f"{type(ex).__name__}: {ex}"}


def health(c):
    beat = {}
    try:
        beat = json.loads(BEAT.read_text(encoding="utf-8"))
    except Exception:
        pass
    age = time.time() - beat.get("t", 0)
    known = {r["rel"]: r for r in c.execute("SELECT rel,size,mtime,off,gen FROM files")}
    lag, bad_copy = [], []
    for src, rel in sources(c):
        try:
            if not src.is_file() or "/memory/" in f"/{rel}":
                continue
            st, r = src.stat(), known.get(rel)
        except FileNotFoundError:
            continue
        if not r or r["size"] != st.st_size:
            if time.time() - st.st_mtime > STALE_S:       # still being written is not a problem
                lag.append(rel)
    for rel, r in known.items():
        p = _gen_path(RAW, rel, r["gen"])
        if r["off"] and (not p.exists() or p.stat().st_size < r["off"]):
            bad_copy.append(rel)
    fails = [dict(r) for r in c.execute("SELECT * FROM fails")]
    out = {s: c.execute("SELECT COUNT(*) FROM outbox WHERE state=?", (s,)).fetchone()[0] for s in ("approved", "synced")}
    out["pending_review"] = len(list((OUTBOX / "pending").glob("*"))) if (OUTBOX / "pending").exists() else 0
    try:
        auto = [p["name"] for p in sync_projects() if p["mode"] == "auto"]
        cfg_error = ""
    except Exception as ex:
        auto, cfg_error = [], f"{type(ex).__name__}: {ex}"
    one = lambda q, *a: c.execute(q, a).fetchone()[0]
    marks = ",".join("?" * len(auto)) or "''"
    detail = {"uploaded": one("SELECT COUNT(*) FROM detail WHERE synced_sha<>''"),
              "queued": one(f"SELECT COUNT(*) FROM detail WHERE {RELEASABLE} AND (approved_sha=sha OR project IN ({marks}))", *auto),
              "waiting_for_review": one(f"SELECT COUNT(*) FROM detail WHERE {RELEASABLE} AND approved_sha<>sha AND project NOT IN ({marks})", *auto),
              "held_sessions": one("SELECT COUNT(*) FROM staged WHERE state LIKE 'held%'")}
    last = c.execute("SELECT * FROM outbox WHERE state='synced' ORDER BY verified_at DESC LIMIT 1").fetchone()
    idx = c.execute("SELECT commit_sha, verified_at FROM outbox WHERE state='index'").fetchone()
    hooks, alerts = hook_state(), []
    if age > STALE_S:
        alerts.append(f"worker heartbeat is {int(age)}s old" if beat else "worker has never run")
    if lag:
        alerts.append(f"{len(lag)} transcript files are not archived yet")
    if bad_copy:
        alerts.append(f"{len(bad_copy)} archive copies are missing or short")
    if not hooks["present"] or hooks["disabled"]:
        alerts.append("logger hooks are missing or disabled (the archive itself does not need them)")
    if cfg_error:
        alerts.append(f"sync_projects.json: {cfg_error}")
    if fails:
        alerts.append(f"{len(fails)} items are waiting for a retry")
    return {"at": now(), "ok": not alerts, "alerts": alerts, "worker_pid": beat.get("pid"), "heartbeat_age_s": int(age),
            "files": len(known), "not_archived": lag[:20], "bad_copies": bad_copy[:20], "retrying": fails[:20],
            "hooks": hooks, "outbox": out, "detail": detail, "latency_1h": latency(c, time.time() - 3600), "last_sync": dict(last) if last else None, "status_index": dict(idx) if idx else None, "last_archived":
            (c.execute("SELECT MAX(at) FROM files").fetchone()[0])}


def write_status(c):
    h = {"version": VERSION, "computer": computer(), **health(c)}
    write_atomic(STATUS / "health.json", json.dumps(h, ensure_ascii=False, indent=1))
    ls, ix = h["last_sync"] or {}, h["status_index"] or {}
    write_atomic(STATUS / "HEALTH_STATUS.md", "\n".join([
        "# Health", "", f"- Checked: {h['at']}", f"- Overall: {'OK' if h['ok'] else 'NEEDS ATTENTION'}",
        *[f"- Alert: {a}" for a in h["alerts"]], f"- Worker: pid {h['worker_pid']}, heartbeat {h['heartbeat_age_s']}s ago",
        f"- Files archived: {h['files']}, last at {h['last_archived']}", f"- Logger hooks on: {', '.join(h['hooks']['present'])}", ""]))
    write_atomic(STATUS / "SYNC_STATUS.md", "\n".join([
        "# GitHub sync", "", "Files and session records need a person's approval, except projects with a recorded authorization. The anonymous session status is automatic.", "",
        f"- Session status last uploaded: {ix.get('verified_at', 'never')} {ix.get('commit_sha', '')}",
        *[f"- Session records, {k.replace('_', ' ')}: {v}" for k, v in h["detail"].items()],
        "- Last hour, event to readable on GitHub: " + ", ".join(f"{k} {v}" for k, v in h["latency_1h"].items()),
        f"- Single files waiting for review: {h['outbox']['pending_review']}", f"- Approved, not yet uploaded: {h['outbox']['approved']}",
        f"- Uploaded and verified: {h['outbox']['synced']}",
        f"- Last verified upload: {ls.get('verified_at', 'none')} {ls.get('name', '')} {ls.get('commit_sha', '')}", ""]))
    rows = ["# Sessions", "", "Local only. Prompts include automatic messages. Task counts come from the session's own list; blank means none.", "",
            f"| Code | Project code | Project | Session | {COLS} |", "|" + " --- |" * 13]
    for s in c.execute("SELECT * FROM sessions ORDER BY last DESC"):
        rows.append("| " + " | ".join(map(str, [code("s", s["sid"]), code("p", s["project"]), s["project"], s["sid"],
                                                *session_row(s)[1]])) + " |")
    write_atomic(STATUS / "SESSION_INDEX.md", "\n".join(rows) + "\n")
    return h


METRICS = "at,worker_pid,cycle_s,files,behind,bad_copies,queued,uploaded,held,failing,errors_logged,cpu_s,memory_mb,latest_commit,events_1h,events_waiting,latency_p50_s,latency_p95_s,latency_max_s"


def memory_mb():
    """Working set of this process."""
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in "peak ws a b c d e f".split()]
    m = Counters(cb=ctypes.sizeof(Counters))
    ok = ctypes.WinDLL("psapi").GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(m), m.cb)
    return round(m.ws / 1e6, 1) if ok else ""


def write_metrics(c, h, seconds):
    """One line per cycle. A gap between two lines means that the worker or the computer was not running."""
    p, log = STATUS / "metrics.csv", ROOT / "errors.jsonl"
    if p.exists() and (p.stat().st_size > 5_000_000 or p.open(encoding="utf-8").readline().strip() != METRICS):
        os.replace(p, p.with_name(f"metrics-{time.strftime('%Y%m%d-%H%M%S')}.csv"))
    last = c.execute("SELECT commit_sha FROM (SELECT commit_sha, verified_at FROM detail UNION ALL SELECT commit_sha, verified_at FROM outbox) "
                     "WHERE commit_sha<>'' ORDER BY verified_at DESC LIMIT 1").fetchone()
    row = [h["at"], os.getpid(), round(seconds, 1), h["files"], len(h["not_archived"]), len(h["bad_copies"]), h["detail"]["queued"], h["detail"]["uploaded"],
           h["detail"]["held_sessions"], len(h["retrying"]), len(log.read_bytes().splitlines()) if log.exists() else 0,
           round(time.process_time(), 1), memory_mb(), last[0][:12] if last else "", *h["latency_1h"].values()]
    with open(p, "a", encoding="utf-8", newline="\n") as f:
        f.write(("" if f.tell() else METRICS + "\n") + ",".join(map(str, row)) + "\n")


def beat(changed=0, errors=0):
    write_atomic(BEAT, json.dumps({"t": time.time(), "pid": os.getpid(), "at": now(), "changed": changed, "errors": errors}))


def cycle(c, full=True):
    t0 = time.time()
    reindex(c)
    changed, errors = scan(c)
    if full:
        finish_recordings(c)
    calm = sync(c)
    beat(changed, errors)
    if full:
        h = write_status(c)
        if calm:
            publish_computer(c, h)
        write_metrics(c, h, time.time() - t0)
    return changed, errors


def worker():
    lock = SingleInstance("worker.lock")
    if not lock.acquire():
        return
    c, full_at = db(), 0.0
    try:
        note_start(c)
    except Exception as ex:
        c.rollback()
        log_error("starts", ex)
    while True:
        began = time.time()
        try:
            full = began - full_at >= FULL_EVERY
            cycle(c, full)
            full_at = began if full else full_at
        except Exception as ex:
            log_error("worker", ex)
            try:
                c.close()
            except Exception:
                pass
            time.sleep(5)
            c = db()
        pause = INTERVAL - (time.time() - began)
        try:                                              # text is waiting: look again as soon as the next upload is allowed
            next_ = float(get(c, "batch_at", 0)) + DETAIL_EVERY - INTERVAL / 2 - time.time()
            pause = min(pause, next_) if next_ > 0 else pause
        except sqlite3.Error:
            pass
        time.sleep(max(1.0 if INTERVAL >= 5 else 0.05, pause))


def watchdog():
    c = db()
    h = health(c)
    restarted = False
    probe = SingleInstance("worker.lock")
    gone = probe.acquire()                                # nobody holds the lock: the worker is really gone
    end = time.time() + INTERVAL + 15                     # after sleep the heartbeat is old until the worker has had one cycle
    while not gone and h["heartbeat_age_s"] > STALE_S and time.time() < end:
        time.sleep(1)
        h, gone = health(c), probe.acquire()
    if gone or h["heartbeat_age_s"] > STALE_S:
        if gone:
            probe.release()
            exe = Path(sys.executable).with_name("pythonw.exe")
            subprocess.Popen([str(exe if exe.exists() else sys.executable), os.path.abspath(__file__), "worker"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=(0x8 | 0x200 | NOWIN) if os.name == "nt" else 0, close_fds=True)
            restarted = True
            log_error("watchdog", RuntimeError("worker was not running"), recovery="worker_restarted")
        else:
            log_error("watchdog", RuntimeError("worker holds its lock but the heartbeat is old"), recovery="needs_attention")
    if h["alerts"]:
        STATUS.mkdir(parents=True, exist_ok=True)
        with open(STATUS / "ALERTS.md", "a", encoding="utf-8", newline="\n") as f:
            f.write(f"- {h['at']} {'; '.join(h['alerts'])}{' -> worker restarted' if restarted else ''}\n")
    return h, restarted


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["worker", "once", "watchdog", "health", "show", "search", "pending", "approve",
                                    "review", "approve-project", "verify-project", "projects", "grant", "revoke"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--reviewer")
    ap.add_argument("--path", action="append", default=[], help="grant: folder of the project; repeat it if the project was moved")
    ap.add_argument("--by", help="grant: who gave the approval")
    ap.add_argument("--ref", help="grant: where it is written down")
    ap.add_argument("--until", help="grant: last day, YYYY-MM-DD, at most 92 days ahead")
    ap.add_argument("--mask-name", action="append", default=[], help="grant: name of the own organisation that may be replaced instead of holding the session")
    ap.add_argument("--reviewed-word", action="append", default=[], help="grant: word of review_words.txt that a person has looked at")
    a = ap.parse_args()
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    if a.cmd == "worker":
        return worker()
    c = db()
    if a.cmd == "once":
        lock = SingleInstance("worker.lock")
        if not lock.acquire():
            raise SystemExit("the worker is running; it will pick up changes by itself")
        print("changed=%d errors=%d" % cycle(c))
    elif a.cmd == "watchdog":
        h, r = watchdog()
        if sys.stdout:
            print(json.dumps({"ok": h["ok"], "alerts": h["alerts"], "restarted": r}, ensure_ascii=False))
    elif a.cmd == "health":
        h = {"version": VERSION, "computer": computer(), **health(c)}
        print(json.dumps(h, ensure_ascii=False, indent=1))
        raise SystemExit(0 if h["ok"] else 2)
    elif a.cmd == "show":
        for p in sorted(MD.rglob(f"{a.arg}*.md")):
            print(p)
    elif a.cmd == "search":
        for p in sorted(MD.rglob("*.md")):
            for n, line in enumerate(p.open(encoding="utf-8", errors="replace"), 1):
                if a.arg.lower() in line.lower():
                    print(f"{p}:{n}: {line.strip()[:200]}")
    elif a.cmd == "pending":
        for p in sorted((OUTBOX / "pending").glob("*")):
            print(p, "|", "; ".join(sorted(set(violations(p.read_text(encoding="utf-8"))))) or "no automatic findings")
    elif a.cmd == "approve":
        if not a.arg or not a.reviewer:
            raise SystemExit("usage: approve NAME --reviewer WHO")
        approve(c, a.arg, a.reviewer)
    elif a.cmd == "review":
        for r in c.execute("SELECT * FROM staged WHERE project=? ORDER BY at", (a.arg,)):
            print(f"{code('s', r['sid'])} {r['state']}, {r['redactions']} masked")
        for d in c.execute(f"SELECT * FROM detail WHERE project=? AND approved_sha<>sha AND {RELEASABLE} ORDER BY path", (a.arg,)):
            print(OUTBOX / "detail" / d["path"], d["bytes"], "bytes")
    elif a.cmd == "approve-project":
        if not a.arg or not a.reviewer:
            raise SystemExit("usage: approve-project PROJECT --reviewer WHO")
        n = c.execute(f"UPDATE detail SET approved_sha=sha, reviewer=? WHERE project=? AND approved_sha<>sha AND {RELEASABLE}", (a.reviewer, a.arg)).rowcount
        c.commit()
        print(f"approved {n} files as they are now; later changes need a new approval")
    elif a.cmd == "projects":
        write_atomic(ROOT / "projects.json", json.dumps(survey(c), ensure_ascii=False, indent=1).encode("utf-8"))
        print(ROOT / "projects.json", "(local only)")
    elif a.cmd == "grant":
        grant(a)
    elif a.cmd == "revoke":
        print("folders without approval now:", revoke(a.arg))
    elif a.cmd == "verify-project":
        raise SystemExit(1 if verify_project(c, a.arg) else 0)


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        log_error("cli", ex, recovery="failed")
        raise
