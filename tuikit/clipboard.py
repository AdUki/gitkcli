"""Copy text to the tmux paste buffer or the system clipboard.

tmux: `tmux load-buffer -w`, when running inside tmux ($TMUX). prefix + ]
pastes it, and with tmux's set-clipboard on, -w also hands the text on to the
outer terminal's clipboard.

System clipboard: the platform's own tool runs as a child: wl-copy on Wayland,
xclip or xsel on X11, pbcopy on macOS. Each of them keeps serving the text
after the app moves on or exits. pyperclip is the last resort (Windows, or a
system with none of those tools). Some of its backends, such as the GTK one,
hold the text only inside the copying process, and other apps cannot paste it.

The preferred target is tried first and the other one if it fails.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import typing

COPY_TIMEOUT = 2.0  # seconds a tool may take to take the text

TMUX, CLIPBOARD = "tmux", "clipboard"
TARGETS = (TMUX, CLIPBOARD)
NAMES = {TMUX: "tmux buffer", CLIPBOARD: "clipboard"}


def in_tmux() -> bool:
    return bool(os.environ.get("TMUX")) and shutil.which("tmux") is not None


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


def _copy_tmux(text: str) -> bool:
    if not in_tmux():
        return False
    # -w (tmux 3.2+) also sets the outer terminal's clipboard; older tmux
    # rejects the flag, so retry without it.
    return _run(["tmux", "load-buffer", "-w", "-"], text) or _run(
        ["tmux", "load-buffer", "-"], text
    )


def _copy_system(text: str) -> bool:
    if any(_run(command, text) for command in _commands()):
        return True
    try:
        import pyperclip

        pyperclip.copy(text)
    except Exception:  # not installed, or no mechanism (PyperclipException)
        return False
    return True


def copy(text: str, preferred: str = TMUX) -> typing.Optional[str]:
    """Put `text` on the `preferred` target, or else on the other one.
    The target that took it (TMUX or CLIPBOARD), or None if neither did."""
    order = (CLIPBOARD, TMUX) if preferred == CLIPBOARD else (TMUX, CLIPBOARD)
    for target in order:
        if (_copy_tmux if target == TMUX else _copy_system)(text):
            return target
    return None
