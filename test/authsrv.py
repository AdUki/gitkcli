"""A throwaway HTTP "git server" for the askpass cases (`run` it before
`launch`): every request is answered 401 + Basic auth, so git asks for a
username and a password; requests under /hang/ are never answered (a push that
hangs, for Esc-cancel).

    python3 "$GKC_TEST_DIR/authsrv.py" PORT [LIFETIME]

Returns once the port listens (the server forks into the background) and the
server exits by itself after LIFETIME seconds (default 20)."""

import errno
import http.server
import os
import sys
import threading
import time


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/hang/"):
            time.sleep(3600)
            return
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="test"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *args):
        pass


def main():
    port = int(sys.argv[1])
    lifetime = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            return  # the previous case's server: it answers the same way
        raise
    server.daemon_threads = True
    if os.fork():
        return  # listening: the case goes on while the child serves
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    threading.Timer(lifetime, lambda: os._exit(0)).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
