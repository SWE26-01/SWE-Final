"""The A2A wire log in a browser page that looks like a terminal (scripts/a2a_log.sh --html).

Reads the same `A2A-WIRE {json}` lines as scripts/a2a_log.py from stdin, in the same time order,
and draws the same plain-text sequence diagram (a2a_log.Story and a2a_log.Diagram), at the width of
the browser window. Serves on 127.0.0.1 only: `/` is the page (a2a_view.html), `/events?cols=N` a
server-sent event stream of drawn blocks that starts with everything seen so far (a reload, a
resize or a second tab misses nothing). A message's block opens to the JSON that went over the
wire. What the services masked stays masked. Standard library only.

  python3 scripts/a2a_view.py [--port 8787] [--no-open] < lines
"""

from __future__ import annotations

import json
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a2a_log  # the shared reader, story and drawing

PAGE = (Path(__file__).resolve().parent / "a2a_view.html").read_bytes()
KEEP = 5000  # views kept for new tabs
PING = 15.0  # seconds between keep-alive comments


class Feed:
    """The views so far (a2a_log.Story), and a way to wait for the next ones."""

    def __init__(self) -> None:
        self.views: list[dict[str, Any]] = []
        self.first = 0  # the index of views[0] since the start
        self.ended = False
        self.changed = threading.Condition()

    def add(self, view: dict[str, Any] | None) -> None:
        with self.changed:
            if view is None:
                self.ended = True
            else:
                self.views.append(view)
                if len(self.views) > KEEP:
                    drop = len(self.views) - KEEP
                    del self.views[:drop]
                    self.first += drop
            self.changed.notify_all()

    def after(self, seen: int, wait: float) -> tuple[list[dict[str, Any]], int, bool]:
        """The views after the first `seen`, how many there are now, and whether the input ended."""
        with self.changed:
            if self.first + len(self.views) <= seen and not self.ended:
                self.changed.wait(wait)
            start = max(0, seen - self.first)
            return self.views[start:], self.first + len(self.views), self.ended


def pump(feed: Feed) -> None:
    story = a2a_log.Story()
    for entry in a2a_log.ordered():
        for view in story.read(entry):
            feed.add(view)
    feed.add(None)


def handler(feed: Feed, port: int) -> type[BaseHTTPRequestHandler]:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "a2a-view"

        def log_message(self, *args: Any) -> None:  # quiet terminal
            pass

        def do_GET(self) -> None:  # http.server's name
            if self.headers.get("Host") not in hosts:  # another site through DNS rebinding
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            url = urlsplit(self.path)
            if url.path == "/":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)
            elif url.path == "/events":
                try:
                    cols = int(parse_qs(url.query).get("cols", ["120"])[0])
                except ValueError:
                    cols = 120
                self.stream(min(240, max(40, cols)))
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def send(self, event: str, data: Any) -> None:
            text = json.dumps(data, ensure_ascii=False, default=str)
            self.wfile.write(f"event: {event}\ndata: {text}\n\n".encode())

        def stream(self, cols: int) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            diagram, seen, told_end = a2a_log.Diagram(cols), 0, False
            try:
                while True:
                    views, seen, ended = feed.after(seen, PING)
                    for view in views:
                        for lines, body in diagram.render(view):
                            self.send(
                                "block",
                                {
                                    "lines": [
                                        a2a_log.html_line(line, diagram.span + diagram.GAP)
                                        for line in lines
                                    ],
                                    "body": body,
                                    "chat": view["type"] in ("open", "close"),
                                },
                            )
                    if ended and not told_end:
                        self.send("end", {})
                        told_end = True
                    if not views:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return

    return Handler


def main() -> None:
    args = sys.argv[1:]
    port = int(args[args.index("--port") + 1]) if "--port" in args else 8787
    feed = Feed()
    server = None
    for candidate in range(port, port + 10):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler(feed, candidate))
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"ports {port}..{port + 9} are all in use (--port picks another)")
    server.daemon_threads = True
    threading.Thread(target=pump, args=(feed,), daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"A2A 통신 보기: {url}  (브라우저에서 열어요 · Ctrl-C로 끝)", flush=True)
    if "--no-open" not in args:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
