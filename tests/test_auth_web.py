"""Logging in over HTTP: the password and users modes, sessions, per-visit
access, tokens and trusted networks."""

import re
import time

import pytest
import yaml
from conftest import ConfigFactory, FakeBackend
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Route

from pal.auth import (
    SESSION_COOKIE,
    Token,
    User,
    hash_password,
    new_token,
    token_hash,
    write_private,
    write_tokens,
    write_users,
)
from pal.visits import load_visits
from pal.web.app import create_app

PASSWORD = "correct horse"
JSON = {"content-type": "application/json"}


def visit_factory(tmp_path, name: str) -> ConfigFactory:
    root = tmp_path / name
    root.mkdir()
    f = ConfigFactory(root)
    f.write(visit={**f.data["visit"], "name": name})
    f.add_run(1)
    return f


@pytest.fixture
def server(tmp_path):
    """Write a two-visit server file with `auth`; returns a function making
    the app."""
    a = visit_factory(tmp_path, "ue_a_SFX")
    b = visit_factory(tmp_path, "ue_b_SFX")

    def make(auth: dict, a_lists: dict | None = None, **extra):
        first = {"config": str(a.path), **a_lists} if a_lists else str(a.path)
        path = tmp_path / "visits.yaml"
        path.write_text(
            yaml.safe_dump({"visits": [first, str(b.path)], "auth": auth, **extra})
        )
        spec = load_visits(path)
        return create_app(
            spec, backend=FakeBackend(), background=False, visits_path=path
        )

    return make


def users_file(tmp_path, **users):
    write_users(
        tmp_path / "auth" / "users.yaml",
        {
            name: User(hash=hash_password(PASSWORD), name=name.title(), groups=groups)
            for name, groups in users.items()
        },
    )


def log_in(client, username=None, password=PASSWORD, next="/"):
    data = {"password": password, "next": next}
    if username:
        data["username"] = username
    return client.post("/auth/login", data=data, follow_redirects=False)


# The password mode


@pytest.fixture
def password_app(server, tmp_path):
    write_private(tmp_path / "auth" / "password", hash_password(PASSWORD))
    return server({"mode": "password"})


def test_login_page_and_logo_need_no_login(password_app):
    with TestClient(password_app) as client:
        page = client.get("/auth/login")
        assert page.status_code == 200
        assert 'src="/auth/static/marv.webp"' in page.text
        assert 'alt="PAL Marv"' in page.text
        assert 'name="password"' in page.text and 'name="username"' not in page.text
        logo = client.get("/auth/static/marv.webp")
        assert logo.status_code == 200 and logo.content[8:12] == b"WEBP"
        assert len(logo.content) < 100_000
        assert client.get("/auth/static/../auth.py").status_code == 404
        assert client.get("/api/version").status_code == 200


def test_unauthenticated_requests_are_refused(password_app):
    with TestClient(password_app) as client:
        for path in ("/api/status", "/ue_a_SFX/api/runs", "/api/visits", "/api/me"):
            response = client.get(path)
            assert response.status_code == 401, path
        page = client.get("/ue_a_SFX/runs?x=1", follow_redirects=False)
        assert page.status_code == 303
        assert page.headers["location"] == "/auth/login?next=%2Fue_a_SFX%2Fruns%3Fx%3D1"
        assert client.get("/", follow_redirects=False).status_code == 303


def test_password_login_and_logout(password_app):
    with TestClient(password_app) as client:
        wrong = log_in(client, password="nope")
        assert wrong.status_code == 401 and "Wrong password" in wrong.text
        response = log_in(client, next="/ue_b_SFX/runs")
        assert response.status_code == 303
        assert response.headers["location"] == "/ue_b_SFX/runs"
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert "Secure" not in cookie
        assert client.get("/api/status").status_code == 200
        me = client.get("/api/me").json()
        assert me["mode"] == "password" and me["username"] is None
        assert me["logout"] == "/auth/logout"
        assert {v["name"]: v["can_edit"] for v in me["visits"]} == {
            "ue_a_SFX": True,
            "ue_b_SFX": True,
        }
        # Logged in, the login page goes on to `next`
        again = client.get("/auth/login?next=/jobs", follow_redirects=False)
        assert again.headers["location"] == "/jobs"

        out = client.post("/auth/logout", follow_redirects=False)
        assert out.headers["location"] == "/auth/login"
        assert client.get("/api/status").status_code == 401


