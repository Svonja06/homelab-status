import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from homelab_status.sources import HostSources


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        payload = json.loads(raw)
        assert "Authorization" not in payload
        assert self.headers["Authorization"] == "Bearer example-token"
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def test_host_sources_http_round_trip():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        sources = HostSources()
        health = sources.http_request(f"http://127.0.0.1:{port}/health", 2)
        assert health.status == 200
        assert health.body == b"ok"
        posted = sources.http_request(
            f"http://127.0.0.1:{port}/",
            2,
            method="POST",
            data=b'{"topic":"homelab-status-example","message":"ok"}',
            headers={"Authorization": "Bearer example-token", "Content-Type": "application/json"},
            follow_redirects=False,
        )
        assert posted.status == 200
    finally:
        server.shutdown()
        server.server_close()
