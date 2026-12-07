"""Bound the local SASH HTTP interface without changing upstream source."""

from __future__ import annotations

import json
import os
import runpy
from urllib.parse import urlsplit


MAX_REQUEST_BYTES = 32 * 1024 * 1024
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _published_port() -> int:
    value = int(os.environ.get("LUMINE_PUBLISHED_PORT", "8000"))
    if not 1 <= value <= 65535:
        raise ValueError("LUMINE_PUBLISHED_PORT must be a TCP port")
    return value


def _host_allowed(headers: list[tuple[bytes, bytes]], path: str, method: str, port: int) -> bool:
    hosts = [value for key, value in headers if key.lower() == b"host"]
    if len(hosts) != 1:
        return False
    try:
        host = hosts[0].decode("ascii")
        parsed = urlsplit("//" + host)
        hostname, host_port = parsed.hostname, parsed.port
    except (UnicodeDecodeError, ValueError):
        return False
    if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        return False
    canonical = f"[{hostname}]:{host_port}" if hostname == "::1" else f"{hostname}:{host_port}"
    if host.lower() != canonical:
        return False
    if hostname in LOCAL_HOSTS and host_port in {8000, port}:
        return True
    return hostname == "server" and host_port == 8000 and method == "GET" and path == "/health"


async def _reject(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}, separators=(",", ":")).encode("utf-8")
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        (b"cache-control", b"no-store"),
    ]})
    await send({"type": "http.response.body", "body": body})


class GuardedApp:
    def __init__(self, app, *, published_port: int | None = None,
                 max_request_bytes: int = MAX_REQUEST_BYTES):
        self.app = app
        self.published_port = _published_port() if published_port is None else published_port
        self.max_request_bytes = max_request_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope["method"].upper()
        path = scope["path"]
        headers = scope.get("headers", [])
        if not _host_allowed(headers, path, method, self.published_port):
            await _reject(send, 400, "Unrecognized local Host")
            return

        if method in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return

        if any(key.lower() == b"origin" or key.lower().startswith(b"sec-fetch-")
               for key, _ in headers):
            await _reject(send, 403, "Browser-originated writes are unavailable")
            return

        try:
            media_types = [value.decode("ascii").split(";", 1)[0].strip().lower()
                           for key, value in headers if key.lower() == b"content-type"]
        except UnicodeDecodeError:
            await _reject(send, 415, "Unsupported Content-Type")
            return
        if path == "/v1/chat/completions" and media_types != ["application/json"]:
            await _reject(send, 415, "Chat requests require application/json")
            return
        if path == "/reset" and media_types not in ([], ["application/json"]):
            await _reject(send, 415, "Reset requests require application/json or no body")
            return

        lengths = [value for key, value in headers if key.lower() == b"content-length"]
        if len(lengths) > 1 or (lengths and not lengths[0].isdigit()):
            await _reject(send, 400, "Invalid Content-Length")
            return
        if lengths and (len(lengths[0]) > 10 or int(lengths[0]) > self.max_request_bytes):
            await _reject(send, 413, "Request body is too large")
            return

        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_request_bytes:
                await _reject(send, 413, "Request body is too large")
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break

        if path == "/reset" and size and media_types != ["application/json"]:
            await _reject(send, 415, "Reset requests with a body require application/json")
            return
        body = b"".join(chunks)
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


def main() -> None:
    import uvicorn

    native_run = uvicorn.run

    def guarded_run(app, *args, **kwargs):
        return native_run(GuardedApp(app), *args, **kwargs)

    uvicorn.run = guarded_run
    # Match ``python -m sash.server``: SASH looks up sys.modules[__name__]
    # while installing its optional vision cache.
    runpy.run_module("sash.server", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