def test_next_must_be_on_this_site(password_app):
    with TestClient(password_app) as client:
        for bad in ("https://evil.example", "//evil.example/x", "/\\evil.example"):
            response = log_in(client, next=bad)
            assert response.headers["location"] == "/", bad
            client.cookies.clear()
        page = client.get("/auth/login", params={"next": "//evil.example"})
        assert 'value="/"' in page.text


def test_password_mode_records_the_typed_name(password_app):
    with TestClient(password_app) as client:
        log_in(client)
        for name in ("ann", "bob"):
            response = client.post(
                "/api/annotate",
                json={"runs": "1", "chip": name, "who": name},
            )
            assert response.status_code == 200, response.text
        engine = password_app.state.engine
        log = engine.db.annotation_log(1)
        # Newest first
        assert [e["who"] for e in log][:2] == ["bob", "ann"]


def test_changing_the_password_ends_sessions(password_app, tmp_path):
    with TestClient(password_app) as client:
        log_in(client)
        assert client.get("/api/status").status_code == 200
        time.sleep(0.01)
        write_private(tmp_path / "auth" / "password", hash_password("another one"))
        assert client.get("/api/status").status_code == 401


def test_session_cookie_is_checked(password_app):
    with TestClient(password_app) as client:
        log_in(client)
        value = client.cookies[SESSION_COOKIE]
        body, mac = value.split(".")
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, f"{body}x.{mac}")
        assert client.get("/api/status").status_code == 401


def test_session_expires(server, tmp_path):
    write_private(tmp_path / "auth" / "password", hash_password(PASSWORD))
    app = server({"mode": "password", "session_hours": 0.0000001})
    with TestClient(app) as client:
        log_in(client)
        time.sleep(0.01)
        assert client.get("/api/status").status_code == 401


def test_changes_need_json_or_the_header(password_app):
    with TestClient(password_app) as client:
        log_in(client)
        form = client.post("/api/config/watch", data={"watch": "false"})
        assert form.status_code == 403
        bare = client.post("/api/jobs/1/retry")
        assert bare.status_code == 403
        marked = client.post("/api/jobs/1/retry", headers={"x-pal-request": "1"})
        assert marked.status_code != 403


def test_failed_logins_are_rate_limited(password_app):
    with TestClient(password_app) as client:
        for _ in range(10):
            assert log_in(client, password="nope").status_code == 401
        assert log_in(client).status_code == 429


def test_view_only_password(server, tmp_path):
    write_private(tmp_path / "auth" / "password", hash_password(PASSWORD))
    app = server({"mode": "password"}, default_access="view")
    with TestClient(app) as client:
        log_in(client)
        assert client.get("/api/runs").status_code == 200
        response = client.post("/api/annotate", json={"runs": "1", "chip": "x"})
        assert response.status_code == 403
        assert client.get("/api/me").json()["admin"] is False


# The users mode


@pytest.fixture
def users_app(server, tmp_path):
    users_file(tmp_path, root=[], ann=[], bob=["sfx"], cat=[])
    return server(
        {"mode": "users", "admins": ["root"]},
        a_lists={"viewers": ["@sfx"], "editors": ["ann"]},
    )


def test_users_login(users_app):
    with TestClient(users_app) as client:
        page = client.get("/auth/login")
        assert 'name="username"' in page.text
        wrong = log_in(client, "ann", "nope")
        assert wrong.status_code == 401
        # The username is kept
        assert (
            'value="ann"' in wrong.text and "Wrong username or password" in wrong.text
        )
        assert log_in(client, "nobody").status_code == 401
        assert log_in(client, "ann").status_code == 303
        me = client.get("/api/me").json()
        assert me["username"] == "ann" and me["name"] == "Ann"
        assert me["admin"] is False


def test_users_mode_records_the_username(users_app):
    with TestClient(users_app) as client:
        log_in(client, "ann")
        response = client.post(
            "/ue_a_SFX/api/annotate",
            json={"runs": "1", "chip": "c1", "who": "someone else"},
        )
        assert response.status_code == 200, response.text
        engine = users_app.state.visits.engines["ue_a_SFX"]
        assert engine.db.annotation_log(1)[-1]["who"] == "ann"
        # Favorites follow the login, not the name given
        client.put(
            "/ue_a_SFX/api/datasets/favorites",
            json={"who": "x", "changes": {"all": True}},
        )
        names = client.get("/ue_a_SFX/api/datasets/favorites").json()["names"]
        assert names == engine.db.dataset_favorites("ann")


