"""Single sign-on against a fake identity provider: discovery, the code flow
with PKCE, the ID token's checks, the username claim and logout."""

import base64
import hashlib
import json
import time
import urllib.parse

import httpx
import pytest
import yaml
from conftest import FakeBackend
from fastapi.testclient import TestClient
from test_auth_web import visit_factory

from pal.auth import ID_TOKEN_COOKIE, SESSION_COOKIE
from pal.visits import load_visits
from pal.web.app import create_app

ISSUER = "https://idp.example/realms/pal"
SECRET = "client-secret"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def jwt(claims: dict) -> str:
    header = b64(json.dumps({"alg": "RS256"}).encode())
    return f"{header}.{b64(json.dumps(claims).encode())}.c2ln"


class FakeIdP:
    """Discovery, token and userinfo endpoints. `claims` go into the next ID
    token (as well as iss/aud/exp/nonce unless overridden); `userinfo` is
    what the userinfo endpoint says."""

    def __init__(self):
        self.claims: dict = {}
        self.userinfo: dict = {}
        self.codes: dict[str, dict] = {}
        self.up = True
        self.requests: list[httpx.Request] = []
        # Changes to the discovery document, and the raw token response
        self.metadata: dict = {}
        self.token_response: httpx.Response | None = None

    def authorize(self, url: str) -> str:
        """What the IdP does after the user logs in: a code for the callback."""
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        params = {k: v[0] for k, v in query.items()}
        code = f"code{len(self.codes)}"
        self.codes[code] = params
        return f"/auth/callback?code={code}&state={params['state']}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.up:
            raise httpx.ConnectError("down")
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
                    "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
                    "userinfo_endpoint": f"{ISSUER}/protocol/openid-connect/userinfo",
                    "end_session_endpoint": f"{ISSUER}/protocol/openid-connect/logout",
                    "code_challenge_methods_supported": ["plain", "S256"],
                    **self.metadata,
                },
            )
        if path.endswith("/token"):
            form = urllib.parse.parse_qs(request.content.decode())
            code = form["code"][0]
            params = self.codes.pop(code, None)
            if params is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            # PKCE: the verifier must match the challenge sent to authorize
            verifier = form["code_verifier"][0]
            challenge = b64(hashlib.sha256(verifier.encode()).digest())
            assert challenge == params["code_challenge"]
            assert params["code_challenge_method"] == "S256"
            if "client_secret" in form:
                assert form["client_secret"] == [SECRET]
                assert form["client_id"] == ["pal"]
                assert "authorization" not in request.headers
            else:
                assert (
                    request.headers["authorization"]
                    == "Basic " + base64.b64encode(f"pal:{SECRET}".encode()).decode()
                )
                # Authenticated, so not named in the body as well
                assert "client_id" not in form
            if self.token_response is not None:
                return self.token_response
            claims = {
                "iss": ISSUER,
                "aud": "pal",
                "sub": "sub-1",
                "exp": time.time() + 300,
                "nonce": params["nonce"],
                **self.claims,
            }
            return httpx.Response(
                200, json={"id_token": jwt(claims), "access_token": "access"}
            )
        if path.endswith("/userinfo"):
            assert request.headers["authorization"] == "Bearer access"
            return httpx.Response(200, json={"sub": "sub-1", **self.userinfo})
        return httpx.Response(404)


@pytest.fixture
def idp():
    return FakeIdP()


