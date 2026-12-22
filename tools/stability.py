#!/usr/bin/env python3
"""Sample the running logger once a minute and write one CSV row per sample.

    stability.py MINUTES OUT.csv

"missing" compares every source file with its archived copy, byte for byte up to the archived length, so it is measured
independently of what the worker reports. The process figures come from Windows, for the worker's process id.
"""
import csv, ctypes, hashlib, json, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path.home() / ".claude" / "cc-archive" / "bin"))
import cc_archive as a

k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = wintypes.HANDLE
psapi = ctypes.WinDLL("psapi")


class Mem(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
        "peak", "ws", "a", "b", "c", "d", "pagefile", "peak_pagefile")]


def process(pid):
    """CPU seconds used so far and working set in MB, or None if the process is gone."""
    h = wintypes.HANDLE(k.OpenProcess(0x1000 | 0x10, False, pid))
    if not h.value:
        return None
    try:
        code, m, t = wintypes.DWORD(), Mem(), [wintypes.FILETIME() for _ in range(4)]
        k.GetExitCodeProcess(h, ctypes.byref(code))
        if code.value != 259 or not k.GetProcessTimes(h, *map(ctypes.byref, t)):
            return None
        psapi.GetProcessMemoryInfo(h, ctypes.byref(m), ctypes.sizeof(m))
        return sum(x.dwHighDateTime * 2 ** 32 + x.dwLowDateTime for x in t[2:]) / 1e7, m.ws / 1e6
    finally:
        k.CloseHandle(h)


def missing(c, quiet_s=150):
    """Records finished at least quiet_s ago that are absent from, or different in, the local archive."""
    known, bad = {r["rel"]: dict(r) for r in c.execute("SELECT * FROM files")}, 0
    for src, rel in a.sources(c):
        try:
            if not src.is_file() or "/memory/" in f"/{rel}" or time.time() - src.stat().st_mtime < quiet_s:
                continue
            data, r = src.read_bytes(), known.get(rel)
        except FileNotFoundError:
            continue
        copy = a._gen_path(a.RAW, rel, r["gen"]) if r else None
        whole = data[:data.rfind(b"\n") + 1] if src.suffix == ".jsonl" else data
        if not copy or not copy.exists() or hashlib.sha256(copy.read_bytes()).digest() != hashlib.sha256(whole).digest():
            bad += 1
    return bad


def remote(t):
    r = subprocess.run(["gh", "api", f"repos/{t['repo']}/commits/{t['branch']}", "--jq", ".sha"], capture_output=True, text=True,
                       creationflags=0x08000000)
    return r.stdout.strip() if r.returncode == 0 else "unreachable"


def main():
    minutes, out = float(sys.argv[1]), Path(sys.argv[2])
    k.SetThreadExecutionState(wintypes.DWORD(0x80000001))      # keep the computer awake; ends with this process
    target, end, prev = json.loads((a.ROOT / "sync_target.json").read_text(encoding="utf-8")), time.time() + minutes * 60, {}
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow("at,worker_pid,worker_alive,heartbeat_age_s,health_ok,files,missing,queued,uploaded,failing,errors_logged,cpu_percent,memory_mb,remote_commit".split(","))
        while True:
            t0 = time.time()
            c = a.db()
            h, miss = a.health(c), missing(c)
            c.close()
            pid = h["worker_pid"] or 0
            p, cpu = process(pid), ""
            if p and pid in prev:
                cpu = round(100 * (p[0] - prev[pid][0]) / (t0 - prev[pid][1]), 2)
            if p:
                prev = {pid: (p[0], t0)}
            log = a.ROOT / "errors.jsonl"
            w.writerow([a.now(), pid, int(bool(p)), h["heartbeat_age_s"], int(h["ok"]), h["files"], miss, h["detail"]["queued"], h["detail"]["uploaded"],
                        len(h["retrying"]), len(log.read_bytes().splitlines()) if log.exists() else 0, cpu, round(p[1], 1) if p else "", remote(target)[:12]])
            f.flush()
            if t0 >= end:
                break
            time.sleep(max(0, 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()
