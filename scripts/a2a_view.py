"""The A2A wire log in a browser page that looks like a terminal (scripts/a2a_log.sh --html).

Reads the same `A2A-WIRE {json}` lines as scripts/a2a_log.py from stdin, in the same time order and
with the same summary (who to whom, the message id, the text that was sent, a DataPart's type and
fields), and serves them on 127.0.0.1 only: `/` is the page (a2a_view.html), `/events` a
server-sent event stream that starts with everything seen so far (a reload or a second tab misses
nothing). Each row opens to the JSON that went over the wire. What the services masked stays
masked; the page shows nothing the log does not hold. Standard library only.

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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import a2a_log  # the shared reader and summary

PAGE = (Path(__file__).resolve().parent / "a2a_view.html").read_bytes()
KEEP = 5000  # events kept for new tabs
PING = 15.0  # seconds between keep-alive comments


class Feed:
    """The events so far, and a way to wait for the next ones."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.first = 1  # the seq of events[0]
        self.changed = threading.Condition()

    def add(self, event: dict[str, Any]) -> None:
        with self.changed:
            event["seq"] = self.first + len(self.events)
            self.events.append(event)
            if len(self.events) > KEEP:
                drop = len(self.events) - KEEP
                del self.events[:drop]
                self.first += drop
            self.changed.notify_all()

    def after(self, seq: int, wait: float) -> list[dict[str, Any]]:
        with self.changed:
            if self.first + len(self.events) - 1 <= seq:
                self.changed.wait(wait)
            start = max(0, seq + 1 - self.first)
            return self.events[start:]


def pump(feed: Feed) -> None:
    story = a2a_log.Story()
    for entry in a2a_log.ordered():
        seen = story.read(entry)
        feed.add(
            {
                "event": "wire",
                "t": entry.get("t"),
                "clock": a2a_log.clock(entry.get("t")),
                "dir": entry.get("dir"),
                "from": entry.get("from"),
                "to": entry.get("to"),
                "src": entry.get("src"),
                "method": entry.get("method"),
                "status": entry.get("status"),
                "url": entry.get("url"),
                "body": entry.get("body"),
                **seen,
            }
        )
    feed.add({"event": "end"})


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
            path = self.path.split("?", 1)[0]
            if path == "/":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(PAGE)))
                self.end_headers()
                self.wfile.write(PAGE)
            elif path == "/events":
                self.stream()
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                seq = int(self.headers.get("Last-Event-ID") or 0)
            except ValueError:
                seq = 0
            meta = {"names": a2a_log.NAMES, "hold": a2a_log.HOLD}
            try:
                self.wfile.write(
                    f"event: meta\ndata: {json.dumps(meta, ensure_ascii=False)}\n\n".encode()
                )
                self.wfile.flush()
                while True:
                    events = feed.after(seq, PING)
                    if not events:
                        self.wfile.write(b": ping\n\n")
                    for event in events:
                        seq = event["seq"]
                        data = json.dumps(event, ensure_ascii=False, default=str)
                        self.wfile.write(
                            f"id: {seq}\nevent: {event['event']}\ndata: {data}\n\n".encode()
                        )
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
