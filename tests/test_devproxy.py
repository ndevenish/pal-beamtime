"""`pal serve --dev`: the frontend passed through from the Vite dev server."""

import threading

import httpx
import pytest
from conftest import FakeBackend
from fastapi.testclient import TestClient
from websockets.sync.server import serve
from websockets.typing import Subprotocol

from pal.web.app import create_app


def test_pages_come_from_vite(factory):
    seen: list[httpx.Request] = []

    def vite(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            text=f"vite {request.url.path}",
            headers={"content-type": "text/javascript", "etag": "W/abc"},
        )

    app = create_app(
        factory.path,
        backend=FakeBackend(),
        background=False,
        vite_url="http://127.0.0.1:5173",
        vite_transport=httpx.MockTransport(vite),
    )
    with TestClient(app) as client:
        r = client.get("/src/main.tsx?t=1", headers={"if-none-match": "W/old"})
        assert r.text == "vite /src/main.tsx" and r.headers["etag"] == "W/abc"
        assert r.headers["content-type"] == "text/javascript"
        assert seen[-1].url.query == b"t=1"
        assert seen[-1].headers["if-none-match"] == "W/old"
        # Valueless parameters pass through as they are: Vite reads `?url`
        # (an asset's URL), not `?url=`
        client.get("/node_modules/x/gemmi.wasm?import&url")
        assert seen[-1].url.query == b"import&url"
        # Sources under an api/ directory are Vite's, not a visit's API
        assert client.get("/src/api/client.ts").text == "vite /src/api/client.ts"
        assert client.get("/ue_nope_SFX/api/status").status_code == 404
        # pal's own routes aren't forwarded
        assert client.get("/api/status").status_code == 200
        assert client.get("/api/nope").status_code == 404
        assert all(not req.url.path.startswith("/api") for req in seen)
        # Dev pages carry no build id, so none is reported
        assert client.get("/api/version").json()["build"] is None


def test_vite_not_running(factory):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    app = create_app(
        factory.path,
        backend=FakeBackend(),
        background=False,
        vite_url="http://127.0.0.1:5173",
        vite_transport=httpx.MockTransport(down),
    )
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 502 and "npm run dev" in r.text


@pytest.fixture
def echo_server():
    """A stand-in for Vite's hot-reload socket: echoes, and reports the
    path and subprotocol it was reached with."""

    def handler(ws):
        ws.send(f"hello {ws.request.path} {ws.subprotocol}")
        for message in ws:
            ws.send(message)

    with serve(
        handler,
        "127.0.0.1",
        0,
        subprotocols=[Subprotocol("vite-hmr")],
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.socket.getsockname()[1]}"
        server.shutdown()


def test_hot_reload_socket_relayed(factory, echo_server):
    app = create_app(
        factory.path, backend=FakeBackend(), background=False, vite_url=echo_server
    )
    with TestClient(app) as client:
        with client.websocket_connect("/?token=xyz", subprotocols=["vite-hmr"]) as ws:
            assert ws.receive_text() == "hello /?token=xyz vite-hmr"
            ws.send_text("ping")
            assert ws.receive_text() == "ping"
            ws.send_bytes(b"\x01")
            assert ws.receive_bytes() == b"\x01"
