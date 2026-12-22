#!/usr/bin/env python3
"""Local, lossless archive of Claude Code sessions, run by a background worker that does not depend on hooks.

Why polling: hooks do not run when a session is killed, runs out of quota mid-turn or never reaches Stop. The session
transcripts under ~/.claude/projects are written continuously by Claude Code itself, so the worker copies those.

  raw/       byte copy of every transcript, subagent transcript and stored tool result (never truncated, never pruned)
  md/        readable rendering of the same data (hidden model reasoning is left out)
  status/    HEALTH_STATUS.md, SYNC_STATUS.md, SESSION_INDEX.md, health.json, ALERTS.md
  outbox/    files that may leave this computer: pending/ -> (a person approves) -> approved/ -> synced/

Files leave this computer only after a person approved that exact content (the approval is tied to its SHA-256).
The one automatic upload is SESSION_STATUS.md: anonymous codes, times and counts in a fixed layout, never any text from a
session. It is off unless sync_target.json contains "status_index": true.

Commands: worker | once | watchdog | health | show SID | search TEXT | pending | approve NAME --reviewer WHO
"""
import argparse, base64, datetime as dt, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, time
from pathlib import Path

HOME = Path.home()
ROOT = Path(os.environ.get("CC_ARCHIVE_ROOT") or HOME / ".claude" / "cc-archive")
SRC = Path(os.environ.get("CC_ARCHIVE_SRC") or HOME / ".claude" / "projects")
SETTINGS = Path(os.environ.get("CC_ARCHIVE_SETTINGS") or HOME / ".claude" / "settings.json")
INTERVAL = float(os.environ.get("CC_ARCHIVE_INTERVAL") or 60)
STALE_S = max(180.0, INTERVAL * 3)
ACTIVE_S = 15 * 60
INDEX_EVERY = float(os.environ.get("CC_ARCHIVE_INDEX_EVERY") or 600)
INDEX_DAYS = 14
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
    """)
    return c


# ---------------------------------------------------------------- retry bookkeeping (survives restarts)
def due(c, key):
    r = c.execute("SELECT next_at FROM fails WHERE key=?", (key,)).fetchone()
    return not r or r["next_at"] <= time.time()


def failed(c, key, component, ex, session=""):
    r = c.execute("SELECT n FROM fails WHERE key=?", (key,)).fetchone()
    n = (r["n"] if r else 0) + 1
    c.execute("INSERT OR REPLACE INTO fails VALUES(?,?,?,?)",
              (key, n, time.time() + min(MAX_BACKOFF, INTERVAL * 2 ** min(n - 1, 10)), f"{type(ex).__name__}: {ex}"[:300]))
    c.commit()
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


def render(e):
    ts, kind, out = e.get("timestamp", ""), e.get("type"), []
    msg = e.get("message") or {}
    content = msg.get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
    if kind == "user":
        for b in blocks:
            if b.get("type") == "text":
                out.append(f"### User · {ts}\n\n{b.get('text', '')}\n")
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
    elif kind == "assistant":
        for b in blocks:
            if b.get("type") == "text":
                out.append(f"### Claude · {ts}\n\n{b.get('text', '')}\n")
            elif b.get("type") == "tool_use":
                out.append(f"#### Tool call: {b.get('name')} · {ts} · {b.get('id', '')}\n\n"
                           + _fence(json.dumps(b.get("input"), ensure_ascii=False, indent=1)))
    elif kind == "system" or e.get("isApiErrorMessage"):
        out.append(f"#### System: {e.get('subtype', '')} · {ts}\n\n{e.get('content', '')}\n")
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
        content = (e.get("message") or {}).get("content")
        if e.get("type") == "user" and isinstance(content, str) and not e.get("isMeta"):
            s["prompts"] += 1
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and e.get("type") == "user" and not e.get("isMeta"):
                s["prompts"] += 1
            elif b.get("type") == "tool_result":
                s["tool_errors"] += bool(b.get("is_error"))
            elif b.get("type") == "tool_use":
                s["tools"] += 1
                i = b.get("input") or {}
                s["subagents"] += b.get("name") in ("Agent", "Task")
                if b.get("name") == "TodoWrite":
                    tasks = {str(n): t.get("status", "") for n, t in enumerate(i.get("todos") or [])}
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
                entries = []
                for line in chunk.splitlines():
                    try:
                        e = json.loads(line)
                        if isinstance(e, dict):
                            entries.append(e)
                    except ValueError:
                        entries.append({"type": "system", "subtype": "unparsed_line", "content": "see raw copy"})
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


def scan(c):
    changed = errors = 0
    for src in SRC.rglob("*"):
        rel = src.relative_to(SRC).as_posix()
        key = "file:" + rel
        try:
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
SECRET = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-\S{10,}"
                    r"|-----BEGIN [A-Z ]*PRIVATE KEY|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{5,}"
                    r"|(?i:\b(?:password|passwd|pwd|secret|token|api[_-]?key|cookie|jsessionid)\b\s*[:=]\s*[^\s<]{6,})")
PERSONAL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]{2,}\b|\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)(?:\.\d{1,3}){2,3}\b"
                      r"|(?i:[a-z]:[\\/]+users[\\/]+[\w.\-]+)|\b[A-Z][12]\d{8}\b|\b09\d{2}-?\d{3}-?\d{3}\b")


def violations(text):
    out = [f"secret-like text on line {text[:m.start()].count(chr(10)) + 1}" for m in SECRET.finditer(text)]
    out += [f"personal or internal identifier on line {text[:m.start()].count(chr(10)) + 1}" for m in PERSONAL.finditer(text)]
    terms = ROOT / "restricted_terms.txt"
    if not terms.exists():
        return out + ["restricted_terms.txt is missing, refusing to approve"]
    for t in terms.read_text(encoding="utf-8").splitlines():
        t = t.strip()
        if t and not t.startswith("#") and t.lower() in text.lower():
            out.append("restricted client term")
    return out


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
    if base64.b64decode(cur.get("content", "")) == data:
        return gh_api(f"repos/{t['repo']}/commits?path={t['dir']}/{name}&per_page=1&sha={t['branch']}")[0]["sha"]
    body = {"message": f"status: {name}", "branch": t["branch"], "content": base64.b64encode(data).decode()}
    if cur.get("sha"):
        body["sha"] = cur["sha"]                          # GitHub rejects the write if someone else changed the file
    commit = gh_api("-X", "PUT", url, body=body)["commit"]["sha"]
    if base64.b64decode(gh_api(f"{url}?ref={commit}")["content"]) != data:
        raise RuntimeError("remote content does not match after upload")
    return commit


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
    t = list(json.loads(s["tasks"]).values())
    n = lambda k: int(s[k] or 0)
    return last, [dt.datetime.fromtimestamp(last, dt.timezone.utc).strftime("%Y-%m-%d %H:%M") if last else "",
                  "active" if time.time() - last < ACTIVE_S else "idle", n("prompts"), n("tools"), n("tool_errors"),
                  n("api_errors"), n("compactions"), n("subagents"), f"{t.count('completed')}/{len(t)}" if t else ""]


COLS = "Last activity (UTC) | State | Prompts | Tools | Tool errors | API errors | Compactions | Subagents | Tasks done"


def publish_index(c, t):
    """Fixed layout, numbers and codes only. Nothing here is copied from a session's text, names or paths."""
    key = "sync:" + INDEX_NAME
    prev = c.execute("SELECT * FROM outbox WHERE name=?", (INDEX_NAME,)).fetchone()
    if not t.get("status_index") or not due(c, key):
        return
    if prev and time.time() - dt.datetime.fromisoformat(prev["verified_at"]).timestamp() < INDEX_EVERY:
        return
    rows = []
    for s in c.execute("SELECT * FROM sessions ORDER BY last DESC"):
        last, cells = session_row(s)
        if last > time.time() - INDEX_DAYS * 86400:
            rows.append("| " + " | ".join(map(str, [code("s", s["sid"]), code("p", s["project"]), *cells])) + " |")
    digest = hashlib.sha256("\n".join(rows).encode()).hexdigest()
    if prev and prev["sha"] == digest:
        return
    body = "\n".join(["# Claude Code session status", "", f"Generated {now()}. Sessions of the last {INDEX_DAYS} days on one computer. "
                      "Codes are anonymous; no names, paths or conversation text.", "",
                      f"| Session | Project | {COLS} |", "|" + " --- |" * 11, *rows, ""])
    try:
        commit = upload(t, INDEX_NAME, body.encode("utf-8"))
        c.execute("INSERT OR REPLACE INTO outbox VALUES(?,?,?,?,?,?,?)", (INDEX_NAME, digest, "", "", "index", commit, now()))
        succeeded(c, key, "status-index")
        c.commit()
    except Exception as ex:
        failed(c, key, "status-index", ex)


