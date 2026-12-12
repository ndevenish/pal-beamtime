"""Logging in over HTTP: who each request comes from, whether it may do what
it asks, the login page and `/auth/*`.

One middleware (`AuthMiddleware`) decides every request from its path and
method alone (`AuthManager.need`): the visit it is about (its URL prefix, or
the default visit for the unprefixed API) and whether it reads (GET, HEAD:
view) or changes (anything else: edit). Handlers never check. The only
routes open to anyone are the login page and its logo, the rest of `/auth`,
`/api/version` and the frontend's hashed assets.
"""

from __future__ import annotations

import asyncio
import hmac
import html
import logging
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.responses import RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ..auth import (
    COOKIE_MAX,
    ID_TOKEN_COOKIE,
    OPEN,
    SESSION_COOKIE,
    STATE_COOKIE,
    STATE_SECONDS,
    Access,
    AuthConfig,
    Identity,
    OidcClient,
    OidcError,
    RateLimit,
    Token,
    User,
    _Cached,
    client_address,
    fingerprint,
    in_networks,
    read_password,
    read_tokens,
    read_users,
    safe_next,
    secret_key,
    sign,
    token_hash,
    unsign,
    verify_password,
)
from ..version import version

if TYPE_CHECKING:
    from ..visits import Central
    from .app import Visits

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "auth_static"
IDENTITY = "pal.identity"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
API_PREFIXES = ("api", "dcserver", "expeye")
# The server's own, over all the visits: need a login, not a visit
SERVER_API = ("api/visits", "api/me")
# Sent by the frontend on every change, as well as JSON: a cross-site form
# can send neither without a CORS preflight, which pal never approves
CSRF_HEADER = "x-pal-request"


def identity_of(request: Request) -> Identity | None:
    """Who the request comes from, as the middleware found."""
    return request.scope.get(IDENTITY)


@dataclass(frozen=True)
class Need:
    """What a request needs. `kind`: `public` (nothing), `login` (anyone
    logged in), `visit` (`role` on `visit`). `api`: answered with JSON rather
    than redirected to the login page."""

    kind: Literal["public", "login", "visit"]
    api: bool = False
    visit: str | None = None
    role: Literal["view", "edit"] = "view"


