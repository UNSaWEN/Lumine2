"""Small fake-request checks for the deployment-only SASH guard."""

import asyncio
from pathlib import Path
import tempfile
import unittest

from guard.guarded_server import GuardedApp
from guard.make_start import make_start


class GuardTests(unittest.TestCase):
    def request(self, *, method="POST", path="/v1/chat/completions", host="127.0.0.1:8012",
                headers=(), chunks=(b"{}",), limit=8):
        seen = {}

        async def app(scope, receive, send):
            seen["scope"] = scope
            if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
                seen["body"] = (await receive())["body"]
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        incoming = [{"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
                    for i, chunk in enumerate(chunks)]
        sent = []

        async def receive():
            return incoming.pop(0)

        async def send(message):
            sent.append(message)

        raw_headers = [(b"host", host.encode()), *[(k.lower().encode(), v.encode()) for k, v in headers]]
        if method == "POST" and path == "/v1/chat/completions" and not any(
                key == b"content-type" for key, _ in raw_headers):
            raw_headers.append((b"content-type", b"application/json"))
        scope = {"type": "http", "method": method, "path": path, "headers": raw_headers}
        asyncio.run(GuardedApp(app, published_port=8012, max_request_bytes=limit)(scope, receive, send))
        return sent[0]["status"], seen, sent

    def test_native_chat_accepts_custom_host_port_and_replays_chunks(self):
        status, seen, _ = self.request(chunks=(b"{", b"}"))
        self.assertEqual(status, 200)
        self.assertEqual(seen["body"], b"{}")

    def test_panel_health_accepts_only_internal_server_host(self):
        self.assertEqual(self.request(method="GET", path="/health", host="server:8000")[0], 200)
        self.assertEqual(self.request(method="POST", path="/reset", host="server:8000", chunks=(b"",))[0], 400)

    def test_rejects_nonlocal_host_and_browser_writes(self):
        self.assertEqual(self.request(host="example.test:8012")[0], 400)
        self.assertEqual(self.request(host="127.0.0.1:08012")[0], 400)
        self.assertEqual(self.request(headers=(("Origin", "http://127.0.0.1:8012"),))[0], 403)
        self.assertEqual(self.request(headers=(("Sec-Fetch-Site", "same-origin"),))[0], 403)
        self.assertEqual(self.request(method="PUT", path="/future", headers=(("Origin", "null"),))[0], 403)

    def test_requires_json_chat_and_allows_bodyless_native_reset(self):
        self.assertEqual(self.request(headers=(("Content-Type", "text/plain"),))[0], 415)
        self.assertEqual(self.request(path="/reset", headers=(("Content-Length", "0"),),
                                      chunks=(b"",))[0], 200)
        self.assertEqual(self.request(path="/reset", headers=(("Content-Type", "text/plain"),),
                                      chunks=(b"{}",))[0], 415)

    def test_rejects_declared_and_streamed_oversize(self):
        self.assertEqual(self.request(headers=(("Content-Length", "9"),))[0], 413)
        self.assertEqual(self.request(headers=(("Content-Length", "9" * 10000),))[0], 413)
        self.assertEqual(self.request(chunks=(b"12345", b"6789"))[0], 413)

    def test_upstream_launcher_must_match_once(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "start.sh"
            target = Path(directory) / "guarded_start.sh"
            source.write_text('exec "$PYTHON_BIN" -m sash.server --host "${SERVER_HOST:-0.0.0.0}"\n')
            make_start(source, target)
            self.assertIn("/opt/lumine2/guard/guarded_server.py --host", target.read_text())
            source.write_text("exec python -m something_else\n")
            with self.assertRaises(SystemExit):
                make_start(source, target)


if __name__ == "__main__":
    unittest.main()
