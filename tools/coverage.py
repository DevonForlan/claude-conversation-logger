#!/usr/bin/env python3
"""Compare every session that may be uploaded with a fresh clone of GitHub, entry by entry. Does not trust the worker's own state.

    coverage.py OUT.json [OUT.csv]

The transcripts written by Claude Code are parsed here again, not with the renderer of the worker. For every prompt, visible reply, tool
call, tool result, notice and recap the check asks: is there a heading with this entry's id, is its text below it, is it there only once,
is the order the same? Masks are counted, not treated as equal by accident: the expected text goes through the same mask as the upload.
Compared are entries older than SETTLE seconds, so that a session that is being written does not look incomplete.
"""
import csv, datetime as dt, json, re, subprocess, sys, tempfile, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path.home() / ".claude/cc-archive/bin")]
import cc_archive as a

SETTLE = 90
HEAD = re.compile(r"^#{3,4} .* · id ([0-9a-f]{8})(?: · \w*)?$", re.M)


def words(x):
    return x if isinstance(x, str) else "\n".join(b.get("text", "") for b in x or [] if isinstance(b, dict) and b.get("type") == "text")


def strings(x):
    """Every text in the parameters of a tool call, written as in JSON."""
    if isinstance(x, (dict, list)):
        for v in x.values() if isinstance(x, dict) else x:
            yield from strings(v)
    elif isinstance(x, str):
        yield json.dumps(x, ensure_ascii=False)[1:-1]


def visible(e):
    """(kind, text) for everything in this entry that the screen showed."""
    t, m, at = e.get("type"), e.get("message") or {}, e.get("attachment") or {}
    body = m.get("content")
    if t == "attachment" and at.get("type") == "queued_command" and not at.get("isMeta"):
        yield "prompt sent meanwhile" if (at.get("origin") or {}).get("kind") == "human" else "notice", words(at.get("prompt"))
    elif t == "attachment" and at.get("type") in ("compact_file_reference", "nested_memory"):
        yield "referenced file", at.get("displayPath") or at.get("filename") or at.get("path", "")
    elif t == "system" and e.get("subtype") in ("away_summary", "informational", "local_command", "compact_boundary"):
        yield "recap" if e["subtype"] == "away_summary" else "system line", str(e.get("content") or "")
    elif t == "system" and e.get("subtype") == "turn_duration":
        yield "turn time", f"{e['durationMs'] / 1000:.1f} s"
    elif t in ("user", "assistant") and not (e.get("isMeta") and not e.get("origin")):
        for b in [{"type": "text", "text": body}] if isinstance(body, str) else body or []:
            if b.get("type") == "text":
                yield "reply" if t == "assistant" else "prompt or notice", b["text"]
            elif b.get("type") == "tool_use":
                yield "tool call", "\n".join([b["id"], *strings(b.get("input"))])
            elif b.get("type") == "tool_result":
                r = e.get("toolUseResult")
                shown = [r.get("stdout", ""), r.get("stderr", "")] if isinstance(r, dict) and ("stdout" in r or "stderr" in r) else [words(b.get("content"))]
                yield "tool result", "\n".join(x for x in shown if x)
                if isinstance(r, dict) and r.get("totalDurationMs"):
                    yield "totals of a subagent", "\n".join(f'"{k}": {r[k]}' for k in ("totalDurationMs", "totalTokens", "totalToolUseCount"))


def released(text, hide):
    """The text as it may leave the computer: secrets masked, and the names that the approval of this project allows to replace."""
    text, masks = a.clean(text)
    text, names = re.subn("|".join(map(re.escape, sorted(hide, key=len, reverse=True))) or r"(?!)", "[NAME]", text, flags=re.I)
    return text, masks, names


def check(entries, text, hide):
    """Counts of one transcript against the joined remote text."""
    heads, blocks = list(HEAD.finditer(text)), {}
    for h, after in zip(heads, [*heads[1:], None]):
        blocks.setdefault(h[1], []).append((h.start(), text[h.start():after.start() if after else None]))
    r = dict(entries=0, missing=0, wrong_text=0, twice=0, out_of_order=0, masks=0, names=0, kinds={}, bad=[])
    place = -1
    for e in entries:
        items = list(visible(e))
        if not items or not e.get("uuid"):
            continue
        k = e["uuid"][:8]
        got = blocks.get(k, [])
        r["entries"] += 1
        if not got:
            r["missing"] += 1
            r["bad"].append(k)
            continue
        r["twice"] += len(got) > len(items)
        r["out_of_order"] += got[0][0] < place
        place, below = got[0][0], "".join(x for _, x in got)
        for kind, x in items:
            want, n, m = released(x.replace("\r", "\n"), hide)      # progress bars rewrite one line; the record shows every state on its own line
            r["masks"] += n
            r["names"] += m
            r["kinds"][kind] = r["kinds"].get(kind, 0) + 1
            pieces = [p.strip() for p in want.split("\n") if p.strip()]
            at = 0
            for p in pieces:                              # every line, in this order
                at = below.find(p, at)
                if at < 0:
                    r["wrong_text"] += 1
                    r["bad"].append(k)
                    break
                at += len(p)
    return r


def load(path):
    out = []
    for ln in Path(path).read_bytes().split(b"\n"):
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return [e for e in out if isinstance(e, dict)]


