"""Logging in through a real Keycloak, with the realm in tests/keycloak/.

Skipped unless PAL_TEST_KEYCLOAK is its address. Start one with

    podman run -d --name pal-kc -p 8080:8080 \\
      -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \\
      -v "$PWD/tests/keycloak:/opt/keycloak/data/import" \\
      quay.io/keycloak/keycloak:26.0 start-dev --import-realm
    PAL_TEST_KEYCLOAK=http://localhost:8080 uv run pytest tests/test_keycloak_e2e.py

(docker works the same way.)
"""

import html
import os
import re
import urllib.parse

import httpx
import pytest
import yaml
from conftest import FakeBackend
from fastapi.testclient import TestClient
from test_auth_web import visit_factory

from pal.visits import load_visits
from pal.web.app import create_app

KEYCLOAK = os.environ.get("PAL_TEST_KEYCLOAK")
pytestmark = pytest.mark.skipif(not KEYCLOAK, reason="set PAL_TEST_KEYCLOAK")
# The redirect URI registered on the realm's client: the TestClient answers it
PUBLIC_URL = "http://127.0.0.1:8000"
PASSWORDS = {"alice": "alice-password", "bob": "bob-password"}


@pytest.fixture
def app(tmp_path):
    a = visit_factory(tmp_path, "ue_a_SFX")
    b = visit_factory(tmp_path, "ue_b_SFX")
    (tmp_path / "oidc-secret").write_text("pal-test-secret\n")
    path = tmp_path / "visits.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "visits": [
                    {
                        "config": str(a.path),
                        "viewers": ["@sfx-team"],
                        "editors": ["def45678"],
                    },
                    {"config": str(b.path), "editors": ["abc12345"]},
                ],
                "auth": {
                    "mode": "oidc",
                    "public_url": PUBLIC_URL,
                    "oidc": {
                        "issuer": f"{KEYCLOAK}/realms/pal/",
                        "client_id": "pal",
                        "client_secret_file": "oidc-secret",
                        "username_claim": "fedid",
                    },
                },
            }
        )
    )
    return create_app(
        load_visits(path), backend=FakeBackend(), background=False, visits_path=path
    )


def keycloak_login(client: TestClient, username: str) -> httpx.Response:
    """Start at pal, log in on Keycloak's form, and come back."""
    start = client.get(
        "/auth/oidc/start", params={"next": "/ue_a_SFX/runs"}, follow_redirects=False
    )
    assert start.status_code == 303, start.text
    with httpx.Client(follow_redirects=False, timeout=20) as browser:
        page = browser.get(start.headers["location"])
        assert page.status_code == 200, page.text[:500]
        action = re.search(
            r'action="([^"]*login-actions/authenticate[^"]*)"', page.text
        )
        assert action, page.text[:2000]
        # Keycloak's cookies are Secure, which httpx won't send over http
        cookies = "; ".join(
            c.split(";", 1)[0] for c in page.headers.get_list("set-cookie")
        )
        answer = browser.post(
            html.unescape(action[1]),
            data={"username": username, "password": PASSWORDS[username]},
            headers={"cookie": cookies},
        )
        assert answer.status_code == 302, answer.text[:2000]
        back = answer.headers["location"]
    assert back.startswith(f"{PUBLIC_URL}/auth/callback?")
    parts = urllib.parse.urlsplit(back)
    return client.get(f"{parts.path}?{parts.query}", follow_redirects=False)


def test_alice_and_bob(app):
    with TestClient(app, base_url=PUBLIC_URL) as client:
        response = keycloak_login(client, "alice")
        assert response.status_code == 303, response.text
        assert response.headers["location"] == "/ue_a_SFX/runs"
        me = client.get("/api/me").json()
        assert me["username"] == "abc12345"
        assert me["name"] == "Alice Example"
        rights = {v["name"]: v["can_edit"] for v in me["visits"]}
        # A viewer of a through the sfx-team group, an editor of b
        assert rights == {"ue_a_SFX": False, "ue_b_SFX": True}
        assert client.get("/ue_a_SFX/api/status").status_code == 200
        assert (
            client.post("/ue_a_SFX/api/config/watch", json={"watch": True}).status_code
            == 403
        )

        out = client.post("/auth/logout", follow_redirects=False)
        location = out.headers["location"]
        assert location.startswith(
            f"{KEYCLOAK}/realms/pal/protocol/openid-connect/logout"
        )
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        assert query["post_logout_redirect_uri"] == [f"{PUBLIC_URL}/"]
        assert "id_token_hint" in query
        # Keycloak accepts it (a confirmation page or a redirect back)
        assert httpx.get(location, follow_redirects=False).status_code in (200, 302)
        assert client.get("/api/me").status_code == 401

    with TestClient(app, base_url=PUBLIC_URL) as client:
        response = keycloak_login(client, "bob")
        assert response.status_code == 303, response.text
        me = client.get("/api/me").json()
        assert me["username"] == "def45678"
        assert {v["name"]: v["can_edit"] for v in me["visits"]} == {"ue_a_SFX": True}
        assert client.get("/ue_b_SFX/api/status").status_code == 404
