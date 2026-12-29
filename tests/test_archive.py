"""Isolated tests: temporary folders and a fake `gh`. Nothing here touches real sessions or the network."""
import base64, hashlib, json, os, sqlite3, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
SCRIPT = HERE / "cc_archive.py"
HOOK = HERE / "claude-conversation-logger.js"

FAKE_GH = r'''
import base64, json, os, sys, hashlib
d = os.environ["FAKE_GH_DIR"]; mode = open(d + "/mode").read()
def die(m): sys.stderr.write(m); sys.exit(1)
if mode == "offline": die("dial tcp: no such host")
a = sys.argv[1:]; store = d + "/store.json"; pend = d + "/pending.json"
load = lambda f, x: json.load(open(f)) if os.path.exists(f) else x
s = load(store, {}); blob = lambda b: hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()
def save(path, raw): s[path] = {"sha": blob(raw), "content": base64.b64encode(raw).decode(), "n": s.get(path, {}).get("n", 0) + 1}
if "PUT" in a:
    if mode == "reject": die("HTTP 409: conflict")
    b = json.load(sys.stdin); path = a[-3]
    if s.get(path) and b.get("sha") != s[path]["sha"]: die("HTTP 409: sha mismatch")
    save(path, base64.b64decode(b["content"])); json.dump(s, open(store, "w")); print(json.dumps({"commit": {"sha": "c0ffee"}}))
elif a[1] == "graphql" and "mutation" not in (ask := json.load(sys.stdin))["query"]:
    v = ask["variables"]; files = {k: s.get("repos/" + v["o"] + "/" + v["n"] + "/contents/" + x.split(":", 1)[1]) for k, x in v.items() if k[0] == "f"}
    print(json.dumps({"data": {"repository": {"ref": {"target": {"oid": "H"}}, **{k: x and {"oid": "0" if mode == "corrupt" else x["sha"]} for k, x in files.items()}}}}))
elif a[1] == "graphql":
    if mode == "reject": die("gh: Something went wrong")
    if mode == "slow": die("gh: HTTP 499")
    if mode == "race" and not os.path.exists(d + "/raced"): open(d + "/raced", "w").close(); die("gh: Expected branch to point to \"X\" but it did not. Pull and try again.")
    i = ask["variables"]["i"]; assert i["expectedHeadOid"] == "H"
    for f in i["fileChanges"]["additions"]: save("repos/" + i["branch"]["repositoryNameWithOwner"] + "/contents/" + f["path"], base64.b64decode(f["contents"]))
    json.dump(s, open(store, "w")); open(d + "/commits", "a").write("x"); print(json.dumps({"data": {"createCommitOnBranch": {"commit": {"oid": "c0ffee", "committedDate": "2026-01-01T00:00:00Z"}}}}))
elif "POST" in a and a[-3].endswith("/git/trees"):
    b = json.load(sys.stdin); json.dump(b["tree"], open(pend, "w")); root = a[-3][:-len("git/trees")] + "contents/"
    same = all(s.get(root + f["path"], {}).get("sha") == blob(f["content"].encode()) for f in b["tree"])
    print(json.dumps({"sha": "T" if same else "T2"}))
elif "POST" in a: print(json.dumps({"sha": "c0ffee", "committer": {"date": "2026-01-01T00:00:00Z"}}))
elif "PATCH" in a:
    if mode == "reject": die("HTTP 422: Update is not a fast forward")
    if mode == "race" and not os.path.exists(d + "/raced"): open(d + "/raced", "w").close(); die("HTTP 422: Update is not a fast forward")
    root = a[-3].split("git/refs")[0] + "contents/"
    for f in json.load(open(pend)): save(root + f["path"], f["content"].encode())
    json.dump(s, open(store, "w")); open(d + "/commits", "a").write("x"); print("{}")
elif "/branches/" in a[-1]: print(json.dumps({"commit": {"sha": "H", "commit": {"tree": {"sha": "T"}, "committer": {"date": "2026-01-01T00:00:00Z"}}}}))
elif "/git/trees/" in a[-1]:
    root = a[-1].split("git/trees/")[0] + "contents/" + a[-1].split(":")[1].split("?")[0].replace("%2F", "/") + "/"
    print(json.dumps({"truncated": False, "tree": [{"path": k[len(root):], "sha": "0" if mode == "corrupt" else v["sha"]} for k, v in s.items() if k.startswith(root)]}))
elif "/commits?" in a[-1]: print(json.dumps([{"sha": "c0ffee"}]))
else:
    path = a[-1].split("?")[0]
    inside = [k for k in s if k.rsplit("/", 1)[0] == path]
    if inside: print(json.dumps([{"path": k.split("/contents/")[1], "sha": "0" if mode == "corrupt" else s[k]["sha"]} for k in inside])); sys.exit()
    if path not in s: die("HTTP 404: Not Found")
    c = s[path]["content"]
    if mode == "corrupt": c = base64.b64encode(b"other").decode()
    print(json.dumps({"sha": s[path]["sha"], "content": c}))
'''


def line(kind, **kw):
    return json.dumps({"type": kind, "timestamp": kw.pop("ts", "2026-01-01T00:00:00Z"), **kw}, ensure_ascii=False) + "\n"


def iso(late=0): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + late))


