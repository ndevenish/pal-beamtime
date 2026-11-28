"""`pal serve --dev`: hand every frontend request to the Vite dev server.

pal stays the one address in development as in production: pages, the API and
Vite's hot-reload WebSocket all go through it, so the URL, the tunnel and the
bound interface don't change between the two.
"""

from __future__ import annotations

import asyncio
import logging
from html import escape

import httpx
from fastapi import Request, WebSocket
from fastapi.responses import HTMLResponse, Response
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.typing import Origin, Subprotocol

logger = logging.getLogger(__name__)

# Per-connection headers, and the ones httpx sets itself or has already undone
# (it decompresses bodies, so the encoding and length no longer apply)
SKIP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "content-encoding",
    "accept-encoding",
}

NOT_RUNNING = """<!doctype html><meta charset="utf-8"><title>pal</title>
<body style="font: 15px system-ui, sans-serif; max-width: 46em; margin: 3em auto">
<h1>The Vite dev server isn't running</h1>
<p><code>pal serve --dev</code> passes the web interface through from Vite at
<code>{url}</code>, which didn't answer ({error}). Start it with</p>
<pre>cd frontend &amp;&amp; npm run dev</pre>
<p>and reload this page. The <a href="/api/status">JSON API</a> works without it.</p>
"""


def _headers(items) -> dict[str, str]:
    return {k: v for k, v in items if k.lower() not in SKIP_HEADERS}


class ViteProxy:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.url = httpx.URL(url)
        self.client = httpx.AsyncClient(base_url=self.url, transport=transport)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def http(self, request: Request, path: str) -> Response:
        try:
            upstream = await self.client.request(
                request.method,
                # The query as sent: as `params` httpx rewrites `?url` (a
                # Vite asset import) to `?url=`, which Vite doesn't recognise
                httpx.URL("/" + path).copy_with(query=request.url.query.encode()),
                headers=_headers(request.headers.items()),
                content=await request.body(),
            )
        except httpx.TransportError as e:
            return HTMLResponse(
                NOT_RUNNING.format(url=escape(str(self.url)), error=escape(repr(e))),
                status_code=502,
            )
        return Response(
            upstream.content,
            status_code=upstream.status_code,
            headers=_headers(upstream.headers.items()),
        )

    async def websocket(self, ws: WebSocket, path: str) -> None:
        """Relay a WebSocket (Vite's hot-reload channel) both ways."""
        scheme = "wss" if self.url.scheme == "https" else "ws"
        target = self.url.copy_with(scheme=scheme, raw_path=b"/" + path.encode())
        query = ws.url.query
        uri = f"{target}?{query}" if query else str(target)
        protocols = [Subprotocol(p) for p in ws.scope.get("subprotocols", [])]
        try:
            # Pass the browser's Origin on, so Vite still insists on the token
            # its client puts in the query (which stops other sites connecting)
            origin = ws.headers.get("origin")
            async with connect(
                uri,
                subprotocols=protocols or None,
                origin=Origin(origin) if origin else None,
            ) as upstream:
                await ws.accept(subprotocol=upstream.subprotocol)

                async def down() -> None:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await ws.send_bytes(message)
                        else:
                            await ws.send_text(message)

                async def up() -> None:
                    while True:
                        message = await ws.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        if message.get("bytes") is not None:
                            await upstream.send(message["bytes"])
                        elif message.get("text") is not None:
                            await upstream.send(message["text"])

                tasks = [asyncio.create_task(down()), asyncio.create_task(up())]
                done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    error = task.exception()
                    if error and not isinstance(
                        error, ConnectionClosed | WebSocketDisconnect
                    ):
                        logger.warning("dev WebSocket relay failed: %r", error)
                code = upstream.close_code
            # 1005/1006 mean "no code"/"dropped" and can't be sent on
            await _close(ws, code if code and code not in (1005, 1006) else 1000)
        except (OSError, InvalidHandshake, TimeoutError) as e:
            logger.warning("can't reach Vite for a WebSocket at %s: %r", uri, e)
            await _close(ws, 1011)


async def _close(ws: WebSocket, code: int) -> None:
    try:
        await ws.close(code)
    except RuntimeError:
        pass  # already closed by the browser
