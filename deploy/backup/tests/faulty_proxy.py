"""HTTP proxy in front of the local S3 mock that can fail, delay or drop requests on demand.

Used only by tests. It forwards every request unchanged apart from hop-by-hop headers, so rclone's
signed requests still reach the mock. Rules are matched on the HTTP method and the object path.
"""

from __future__ import annotations

import http.client
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade"}


class FaultyProxy(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, upstream_host: str, upstream_port: int):
        super().__init__(addr, _Handler)
        self.upstream = (upstream_host, upstream_port)
        self.lock = threading.Lock()
        self.seen: list[tuple[str, str]] = []  # (method, path) for every request received
        self.fail_rules: list[dict] = []  # {"method", "contains", "remaining", "status"}
        self.delay_rules: list[dict] = []  # {"method", "contains", "seconds"}

    def fail(self, method: str, contains: str, times: int, status: int = 503) -> None:
        with self.lock:
            self.fail_rules.append({"method": method, "contains": contains, "remaining": times, "status": status})

    def delay(self, method: str, contains: str, seconds: float) -> None:
        with self.lock:
            self.delay_rules.append({"method": method, "contains": contains, "seconds": seconds})

    def saw(self, method: str, contains: str) -> bool:
        with self.lock:
            return any(m == method and contains in p for m, p in self.seen)

    def _match_fail(self, method: str, path: str) -> int | None:
        with self.lock:
            for rule in self.fail_rules:
                if rule["method"] == method and rule["contains"] in path and rule["remaining"] > 0:
                    rule["remaining"] -= 1
                    return rule["status"]
        return None

    def _match_delay(self, method: str, path: str) -> float:
        with self.lock:
            for rule in self.delay_rules:
                if rule["method"] == method and rule["contains"] in path:
                    return rule["seconds"]
        return 0.0


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence test output
        return

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            out = bytearray()
            while True:
                size = int(self.rfile.readline().split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass  # trailers
                    return bytes(out)
                out += self.rfile.read(size)
                self.rfile.readline()  # CRLF after each chunk
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length else b""

    def _forward(self) -> None:
        proxy: FaultyProxy = self.server  # type: ignore[assignment]
        body = self._read_body()
        with proxy.lock:
            proxy.seen.append((self.command, self.path))
        delay = proxy._match_delay(self.command, self.path)
        if delay:
            time.sleep(delay)
        status = proxy._match_fail(self.command, self.path)
        if status is not None:
            payload = b"<Error><Code>InternalError</Code><Message>injected</Message></Error>"
            self.send_response(status)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            return
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        headers["Connection"] = "close"
        conn = http.client.HTTPConnection(*proxy.upstream, timeout=60)
        conn.request(self.command, self.path, body=body or None, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        self.send_response(resp.status)
        for key, value in resp.getheaders():
            if key.lower() in HOP:
                continue
            if self.command != "HEAD" and key.lower() == "content-length":
                continue  # HEAD keeps the object's real size; other methods get the length of what we send
            self.send_header(key, value)
        if self.command != "HEAD":
            self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        conn.close()

    do_GET = _forward
    do_PUT = _forward
    do_HEAD = _forward
    do_POST = _forward
    do_DELETE = _forward