class AuthManager:
    """The auth settings as a running server sees them: the mode and OIDC
    client fixed at startup, the lists and files re-read as they change."""

    def __init__(
        self,
        central: Central,
        visits: Visits,
        transport: httpx.BaseTransport | None = None,
    ):
        self.central = central
        self.visits = visits
        auth = central.spec.auth
        self.mode = auth.mode
        self.key = secret_key(auth.secret_file) if self.mode != "none" else b""
        self.oidc = (
            OidcClient(auth.oidc, transport)
            if self.mode == "oidc" and auth.oidc
            else None
        )
        if self.oidc and not auth.public_url:
            logger.warning(
                "auth.mode is oidc without public_url: the redirect URI is "
                "made from each request's Host header, which behind a proxy "
                "is likely not the address registered with the provider"
            )
        self.limits = RateLimit()
        self._files: dict[Path, _Cached] = {}
        central.banner_sources.append(self.banners)

    @property
    def config(self) -> AuthConfig:
        return self.central.spec.auth

    def _cached(self, path: Path, parse) -> Any:
        cached = self._files.get(path)
        if cached is None:
            cached = self._files[path] = _Cached(path, parse)
        return cached.get()

    def users(self) -> dict[str, User]:
        return self._cached(self.config.users_file, read_users)

    def tokens(self) -> dict[str, Token]:
        return self._cached(self.config.tokens_file, read_tokens)

    def password(self) -> str | None:
        return self._cached(self.config.password_file, read_password)

    def banners(self) -> list[str]:
        out = []
        if self.oidc and self.oidc.error:
            out.append(self.oidc.error)
        if self.mode == "password" and not self.config.password_file.exists():
            out.append(
                f"No shared password is set ({self.config.password_file}): "
                "set one with `pal auth set-password`"
            )
        return out

    def access(self) -> Access:
        spec = self.central.spec
        return Access(
            spec.auth,
            {e.name: spec.access_for(e.config_path) for e in self.visits},
            spec.default_access,
        )

    # Which request needs what

    def need(self, path: str, method: str) -> Need:
        path = path.lstrip("/")
        first, _, rest = path.partition("/")
        changes = method.upper() not in SAFE_METHODS
        if first == "auth" or path == "api/version":
            return Need("public")
        if first == "assets" or path.startswith("favicon"):
            return Need("public") if not changes else Need("login")
        if path in SERVER_API:
            return Need("login", api=True)
        if first in self.visits.engines:
            visit, sub = first, rest
        elif first in API_PREFIXES:
            visit, sub = self.visits.default, path
        else:
            # The frontend's pages and files, the API docs
            return Need("login", api=path.startswith(("docs", "openapi.json", "redoc")))
        api = sub.partition("/")[0] in API_PREFIXES
        return Need("visit", api=api, visit=visit, role="edit" if changes else "view")

    # Who is asking

    def identify(self, request: Request) -> Identity | Literal["bad-token"] | None:
        auth = self.config
        if self.mode == "none":
            return OPEN
        peer = request.client.host if request.client else None
        address = client_address(
            peer, request.headers.get("x-forwarded-for"), auth.behind_proxy
        )
        if in_networks(address, auth.trusted_networks):
            return OPEN
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return self._token(header[7:].strip()) or "bad-token"
        cookie = request.cookies.get(SESSION_COOKIE)
        return self._session(cookie) if cookie else None

    def _token(self, value: str) -> Identity | None:
        digest = token_hash(value)
        for name, token in self.tokens().items():
            if token.sha256 == digest:
                return Identity(
                    "token",
                    username=name,
                    token_visits=frozenset(token.visits)
                    if token.visits is not None
                    else None,
                    token_role=token.role,
                )
        return None

    def _session(self, cookie: str) -> Identity | None:
        payload = unsign(self.key, cookie)
        if payload is None or payload.get("m") != self.mode:
            return None
        if self.mode == "password":
            stored = self.password()
            if not stored or payload.get("pw") != fingerprint(stored):
                return None
            return Identity("password")
        username = payload.get("u")
        if not isinstance(username, str):
            return None
        groups = frozenset(payload.get("g") or [])
        name = payload.get("n")
        if self.mode == "users":
            user = self.users().get(username)
            if user is None or payload.get("pw") != fingerprint(user.hash):
                return None
            groups, name = frozenset(user.groups), user.name
        return Identity("session", username=username, name=name, groups=groups)

    def session_cookie(self, payload: dict) -> str:
        now = time.time()
        return sign(
            self.key,
            {
                **payload,
                "m": self.mode,
                "iat": now,
                "exp": now + self.config.session_hours * 3600,
            },
        )

    def set_cookie(
        self,
        response: Response,
        name: str,
        value: str,
        max_age: float,
        path: str = "/",
    ) -> None:
        response.set_cookie(
            name,
            value,
            max_age=int(max_age),
            path=path,
            httponly=True,
            samesite="lax",
            secure=self.config.secure,
        )

    def base_url(self, request: Request) -> str:
        return self.config.public_url or str(request.base_url).rstrip("/")


def _json(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


class AuthMiddleware:
    """Decides every HTTP request before it reaches a route (pure ASGI, so
    event streams pass through untouched)."""

    def __init__(self, app: ASGIApp, manager: AuthManager):
        self.app = app
        self.manager = manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # The dev server's hot-reload WebSocket
            await self.app(scope, receive, send)
            return
        manager = self.manager
        request = Request(scope)
        identity = manager.identify(request)
        if identity == "bad-token":
            bad = _json(401, "That API token isn't valid (revoked?)")
            await bad(scope, receive, send)
            return
        if identity is not None:
            scope[IDENTITY] = identity
        response = self._refuse(request, identity)
        if response is not None:
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _refuse(self, request: Request, identity: Identity | None) -> Response | None:
        manager = self.manager
        need = manager.need(request.url.path, request.method)
        if need.kind == "public":
            return None
        if identity is None:
            if need.api:
                return _json(401, "Not logged in")
            target = request.url.path + (
                f"?{request.url.query}" if request.url.query else ""
            )
            return RedirectResponse(
                "/auth/login?" + urllib.parse.urlencode({"next": target}),
                status_code=303,
            )
        if (
            identity.source in ("session", "password")
            and request.method not in SAFE_METHODS
            and need.api
            and not request.headers.get("content-type", "").startswith(
                "application/json"
            )
            and CSRF_HEADER not in request.headers
        ):
            return _json(403, f"Changes need a JSON body or the {CSRF_HEADER} header")
        if need.kind == "login" or need.visit is None:
            return None
        role = manager.access().role(identity, need.visit)
        if role is None:
            # As if it weren't there: its name isn't revealed
            return _json(404, "Not Found") if need.api else _not_found()
        if need.role == "edit" and role != "edit":
            return _json(403, f"You can only view {need.visit}, not change it")
        return None


def _not_found() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><title>Not found</title><p>Not found</p>", status_code=404
    )


