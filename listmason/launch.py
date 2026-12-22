"""``listmason app [FOLDER]``: open the table app with one click.

Keeps one server running in the background on 127.0.0.1:8765 for the folder,
and opens the browser on it. A server that is already running is reused when it
serves the same folder with the current code; otherwise it is replaced, unless a
run is going on it, which is never interrupted. Built to sit behind a Dock or
Spotlight launcher, so it never asks anything and returns at once.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from . import env
from .app_server import code_stamp

PORT = 8765


def _info(port: int) -> dict | None:
    """The running server's workspace answer, or None when nothing answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/workspace", timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def _listener(port: int) -> int | None:
    """The process listening on the port, if it is a ListMason server."""
    try:
        pids = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    except OSError:
        return None
    for pid in pids:
        command = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout
        if "listmason" in command and " open" in command:
            return int(pid)
    return None


def _stop(pid: int) -> None:
    os.kill(pid, signal.SIGTERM)
    if os.name == "nt":  # ends the process outright, and has no signal 0 to ask with
        time.sleep(0.5)
        return
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)


def _python() -> str:
    """The Python to run the server with. The Windows shortcut uses pythonw.exe, which has no
    output of its own, so the server gets the ordinary one beside it."""
    plain = Path(sys.executable).with_name("python.exe")
    return str(plain) if Path(sys.executable).name.lower() == "pythonw.exe" and plain.is_file() else sys.executable


def tell(message: str) -> None:
    """Show a problem in a window, for a shortcut that has no terminal to print it in."""
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "ListMason", 0x10)


def ensure(folder: Path, port: int = PORT, open_browser: bool = True) -> str:
    """Make sure a current server for the folder is running; return what was done."""
    folder = folder.resolve()
    url = f"http://127.0.0.1:{port}/"
    info = _info(port)
    note = "reused"
    if info is not None:
        server = info.get("server") or {}
        current = Path(info.get("folder", "")) == folder and server.get("code") == code_stamp()
        if not current:
            if server.get("jobs_running"):
                note = "kept: a run is going on it, so the older server stays until it finishes"
            else:
                pid = server.get("pid") or _listener(port)
                if not pid:
                    raise OSError(f"port {port} is in use by something that is not a ListMason server")
                _stop(int(pid))
                info = None
                note = "restarted with the current code"
    if info is None:
        log = env.home() / "app.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        # Out of the terminal's hands on both systems, so closing it does not close the app.
        apart = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} \
            if os.name == "nt" else {"start_new_session": True}
        with log.open("a", encoding="utf-8") as handle:
            subprocess.Popen(
                [_python(), "-m", "listmason", "open", str(folder), "--port", str(port), "--no-browser"],
                cwd=Path(__file__).resolve().parent.parent, stdout=handle, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, **apart)
        for _ in range(50):
            if _info(port) is not None:
                break
            time.sleep(0.1)
        else:
            raise OSError(f"the server did not start; see {log}")
        if note == "reused":
            note = "started"
    if open_browser:
        webbrowser.open(url)
    return f"{note}: {url} ({folder})"