def test_per_visit_access(users_app):
    def visits(client):
        return [v["name"] for v in client.get("/api/visits").json()["visits"]]

    with TestClient(users_app) as client:
        log_in(client, "root")
        assert visits(client) == ["ue_a_SFX", "ue_b_SFX"]
        assert client.get("/api/me").json()["admin"] is True
        assert (
            client.post("/ue_b_SFX/api/config/watch", json={"watch": True}).status_code
            == 200
        )

    with TestClient(users_app) as client:
        log_in(client, "ann")
        # An editor of a only; b has no lists and there's no default_access
        assert visits(client) == ["ue_a_SFX"]
        assert client.get("/ue_b_SFX/api/status").status_code == 404
        assert client.get("/ue_b_SFX/runs").status_code == 404
        assert client.get("/ue_a_SFX/api/status").status_code == 200
        # The unprefixed API is the default visit's (a)
        assert client.get("/api/status").json()["visit"] == "ue_a_SFX"
        assert (
            client.post("/ue_a_SFX/api/config/watch", json={"watch": True}).status_code
            == 200
        )
        assert client.get("/api/visits").json()["unavailable"] == []

    with TestClient(users_app) as client:
        log_in(client, "bob")  # a viewer of a, through @sfx
        assert visits(client) == ["ue_a_SFX"]
        assert client.get("/ue_a_SFX/api/runs").status_code == 200
        response = client.post("/ue_a_SFX/api/config/watch", json={"watch": True})
        assert response.status_code == 403
        assert "view" in response.json()["detail"]
        me = client.get("/api/me").json()
        assert me["visits"] == [
            {"name": "ue_a_SFX", "can_view": True, "can_edit": False}
        ]

    with TestClient(users_app) as client:
        log_in(client, "cat")  # on no list
        assert visits(client) == []
        assert client.get("/api/status").status_code == 404


def test_default_access(server, tmp_path):
    users_file(tmp_path, cat=[])
    app = server({"mode": "users"}, a_lists={"editors": ["x"]}, default_access="view")
    with TestClient(app) as client:
        log_in(client, "cat")
        # b has no lists: default_access; a has lists without cat
        assert [v["name"] for v in client.get("/api/visits").json()["visits"]] == [
            "ue_b_SFX"
        ]


def test_removing_a_user_ends_their_sessions(users_app, tmp_path):
    with TestClient(users_app) as client:
        log_in(client, "ann")
        assert client.get("/api/status").status_code == 200
        time.sleep(0.01)
        users_file(tmp_path, root=[])
        assert client.get("/api/status").status_code == 401


# Every route is protected


SAMPLE = {"path": "x/y", "run": "1", "frame": "1", "job_id": "1", "id": "1"}
PUBLIC = {
    "/auth/login",
    "/auth/static/{name}",
    "/auth/oidc/start",
    "/auth/callback",
    "/auth/logout",
    "/api/version",
}


def _concrete(path: str) -> str:
    return re.sub(
        r"{(\w+)(:\w+)?}",
        lambda m: SAMPLE.get(m[1], "1" if "id" in m[1] else "x"),
        path,
    )


def walk(routes, prefix=""):
    """(path, methods) of every route, through included routers."""
    for route in routes:
        if hasattr(route, "original_router"):
            yield from walk(
                route.original_router.routes, prefix + route.include_context.prefix
            )
        elif isinstance(route, (APIRoute, Route)):
            yield prefix + route.path, route.methods or set()