def prompt(t):
    return line("user", message={"role": "user", "content": t}, cwd="C:/demo/project-a")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        t = Path(self.tmp.name)
        self.root, self.src, self.gh = t / "archive", t / "projects", t / "gh"
        self.src.mkdir(); self.gh.mkdir()
        (self.gh / "gh.py").write_text(FAKE_GH); self.mode("ok")
        (t / "settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "x cc_global_log.py"}]}]}}))
        self.env = {**os.environ, "CC_ARCHIVE_ROOT": str(self.root), "CC_ARCHIVE_SRC": str(self.src), "CC_ARCHIVE_TASKS": str(t / "tasks"), "PYTHONUTF8": "1",
                    "CC_ARCHIVE_SETTINGS": str(t / "settings.json"), "CC_ARCHIVE_INTERVAL": "0.2",
                    "CC_ARCHIVE_GH": str(self.gh / "gh.py"), "FAKE_GH_DIR": str(self.gh)}
        self.procs, self.detached = [], None

    def tearDown(self):
        for p in self.procs:
            p.kill(); p.wait()
        if self.detached:                                 # started by the watchdog, so not a child of this test
            for _ in range(100):
                if self.beat() != self.detached: subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.beat())], capture_output=True); break
                time.sleep(0.1)
        self.tmp.cleanup()

    def beat(self): return json.loads((self.root / "heartbeat.json").read_text())["pid"]      # in a virtual environment not the pid of Popen

    def mode(self, m): (self.gh / "mode").write_text(m)

    def run_(self, *a, ok=True):
        r = subprocess.run([sys.executable, str(SCRIPT), *a], env=self.env, capture_output=True, text=True, encoding="utf-8")
        if ok: self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r

    def start(self):
        p = subprocess.Popen([sys.executable, str(SCRIPT), "worker"], env=self.env); self.procs.append(p); return p

    def put(self, rel, text, mode="a"):
        p = self.src / rel; p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, mode, encoding="utf-8", newline="\n") as f: f.write(text)
        return p

    def raw(self, rel): return (self.root / "raw" / rel).read_bytes()

    def wait(self, cond, s=15):
        end = time.time() + s
        while time.time() < end:
            try:
                if cond(): return
            except (OSError, ValueError): pass
            time.sleep(0.1)
        self.fail("condition not met in time")

    def health(self): return json.loads(self.run_("health", ok=False).stdout)

    def errors(self): return [json.loads(l) for l in (self.root / "errors.jsonl").read_text(encoding="utf-8").splitlines()]

    def outbox(self, name, text, approve=True):
        (self.root / "restricted_terms.txt").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "restricted_terms.txt").write_text("ClientCorp\n")
        (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main"}))
        p = self.root / "outbox" / "pending" / name; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return self.run_("approve", name, "--reviewer", "tester", ok=False) if approve else None


class Archive(Base):
    def test_long_prompt_and_output_are_complete(self):
        long, out = "長文" * 60000, "o" * 500000
        self.put("p/s.jsonl", prompt(long) + line("user", message={"content": [{"type": "tool_result", "tool_use_id": "t", "is_error": True,
                 "content": "x"}]}, toolUseResult={"stdout": out, "stderr": "boom-stderr", "exitCode": 3}))
        self.run_("once")
        md = (self.root / "md/p/s.md").read_text(encoding="utf-8")
        self.assertIn(long, md); self.assertIn(out, md); self.assertIn("boom-stderr", md); self.assertIn('"exitCode": 3', md)
        self.assertEqual(self.raw("p/s.jsonl"), (self.src / "p/s.jsonl").read_bytes())

    def test_incremental_partial_line_and_no_duplicates(self):
        self.put("p/s.jsonl", prompt("one")); self.run_("once")
        half = prompt("two"); self.put("p/s.jsonl", half[:20]); self.run_("once")
        self.put("p/s.jsonl", half[20:]); self.run_("once"); self.run_("once")
        self.assertEqual(self.raw("p/s.jsonl"), (self.src / "p/s.jsonl").read_bytes())
        self.assertEqual((self.root / "md/p/s.md").read_text(encoding="utf-8").count("### User"), 2)

    def test_rewritten_transcript_keeps_old_copy(self):
        self.put("p/s.jsonl", prompt("old") * 3); self.run_("once"); old = self.raw("p/s.jsonl")
        self.put("p/s.jsonl", prompt("new"), "w"); self.run_("once")
        self.assertEqual(self.raw("p/s.jsonl"), old); self.assertIn(b"new", self.raw("p/s.gen2.jsonl"))

    def test_source_deleted_archive_stays(self):
        p = self.put("p/s.jsonl", prompt("keep")); self.run_("once"); p.unlink(); self.run_("once")
        self.assertIn(b"keep", self.raw("p/s.jsonl"))

    def test_subagents_and_tool_files(self):
        self.put("p/s/subagents/agent-1.jsonl", prompt("sub")); self.put("p/s/tool-results/b.txt", "big output")
        self.run_("once")
        self.assertIn(b"sub", self.raw("p/s/subagents/agent-1.jsonl")); self.assertEqual(self.raw("p/s/tool-results/b.txt"), b"big output")

    def test_hidden_reasoning_is_not_rendered(self):
        self.put("p/s.jsonl", line("assistant", message={"content": [{"type": "thinking", "thinking": "HIDDEN"}, {"type": "text", "text": "shown"}]}))
        self.run_("once"); md = (self.root / "md/p/s.md").read_text(encoding="utf-8")
        self.assertNotIn("HIDDEN", md); self.assertIn("shown", md)

    def test_many_sessions_and_projects_while_worker_runs(self):
        self.start()
        def w(i):
            for n in range(40): self.put(f"p{i % 3}/s{i}.jsonl", prompt(f"{i}-{n}")); time.sleep(0.01)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(9)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.wait(lambda: all(self.raw(f"p{i % 3}/s{i}.jsonl") == (self.src / f"p{i % 3}/s{i}.jsonl").read_bytes() for i in range(9)))
        idx = lambda: (self.root / "status/SESSION_INDEX.md").read_text(encoding="utf-8")
        self.wait(lambda: idx().count("| 40 |") == 9)

    def test_killed_worker_is_restarted_and_catches_up(self):
        p = self.start(); self.put("p/s.jsonl", prompt("a")); self.wait(lambda: self.raw("p/s.jsonl"))
        self.start().wait(10)                                        # a second worker leaves at once
        self.assertIsNone(p.poll())
        old = self.beat(); p.kill(); p.wait(); self.put("p/s.jsonl", prompt("b"))
        self.detached = old; self.assertTrue(json.loads(self.run_("watchdog").stdout)["restarted"])
        self.wait(lambda: b'"b"' in self.raw("p/s.jsonl"))
        self.wait(lambda: self.beat() != old)
        self.assertIn("worker_restarted", [e["recovery_status"] for e in self.errors()])

    def test_old_heartbeat_after_sleep_is_no_alarm(self):
        self.env["CC_ARCHIVE_INTERVAL"] = "4"; self.start(); self.put("p/s.jsonl", prompt("a")); self.wait(lambda: self.beat()); b = self.root / "heartbeat.json"
        old = json.loads(b.read_text()); b.write_text(json.dumps({**old, "t": old["t"] - 9999}))
        self.assertFalse(json.loads(self.run_("watchdog").stdout)["restarted"])
        self.assertFalse((self.root / "status/ALERTS.md").exists())

    def test_crash_between_write_and_checkpoint(self):
        self.put("p/s.jsonl", prompt("a")); self.run_("once")
        with open(self.root / "raw/p/s.jsonl", "ab") as f: f.write(b"half written garb")
        self.put("p/s.jsonl", prompt("b")); self.run_("once")
        self.assertEqual(self.raw("p/s.jsonl"), (self.src / "p/s.jsonl").read_bytes())

    def test_failure_is_logged_then_recovers(self):
        self.put("p/s.jsonl", prompt("a")); (self.root / "raw").mkdir(parents=True); (self.root / "raw/p").write_text("in the way")
        self.run_("once"); e = self.errors()[-1]
        self.assertEqual((e["component"], e["recovery_status"], e["retry_count"]), ("archive", "will_retry", 1))
        self.assertFalse(self.health()["ok"])
        (self.root / "raw/p").unlink(); time.sleep(0.4); self.run_("once")
        self.assertEqual(self.errors()[-1]["recovery_status"], "recovered"); self.assertTrue(self.health()["ok"])

    def test_missing_hooks_raise_an_alert(self):
        self.run_("once"); Path(self.env["CC_ARCHIVE_SETTINGS"]).write_text("{}")
        self.assertTrue(any("hooks" in a for a in self.health()["alerts"]))


class Outbox(Base):
    def store(self): return json.loads((self.gh / "store.json").read_text())

    def test_only_approved_files_leave_and_are_verified(self):
        self.outbox("a.md", "phase 1 done"); self.outbox("b.md", "not reviewed", approve=False); self.run_("once"); self.run_("once")
        self.assertEqual(list(self.store()), ["repos/o/r/contents/s/a.md"]); self.assertEqual(self.store()["repos/o/r/contents/s/a.md"]["n"], 1)
        h = self.health()["outbox"]; self.assertEqual((h["synced"], h["pending_review"]), (1, 1))

    def test_offline_rejected_and_corrupt_uploads_are_retried(self):
        self.outbox("a.md", "text")
        for m in ("offline", "reject", "corrupt"):
            self.mode(m); self.run_("once"); self.assertEqual(self.health()["outbox"]["synced"], 0, m); time.sleep(1)
        self.mode("ok"); time.sleep(0.5); self.run_("once")
        self.assertEqual(self.health()["outbox"]["synced"], 1); self.assertEqual(self.errors()[-1]["recovery_status"], "recovered")

    def test_filter_blocks_sensitive_text(self):
        for bad in ("password = hunter2222", "ghp_" + "a" * 36, "see clientcorp report", "host 10.1.2.3", "C:\\Users\\someone\\x",
                    "me@example.com", "-----BEGIN RSA PRIVATE KEY", "Cookie: abcdefgh"):
            r = self.outbox("x.md", bad); self.assertNotEqual(r.returncode, 0, bad)
        self.assertFalse((self.root / "outbox/approved/x.md").exists())

    def test_change_after_approval_is_not_uploaded(self):
        self.outbox("a.md", "text"); (self.root / "outbox/approved/a.md").write_text("changed"); self.run_("once")
        self.assertFalse((self.gh / "store.json").exists())


class StatusIndex(Base):
    KEY = "repos/o/r/contents/s/SESSION_STATUS.md"

    def setUp(self):
        super().setUp(); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"; self.root.mkdir()
        self.target(True); now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.p = line("user", ts=now, message={"content": "PRIVATE-TEXT"}, cwd="C:/demo/PRIVATE-PROJECT")
        self.put("PRIVATE-DIR/PRIVATE-SID.jsonl", self.p)

    def target(self, on): (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": on}))

    def remote(self):
        d = json.loads((self.gh / "store.json").read_text())[self.KEY]; return base64.b64decode(d["content"]).decode(), d["n"]

    def test_new_project_appears_without_names_or_text(self):
        self.run_("once"); text, n = self.remote()
        self.assertNotIn("PRIVATE", text); self.assertEqual((text.count("| active |"), n), (1, 1))
        self.run_("once"); self.assertEqual(self.remote()[1], 1)                    # unchanged: no extra commit
        self.put("other/new.jsonl", self.p); self.run_("once"); text, n = self.remote()
        self.assertEqual((text.count("| active |"), n), (2, 2)); self.assertNotIn("PRIVATE", text)
        codes = [l.split(" | ")[0][2:] for l in text.splitlines() if "| active |" in l]
        local = (self.root / "status/SESSION_INDEX.md").read_text(encoding="utf-8")
        self.assertTrue(all(k in local for k in codes)); self.assertIn("PRIVATE-SID", local)

    def test_off_by_default_and_retried_after_an_outage(self):
        self.target(False); self.run_("once"); self.assertFalse((self.gh / "store.json").exists())
        self.target(True); self.mode("offline"); self.run_("once"); self.assertFalse(self.health()["ok"])
        self.mode("ok"); time.sleep(0.4); self.run_("once"); self.assertEqual(self.remote()[1], 1); self.assertTrue(self.health()["ok"])


class Computers(Base):
    def setUp(self):
        super().setUp(); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"; self.first = self.root; self.second = self.root.with_name("archive2")
        self.put("PRIVATE-DIR/PRIVATE-SID.jsonl", line("user", ts=iso(), message={"content": "PRIVATE-TEXT"}, cwd="C:/demo/PRIVATE-PROJECT"))
        for r, more in ((self.first, {}), (self.second, {"primary": False, "label": "laptop 2"})):
            r.mkdir(); (r / "restricted_terms.txt").write_text("ClientCorp\n"); (r / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": True, **more}))

    def on(self, root): self.env["CC_ARCHIVE_ROOT"] = str(root); self.run_("once"); return json.loads((root / "status/health.json").read_text())["computer"]

    def files(self): return {k.split("contents/s/")[1]: (base64.b64decode(v["content"]).decode(), v["n"]) for k, v in json.loads((self.gh / "store.json").read_text()).items()}

    def test_two_computers_do_not_overwrite_each_other(self):
        a = self.on(self.first); index = self.files()["SESSION_STATUS.md"]; b = self.on(self.second); f = self.files()
        self.assertNotEqual(a, b); self.assertEqual(f["SESSION_STATUS.md"], index); self.assertIn("| active |", f[f"computers/{b}-sessions.md"][0])
        page = f["COMPUTERS.md"][0]; self.assertIn(f"| {a} | - |", page); self.assertIn(f"| {b} | laptop 2 |", page); self.assertEqual(page.count("| OK |"), 2)
        self.assertNotIn("PRIVATE", "".join(v[0] for v in f.values())); self.on(self.first); self.assertEqual(self.files()["COMPUTERS.md"][1], f["COMPUTERS.md"][1])    # nothing new: no commit

    def test_old_version_and_silent_computer_are_shown(self):
        self.on(self.second); s = json.loads((self.gh / "store.json").read_text()); k = next(k for k in s if k.endswith(".json"))
        x = {**json.loads(base64.b64decode(s[k]["content"])), "version": "2026.1.2", "reported": "2026-01-02 03:04"}; del x["hooks"]
        s[k]["content"] = base64.b64encode(json.dumps(x).encode()).decode(); (self.gh / "store.json").write_text(json.dumps(s)); self.on(self.first)
        row = next(l for l in self.files()["COMPUTERS.md"][0].splitlines() if "laptop 2" in l); self.assertIn("(update needed)", row); self.assertIn("no recent report (was OK)", row)

    def test_a_restricted_label_is_not_uploaded(self):
        (self.first / "restricted_terms.txt").write_text("ClientCorp\n"); t = self.first / "sync_target.json"; t.write_text(json.dumps({**json.loads(t.read_text()), "label": "ClientCorp pc"}))
        self.on(self.first); self.assertNotIn("COMPUTERS.md", self.files()); self.assertFalse(self.health()["ok"])

    def test_scope_table_says_what_is_uploaded(self):
        cfg = lambda until: (self.first / "sync_projects.json").write_text(json.dumps({"projects": [{"path": "C:/PRIVATE/DIR", "name": "demo", "mode": "auto", "authorized_by": "x", "authorization_ref": "y", "valid_until": until}]}))
        row = lambda: self.files()["SESSION_STATUS.md"][0].split("## Upload scope")[1]
        self.on(self.first); self.assertIn("| status only (not approved) |  | 1 | 0 |", row())
        (self.first / "restricted_terms.txt").write_text("ClientCorp\n"); sub = "C--PRIVATE-DIR/s2.jsonl"; self.put(sub, line("user", ts=iso(), message={"content": "hello"}, cwd="C:/PRIVATE/DIR"))
        cfg("2999-01-01"); self.on(self.first); self.on(self.first); self.assertIn("| complete records, automatic | 2999-01-01 | 1 | 0 |", row())
        cfg("2020-01-01"); self.on(self.first); self.assertIn("only after a person approves them | 2020-01-01 (ended) | 1 | 0 |", row())


class Detail(Base):
    def setUp(self):
        super().setUp(); self.env["CC_ARCHIVE_DETAIL_EVERY"] = "0"; self.root.mkdir()
        (self.root / "restricted_terms.txt").write_text("ClientCorp\n")
        (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main"}))
        self.cfg()

    def cfg(self, **kw):
        p = {"path": "C:/demo/project-a", "name": "demo", "mode": "auto", "authorized_by": "x", "authorization_ref": "y", "valid_until": "2999-01-01", **kw}
        (self.root / "sync_projects.json").write_text(json.dumps({"projects": [p]}))

    def store(self, live=False):
        f = self.gh / "store.json"
        return {k: (base64.b64decode(v["content"]).decode(), v["n"]) for k, v in json.loads(f.read_text()).items() if live or not k.endswith(("LIVE.md", "INDEX.md", "LATEST.md"))} if f.exists() else {}

    def text(self): return "".join(v[0] for k, v in sorted(self.store().items()) if "/session-" in k)

    def test_authorized_project_syncs_everything_incrementally(self):
        big = "\n".join(f"line {i}" for i in range(90000)); S = "C--demo-project-a/s1"
        self.put(S + ".jsonl", prompt("PROMPT-1") + line("assistant", message={"content": [{"type": "text", "text": "REPLY-1"},
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "CMD-1"}},
            {"type": "tool_use", "id": "a", "name": "TaskCreate", "input": {"subject": "TASK-A"}},
            {"type": "tool_use", "id": "b", "name": "TaskCreate", "input": {"subject": "TASK-B"}},
            {"type": "tool_use", "id": "c", "name": "TaskUpdate", "input": {"taskId": "1", "status": "completed"}}]})
            + line("user", message={"content": [{"type": "tool_result", "content": "x"}]}, toolUseResult={"stdout": big, "stderr": "ERR-1"}))
        self.put(S + "/subagents/agent-1.jsonl", prompt("SUBAGENT-1")); self.put(S + "/tool-results/b1.txt", "BACKGROUND-1")
        self.run_("once"); st = self.store(); t = self.text()
        for m in ("PROMPT-1", "REPLY-1", "CMD-1", "ERR-1", big): self.assertIn(m, t)
        rest = "".join(v[0] for v in st.values())
        for m in ("SUBAGENT-1", "BACKGROUND-1", "1 of 2 tasks (50%)", "1 completed, 0 running, 1 pending", "Session start (UTC): 20", "- [x] #1 TASK-A", "- [ ] #2 TASK-B"): self.assertIn(m, rest)
        self.run_("once"); self.assertEqual(self.store(), st)                       # no duplicate uploads
        self.put(S + ".jsonl", prompt("PROMPT-2")); self.run_("once"); new = self.store()
        changed = [k for k in new if new[k] != st.get(k)]; self.assertIn("PROMPT-2", self.text())
        self.assertEqual(sorted(k.split("/")[-1][:8] for k in changed), ["latest.m", "progress", "session-"])   # earlier parts untouched
        self.assertEqual(self.run_("verify-project", "demo").returncode, 0)

    def test_review_mode_and_expired_authorization_wait(self):
        S = "C--demo-project-a/s1.jsonl"; self.put(S, prompt("ONE"))
        for kw in ({"mode": "review"}, {"valid_until": "2020-01-01"}, {"authorized_by": ""}, {"authorization_ref": ""}):
            self.cfg(**kw); self.run_("once"); self.assertEqual(self.store(), {}, kw)
        self.assertEqual(self.health()["detail"]["waiting_for_review"], 3)
        self.run_("approve-project", "demo", "--reviewer", "me"); self.run_("once"); self.assertIn("ONE", self.text())
        self.put(S, prompt("TWO")); self.run_("once"); self.assertNotIn("TWO", self.text())         # new text needs a new approval

    def test_sensitive_sessions_are_held_or_masked(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("about clientcorp"))
        self.put("C--demo-project-a/s2.jsonl", prompt("ok") + line("user", message={"content": "moved"}, cwd="C:/demo/other"))
        self.put("C--demo-project-ab/s3.jsonl", line("user", message={"content": "neighbour"}, cwd="C:/demo/project-ab"))
        self.put("C--other/s4.jsonl", line("user", message={"content": "unlisted"}, cwd="C:/other"))
        self.run_("once"); self.assertEqual(self.store(), {}); self.assertEqual(self.health()["detail"]["held_sessions"], 2)
        bad = ["hunter2222", "ghp_" + "a" * 36, "10.1.2.3", "me@example.com", "abc.def.ghi-jkl", "pa55word", "MIIEKEY", "INJECTED"]
        self.put("C--demo-project-a/s5.jsonl", prompt("KEEP password = hunter2222 " + bad[1] + " 10.1.2.3 me@example.com Authorization: Bearer abc.def.ghi-jkl "
                 '{"db_password": "pa55word"} <system-reminder>INJECTED</system-reminder>\n-----BEGIN RSA PRIVATE KEY-----\nMIIEKEY\n-----END RSA PRIVATE KEY-----\nEND'))
        self.run_("once"); t = "".join(v[0] for v in self.store().values()); self.assertIn("KEEP", t); self.assertIn("END", t)
        for b in bad: self.assertNotIn(b, t)

    def test_own_home_folder_is_masked_but_client_terms_still_hold(self):
        u = Path.home().name; (self.root / "restricted_terms.txt").write_text(f"ClientCorp\nOrgName\n{u}\n" + "".join(d.name[11:] + "\n" for d in Path.home().glob("OneDrive - *")))
        forms = [f"C:\\\\Users\\\\{u}\\\\a", f"C:\\Users\\{u}\\b", f"C:/Users/{u}/c", f"/c/Users/{u}/d", "C--Users-" + "".join(x if x.isalnum() else "-" for x in u) + "-e", f"drwxr-xr-x 1 {u} 1049089"]
        forms += [f"C:/Users/{u}/{d.name}/x" for d in Path.home().glob("OneDrive - *")] + [f"C:\\Users\\{u}\\{d.name}\\x" for d in Path.home().glob("OneDrive - *")]
        self.put("C--demo-project-a/s1.jsonl", prompt("KEEP " + " ".join(forms)))
        self.put("C--demo-project-a/s2.jsonl", prompt(f"C:/Users/{u}/ClientCorp/x"))
        self.put("C--demo-project-a/s3.jsonl", prompt(f"mail {u}@orgname.example"))
        self.put("C--demo-project-a/s4.jsonl", prompt("mail someone@clientcorp.com"))
        self.run_("once"); t = "".join(v[0] for v in self.store().values()); self.assertIn("KEEP", t); self.assertNotIn(u.lower(), t.lower())
        self.assertEqual(self.health()["detail"]["held_sessions"], 3)

    def test_repeated_request_copies_are_not_counted(self):
        call = {"content": [{"type": "tool_use", "id": "a", "name": "TaskCreate", "input": {"subject": "ONLY-TASK"}}]}
        self.put("C--demo-project-a/s1.jsonl", prompt("x") + line("assistant", message=call) + json.dumps({"type": "api-request-blob", "message": {"role": "assistant", **call}}) + "\n")
        self.run_("once"); p = next(v[0] for k, v in self.store().items() if k.endswith("progress.md"))
        self.assertIn("] #1 ONLY-TASK", p); self.assertNotIn("#2", p); self.assertIn("- Tools: 1\n", p)

    def test_progress_page_shows_dependencies_blockers_failures_and_next(self):
        use = lambda n, name, **i: line("assistant", message={"content": [{"type": "tool_use", "id": n, "name": name, "input": i}]})
        self.put("C--demo-project-a/s1.jsonl", prompt("x") + use("1", "TaskCreate", subject="ONE", metadata={"phase": "PHASE-1"}) + use("2", "TaskCreate", subject="TWO")
                 + use("3", "TaskCreate", subject="THREE") + use("4", "TaskCreate", subject="GONE") + use("5", "TaskUpdate", taskId="1", status="in_progress")
                 + use("6", "TaskUpdate", taskId="2", addBlockedBy=["1"]) + use("7", "TaskUpdate", taskId="4", status="deleted") + use("8", "Bash", command="x")
                 + line("user", message={"content": [{"type": "tool_result", "tool_use_id": "8", "is_error": True, "content": "Exit code 7\nboom"}]}))
        page = lambda: next(v[0] for k, v in self.store().items() if k.endswith("progress.md"))
        self.run_("once"); p = page()
        for m in ("Current phase: PHASE-1", "Current task: ONE", "0 completed, 1 running, 2 pending", "Tasks done: 0/3\n", "Blocked: TWO (waits for: ONE)", "Next: THREE\n", "#2 TWO (pending; after #1)", "Bash: Exit code 7"): self.assertIn(m, p)
        self.assertNotIn("GONE", p)
        self.put("C--demo-project-a/s1.jsonl", use("9", "TaskUpdate", taskId="1", status="completed")); self.run_("once"); p = page()
        for m in ("Blocked: none", "Next: TWO; THREE\n", "1 of 3 tasks (33%)"): self.assertIn(m, p)

    def test_unfinished_turn_is_uploaded_while_the_command_runs(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("ASKED") + line("assistant", uuid="u2", ts=iso(5), message={"content": [{"type": "text", "text": "WORKING"},
                 {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "long job"}}]}))
        o = Path(self.env["CC_ARCHIVE_TASKS"]) / "h/s1/tasks/b1.output"; o.parent.mkdir(parents=True); o.write_text("STEP-1\nhalf-written pass")
        self.run_("once"); st = self.store(live=True); everything = "".join(v[0] for v in st.values())
        for m in ("ASKED", "WORKING", "STEP-1", "Bash since 20", "waiting for Bash"): self.assertIn(m, everything)
        self.assertNotIn("half-written", everything); self.assertEqual((self.gh / "commits").read_text(), "x")        # one commit for all files
        o.write_text("STEP-1\nSTEP-2\n"); self.run_("once"); self.assertIn("STEP-2", "".join(v[0] for v in self.store().values()))
        self.put("C--demo-project-a/s1.jsonl", line("user", uuid="u3", ts=iso(), message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]})); self.run_("once")
        self.assertIn("no call running", next(v[0] for k, v in self.store(live=True).items() if k.endswith("LIVE.md")))
        page = lambda: next(v[0] for k, v in self.store(live=True).items() if k.endswith("LIVE.md"))
        self.put("C--demo-project-a/s1.jsonl", line("assistant", uuid="u4", ts=iso(), message={"content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "bg"}}]})
                 + line("user", uuid="u5", ts=iso(), message={"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "Command running in background with ID: b1. Output is"}]})); self.run_("once")
        self.assertIn("waiting for Bash in the background since 20", page()); self.assertIn("output last written 20", "".join(v[0] for v in self.store().values()))
        self.put("C--demo-project-a/s1.jsonl", line("queue-operation", operation="enqueue", content="<task-notification>\n<task-id>b1</task-id>")); self.run_("once"); self.assertIn("no call running", page())
        h = self.health()["latency_1h"]; self.assertEqual((h["events"], h["waiting"]), (4, 0)); self.assertLess(h["max_s"], 60)

    def test_someone_else_pushing_at_the_same_time(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("ONE")); self.mode("race"); self.run_("once"); self.assertIn("ONE", self.text()); self.assertTrue(self.health()["ok"])

    def test_big_commits_take_the_other_way_and_survive_a_push_in_between(self):
        self.env["CC_ARCHIVE_SMALL"] = "1"; self.put("C--demo-project-a/s1.jsonl", prompt("ONE")); self.mode("race"); self.run_("once"); self.assertIn("ONE", self.text()); self.assertTrue((self.gh / "pending.json").exists())
        self.mode("ok"); self.put("C--demo-project-a/s1.jsonl", prompt("TWO")); self.env["CC_ARCHIVE_SMALL"] = ""; (self.gh / "pending.json").unlink(); self.run_("once")
        self.assertIn("TWO", self.text()); self.assertFalse((self.gh / "pending.json").exists()); self.assertTrue(self.health()["ok"])

    def test_a_single_request_that_takes_too_long_is_replaced_at_once(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("ONE")); self.mode("slow"); self.run_("once"); self.assertIn("ONE", self.text()); self.assertTrue(self.health()["ok"]); self.assertTrue((self.gh / "pending.json").exists())
        self.assertFalse((self.root / "errors.jsonl").exists() and "batch" in (self.root / "errors.jsonl").read_text())

    def test_own_home_folder_without_its_separators_is_no_mention(self):
        u = Path.home().name; (self.root / "restricted_terms.txt").write_text(f"ClientCorp\n{u}\n")
        self.put("C--demo-project-a/s1.jsonl", prompt(f"KEEP grep: C:Users{u}AppDataLocal/x: No such file, C%3A%5CUsers%5C{u}%5Ca c:\\Users{u}Desktop")); self.run_("once"); t = self.text()
        self.assertIn("grep: ~AppDataLocal/x: No such file, ~%5Ca ~Desktop", t); self.assertNotIn(u, t); self.assertEqual(self.held(), 0)
        for i, x in enumerate([f"C:Users{u}2", f"D:projects{u}", f"C:Users{u} for ClientCorp", f"XC:Users{u}a"]): self.put(f"C--demo-project-a/h{i}.jsonl", prompt("HOLD " + x))
        self.run_("once"); self.assertEqual(self.held(), 4); self.assertNotIn("HOLD", self.text())

    def test_a_hold_is_told_where_the_newest_turn_was(self):
        page = lambda n: next(v[0] for k, v in self.store(True).items() if k.endswith(n)); (self.root / "restricted_terms.txt").write_text("ClientCorp\n")
        self.put("C--demo-project-a/s1.jsonl", prompt("GOOD") + self.said("OLD-REPLY")); self.run_("once"); self.assertIn("OLD-REPLY", page("LATEST.md"))
        self.put("C--demo-project-a/s1.jsonl", prompt("about ClientCorp")); self.run_("once"); con = sqlite3.connect(self.root / "state.db")
        con.execute("UPDATE kv SET value=? WHERE key='batch_at'", (str(time.time() - 200),)); con.commit(); con.close(); self.run_("once")
        self.assertIn("the upload of this session is stopped", page("LATEST.md")); self.assertNotIn("OLD-REPLY", page("LATEST.md")); self.assertIn("earlier part", page("INDEX.md")); self.assertNotIn("ClientCorp", "".join(v[0] for v in self.store(True).values()))

    def test_referenced_files_and_totals_of_a_subagent_are_shown(self):
        at = lambda k, **kw: line("attachment", uuid="cccccccc-1", attachment={"type": k, **kw})
        self.put("C--demo-project-a/s1.jsonl", prompt("ASKED") + at("compact_file_reference", filename="C:/demo/project-a/a.py", displayPath="REF.py", pathOnly=True) + at("nested_memory", path="x", displayPath="RULES.md", content="HIDDEN-TEXT")
                 + line("ai-title", aiTitle="WINDOW-TITLE") + line("permission-mode", permissionMode="auto")
                 + line("user", uuid="dddddddd-1", message={"content": [{"type": "tool_result", "tool_use_id": "t", "content": "DONE"}]}, toolUseResult={"totalDurationMs": 61000, "totalTokens": 777, "totalToolUseCount": 5, "agentId": "NOT-SHOWN"}))
        self.run_("once"); t = self.text(); every = "".join(v[0] for v in self.store(True).values())
        for m in ("#### Referenced file · 2026-01-01T00:00:00Z · id cccccccc\n\nREF.py", "#### Loaded file", "RULES.md", '"totalDurationMs": 61000, "totalTokens": 777, "totalToolUseCount": 5'): self.assertIn(m, t)
        self.assertIn("Title shown in the window: WINDOW-TITLE", every); self.assertIn("Permission mode: auto", every); self.assertNotIn("HIDDEN-TEXT", every); self.assertNotIn("NOT-SHOWN", every)

    def test_random_call_id_is_not_a_mention(self):
        (self.root / "restricted_terms.txt").write_text("abc\n"); use = lambda i: line("assistant", ts=iso(), message={"content": [{"type": "tool_use", "id": i, "name": "Bash", "input": {"command": "x"}}]})
        self.put("C--demo-project-a/s1.jsonl", prompt("FIRST") + use("toolu_01LRpKRUGQo2kAbCPWe5eevk")); self.put("C--demo-project-a/s3.jsonl", line("mode")); self.run_("once"); self.assertIn("FIRST", self.text())
        self.put("C--demo-project-a/s2.jsonl", prompt("SECOND toolu_01_abc") + use("t1")); self.put("C--demo-project-a/s4.jsonl", prompt("THIRD") + use("toolu_01LRpKRUGQo2kABC-client")); self.run_("once")
        self.assertNotIn("SECOND", self.text()); self.assertNotIn("THIRD", self.text()); self.assertEqual(self.health()["detail"]["held_sessions"], 2)
        self.put("C--demo-project-a/s1.jsonl", prompt("more")); self.run_("once"); self.assertEqual("".join(v[0] for v in self.store(live=True).values()).count("waits for a person"), 2)

    def test_index_says_why_there_is_no_detail(self):
        (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": True})); n = lambda t: line("user", ts=iso(), cwd="C:/demo/project-a", message={"content": t})
        self.put("C--demo-project-a/s1.jsonl", n("fine")); self.put("C--demo-project-a/s2.jsonl", n("ClientCorp")); self.put("C--else/s3.jsonl", n("SECRET-NAME")); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"; self.run_("once")
        p = next(v[0] for k, v in self.store().items() if k.endswith("SESSION_STATUS.md"))
        for m in ("yes: automatic", "no: held for review", "no: project not approved"): self.assertIn(m, p)
        self.assertNotIn("SECRET-NAME", p)

    def test_new_session_of_an_approved_project_is_never_called_not_approved(self):
        (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": True})); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"
        page = lambda: next(v[0] for k, v in self.store().items() if k.endswith("SESSION_STATUS.md")).split("## Coverage")[0]
        self.put("C--demo-project-a/s1.jsonl", line("user", ts=iso(), cwd="C:/demo/project-a", message={"content": "fine"}))
        self.env["CC_ARCHIVE_DETAIL_EVERY"] = "3600"; self.run_("once"); con = sqlite3.connect(self.root / "state.db")
        con.execute("UPDATE detail SET synced_sha=''"); con.execute("INSERT OR REPLACE INTO kv VALUES('batch_at', ?)", (str(time.time()),)); con.commit(); was = page()
        self.run_("once"); self.assertEqual(page(), was); con.execute("UPDATE kv SET value=? WHERE key='batch_at'", (str(time.time() - 200),)); con.commit()      # gives way to waiting text, at most two minutes
        self.run_("once"); self.assertIn("not yet: first upload has not finished", page()); self.assertNotIn("not approved", page())
        con.execute("DELETE FROM staged"); con.execute("INSERT OR REPLACE INTO fails VALUES('stage:demo', 1, ?, 'x')", (time.time() + 999,)); con.commit()
        self.run_("once"); self.assertIn("not yet: new session, is being prepared", page()); self.assertIn("| complete records, automatic |", page())
        con.execute("DELETE FROM fails"); con.commit(); con.close()
        self.env["CC_ARCHIVE_DETAIL_EVERY"] = "0"; self.run_("once"); self.assertIn("yes: automatic", page())

    def test_live_page_gets_the_delay_of_the_last_upload(self):
        self.run_("once"); time.sleep(1.1)                    # events are measured from the first run on
        page = lambda: next(v for k, v in self.store(True).items() if k.endswith("LIVE.md")); self.put("C--demo-project-a/s1.jsonl", line("user", ts=iso(), uuid="u1", timestamp=iso(), message={"content": "fine"}, cwd="C:/demo/project-a"))
        self.run_("once"); self.assertIn("nothing measured yet; 1 more", page()[0]); self.run_("once"); self.assertEqual(page()[1], 1)
        for n in (2, 2):                                   # once more after two quiet minutes, then never again
            con = sqlite3.connect(self.root / "state.db"); con.execute("INSERT OR REPLACE INTO kv VALUES('batch_at', ?)", (str(time.time() - 121),)); con.commit(); con.close()
            self.run_("once"); self.assertEqual(page()[1], n); self.assertIn("1 events, median", page()[0])

    def said(self, text, stop="end_turn", n=0): return line("assistant", uuid=f"aaaaaaa{n}-1", ts=f"2026-01-01T00:00:{n:02d}Z", cwd="C:/demo/project-a", message={"stop_reason": stop, "content": [{"type": "text", "text": text}]})

    def test_everything_the_user_saw_is_shown_and_nothing_else(self):
        q = lambda text, **kw: line("attachment", uuid="bbbbbbbb-1", attachment={"type": "queued_command", "prompt": text, **kw})
        self.put("C--demo-project-a/s1.jsonl", prompt("ASKED") + q("SENT-MEANWHILE", origin={"kind": "human"}, humanTurn=True) + q("HIDDEN-1", isMeta=True)
                 + line("user", isMeta=True, message={"content": "HIDDEN-2"}) + line("user", origin={"kind": "task-notification"}, message={"content": "TASK-ENDED"})
                 + self.said("REPLY", n=3) + line("system", subtype="turn_duration", durationMs=12345) + line("system", subtype="away_summary", content="RECAP-TEXT"))
        self.run_("once"); t = self.text(); every = "".join(v[0] for v in self.store(True).values())
        self.assertIn("### User (sent while Claude was working) · 2026-01-01T00:00:00Z · id bbbbbbbb\n\nSENT-MEANWHILE", t); self.assertNotIn("HIDDEN", every)
        for m in ("#### Notice: task-notification", "Turn ended after 12.3 s", "### Claude · 2026-01-01T00:00:03Z · id aaaaaaa3", "#### Recap shown by Claude Code"): self.assertIn(m, t)
        self.assertIn("- Prompts: 2", every); self.assertEqual(t.count("### User"), 2)

    def test_latest_turn_is_complete_and_has_one_address(self):
        S, st = "C--demo-project-a/s1.jsonl", lambda name: next(v[0] for k, v in self.store(True).items() if k.endswith("demo/" + name)); long = "\n".join(f"{i}. step {i}" for i in range(30000))
        self.put(S, prompt("FIRST") + self.said("ANSWER-1")); self.run_("once"); self.assertIn("ANSWER-1", st("LATEST.md"))
        self.put(S, prompt("SECOND") + self.said("CHECKING", "tool_use", 1)); self.run_("once"); page = st("LATEST.md")
        self.assertIn("- State: Claude is still working", page); self.assertNotIn("## Final reply", page); self.assertNotIn("ANSWER-1", page)
        self.put(S, self.said(long, n=2)); self.run_("once"); files = {k.split("/")[-1]: v[0] for k, v in self.store().items()}
        self.assertIn("complete, this is the final reply", st("LATEST.md")); whole = files.pop("latest.md") + "".join(v for k, v in sorted(files.items()) if k.startswith("latest-")); self.assertIn(long, whole); self.assertIn("CHECKING", whole)
        self.put(S, prompt("<command-name>/recap</command-name>") + line("system", subtype="local_command", content="<local-command-stdout>RECAP-1</local-command-stdout>")); self.run_("once"); page = st("LATEST.md")
        self.assertIn("## Final reply", page); self.assertIn("\n\nRECAP-1\n", page); self.assertIn("SECOND", page)
        self.assertIn("It continues in [latest-0002.md]", page)
        page = st("INDEX.md"); self.assertIn("| 3 | 0 | complete, this is the final reply | FIRST | [latest turn](https://github.com/o/r/blob/main/s/demo/", page)

    def test_continuation_of_an_older_turn_is_emptied(self):
        S = "C--demo-project-a/s1.jsonl"; self.put(S, prompt("ONE") + self.said("x\n" * 150000)); self.run_("once"); self.put(S, prompt("TWO") + self.said("SHORT", n=1)); self.run_("once")
        f = {k.split("/")[-1]: v[0] for k, v in self.store(True).items()}; self.assertIn("SHORT", f["LATEST.md"]); self.assertNotIn("continues in", f["LATEST.md"]); self.assertIn("does not need this page", f["latest-0002.md"])

    def test_coverage_counts_every_session(self):
        (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": True})); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"
        n = lambda t: line("user", ts=iso(), cwd="C:/demo/project-a", message={"content": t}); page = lambda: next(v[0] for k, v in self.store().items() if k.endswith("SESSION_STATUS.md")).split("## Coverage")[1]
        self.put("C--demo-project-a/s1.jsonl", n("fine")); self.put("C--demo-project-a/s2.jsonl", n("ClientCorp")); self.put("C--else/s3.jsonl", prompt("old and not approved")); self.run_("once"); p = page()
        for m in ("of all recorded sessions: 1 of 3 (33%)", "may be uploaded: 1 of 1 (100%)", "verified | 1 |", "stays on this computer | 1 |", "only anonymous status | 1 |"): self.assertIn(m, p)

    def test_authorization_taken_back_stops_uploads(self):
        S = "C--demo-project-a/s1.jsonl"; self.put(S, prompt("BEFORE")); self.run_("once"); self.assertIn("BEFORE", self.text())
        (self.root / "sync_projects.json").write_text(json.dumps({"projects": []})); self.put(S, prompt("AFTER-1")); self.run_("once")
        self.cfg(mode="review"); self.put(S, prompt("AFTER-2")); self.run_("once"); self.assertNotIn("AFTER", "".join(v[0] for v in self.store(True).values()))
        self.cfg(); self.run_("once"); t = self.text(); self.assertEqual([t.count(x) for x in ("BEFORE", "AFTER-1", "AFTER-2")], [1, 1, 1])    # approved again: complete, no duplicates

    def test_new_rendering_rules_apply_to_old_records(self):
        S = "C--demo-project-a/s1.jsonl"; self.put(S, prompt("ONE")); self.run_("once"); md = next((self.root / "md").rglob("s1*.md")); right = md.read_bytes(); md.write_bytes(b"old rendering\n")
        con = sqlite3.connect(self.root / "state.db"); con.execute("PRAGMA user_version=1"); con.execute("UPDATE files SET md_off=14"); con.execute("UPDATE staged SET mark=''"); con.commit(); con.close()
        self.run_("once"); self.assertEqual(md.read_bytes(), right); self.put(S, prompt("TWO")); self.run_("once"); t = self.text(); self.assertEqual((t.count("ONE"), t.count("TWO"), t.count("old rendering")), (1, 1, 0))

    def test_running_session_goes_before_old_records(self):
        n = lambda t, ts: line("user", ts=ts, cwd="C:/demo/project-a", message={"content": t})
        for i in range(40): self.put(f"C--demo-project-a/old{i}.jsonl", n("OLD", "2026-01-01T00:00:00Z"))
        self.put("C--demo-project-a/zz.jsonl", n("RUNNING", iso())); self.run_("once")
        t = self.text(); self.assertIn("RUNNING", t); self.assertLess(t.count("OLD"), 40)            # 100 files per commit, 123 are waiting

    def test_changed_file_is_repaired_and_removed_file_stays_removed(self):
        for i in (1, 2): self.put(f"C--demo-project-a/s{i}.jsonl", prompt(f"TEXT-{i}"))
        self.run_("once"); f = self.gh / "store.json"; s = json.loads(f.read_text()); k = sorted(x for x in s if "/session-" in x)
        was = self.store()[k[0]][0]; s[k[0]].update(sha="0", content=base64.b64encode(b"damaged").decode()); del s[k[1]]; f.write_text(json.dumps(s))
        self.env["CC_ARCHIVE_AUDIT_EVERY"] = "0"; self.run_("once"); st = self.store(); self.assertEqual(st[k[0]][0], was); self.assertNotIn(k[1], st)
        con = sqlite3.connect(self.root / "state.db"); a = json.loads(con.execute("SELECT value FROM kv WHERE key='audit'").fetchone()[0]); con.close(); self.assertEqual((a["same"], a["repaired"], a["removed"]), (4, 1, 1))

    def test_only_a_start_by_the_sign_in_counts(self):
        code = f"import sys; sys.path.insert(0, {str(SCRIPT.parent)!r}); import cc_archive as a; r = lambda s, t: dict(signin=1000.0, start=1000.0 + s, trigger=t, claude=0, version='1'); " \
               "print([b'VERIFIED' in a.starts_page([x]) for x in (r(20, True), r(20, False), r(9000, True))], a.signed_in_at() > 1e9)"
        r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True); self.assertEqual(r.stdout.strip(), "[True, False, False] True", r.stderr)

    def test_hidden_reasoning_is_no_event(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("x") + line("assistant", uuid="t1", ts=iso(), message={"content": [{"type": "thinking", "thinking": "HIDDEN"}]}) + line("assistant", uuid="t2", ts=iso(), message={"content": [{"type": "text", "text": "SHOWN"}]}))
        self.run_("once"); con = sqlite3.connect(self.root / "state.db"); ids = [r[0] for r in con.execute("SELECT id FROM events")]; con.close(); self.assertEqual(ids, ["t2"]); self.assertNotIn("HIDDEN", self.text())

    def held(self): return self.health()["detail"]["held_sessions"]

    def test_names_of_this_computer_are_no_mention(self):
        u = Path.home().name; self.env.update(COMPUTERNAME="CLIENTCORP-PC7", USERDOMAIN="CLIENTCORP"); (self.root / "restricted_terms.txt").write_text(f"ClientCorp\n{u}\n" + "".join(d.name[11:] + "\n" for d in Path.home().glob("OneDrive - *")))
        own = ["host CLIENTCORP-PC7 ok?", f"CLIENTCORP\\{u}", f"clientcorp\\\\{u}"] + [x for d in Path.home().glob("OneDrive - *.*") for x in (f"<{u}@{d.name[11:]}>", f"$HOME\\{d.name}\\a")]
        self.put("C--demo-project-a/s1.jsonl", prompt("KEEP " + " ".join(own))); self.run_("once"); t = self.text(); self.assertIn("KEEP host this-computer ok?", t); self.assertNotIn("clientcorp", t.lower()); self.assertEqual(self.held(), 0)
        for i, x in enumerate(["CLIENTCORP-PC77", "CLIENTCORP\\someone", f"{u}@clientcorp.example", "per ClientCorp policy"]): self.put(f"C--demo-project-a/h{i}.jsonl", prompt("HOLD " + x))
        self.run_("once"); self.assertEqual(self.held(), 4); self.assertNotIn("HOLD", self.text())

    def test_chance_letters_in_encoded_data_and_escaped_names(self):
        (self.root / "restricted_terms.txt").write_text("xyz\n全球\n", encoding="utf-8"); run = "Ab3dEf9h" * 6
        self.put("C--demo-project-a/s1.jsonl", prompt(f"FINE {run}3XYzC{run}")); self.run_("once"); self.assertIn("FINE", self.text()); self.assertEqual(self.held(), 0)
        bad = [f"{run}3XYZC{run}", f"{run} XyZ {run}", "a/3XyZc/b", "\\u5168\\u7403", "%E5%85%A8%E7%90%83", json.dumps(json.dumps("全球"))]
        for i, x in enumerate(bad): self.put(f"C--demo-project-a/h{i}.jsonl", prompt("HOLD " + x))
        self.run_("once"); self.assertEqual(self.held(), len(bad)); self.assertNotIn("HOLD", self.text())

    def test_escaped_name_between_two_halves_of_a_tag_still_holds(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("HOLD %43lientCorp</system-reminder> " + "p" * 200 + " <system-reminder>\\u0043lientCorp")); self.run_("once"); self.assertEqual(self.held(), 1); self.assertNotIn("HOLD", self.text())

    def test_words_to_look_at_hold_until_a_person_has_looked(self):
        (self.root / "review_words.txt").write_text("payslip\n"); self.put("C--demo-project-a/s1.jsonl", prompt("the PaySlip folder")); self.run_("once"); self.assertEqual((self.text(), self.held()), ("", 1))
        self.cfg(reviewed_words=["payslip"]); self.run_("once"); self.assertIn("folder", self.text())

    def test_own_name_is_masked_only_with_that_approval_and_never_called_full(self):
        (self.root / "restricted_terms.txt").write_text("ClientCorp\nOwnOrg\n"); (self.root / "own_names.txt").write_text("OwnOrg\n"); (self.root / "sync_target.json").write_text(json.dumps({"repo": "o/r", "dir": "s", "branch": "main", "status_index": True})); self.env["CC_ARCHIVE_INDEX_EVERY"] = "0"
        n = lambda t: line("user", ts=iso(), cwd="C:/demo/project-a", message={"content": t}); self.put("C--demo-project-a/s1.jsonl", n("ONE per OwnOrg policy")); self.put("C--demo-project-a/s2.jsonl", n("TWO OwnOrg and ClientCorp")); self.put("C--demo-project-a/s3.jsonl", n("THREE \\u004fwnOrg"))
        self.run_("once"); self.assertEqual(self.held(), 3); self.cfg(mask_names=["OwnOrg", "ClientCorp"]); self.run_("once"); f = self.store(True); t = "".join(v[0] for v in f.values())
        self.assertIn("ONE per [NAME] policy", t); self.assertNotIn("ownorg", t.lower()); self.assertNotIn("TWO", t); self.assertNotIn("THREE", t); self.assertTrue(all(v[0].startswith("> **De-identified, not a full") for k, v in f.items() if "/session-" in k or "/latest" in k))
        p = next(v[0] for k, v in f.items() if k.endswith("SESSION_STATUS.md")); self.assertIn("not a full record | 1 |", p); self.assertIn("Full record on GitHub, verified | 0 |", p); self.assertIn("yes: automatic, de-identified", p)

    def test_one_approval_brings_open_and_old_sessions_without_a_restart(self):
        (self.root / "sync_projects.json").unlink(); A, B = "C--demo-project-a", "D--moved-project-a"; at = lambda cwd, t: line("user", ts=iso(), cwd=cwd, message={"content": t})
        self.put(f"{A}/s1.jsonl", at("C:/demo/project-a", "OLD")); self.put(f"{B}/s2.jsonl", at("D:/moved/project-a", "OPEN-1")); self.start(); self.wait(lambda: (self.root / "raw" / B / "s2.jsonl").exists()); self.assertEqual(self.store(), {})
        day = lambda d: time.strftime("%Y-%m-%d", time.localtime(time.time() + d * 86400)); g = lambda name="proj", until=day(30), **k: self.run_("grant", name, "--path", "C:/demo/project-a", "--path", "D:/moved/project-a", "--by", "x", "--ref", "y", "--until", until, ok=k.get("ok", True))
        for bad in ({"until": day(400)}, {"until": day(-1)}, {"name": "ClientCorp"}): self.assertNotEqual(g(ok=False, **bad).returncode, 0)
        g(); self.wait(lambda: "OLD" in self.text() and "OPEN-1" in self.text()); self.put(f"{B}/s2.jsonl", at("D:/moved/project-a", "OPEN-2")); self.put(f"{B}/s5.jsonl", at("D:/moved/project-a", "NEW")); self.wait(lambda: "OPEN-2" in self.text() and "NEW" in self.text())
        self.assertEqual([self.text().count(x) for x in ("OLD", "OPEN-1", "OPEN-2", "NEW")], [1] * 4); self.run_("revoke", "proj"); self.put(f"{B}/s2.jsonl", at("D:/moved/project-a", "AFTER")); time.sleep(3); self.assertNotIn("AFTER", self.text())

    def test_an_approval_is_only_for_its_destination(self):
        self.cfg(destination="someone/else"); self.put("C--demo-project-a/s1.jsonl", prompt("ONE")); self.run_("once"); self.assertEqual(self.text(), ""); self.cfg(destination="o/r"); self.run_("once"); self.assertIn("ONE", self.text())

    def test_survey_says_what_an_approval_would_do(self):
        (self.root / "own_names.txt").write_text("OwnOrg\n"); (self.root / "restricted_terms.txt").write_text("ClientCorp\nOwnOrg\n"); self.put("C--demo-project-a/s1.jsonl", prompt("OwnOrg ClientCorp")); self.run_("once"); self.run_("projects")
        x = json.loads((self.root / "projects.json").read_text(encoding="utf-8"))["C:/demo/project-a"][0]; self.assertEqual((x["other_names"], x["own_names"]), (["clientcorp"], ["ownorg"]))

    def test_known_harmless_word_is_no_mention(self):
        (self.root / "restricted_terms.txt").write_text("abc\n"); (self.root / "harmless_words.txt").write_text("dabcot\n"); self.put("C--demo-project-a/s1.jsonl", prompt("KEEP dabcot.example")); self.put("C--demo-project-a/s2.jsonl", prompt("HOLD dabcot and dabcots")); self.run_("once")
        self.assertIn("KEEP dabcot.example", self.text()); self.assertNotIn("HOLD", self.text())

    def test_worker_keeps_a_growing_session_with_many_files_complete_and_still_holds_it(self):
        S = "C--demo-project-a/s1.jsonl"; self.put(S, prompt("ONE"))
        for i in range(4): self.put(f"C--demo-project-a/s1/subagents/agent-{i}.jsonl", prompt(f"SUB-{i}"))
        every = lambda: "".join(v[0] for v in self.store().values()); self.start(); self.wait(lambda: "SUB-3" in every()); self.put(S, prompt("TWO")); self.put("C--demo-project-a/s1/subagents/agent-2.jsonl", prompt("SUB-MORE")); self.wait(lambda: "TWO" in self.text() and "SUB-MORE" in every())
        n = {k.split("/")[-1]: v[1] for k, v in self.store().items()}; self.assertEqual(n["agent-0-0001.md"], 1); self.assertEqual([self.text().count(x) for x in ("ONE", "TWO")], [1, 1])
        self.put("C--demo-project-a/s1/subagents/agent-1.jsonl", prompt("HOLD ClientCorp")); self.put(S, prompt("THREE")); self.wait(lambda: self.held() == 1); time.sleep(3); t = "".join(v[0] for v in self.store(True).values()); self.assertNotIn("HOLD", t); self.assertNotIn("THREE", t)

    def test_old_records_do_not_delay_the_newest_session(self):
        self.env["CC_ARCHIVE_STAGE_S"] = "0"
        for i in range(3): self.put(f"C--demo-project-a/s{i}.jsonl", prompt(f"REC-{i}")); time.sleep(0.05)
        self.run_("once"); self.assertIn("REC-2", self.text()); self.assertNotIn("REC-0", self.text()); self.run_("once"); self.run_("once"); self.assertIn("REC-0", self.text())

    def test_newest_text_of_a_big_session_goes_before_its_other_files(self):
        self.env["CC_ARCHIVE_MAX_FILES"] = "3"; self.put("C--demo-project-a/s1.jsonl", prompt("MAIN"))
        for i in range(5): self.put(f"C--demo-project-a/s1/subagents/agent-{i}.jsonl", prompt(f"SUB-{i}"))
        self.run_("once"); n = {k.split("/")[-1] for k in self.store()}; self.assertEqual(n, {"latest.md", "progress.md", "session-0001.md"}); self.run_("once"); self.run_("once"); self.assertEqual(len(self.store()), 8)

    def test_backfill_after_an_approval_is_no_delay(self):
        self.put("C--demo-project-a/s1.jsonl", line("user", uuid="u-old", ts=iso(-900), cwd="C:/demo/project-a", message={"content": "OLD"}) + line("user", uuid="u-new", ts=iso(5), cwd="C:/demo/project-a", message={"content": "NEW"}))
        self.cfg(granted_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 60))); self.run_("once"); self.assertIn("OLD", self.text()); con = sqlite3.connect(self.root / "state.db"); ids = [r[0] for r in con.execute("SELECT id FROM events")]; con.close(); self.assertEqual(ids, ["u-new"])

    def test_every_cycle_is_measured(self):
        self.run_("once"); self.put("C--demo-project-a/s1.jsonl", prompt("x")); self.run_("once")
        rows = [x.split(",") for x in (self.root / "status/metrics.csv").read_text().splitlines()]
        self.assertEqual(len(rows), 3); self.assertTrue(all(len(x) == len(rows[0]) for x in rows)); self.assertGreater(float(rows[2][rows[0].index("memory_mb")]), 1)
        self.assertEqual(rows[2][rows[0].index("uploaded")], "3")

    def test_background_output_is_archived_while_it_grows(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("x")); o = Path(self.env["CC_ARCHIVE_TASKS"]) / "h/s1/tasks/b1.output"; o.parent.mkdir(parents=True)
        o.write_text("BG-1\n"); self.run_("once"); o.write_text("BG-1\nBG-2\n"); self.run_("once"); o.unlink(); self.run_("once")
        raw = [f for f in (self.root / "raw").rglob("*b1*")]; self.assertEqual([f.read_text() for f in raw], ["BG-1\nBG-2\n"])
        self.assertIn("BG-2", "".join(v[0] for v in self.store().values()))

    def test_last_lines_of_a_deleted_output_file_come_from_the_result(self):
        call = lambda i: line("assistant", uuid="c" + i, ts=iso(), message={"content": [{"type": "tool_use", "id": i, "name": "Bash", "input": {"command": "job"}}]})
        done = lambda i, t: line("user", uuid="r" + i, ts=iso(1), message={"content": [{"type": "tool_result", "tool_use_id": i, "content": t}]})
        d = Path(self.env["CC_ARCHIVE_TASKS"]) / "h/s1/tasks"; d.mkdir(parents=True); out = lambda n: next(v[0] for k, v in self.store().items() if f"/output-{n}-" in k)
        self.put("C--demo-project-a/s1.jsonl", prompt("x") + call("t1") + call("t2") + call("t3")); (d / "f1.output").write_text("L-1\nL-2\nhal"); (d / "f2.output").write_text("other\n"); (d / "f3.output").write_text("A\n")
        self.run_("once"); self.assertEqual(out("f1"), "L-1\nL-2\n")
        for n in ("f1", "f2", "f3"): (d / f"{n}.output").unlink()
        self.put("C--demo-project-a/s1.jsonl", done("t1", "Exit code 3\nL-1\nL-2\nhalf\nL-4 ghp_" + "a" * 36) + done("t2", "Output too large, saved elsewhere") + done("t3", "A")); self.run_("once")
        self.assertTrue(out("f1").startswith("L-1\nL-2\nhalf\nL-4")); self.assertIn("last 2 lines were added", out("f1")); self.assertNotIn("ghp_", out("f1"))
        self.assertIn("may be missing here", out("f2")); self.assertEqual(out("f3"), "A\n")

    def test_result_completing_an_output_file_can_still_hold_the_session(self):
        d = Path(self.env["CC_ARCHIVE_TASKS"]) / "h/s1/tasks"; d.mkdir(parents=True); (d / "f1.output").write_text("L-1\n")
        self.put("C--demo-project-a/s1.jsonl", prompt("x") + line("user", uuid="r1", ts=iso(1), message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "L-1\nClientCorp"}]}))
        self.run_("once"); self.assertEqual(self.store(), {})

    def test_empty_output_file_uploads(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("x")); self.put("C--demo-project-a/s1/tool-results/empty.txt", "")
        self.run_("once"); self.assertEqual([v[0] for k, v in self.store().items() if "output-empty" in k], [""]); self.assertTrue(self.health()["ok"])

    def test_parts_stay_below_the_github_limit(self):
        zh = "\u6e2c\u8a66" * 700000 + "\n" + "\u6e2c\u8a66\n" * 200000
        self.put("C--demo-project-a/s1.jsonl", prompt(zh))
        for _ in range(3): self.run_("once")                                       # 4 MB per commit
        self.assertEqual(self.health()["detail"]["queued"], 0)
        self.assertIn(zh, self.text()); self.assertLess(max(len(v[0].encode()) for v in self.store().values()), 1_000_000)

    def test_retry_after_failures(self):
        self.put("C--demo-project-a/s1.jsonl", prompt("ONE"))
        for m, w in (("offline", 0.5), ("reject", 0.9), ("corrupt", 1.8)): self.mode(m); self.run_("once"); self.assertGreater(self.health()["detail"]["queued"], 0, m); time.sleep(w)
        self.mode("ok"); time.sleep(0.8); self.run_("once"); self.assertIn("ONE", self.text()); self.assertTrue(self.health()["ok"])


class Pieces(unittest.TestCase):
    """A growing file is masked piece by piece. Whatever is cut where, nothing may get through that the whole text at once would mask or hold."""
    def test_pieces_1(self): self.same(1)
    def test_pieces_2(self): self.same(2)
    def test_pieces_3(self): self.same(3)
    def test_pieces_7(self): self.same(7)

    def same(self, seed):
        import random, re
        sys.path.insert(0, str(HERE)); import cc_archive as a
        u = Path.home().name; hide = re.compile("ownname", re.I); terms, words = {"clientcorp", "ownname", u.lower()}, ["salary"]
        bits = ["\n### User · x\n\n", "\n#### Tool result · y\n", "\n### ", "\n#### ", "text ", "\n", " ", '"', "\\", "-----BEGIN RSA PRIVATE KEY-----\n", "MIIEKEY\n", "-----END RSA PRIVATE KEY-----", "-----BEGIN", "<system-reminder>", "</system-reminder>", "INJECTED",
                '"db_password": "', '"token" : ', "password", ":", "=", "password:\n", "hunter2222", "Bearer ", "abc.def.ghi-jkl", "ClientCorp", "Client", "Corp", "OwnName", "\\u0043lientCorp", "%43lientCorp", f"C:\\Users\\{u}", f"C:Users{u}App", f"/users/{u}", u, "me@example.com", "10.1.2.3", "ghp_" + "a" * 30, "salary", "####", "x" * 70]
        rnd, before = random.Random(seed), a.CUT; cuts = opens = 0
        try:
            for n in range(700):
                a.CUT = rnd.choice([1, 20, 90]); old, text = None, ""
                for _ in range(rnd.randint(2, 7)):
                    text += "".join(rnd.choice(bits) for _ in range(rnd.randint(1, 14))); old = a.check_text(old, text, terms, words, hide)
                v = a.neutral(text); found = a.mentions("", terms, v); safe, k = a.clean(text, v); safe, m = hide.subn("[NAME]", safe)
                self.assertEqual((old["found"], old["words"], old["left"], old["safe"]), (found, a.mentions("", words, v), bool(found and a.mentions("", terms, hide.sub("", v))), (safe, k, m)), repr(text))
                cuts += len(old["done"]); opens += a._open(text, v)
        finally: a.CUT = before
        self.assertGreater(cuts, 500); self.assertGreater(opens, 50)


class Hook(Base):
    def hook(self, payload):
        return subprocess.run(["node", str(HOOK)], input=payload, env={**self.env, "CLAUDE_PROJECT_DIR": self.tmp.name},
                              capture_output=True, text=True, encoding="utf-8")

    def test_full_output_and_visible_failure(self):
        big = "x" * 50000
        p = self.put("p/s.jsonl", prompt("hi") + line("user", message={"content": [{"type": "tool_result", "content": big}]}))
        self.assertEqual(self.hook(json.dumps({"session_id": "s", "transcript_path": str(p)})).returncode, 0)
        self.assertIn(big, next((self.root / "turns").rglob("*.md")).read_text(encoding="utf-8"))
        self.assertEqual(self.hook("not json").returncode, 0); self.assertEqual(self.errors()[-1]["component"], "stop-hook")


if __name__ == "__main__":
    unittest.main()
