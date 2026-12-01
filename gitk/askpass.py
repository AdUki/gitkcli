"""Answering git's questions (a username, a password, an ssh passphrase or
host-key confirmation) in a popup instead of on the terminal.

git and ssh ask through an *askpass* program when one is configured
(GIT_ASKPASS, SSH_ASKPASS with SSH_ASKPASS_REQUIRE=force): it gets the prompt
as its argument and prints the answer. Ours is a tiny script that forwards the
prompt over a Unix socket to the app and prints what the user typed into the
popup. Commands also run without a controlling terminal (see jobs._git_env and
start_new_session), so nothing can fall back to reading the tty curses owns -
which is what used to hang the whole app on "Username for '...':".

Protocol, one connection per question: the helper sends the prompt (UTF-8)
ended by a NUL; the app replies b"1" + answer, or b"0" to refuse (the helper
then exits 1 and git gives up with "could not read Username ..."). The helper
holds the connection open while it waits, so the app sees it close (EOF) if git
or the helper is killed (Esc) and drops the question.
"""

from __future__ import annotations

import os
import re
import select
import shlex
import shutil
import socket
import stat
import sys
import tempfile
import typing

SOCKET_ENV = "GITKCLI_ASKPASS_SOCKET"

_HELPER = """\
import os, socket, sys
prompt = " ".join(sys.argv[1:]) or "Password:"
s = socket.socket(socket.AF_UNIX)
try:
    s.connect(os.environ["%(env)s"])
    s.sendall(prompt.encode("utf-8", "surrogateescape") + b"\\0")
    reply = b""
    while True:
        chunk = s.recv(4096)
        if not chunk:
            break
        reply += chunk
except (OSError, KeyError):
    sys.exit(1)
if reply[:1] != b"1":
    sys.exit(1)
sys.stdout.buffer.write(reply[1:] + b"\\n")
""" % {"env": SOCKET_ENV}


_SECRET = re.compile(r"\b(password|passphrase|pin|token)\b", re.IGNORECASE)


def is_secret(prompt: str) -> bool:
    """Whether the answer to `prompt` should be masked while typed."""
    return _SECRET.search(prompt) is not None


class Question:
    """One pending question: its prompt and the connection to answer on."""

    def __init__(self, conn: socket.socket, prompt: str):
        self.conn = conn
        self.prompt = prompt

    def answer(self, text: typing.Optional[str]):
        """Reply with `text`, or refuse with None; closes the connection."""
        try:
            if text is None:
                self.conn.sendall(b"0")
            else:
                self.conn.sendall(b"1" + text.encode("utf-8", "surrogateescape"))
        except OSError:
            pass
        self.close()

    def asker_gone(self) -> bool:
        """Whether the helper hung up (git was killed or gave up)."""
        try:
            readable, _, _ = select.select([self.conn], [], [], 0)
            return bool(readable) and self.conn.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def close(self):
        try:
            self.conn.close()
        except OSError:
            pass


def supported() -> bool:
    """Whether this platform has Unix sockets for the helper to reach us on
    (not Windows: there git's credential manager asks in its own window)."""
    return hasattr(socket, "AF_UNIX") and os.name != "nt"


class AskpassServer:
    """The app's end: a listening socket plus the helper script, in a private
    temporary directory. `env()` is what git commands must run with; `poll()`
    (each loop pass) returns the questions that arrived since the last call."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="gitkcli-askpass-")
        self.socket_path = os.path.join(self.dir, "socket")
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(self.socket_path)
        self.sock.listen(8)
        self.sock.setblocking(False)
        # Partial prompts: a helper that connected but has not sent its NUL.
        self._incoming: typing.Dict[socket.socket, bytes] = {}

        script = os.path.join(self.dir, "askpass.py")
        with open(script, "w") as f:
            f.write(_HELPER)
        self.helper = os.path.join(self.dir, "askpass")
        with open(self.helper, "w") as f:
            f.write(
                '#!/bin/sh\nexec %s -I %s "$@"\n'
                % (shlex.quote(sys.executable), shlex.quote(script))
            )
        os.chmod(self.helper, stat.S_IRWXU)

    def env(self) -> typing.Dict[str, str]:
        return {
            "GIT_ASKPASS": self.helper,
            "SSH_ASKPASS": self.helper,
            "SSH_ASKPASS_REQUIRE": "force",
            # If the askpass refuses, git must not try the terminal instead.
            "GIT_TERMINAL_PROMPT": "0",
            SOCKET_ENV: self.socket_path,
        }

    def poll(self) -> typing.List[Question]:
        while True:
            try:
                conn, _ = self.sock.accept()
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            conn.setblocking(False)
            self._incoming[conn] = b""

        questions = []
        for conn in list(self._incoming):
            try:
                chunk = conn.recv(4096)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                chunk = b""
            if not chunk:  # hung up before asking
                del self._incoming[conn]
                conn.close()
                continue
            data = self._incoming[conn] + chunk
            if b"\0" not in data:
                self._incoming[conn] = data
                continue
            del self._incoming[conn]
            prompt = data.split(b"\0", 1)[0].decode("utf-8", errors="replace")
            questions.append(Question(conn, prompt))
        return questions

    def close(self):
        for conn in self._incoming:
            conn.close()
        self._incoming = {}
        try:
            self.sock.close()
        except OSError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)
