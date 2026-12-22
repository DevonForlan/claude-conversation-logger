#!/usr/bin/env python3
"""Run a program in a Windows pseudo-terminal, show it normally, and record every byte it draws (asciicast v2).

    cc_term_record.py claude [args...]

Opt-in: only sessions started through this wrapper are recorded. Keystrokes are passed on but not recorded; what the
program echoes on screen is. Recordings stay in ~/.claude/cc-archive/terminal and can hold anything shown on screen.
"""
import ctypes, json, os, re, shutil, sys, threading, time
from ctypes import wintypes
from pathlib import Path

from winpty import PtyProcess

ROOT = Path(os.environ.get("CC_ARCHIVE_ROOT") or Path.home() / ".claude" / "cc-archive")
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetStdHandle.restype = wintypes.HANDLE


def console_mode(std, clear, set_):
    h = wintypes.HANDLE(k32.GetStdHandle(std))
    old = wintypes.DWORD()
    if not k32.GetConsoleMode(h, ctypes.byref(old)):
        return None
    k32.SetConsoleMode(h, (old.value & ~clear) | set_)
    return h, old.value


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    exe = shutil.which(sys.argv[1])
    if not exe:
        raise SystemExit(f"not found: {sys.argv[1]}")
    size = shutil.get_terminal_size((120, 30))
    out_dir = ROOT / "terminal"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.cast"
    pty = PtyProcess.spawn([exe, *sys.argv[2:]], dimensions=(size.lines, size.columns))
    start = time.time()
    rec = open(path, "w", encoding="utf-8", newline="\n")
    rec.write(json.dumps({"version": 2, "width": size.columns, "height": size.lines, "timestamp": int(start),
                          "command": Path(exe).name}) + "\n")

    # Raw input: no line buffering, no echo, Ctrl+C goes to the program, arrow keys arrive as escape sequences.
    saved = [m for m in (console_mode(-10, 0x1 | 0x2 | 0x4, 0x200), console_mode(-11, 0, 0x4)) if m]
    cp_in, cp_out = k32.GetConsoleCP(), k32.GetConsoleOutputCP()
    k32.SetConsoleCP(65001)
    k32.SetConsoleOutputCP(65001)

    def keys():
        pending = b""
        while pty.isalive():
            try:
                data = os.read(0, 1024)
            except OSError:
                return
            if not data:
                return
            pending += data
            try:
                text, pending = pending.decode("utf-8"), b""
            except UnicodeDecodeError as ex:              # a character split across two reads
                text, pending = pending[:ex.start].decode("utf-8", "replace"), pending[ex.start:]
            if text:
                pty.write(text)

    def resize():
        last = size
        while pty.isalive():
            time.sleep(0.5)
            cur = shutil.get_terminal_size((last.columns, last.lines))
            if cur != last:
                pty.setwinsize(cur.lines, cur.columns)
                rec.write(json.dumps([round(time.time() - start, 3), "r", f"{cur.columns}x{cur.lines}"]) + "\n")
                last = cur

    threading.Thread(target=keys, daemon=True).start()
    threading.Thread(target=resize, daemon=True).start()
    try:
        while True:
            try:
                data = pty.read(65536)
            except EOFError:
                break
            if data:
                rec.write(json.dumps([round(time.time() - start, 3), "o", data], ensure_ascii=False) + "\n")
                rec.flush()
                os.write(1, data.encode("utf-8", "replace"))
    finally:
        rec.close()
        for h, mode in saved:
            k32.SetConsoleMode(h, mode)
        k32.SetConsoleCP(cp_in)
        k32.SetConsoleOutputCP(cp_out)
        text = "".join(json.loads(l)[2] for l in open(path, encoding="utf-8").read().splitlines()[1:] if '"o"' in l)
        text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b[@-_]", "", text)
        path.with_suffix(".txt").write_text(text, encoding="utf-8")
    sys.exit(pty.exitstatus or 0)


if __name__ == "__main__":
    main()