@pytest.fixture
def oidc_app(tmp_path, idp):
    a = visit_factory(tmp_path, "ue_a_SFX")
    b = visit_factory(tmp_path, "ue_b_SFX")
    (tmp_path / "oidc-secret").write_text(SECRET + "\n")

    def make(allow="listed", **oidc):
        path = tmp_path / "visits.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "visits": [
                        {
                            "config": str(a.path),
                            "viewers": ["@sfx-team"],
                            "editors": ["abc12345"],
                        },
                        str(b.path),
                    ],
                    "auth": {
                        "mode": "oidc",
                        "admins": ["root0001"],
                        "public_url": "https://pal.example",
                        "oidc": {
                            "issuer": ISSUER + "/",
                            "client_id": "pal",
                            "display_name": "PAL SSO",
                            "client_secret_file": "oidc-secret",
                            "allow": allow,
                            **oidc,
                        },
                    },
                }
            )
        )
        return create_app(
            load_visits(path),
            backend=FakeBackend(),
            background=False,
            visits_path=path,
            oidc_transport=httpx.MockTransport(idp.handler),
        )

    return make


def https_client(app) -> TestClient:
    # Cookies are Secure (public_url is https)
    return TestClient(app, base_url="https://pal.example")


def log_in(client: TestClient, idp: FakeIdP, next="/ue_a_SFX/runs"):
    start = client.get(
        "/auth/oidc/start", params={"next": next}, follow_redirects=False
    )
    assert start.status_code == 303, start.text
    location = start.headers["location"]
    assert location.startswith(f"{ISSUER}/protocol/openid-connect/auth?")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
    assert query["redirect_uri"] == ["https://pal.example/auth/callback"]
    assert query["scope"] == ["openid profile email"]
    assert query["client_id"] == ["pal"]
    return client.get(idp.authorize(location), follow_redirects=False)


def test_login_page_has_the_button(oidc_app):
    with https_client(oidc_app()) as client:
        page = client.get("/auth/login", params={"next": "/ue_a_SFX/jobs"})
        assert "Log in with PAL SSO" in page.text
        assert "/auth/oidc/start?next=%2Fue_a_SFX%2Fjobs" in page.text
        assert 'name="password"' not in page.text
        # Pages go to the login page, never straight to the IdP
        response = client.get("/ue_a_SFX/runs", follow_redirects=False)
        assert response.headers["location"].startswith("/auth/login")


def test_oidc_login(oidc_app, idp):
    idp.claims = {"fedid": "abc12345", "name": "Ann Example", "groups": ["/x"]}
    app = oidc_app()
    with https_client(app) as client:
        response = log_in(client, idp)
        assert response.status_code == 303, response.text
        assert response.headers["location"] == "/ue_a_SFX/runs"
        cookies = response.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(SESSION_COOKIE))
        assert "Secure" in session and "HttpOnly" in session
        id_cookie = next(c for c in cookies if c.startswith(ID_TOKEN_COOKIE))
        assert "Path=/auth/logout" in id_cookie
        me = client.get("/api/me").json()
        assert me["username"] == "abc12345" and me["name"] == "Ann Example"
        assert me["visits"] == [
            {"name": "ue_a_SFX", "can_view": True, "can_edit": True}
        ]
        response = client.post(
            "/ue_a_SFX/api/annotate",
            json={"runs": "1", "chip": "c1", "who": "someone else"},
        )
        assert response.status_code == 200
        engine = app.state.visits.engines["ue_a_SFX"]
        assert engine.db.annotation_log(1)[0]["who"] == "abc12345"

        out = client.post("/auth/logout", follow_redirects=False)
        location = out.headers["location"]
        assert location.startswith(f"{ISSUER}/protocol/openid-connect/logout?")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        assert query["client_id"] == ["pal"]
        assert query["post_logout_redirect_uri"] == ["https://pal.example/"]
        assert query["id_token_hint"][0].count(".") == 2
        assert client.get("/api/me").status_code == 401


def test_groups_and_userinfo(oidc_app, idp):
    # No fedid in the ID token: it comes from the userinfo endpoint
    idp.claims = {"groups": ["/sfx-team"]}
    idp.userinfo = {"fedid": "xyz98765"}
    with https_client(oidc_app()) as client:
        assert log_in(client, idp).status_code == 303
        me = client.get("/api/me").json()
        assert me["username"] == "xyz98765"
        assert me["visits"] == [
            {"name": "ue_a_SFX", "can_view": True, "can_edit": False}
        ]


