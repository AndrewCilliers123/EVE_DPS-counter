"""Start other EVE helper programs (e.g. EVE-O Preview) together with EVE DPS."""
import os
import subprocess

# Windows process-creation flags: no console window, and keep running after EVE DPS closes.
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def is_running(exe_path: str) -> bool:
    """True if a process with this program's file name is already running."""
    name = os.path.basename(exe_path or "")
    if not name:
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"],
            capture_output=True, timeout=10, creationflags=_CREATE_NO_WINDOW,
        ).stdout
    except Exception:
        return False
    # tasklist prints in the console's code page, not UTF-8; program names are plain text either way
    text = (out or b"").decode("mbcs", errors="replace")
    return f'"{name.lower()}"' in text.lower()


def start(exe_path: str) -> str:
    """Start the program unless it's already running. Returns 'started', 'running', 'missing' or 'failed'."""
    if not exe_path or not os.path.isfile(exe_path):
        return "missing"
    if is_running(exe_path):
        return "running"
    try:
        subprocess.Popen(
            [exe_path], cwd=os.path.dirname(exe_path), close_fds=True,
            creationflags=_DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP,
        )
        return "started"
    except Exception:
        return "failed"