def main():
    t = json.loads((a.ROOT / "sync_target.json").read_text(encoding="utf-8"))
    old = lambda e: not e.get("timestamp") or dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp() < time.time() - SETTLE
    projects = a.sync_projects()
    local, all_ = [], [f for f in a.SRC.glob("*/*.jsonl")]
    for f in all_:
        p = next((p for p in projects if p["mode"] == "auto" and a.in_project(p, f.parent.name)), None)
        if p:
            parts = [("session", f), *[(re.sub(r"[^\w-]", "_", g.stem), g) for g in sorted(f.with_suffix("").rglob("*.jsonl"))]]
            newest = [words(e["message"]["content"]) for e in load(f) if e.get("type") == "assistant" and not old(e) and words((e.get("message") or {}).get("content"))]
            local.append((p["name"], p["mask_names"], f.stem, [(n, [e for e in load(g) if old(e)]) for n, g in parts], newest))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        subprocess.run(["gh", "repo", "clone", t["repo"], d, "--", "--depth", "1", "-q", "-b", t["branch"]], check=True)
        head = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        may = {(n, a.code("s", s)) for n, _, s, _, _ in local}
        there = {x.name: x.parent.name for x in (Path(d) / t["dir"]).glob("*/*") if x.is_dir() and re.fullmatch("[0-9a-f]{6}", x.name)}
        recorded = {a.code("s", r["sid"]): r["sid"] for r in a.db().execute("SELECT sid FROM sessions")}
        leaked = [k for k, name in there.items() if k in recorded and (name, k) not in may]      # excluded or held sessions must not be on GitHub
        leaked += [a.code("s", r["sid"]) for r in a.db().execute("SELECT sid FROM staged WHERE state LIKE 'held%'") if a.code("s", r["sid"]) in there]
        rows = []
        for name, hide, sid, parts, newest in local:
            folder, row = Path(d) / t["dir"] / name / a.code("s", sid), dict(project=name, session=a.code("s", sid), files=0, entries=0, missing=0, wrong_text=0, twice=0, out_of_order=0, masks=0, names=0, bad=[], kinds={})
            read = lambda n: "".join(x.read_text(encoding="utf-8") for x in sorted(folder.glob(f"{n}-[0-9][0-9][0-9][0-9].md")))
            for n, entries in parts:
                r = check(entries, read(n), hide)
                row["files"] += 1
                row["bad"] += r.pop("bad")
                for k, v in r.pop("kinds").items():
                    row["kinds"][k] = row["kinds"].get(k, 0) + v
                for k, v in r.items():
                    row[k] += v
            main_ = parts[0][1]
            begins = max((i for i, e in enumerate(main_) if e.get("type") == "user" and a.prompt_text(e) is not None and not a.prompt_text(e).startswith(("[Request interrupted", "<command-"))), default=0)
            replies = [words(e["message"]["content"]) for e in main_[begins:] if e.get("type") == "assistant" and words((e.get("message") or {}).get("content"))]
            latest = "".join(x.read_text(encoding="utf-8") for x in sorted(folder.glob("latest*.md"), key=lambda x: (x.stem != "latest", x.stem)))
            row["last_reply_complete"] = any(released(x, hide)[0].strip() in latest for x in [replies[-1], *newest]) if replies else None      # the session may have gone on meanwhile
            row["turns"] = sum(any(k.startswith("prompt") for k, _ in visible(e)) and not e.get("origin", {}).get("kind", "human") != "human" for e in main_)
            row["state"] = "nothing said" if not row["entries"] else "FULL" if not (row["missing"] or row["wrong_text"] or row["twice"] or row["out_of_order"] or row["last_reply_complete"] is False) else "INCOMPLETE"
            if row["state"] == "FULL" and "**De-identified, not a full record.**" in read("session")[:200]:
                row["state"] = "COMPLETE, DE-IDENTIFIED"
            rows.append(row)
    c, total = a.db(), {k: sum(r[k] for r in rows) for k in ("files", "entries", "missing", "wrong_text", "twice", "out_of_order", "masks", "names")}
    total["kinds"] = {k: sum(r["kinds"].get(k, 0) for r in rows) for k in sorted({k for r in rows for k in r["kinds"]})}
    held = c.execute("SELECT COUNT(*) FROM staged WHERE state LIKE 'held%'").fetchone()[0]
    result = dict(at=a.now(), commit=head, transcripts_on_disk=len(all_), sessions_recorded=c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], projects_recorded=c.execute("SELECT COUNT(DISTINCT project) FROM sessions").fetchone()[0],
                  eligible=sum(r["state"] != "nothing said" for r in rows), full=sum(r["state"] == "FULL" for r in rows), deidentified=sum(r["state"].startswith("COMPLETE") for r in rows), eligible_projects=len({r["project"] for r in rows}), held=held, not_allowed_but_on_github=len(set(leaked)), total=total, latency=a.latency(c, time.time() - 86400), sessions=rows)
    Path(sys.argv[1]).write_text(json.dumps(result, indent=1), encoding="utf-8")
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            keys = ("project", "session", "state", "turns", "files", "entries", "missing", "wrong_text", "twice", "out_of_order", "masks", "names", "last_reply_complete")
            w.writerows([keys, *[[r[k] for k in keys] for r in rows]])
    print(json.dumps({k: v for k, v in result.items() if k != "sessions"}, indent=1))
    for r in [r for r in rows if r["state"] == "INCOMPLETE"][:10]:
        print({k: v for k, v in r.items() if k != "kinds"})


if __name__ == "__main__":
    main()