# The login page


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>pal: log in</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
    background: linear-gradient(135deg, #2c3e50 0%, #34495e 100%);
    font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    color: #1f2933;
  }}
  .card {{
    width: 90%; max-width: 400px; background: #fff; border-radius: 6px;
    box-shadow: 0 7px 8px -4px rgba(0,0,0,.2), 0 12px 17px 2px rgba(0,0,0,.14),
      0 5px 22px 4px rgba(0,0,0,.12);
    overflow: hidden; text-align: center;
  }}
  img {{ display: block; width: 100%; height: auto; }}
  .content {{ padding: 24px 48px 40px; }}
  form {{ display: flex; flex-direction: column; gap: 12px; text-align: left; }}
  label {{ font-size: 13px; color: #52606d; }}
  input {{
    width: 100%; margin-top: 2px; padding: 10px 12px; font: inherit;
    border: 1px solid #c3cad3; border-radius: 4px;
  }}
  input:focus {{ outline: 2px solid #1976d2; outline-offset: -1px;
    border-color: transparent; }}
  .button {{
    display: inline-block; margin-top: 8px; padding: 12px 32px; border: 0;
    border-radius: 4px; background: #1976d2; color: #fff; font: inherit;
    font-weight: 600; letter-spacing: .02em; text-decoration: none;
    cursor: pointer; text-align: center;
    box-shadow: 0 3px 1px -2px rgba(0,0,0,.2), 0 2px 2px rgba(0,0,0,.14);
  }}
  .button:hover {{ background: #1565c0; }}
  .error {{
    margin: 0 0 20px; padding: 8px 12px; border-radius: 4px;
    background: #fdecea; color: #b71c1c; text-align: left;
  }}
  footer {{ margin-top: 16px; color: rgba(255,255,255,.55); font-size: 12px; }}
</style>
</head>
<body>
<main class="card">
<img src="/auth/static/marv.webp" alt="PAL Marv" width="800" height="447">
<div class="content">{error}{controls}</div>
</main>
<footer>pal {version}</footer>
</body>
</html>
"""


def login_page(
    manager: AuthManager,
    next_path: str,
    error: str | None = None,
    username: str = "",
    status: int = 200,
) -> HTMLResponse:
    esc = html.escape
    next_field = f'<input type="hidden" name="next" value="{esc(next_path)}">'
    if manager.mode == "oidc" and manager.config.oidc:
        href = "/auth/oidc/start?" + urllib.parse.urlencode({"next": next_path})
        controls = (
            f'<a class="button" href="{esc(href)}">Log in with '
            f"{esc(manager.config.oidc.display_name)}</a>"
        )
    else:
        user_field = (
            '<label>Username<input name="username" autocomplete="username" '
            f'value="{esc(username)}" required{"" if username else " autofocus"}>'
            "</label>"
            if manager.mode == "users"
            else ""
        )
        focus = " autofocus" if manager.mode == "password" or username else ""
        controls = (
            '<form method="post" action="/auth/login">'
            f"{next_field}{user_field}"
            '<label>Password<input type="password" name="password" '
            f'autocomplete="current-password" required{focus}></label>'
            '<button class="button" type="submit">Log in</button></form>'
        )
    return HTMLResponse(
        PAGE.format(
            error=(
                f'<p class="error" role="alert">{html.escape(error, quote=False)}</p>'
                if error
                else ""
            ),
            controls=controls,
            version=esc(version()),
        ),
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


# GET /api/me


class VisitRights(BaseModel):
    name: str
    can_view: bool
    can_edit: bool


class Me(BaseModel):
    mode: Literal["none", "password", "users", "oidc"]
    username: str | None = Field(
        description="who changes are recorded as made by; null when that is "
        "the name typed in the header (modes none and password)"
    )
    name: str | None = Field(description="the display name, if known")
    admin: bool
    visits: list[VisitRights] = Field(description="the visits this user can view")
    logout: str | None = Field(description="POST here to log out, when logged in")


def build_router(manager: AuthManager) -> APIRouter:
    router = APIRouter()

    def done(request: Request, next_path: str) -> RedirectResponse:
        return RedirectResponse(next_path, status_code=303)

    @router.get("/api/me")
    def me(request: Request) -> Me:
        identity = identity_of(request) or OPEN
        access = manager.access()
        visits = []
        for engine in manager.visits:
            role = access.role(identity, engine.name)
            if role:
                visits.append(
                    VisitRights(
                        name=engine.name, can_view=True, can_edit=role == "edit"
                    )
                )
        logged_in = identity.source in ("password", "session")
        return Me(
            mode=manager.mode,
            username=identity.who,
            name=identity.name or identity.username,
            admin=manager.mode != "none" and access.is_admin(identity),
            visits=visits,
            logout="/auth/logout" if logged_in else None,
        )

    @router.get("/auth/static/{name}", include_in_schema=False)
    def static(name: str) -> Response:
        file = STATIC / name
        if "/" in name or name.startswith(".") or not file.is_file():
            return _not_found()
        return FileResponse(file, headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/auth/login", include_in_schema=False)
    def login(request: Request, next: str = "/", error: str | None = None):
        next_path = safe_next(next)
        identity = identity_of(request)
        if manager.mode == "none" or (
            identity is not None and identity.source != "token"
        ):
            return done(request, next_path)
        return login_page(manager, next_path, error)

    @router.post("/auth/login", include_in_schema=False)
    async def login_post(request: Request):
        form = urllib.parse.parse_qs((await request.body()).decode(errors="replace"))

        def field(name: str) -> str:
            return (form.get(name) or [""])[0]

        next_path = safe_next(field("next"))
        if manager.mode not in ("password", "users"):
            return done(request, "/auth/login")
        origin = request.headers.get("origin")
        if origin and origin != "null":
            if urllib.parse.urlsplit(origin).netloc != request.headers.get("host"):
                return login_page(
                    manager, next_path, "Log in from pal's own page", status=403
                )
        username = field("username").strip() if manager.mode == "users" else ""
        password = field("password")
        peer = request.client.host if request.client else ""
        address = (
            client_address(
                peer,
                request.headers.get("x-forwarded-for"),
                manager.config.behind_proxy,
            )
            or ""
        )
        keys = (f"addr:{address}", f"user:{username}" if username else "")
        if manager.limits.blocked(*keys):
            logger.warning(
                "Login refused (too many failures): %s from %s", username, address
            )
            return login_page(
                manager,
                next_path,
                "Too many failed logins: wait a minute",
                username,
                status=429,
            )
        # Verifying is slow on purpose (scrypt): off the event loop
        payload = await asyncio.to_thread(_check_login, manager, username, password)
        if payload is None:
            manager.limits.fail(*keys)
            logger.warning(
                "Failed login%s from %s",
                f" for {username}" if username else "",
                address,
            )
            message = (
                "Wrong username or password"
                if manager.mode == "users"
                else "Wrong password"
            )
            return login_page(manager, next_path, message, username, status=401)
        logger.info("Logged in%s from %s", f": {username}" if username else "", address)
        response = done(request, next_path)
        manager.set_cookie(
            response,
            SESSION_COOKIE,
            manager.session_cookie(payload),
            manager.config.session_hours * 3600,
        )
        return response

    @router.get("/auth/oidc/start", include_in_schema=False)
    async def oidc_start(request: Request, next: str = "/"):
        next_path = safe_next(next)
        if manager.oidc is None:
            return done(request, "/auth/login")
        redirect_uri = manager.base_url(request) + "/auth/callback"
        try:
            url, pending = await asyncio.to_thread(
                manager.oidc.start, redirect_uri, next_path
            )
        except OidcError as e:
            return login_page(manager, next_path, str(e), status=503)
        response = RedirectResponse(url, status_code=303)
        manager.set_cookie(
            response,
            STATE_COOKIE,
            sign(manager.key, pending),
            STATE_SECONDS,
            path="/auth",
        )
        return response

    @router.get("/auth/callback", include_in_schema=False)
    async def oidc_callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        error_description: str | None = None,
        iss: str | None = None,
    ):
        oidc = manager.oidc
        if oidc is None:
            return done(request, "/auth/login")
        cookie = request.cookies.get(STATE_COOKIE)
        pending = unsign(manager.key, cookie) if cookie else None
        next_path = safe_next(pending.get("next") if pending else "/")

        def failed(message: str, status: int = 400) -> HTMLResponse:
            logger.warning("OIDC login failed: %s", message)
            response = login_page(manager, next_path, message, status=status)
            response.delete_cookie(STATE_COOKIE, path="/auth")
            return response

        ours = (
            pending is not None
            and state is not None
            and hmac.compare_digest(state, str(pending.get("state", "")))
        )
        if error:
            # Only a response to a login started here gets its text shown,
            # so a crafted link can't put words on pal's page
            detail = (error_description or error) if ours else error
            return failed(f"The identity provider refused the login: {detail}", 403)
        if pending is None:
            return failed(
                "That login took too long or was started elsewhere: try again"
            )
        if not code or not ours:
            return failed("That login doesn't match the one started here: try again")
        redirect_uri = manager.base_url(request) + "/auth/callback"
        try:
            oidc.check_response_issuer(iss)
            user = await asyncio.to_thread(oidc.finish, code, pending, redirect_uri)
        except OidcError as e:
            return failed(str(e), 403)
        identity = Identity(
            "session",
            username=user.username,
            name=user.name,
            groups=frozenset(user.groups),
        )
        if refusal := manager.access().may_log_in(identity):
            return failed(refusal, 403)
        session = manager.session_cookie(
            {"u": user.username, "n": user.name, "g": user.groups}
        )
        if len(SESSION_COOKIE) + len(session) > COOKIE_MAX:
            # A browser would drop it, and the login go round in circles:
            # keep only the groups the server file names
            named = manager.access().groups_named()
            groups = [g for g in user.groups if g in named]
            logger.info(
                "%s is in %d groups: keeping the %d that pal's lists name",
                user.username,
                len(user.groups),
                len(groups),
            )
            session = manager.session_cookie(
                {"u": user.username, "n": user.name, "g": groups}
            )
            if len(SESSION_COOKIE) + len(session) > COOKIE_MAX:
                return failed(
                    "Your identity is too large to keep in a cookie: ask for "
                    "fewer group claims in the provider's client settings",
                    500,
                )
        logger.info("Logged in with OIDC: %s", user.username)
        response = done(request, next_path)
        response.delete_cookie(STATE_COOKIE, path="/auth")
        hours = manager.config.session_hours * 3600
        manager.set_cookie(response, SESSION_COOKIE, session, hours)
        # Only the logout's id_token_hint; without it the provider asks
        # before logging out
        if len(ID_TOKEN_COOKIE) + len(user.id_token) <= COOKIE_MAX:
            manager.set_cookie(
                response, ID_TOKEN_COOKIE, user.id_token, hours, path="/auth/logout"
            )
        return response

    @router.post("/auth/logout", include_in_schema=False)
    def logout(request: Request):
        target = "/auth/login"
        if manager.oidc is not None:
            after = manager.base_url(request) + "/"
            target = (
                manager.oidc.logout_url(request.cookies.get(ID_TOKEN_COOKIE), after)
                or target
            )
        response = RedirectResponse(target, status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(ID_TOKEN_COOKIE, path="/auth/logout")
        return response

    return router


def _check_login(manager: AuthManager, username: str, password: str) -> dict | None:
    """The session's contents if the password is right."""
    if manager.mode == "password":
        stored = manager.password()
        if stored and verify_password(password, stored):
            return {"pw": fingerprint(stored)}
        return None
    user = manager.users().get(username)
    if user is None:
        # As slow as a wrong password, so as not to say who exists
        verify_password(password, _DUMMY)
        return None
    if not verify_password(password, user.hash):
        return None
    return {
        "u": username,
        "n": user.name,
        "g": user.groups,
        "pw": fingerprint(user.hash),
    }


_DUMMY = (
    "scrypt$32768$8$1$AAAAAAAAAAAAAAAAAAAAAA$"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
)
