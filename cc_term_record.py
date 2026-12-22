#!/usr/bin/env python3
"""Run a program in a Windows pseudo-terminal, show it normally, and record every byte it draws (asciicast v2).

    cc_term_record.py claude [args...]      or the launcher claude-recorded.exe [args...], which deploy.ps1 creates

If there is no real terminal, or recording cannot start, the program runs normally without a recording. Keystrokes are passed
on but not recorded; what the program echoes on screen is. Every update is flushed, so a closed window loses nothing already
drawn; the worker then creates the .txt version. Recordings stay in ~/.claude/cc-archive/terminal and can hold anything shown on screen.
"""
import ctypes, json, os, shutil, subprocess, sys, threading, time
from ctypes import wintypes
from pathlib import Path

from cc_archive import ROOT, cast_to_text, log_error

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetStdHandle.restype = wintypes.HANDLE


def console_mode(std, clear, set_):
    h = wintypes.HANDLE(k32.GetStdHandle(std))
    old = wintypes.DWORD()
    if not k32.GetConsoleMode(h, ctypes.byref(old)):
        return None
    k32.SetConsoleMode(h, (old.value & ~clear) | set_)
    return h, old.value


def read_keys():
    """ReadConsoleW, not ReadFile: ReadFile can lose non-ASCII input such as Chinese on a UTF-8 console."""
    h, buf, n = wintypes.HANDLE(k32.GetStdHandle(-10)), ctypes.create_unicode_buffer(4096), wintypes.DWORD()
    high = ""
    while k32.ReadConsoleW(h, buf, 4095, ctypes.byref(n), None) and n.value:
        text = high + ctypes.wstring_at(buf, n.value)
        high = text[-1] if 0xD800 <= ord(text[-1]) < 0xDC00 else ""      # half of a surrogate pair
        text = text[:-1] if high else text
        if text:
            yield text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def show(data):
    b = data.encode("utf-8", "replace")
    while b:
        b = b[os.write(1, b[:16384]):]


ONE_OFF = {"-p", "--print", "-v", "--version", "-h", "--help"}
COMMANDS = {"agents", "auth", "config", "doctor", "install", "mcp", "plugin", "setup-token", "update", "upgrade"}


def claude():
    """Entry point of claude-recorded.exe: record interactive sessions, run everything else unchanged."""
    exe, args = shutil.which("claude"), sys.argv[1:]
    if not exe:
        raise SystemExit("claude was not found")
    options = args[:args.index("--")] if "--" in args else args
    if os.environ.get("CC_NO_RECORD") or ONE_OFF & set(options) or COMMANDS & set(options[:1]):
        sys.exit(subprocess.call([exe, *args]))
    sys.argv = [sys.argv[0], exe, *args]
    main()


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    exe = shutil.which(sys.argv[1])
    if not exe:
        raise SystemExit(f"not found: {sys.argv[1]}")
    plain = lambda: sys.exit(subprocess.call([exe, *sys.argv[2:]]))
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        plain()
    size = shutil.get_terminal_size((120, 30))
    try:
        from winpty import PtyProcess
        out_dir = ROOT / "terminal"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.cast"
        rec = open(path, "w", encoding="utf-8", newline="\n")
        pty = PtyProcess.spawn([exe, *sys.argv[2:]], dimensions=(size.lines, size.columns))
    except Exception as ex:
        log_error("terminal-recorder", ex, recovery="started_without_recording")
        plain()
    start = time.time()
    rec.write(json.dumps({"version": 2, "width": size.columns, "height": size.lines, "timestamp": int(start),
                          "command": Path(exe).name}) + "\n")

    # Raw input: no line buffering, no echo, Ctrl+C goes to the program, arrow keys arrive as escape sequences.
    saved = [m for m in (console_mode(-10, 0x1 | 0x2 | 0x4, 0x200), console_mode(-11, 0, 0x4)) if m]
    cp_in, cp_out = k32.GetConsoleCP(), k32.GetConsoleOutputCP()
    k32.SetConsoleCP(65001)
    k32.SetConsoleOutputCP(65001)

    def keys():
        for text in read_keys():
            if not pty.isalive():
                return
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
                show(data)
    finally:
        rec.close()
        for h, mode in saved:
            k32.SetConsoleMode(h, mode)
        k32.SetConsoleCP(cp_in)
        k32.SetConsoleOutputCP(cp_out)
        cast_to_text(path)
    sys.exit(pty.exitstatus or 0)


if __name__ == "__main__":
    main()