@pytest.mark.parametrize(
    "claims, message",
    [
        ({"fedid": "abc12345", "nonce": "wrong"}, "doesn't match this login"),
        ({"fedid": "abc12345", "aud": "other"}, "another client"),
        ({"fedid": "abc12345", "aud": ["pal", "x"], "azp": "x"}, "another client"),
        ({"fedid": "abc12345", "exp": time.time() - 120}, "expired"),
        ({"fedid": "abc12345", "exp": "soon"}, "unreadable ID token"),
        ({"fedid": "abc12345", "sub": None}, "unreadable ID token"),
        ({"fedid": "abc12345", "azp": "x"}, "another client"),
        ({"fedid": "abc12345", "iss": "https://evil.example"}, "another issuer"),
        ({"preferred_username": "abc12345"}, "no 'fedid' claim"),
        ({"fedid": "stranger1"}, "isn't allowed"),
    ],
)
def test_refused_logins(oidc_app, idp, claims, message):
    idp.claims = claims
    with https_client(oidc_app()) as client:
        response = log_in(client, idp)
        # Back on the login page with the reason, not a redirect loop
        assert response.status_code == 403
        assert message in response.text
        assert "Log in with PAL SSO" in response.text
        assert SESSION_COOKIE not in response.headers.get("set-cookie", "")
        assert client.get("/api/me").status_code == 401


def test_allow_any_with_a_group(oidc_app, idp):
    app = oidc_app(allow="any", require_group="staff")
    with https_client(app) as client:
        idp.claims = {"fedid": "stranger1", "groups": []}
        assert log_in(client, idp).status_code == 403
        idp.claims = {"fedid": "stranger1", "groups": ["staff"]}
        assert log_in(client, idp).status_code == 303
        # Logged in, but on no visit's lists
        assert client.get("/api/me").json()["visits"] == []


def test_state_is_checked(oidc_app, idp):
    idp.claims = {"fedid": "abc12345"}
    with https_client(oidc_app()) as client:
        start = client.get("/auth/oidc/start", follow_redirects=False)
        callback = idp.authorize(start.headers["location"])
        forged = callback.split("&state=")[0] + "&state=forged"
        response = client.get(forged, follow_redirects=False)
        assert response.status_code == 400 and "doesn't match" in response.text
    # A callback with no login started here (no state cookie)
    with https_client(oidc_app()) as client:
        response = client.get("/auth/callback?code=x&state=y", follow_redirects=False)
        assert response.status_code == 400 and "try again" in response.text
        # An error for no login started here: its description isn't shown
        response = client.get(
            "/auth/callback?error=access_denied&error_description=Call+555",
            follow_redirects=False,
        )
        assert response.status_code == 403 and "access_denied" in response.text
        assert "Call 555" not in response.text
    # An error answering a login started here is shown in full
    with https_client(oidc_app()) as client:
        start = client.get("/auth/oidc/start", follow_redirects=False)
        query = urllib.parse.parse_qs(
            urllib.parse.urlsplit(start.headers["location"]).query
        )
        response = client.get(
            "/auth/callback",
            params={
                "error": "access_denied",
                "error_description": "No way",
                "state": query["state"][0],
            },
            follow_redirects=False,
        )
        assert response.status_code == 403 and "No way" in response.text


def test_response_issuer(oidc_app, idp):
    """RFC 9207: an iss parameter on the callback must be this issuer."""
    idp.claims = {"fedid": "abc12345"}
    with https_client(oidc_app()) as client:
        start = client.get("/auth/oidc/start", follow_redirects=False)
        callback = idp.authorize(start.headers["location"])
        bad = callback + "&iss=" + urllib.parse.quote("https://evil.example")
        response = client.get(bad, follow_redirects=False)
        assert response.status_code == 403 and "another identity" in response.text
        start = client.get("/auth/oidc/start", follow_redirects=False)
        callback = idp.authorize(start.headers["location"])
        good = callback + "&iss=" + urllib.parse.quote(ISSUER)
        assert client.get(good, follow_redirects=False).status_code == 303


