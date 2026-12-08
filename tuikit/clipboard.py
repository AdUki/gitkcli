"""Copy text to the system clipboard.

The platform's own clipboard tool runs as a child: wl-copy on Wayland, xclip
or xsel on X11, pbcopy on macOS. Each of them keeps serving the text after the
app moves on or exits. pyperclip is the fallback (Windows, or a system with
none of those tools). Some of its backends, such as the GTK one, hold the text
only inside the copying process, and other apps cannot paste it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import typing

COPY_TIMEOUT = 2.0  # seconds a tool may take to take the text


def _commands() -> typing.List[typing.List[str]]:
    if sys.platform == "darwin":
        return [["pbcopy"]]
    if sys.platform == "win32":
        return []
    commands = []
    if os.environ.get("WAYLAND_DISPLAY"):
        commands.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        commands.append(["xclip", "-selection", "clipboard"])
        commands.append(["xsel", "--clipboard", "--input"])
    return commands


def _run(command: typing.List[str], text: str) -> bool:
    if shutil.which(command[0]) is None:
        return False
    try:
        # The tool forks a child that keeps serving the selection: its own
        # session keeps that child out of the app's Ctrl+C, and output to
        # DEVNULL keeps communicate() from waiting on it.
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        proc.communicate(text.encode("utf-8"), timeout=COPY_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def copy(text: str) -> typing.Optional[str]:
    """Put `text` on the clipboard. None on success, else why it failed."""
    for command in _commands():
        if _run(command, text):
            return None
    try:
        import pyperclip

        pyperclip.copy(text)
    except ImportError:
        return "no clipboard tool found (install wl-clipboard, xclip or xsel)"
    except Exception as e:
        if type(e).__name__ == "PyperclipException":  # no mechanism found
            return "no clipboard available"
        return f"clipboard error: {e}"
    return None
