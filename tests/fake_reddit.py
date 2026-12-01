"""A real local HTTP server that plays Reddit: it records every request it gets and answers
from a script, so a test sees exactly what the app sends."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


class FakeReddit:
    """``script`` maps ``"METHOD /path"`` to a list of answers ``(status, headers, body)``,
    used in order; the last one repeats. ``requests`` is what arrived."""

    def __init__(self):
        self.script: dict[str, list[tuple[int, dict, object]]] = {}
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            """Answers every request from the script and records it."""

            def _answer(self):
                size = int(self.headers.get("content-length") or 0)
                path = self.path.split("?")[0]
                outer.requests.append(
                    {
                        "method": self.command,
                        "target": self.path,
                        "path": path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": self.rfile.read(size).decode(),
                    }
                )
                answers = outer.script.get(f"{self.command} {path}", [(200, {}, {})])
                seen = sum(
                    1
                    for r in outer.requests
                    if (r["method"], r["path"]) == (self.command, path)
                )
                status, headers, body = answers[min(seen, len(answers)) - 1]
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def on(self, call: str, *answers: tuple[int, dict, object]) -> None:
        """Script the answers to ``"METHOD /path"``."""
        self.script[call] = list(answers)

    def to(self, call: str) -> list[dict]:
        """The requests that arrived for ``"METHOD /path"``."""
        return [r for r in self.requests if f"{r['method']} {r['path']}" == call]

    def close(self):
        """Stop the server."""
        self.server.shutdown()
        self.server.server_close()