def sync(c):
    cfg = ROOT / "sync_target.json"
    if not cfg.exists():
        return
    t = json.loads(cfg.read_text(encoding="utf-8"))
    publish_index(c, t)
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
    for src in SRC.rglob("*"):
        rel = src.relative_to(SRC).as_posix()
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
    if fails:
        alerts.append(f"{len(fails)} items are waiting for a retry")
    return {"at": now(), "ok": not alerts, "alerts": alerts, "worker_pid": beat.get("pid"), "heartbeat_age_s": int(age),
            "files": len(known), "not_archived": lag[:20], "bad_copies": bad_copy[:20], "retrying": fails[:20],
            "hooks": hooks, "outbox": out, "last_sync": dict(last) if last else None, "status_index": dict(idx) if idx else None, "last_archived":
            (c.execute("SELECT MAX(at) FROM files").fetchone()[0])}


def write_status(c):
    h = health(c)
    write_atomic(STATUS / "health.json", json.dumps(h, ensure_ascii=False, indent=1))
    ls, ix = h["last_sync"] or {}, h["status_index"] or {}
    write_atomic(STATUS / "HEALTH_STATUS.md", "\n".join([
        "# Health", "", f"- Checked: {h['at']}", f"- Overall: {'OK' if h['ok'] else 'NEEDS ATTENTION'}",
        *[f"- Alert: {a}" for a in h["alerts"]], f"- Worker: pid {h['worker_pid']}, heartbeat {h['heartbeat_age_s']}s ago",
        f"- Files archived: {h['files']}, last at {h['last_archived']}", f"- Logger hooks on: {', '.join(h['hooks']['present'])}", ""]))
    write_atomic(STATUS / "SYNC_STATUS.md", "\n".join([
        "# GitHub sync", "", "Files need a person's approval. The anonymous session status is automatic.", "",
        f"- Session status last uploaded: {ix.get('verified_at', 'never')} {ix.get('commit_sha', '')}",
        f"- Waiting for review: {h['outbox']['pending_review']}", f"- Approved, not yet uploaded: {h['outbox']['approved']}",
        f"- Uploaded and verified: {h['outbox']['synced']}",
        f"- Last verified upload: {ls.get('verified_at', 'none')} {ls.get('name', '')} {ls.get('commit_sha', '')}", ""]))
    rows = ["# Sessions", "", "Local only. Prompts include automatic messages. Task counts come from the session's own list; blank means none.", "",
            f"| Code | Project code | Project | Session | {COLS} |", "|" + " --- |" * 13]
    for s in c.execute("SELECT * FROM sessions ORDER BY last DESC"):
        rows.append("| " + " | ".join(map(str, [code("s", s["sid"]), code("p", s["project"]), s["project"], s["sid"],
                                                *session_row(s)[1]])) + " |")
    write_atomic(STATUS / "SESSION_INDEX.md", "\n".join(rows) + "\n")
    return h


def cycle(c):
    changed, errors = scan(c)
    sync(c)
    write_atomic(BEAT, json.dumps({"t": time.time(), "pid": os.getpid(), "at": now(), "changed": changed, "errors": errors}))
    write_status(c)
    return changed, errors


def worker():
    lock = SingleInstance("worker.lock")
    if not lock.acquire():
        return
    c = db()
    while True:
        try:
            cycle(c)
        except Exception as ex:
            log_error("worker", ex)
            try:
                c.close()
            except Exception:
                pass
            time.sleep(5)
            c = db()
        time.sleep(INTERVAL)


def watchdog():
    c = db()
    h = health(c)
    restarted = False
    if h["heartbeat_age_s"] > STALE_S:
        probe = SingleInstance("worker.lock")
        if probe.acquire():                               # nobody holds the lock: the worker is really gone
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
    ap.add_argument("cmd", choices=["worker", "once", "watchdog", "health", "show", "search", "pending", "approve"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--reviewer")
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
        h = health(c)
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


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        log_error("cli", ex, recovery="failed")
        raise
