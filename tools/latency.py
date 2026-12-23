#!/usr/bin/env python3
"""Measure independently of the worker how long a Claude Code event takes to become readable on GitHub.

    latency.py watch PROJECT_DIR GITHUB_DIR MINUTES OUT.csv

PROJECT_DIR: folder with the transcripts (~/.claude/projects/...). GITHUB_DIR: OWNER/REPO/path of the synced project.
Every marker of the form LAT-<run>-<number> is followed: event = time stamp in the transcript (or first seen in a command's output
file), disk = first seen on disk, commit = time of the GitHub commit, read = first time this tool read it back with a separate
GitHub request. The output file of a foreground command disappears when the command ends, so its last lines may only arrive with the transcript;
"lost" therefore means: read back from neither place.
"""
import base64, csv, datetime as dt, json, re, subprocess, sys, tempfile, threading, time
from pathlib import Path

MARK = re.compile(r"LAT-\w+-\d+(?!\d)")
TASKS = Path(tempfile.gettempdir()) / "claude"


def api(path):
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8", timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return json.loads(r.stdout) if r.returncode == 0 else None


def epoch(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def outputs(e):
    """Text a reader sees: replies and command output. Prompts and command lines are left out, they contain markers as instructions."""
    m = (e.get("message") or {}).get("content")
    for b in m if isinstance(m, list) else []:
        if e.get("type") == "assistant" and b.get("type") == "text":
            yield b["text"]
        elif e.get("type") == "user" and b.get("type") == "tool_result":
            c = b.get("content")
            yield c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict))


def disk(folder, seen, sizes, now):
    for f in folder.rglob("*.jsonl"):
        n = f.stat().st_size
        if sizes.get(f) == n:
            continue
        sizes[f] = n
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"LAT-' not in ln and "LAT-" not in ln:
                continue
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            for text in outputs(e):
                for m in MARK.findall(text):
                    if (m, "transcript") not in seen:
                        seen[m, "transcript"] = (epoch(e["timestamp"]), now)
    sids = {f.stem for f in folder.glob("*.jsonl")}
    for f in [*TASKS.glob("*/*/tasks/*.output"), *folder.glob("*/tool-results/*.txt")]:      # long output has a file of its own
        if f.parent.parent.name in sids:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for m in MARK.findall(text[:text.rfind("\n") + 1]):
                seen.setdefault((m, "output file"), (now, now))


def main():
    folder, target, minutes, out = Path(sys.argv[2]), sys.argv[3], float(sys.argv[4]), Path(sys.argv[5])
    owner, repo, path = target.split("/", 2)
    base = f"repos/{owner}/{repo}/contents/{path}"
    seen, sizes, shas, read, where, commits, next_remote = {}, {}, {}, {}, {}, {}, 0
    disk(folder, seen, sizes, time.time())
    old = {m for m, _ in seen}                            # markers of earlier runs
    for d in (x for x in api(base) or [] if x["type"] == "dir"):      # files of earlier runs; done before the clock starts
        shas.update({f["path"]: f["sha"] for f in api(f"repos/{owner}/{repo}/contents/{d['path']}") or []})
        shas[d["path"]] = d["sha"]
    end = time.time() + minutes * 60
    print(f"ready {time.strftime('%H:%M:%S')}", flush=True)

    def save():
        rows, stamp = [], lambda t: dt.datetime.fromtimestamp(t).strftime("%H:%M:%S") if t else ""
        for k, (event, landed) in sorted(list(seen.items()), key=lambda x: x[1]):
            if k[0] in old:
                continue
            w = where.get(k, ("", "", ""))
            rows.append([k[0], k[1], stamp(event), stamp(landed), stamp(w[1]), stamp(read.get(k)), round(landed - event, 1),
                         round(read[k] - event, 1) if k in read else "", w[0], w[2][:12]])
        with open(out, "w", newline="", encoding="utf-8") as f:
            csv.writer(f, lineterminator="\n").writerows([["marker", "source", "event", "on_disk", "commit", "read_back", "disk_s", "total_s", "file", "commit_sha"], *rows])
        return rows

    def follow():                                         # own thread: slow GitHub requests must not delay the time stamps
        while time.time() < end:
            disk(folder, seen, sizes, time.time())
            time.sleep(0.4)
    threading.Thread(target=follow, daemon=True).start()
    saved = time.time()
    while time.time() < end:
        if time.time() - saved > 60:                      # keep what was measured if this program is stopped
            saved = time.time()
            save()
        if time.time() >= next_remote:
            next_remote = time.time() + 4
            top = api(base) or []
            for d in (x for x in top if x["type"] == "dir" and shas.get(x["path"]) != x["sha"]):
                files = api(f"repos/{owner}/{repo}/contents/{d['path']}")
                if files is None:
                    continue
                for f in files:
                    if shas.get(f["path"]) == f["sha"] or not re.search(r"/(session|agent|output)-", f["path"]):
                        continue
                    got = api(f"repos/{owner}/{repo}/git/blobs/{f['sha']}")
                    if not got:
                        continue
                    t, kind = time.time(), "output file" if "/output-" in f["path"] else "transcript"
                    text = base64.b64decode(got["content"]).decode("utf-8")
                    for m in set(MARK.findall(re.sub(r"(?s)#### Tool call:.*?\n```\n.*?\n```|### User .*?(?=\n###)", "", text))):
                        if m not in old and (m, kind) not in read:
                            read[m, kind], where[m, kind] = t, f["path"]
                            if f["sha"] not in commits:
                                c = api(f"repos/{owner}/{repo}/commits?path={f['path']}&per_page=1")
                                commits[f["sha"]] = (epoch(c[0]["commit"]["committer"]["date"]), c[0]["sha"]) if c else ("", "")
                            where[m, kind] = (f["path"], *commits[f["sha"]])
                    shas[f["path"]] = f["sha"]
                shas[d["path"]] = d["sha"]
        time.sleep(0.5)
    rows = save()
    for kind in ("transcript", "output file"):
        v, n = sorted(r[7] for r in rows if r[1] == kind and r[7] != ""), sum(r[1] == kind for r in rows)
        if n:
            at = lambda q: v[min(len(v) - 1, int(q * len(v)))] if v else "-"
            print(f"{kind}: {n} markers, not read back {n - len(v)}, p50 {at(.5)} s, p95 {at(.95)} s, max {at(1)} s, over 60 s: {sum(x > 60 for x in v)}")

    marks = {r[0] for r in rows}
    print(f"lost: {sorted(marks - {m for m, _ in read}) or 0} of {len(marks)}; run {dt.datetime.fromtimestamp(end - minutes * 60):%H:%M:%S} to {dt.datetime.fromtimestamp(end):%H:%M:%S}")


if __name__ == "__main__":
    main()