@pytest.mark.parametrize(
    "metadata, message",
    [
        ({"issuer": "https://evil.example"}, "its issuer is"),
        ({"token_endpoint": "http://idp.example/token"}, "isn't https"),
        ({"code_challenge_methods_supported": ["plain"]}, "S256"),
    ],
)
def test_discovery_is_checked(oidc_app, idp, metadata, message):
    idp.metadata = metadata
    app = oidc_app()
    with https_client(app) as client:
        response = client.get("/auth/oidc/start", follow_redirects=False)
        assert response.status_code == 503
        assert any(message in b for b in app.state.engine.banners())


def test_issuer_with_a_trailing_slash(oidc_app, idp):
    # Some providers' issuers end in /: ID tokens are checked against the
    # provider's own spelling, not the trimmed config value
    idp.metadata = {"issuer": ISSUER + "/"}
    idp.claims = {"fedid": "abc12345", "iss": ISSUER + "/"}
    with https_client(oidc_app()) as client:
        assert log_in(client, idp).status_code == 303
    idp.claims = {"fedid": "abc12345"}
    with https_client(oidc_app()) as client:
        response = log_in(client, idp)
        assert response.status_code == 403 and "another issuer" in response.text


def test_client_secret_post(oidc_app, idp):
    idp.metadata = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}
    idp.claims = {"fedid": "abc12345"}
    with https_client(oidc_app()) as client:
        assert log_in(client, idp).status_code == 303


def test_unreadable_token_response(oidc_app, idp):
    idp.token_response = httpx.Response(200, content=b"<html>oops</html>")
    with https_client(oidc_app()) as client:
        response = log_in(client, idp)
        assert response.status_code == 403 and "unreadable" in response.text


def test_many_groups(oidc_app, idp):
    """Too many groups for a cookie: only those pal's lists name are kept."""
    groups = [f"/group-{i:04d}-with-a-long-name" for i in range(300)]
    idp.claims = {"fedid": "def45678", "groups": [*groups, "/sfx-team"]}
    with https_client(oidc_app()) as client:
        response = log_in(client, idp)
        assert response.status_code == 303, response.text
        session = next(
            c
            for c in response.headers.get_list("set-cookie")
            if c.startswith(SESSION_COOKIE)
        )
        assert len(session) < 4096
        # The ID token is too big to keep for the logout: logging out still works
        assert ID_TOKEN_COOKIE not in response.headers.get("set-cookie", "")
        me = client.get("/api/me").json()
        assert me["visits"] == [
            {"name": "ue_a_SFX", "can_view": True, "can_edit": False}
        ]


def test_logout_after_restart(oidc_app, idp):
    """A session from before a restart still logs out at the provider."""
    idp.claims = {"fedid": "abc12345"}
    with https_client(oidc_app()) as client:
        assert log_in(client, idp).status_code == 303
        cookie = client.cookies.get(SESSION_COOKIE)
    with https_client(oidc_app()) as client:
        client.cookies.set(SESSION_COOKIE, cookie, domain="pal.example")
        out = client.post("/auth/logout", follow_redirects=False)
        assert out.headers["location"].startswith(
            f"{ISSUER}/protocol/openid-connect/logout?"
        )


def test_unreachable_idp(oidc_app, idp):
    idp.up = False
    app = oidc_app()
    with https_client(app) as client:
        response = client.get("/auth/oidc/start", follow_redirects=False)
        assert response.status_code == 503 and "can't be reached" in response.text
        # The banner, for when someone is logged in (a token here)
        assert any("Single sign-on" in b for b in app.state.engine.banners())
        # Retried on the next login
        idp.up = True
        idp.claims = {"fedid": "abc12345"}
        assert log_in(client, idp).status_code == 303
        assert not any("Single sign-on" in b for b in app.state.engine.banners())