def test_route_walk(users_app):
    """Every route needs at least view, every change edit, but the few that
    anyone may use. Checked through the middleware's own decision, and by
    asking: so a route added later can't slip through."""
    manager = users_app.state.auth
    routes = list(walk(users_app.routes))
    assert len(routes) > 200
    checked = 0
    with TestClient(users_app) as anonymous, TestClient(users_app) as viewer:
        log_in(viewer, "bob")
        for route, methods in routes:
            path = _concrete(route)
            for method in methods:
                need = manager.need(path, method)
                if route in PUBLIC:
                    assert need.kind == "public", route
                    continue
                assert need.kind != "public", (method, route)
                if need.kind == "visit":
                    expected = "view" if method in ("GET", "HEAD") else "edit"
                    assert need.role == expected, (method, route)
                response = anonymous.request(method, path, follow_redirects=False)
                assert response.status_code in (401, 303), (method, route)
                if method not in ("GET", "HEAD") and need.kind == "visit":
                    response = viewer.request(
                        method, path, json={}, follow_redirects=False
                    )
                    # bob views only a (also the unprefixed routes): 403
                    # there, 404 on b
                    assert response.status_code in (403, 404), (method, route)
                    assert (response.status_code == 403) == (
                        need.visit == "ue_a_SFX"
                    ), (method, route)
                checked += 1
    assert checked > 100


# Tokens and trusted networks


def make_token(tmp_path, name, visits=None, role="view"):
    token = new_token()
    path = tmp_path / "auth" / "tokens.yaml"
    from pal.auth import read_tokens

    tokens = read_tokens(path) if path.exists() else {}
    tokens[name] = Token(sha256=token_hash(token), visits=visits, role=role)
    write_tokens(path, tokens)
    return {"authorization": f"Bearer {token}"}


def test_tokens(users_app, tmp_path):
    live = make_token(tmp_path, "live", visits=["ue_a_SFX"], role="edit")
    viewer = make_token(tmp_path, "look", role="view")
    with TestClient(users_app) as client:
        assert client.get("/api/status", headers=live).status_code == 200
        assert client.get("/ue_b_SFX/api/status", headers=live).status_code == 404
        response = client.post(
            "/api/annotate",
            json={"runs": "1", "chip": "t", "who": "x"},
            headers=live,
        )
        assert response.status_code == 200
        engine = users_app.state.engine
        assert engine.db.annotation_log(1)[-1]["who"] == "token:live"

        assert client.get("/ue_b_SFX/api/status", headers=viewer).status_code == 200
        response = client.post(
            "/api/annotate", json={"runs": "1", "chip": "t"}, headers=viewer
        )
        assert response.status_code == 403

        time.sleep(0.01)
        write_tokens(tmp_path / "auth" / "tokens.yaml", {})
        assert client.get("/api/status", headers=live).status_code == 401
        bad = {"authorization": "Bearer nonsense"}
        assert client.get("/api/status", headers=bad).status_code == 401


def test_trusted_networks(server, tmp_path):
    users_file(tmp_path, ann=[])
    app = server({"mode": "users", "trusted_networks": ["10.1.2.0/24"]})
    with TestClient(app, client=("10.1.2.3", 5000)) as client:
        assert client.get("/api/status").status_code == 200
        # As without a login: who is the name given
        client.post("/api/annotate", json={"runs": "1", "chip": "c", "who": "eve"})
        assert app.state.engine.db.annotation_log(1)[-1]["who"] == "eve"
    with TestClient(app, client=("10.9.9.9", 5000)) as client:
        assert client.get("/api/status").status_code == 401
    # X-Forwarded-For isn't believed without behind_proxy
    forwarded = {"x-forwarded-for": "10.1.2.3"}
    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        assert client.get("/api/status", headers=forwarded).status_code == 401


def test_behind_proxy(server, tmp_path):
    users_file(tmp_path, ann=[])
    app = server(
        {"mode": "users", "trusted_networks": ["10.1.2.0/24"], "behind_proxy": True}
    )
    forwarded = {"x-forwarded-for": "1.2.3.4, 10.1.2.3"}
    with TestClient(app, client=("127.0.0.1", 5000)) as client:
        assert client.get("/api/status", headers=forwarded).status_code == 200
        spoofed = {"x-forwarded-for": "10.1.2.3, 1.2.3.4"}
        assert client.get("/api/status", headers=spoofed).status_code == 401
    # Only from the proxy (loopback) is the header believed
    with TestClient(app, client=("10.9.9.9", 5000)) as client:
        assert client.get("/api/status", headers=forwarded).status_code == 401


def test_none_mode_is_unchanged(server):
    app = server({"mode": "none"})
    with TestClient(app) as client:
        assert client.get("/api/status").status_code == 200
        me = client.get("/api/me").json()
        assert me["mode"] == "none" and me["username"] is None and me["logout"] is None
        assert len(me["visits"]) == 2
        assert client.get("/auth/login", follow_redirects=False).status_code == 303
