"""Logging in: the server file's `auth` section, the files it refers to, and
who may do what on which visit.

Nothing here knows about HTTP requests beyond plain values; the web side
(`web/auth.py`) turns a request into an `Identity` and asks `Access` what it
may do. Secrets never live in the server file: the cookie key, password
hashes, API token hashes and the OIDC client secret are in files it names.

Modes:

- `none`: no login; `who` is the typed name (the default).
- `password`: one shared password. The session proves only that someone knows
  it, so `who` is still the typed name, and everyone gets `default_access`
  (`edit` unless set) on every visit.
- `users`: a local users file with scrypt hashes; `who` is the username.
- `oidc`: single sign-on; `who` is the configured username claim.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

AuthMode = Literal["none", "password", "users", "oidc"]
Role = Literal["view", "edit"]
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

SESSION_COOKIE = "pal_session"
STATE_COOKIE = "pal_oidc"
ID_TOKEN_COOKIE = "pal_id_token"
# How long the OIDC state cookie lasts: one trip to the IdP and back
STATE_SECONDS = 300
# Clock skew allowed between pal and the IdP when checking an ID token's exp
CLOCK_LEEWAY = 60
# Browsers drop a cookie whose name and value exceed 4096 bytes, silently
COOKIE_MAX = 4000


# Config


class OidcConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str = Field(
        description="the realm URL: discovery is at "
        "{issuer}/.well-known/openid-configuration"
    )
    client_id: str
    display_name: str = Field(
        default="Keycloak", description='the login button says "Log in with <this>"'
    )
    client_secret_file: Path | None = None
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email"])
    username_claim: str = Field(
        default="fedid",
        description="a unique, stable username: preferred_username for stock Keycloak",
    )
    name_claim: str = "name"
    groups_claim: str | None = "groups"
    allow: Literal["any", "listed"] = Field(
        default="listed",
        description="listed: only usernames or @groups named somewhere in the "
        "server file's admins or visits' lists may log in",
    )
    require_group: str | None = Field(
        default=None, description="with allow: any, only members of this group"
    )

    @field_validator("issuer")
    @classmethod
    def _trim(cls, value: str) -> str:
        # As ssx-live does with KEYCLOAK_URL; the provider's own spelling
        # (from discovery) is what ID tokens are checked against
        if not value.startswith(("http://", "https://")):
            raise ValueError("oidc.issuer must be a URL (https://...)")
        return value.rstrip("/")

    @field_validator("scopes")
    @classmethod
    def _openid(cls, value: list[str]) -> list[str]:
        if "openid" not in value:
            raise ValueError("oidc.scopes must include openid")
        return value


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: AuthMode = "none"
    secret_file: Path = Path("auth/secret")
    session_hours: float = 12
    public_url: str | None = Field(
        default=None,
        description="the address people use, for OIDC redirects and Secure cookies",
    )
    admins: list[str] = Field(default_factory=list)
    password_file: Path = Path("auth/password")
    users_file: Path = Path("auth/users.yaml")
    oidc: OidcConfig | None = None
    tokens_file: Path = Path("auth/tokens.yaml")
    trusted_networks: list[Network] = Field(default_factory=list)
    behind_proxy: bool | list[Network] = Field(
        default=False,
        description="take the client address from X-Forwarded-For when the "
        "connection comes from the proxy: true for a proxy on this host "
        "(loopback), or the proxies' networks",
    )

    @field_validator("public_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("public_url must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("session_hours")
    @classmethod
    def _hours(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("session_hours must be positive")
        return value

    @model_validator(mode="after")
    def _mode(self) -> AuthConfig:
        if self.mode == "oidc" and self.oidc is None:
            raise ValueError("auth.mode oidc needs an auth.oidc section")
        return self

    def resolve(self, base: Path) -> None:
        """Make the files' paths absolute, relative to the server file."""

        def absolute(path: Path) -> Path:
            path = path.expanduser()
            return path if path.is_absolute() else base / path

        for name in ("secret_file", "password_file", "users_file", "tokens_file"):
            setattr(self, name, absolute(getattr(self, name)))
        if self.oidc and self.oidc.client_secret_file:
            self.oidc.client_secret_file = absolute(self.oidc.client_secret_file)

    @property
    def secure(self) -> bool:
        return bool(self.public_url and self.public_url.startswith("https://"))

    def restart_fields(self) -> tuple:
        """What a running server can't change without a restart."""
        return (self.mode, self.oidc, self.secret_file)


class VisitAccess(BaseModel):
    """A visit's lists: who may view it and who may edit it (and so view)."""

    model_config = ConfigDict(extra="forbid")

    config: Path
    viewers: list[str] = Field(default_factory=list)
    editors: list[str] = Field(default_factory=list)

    @property
    def listed(self) -> bool:
        return bool(self.viewers or self.editors)


# Passwords

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * n * r * p * 2
    )


def hash_password(password: str) -> str:
    """`scrypt$n$r$p$salt$hash`."""
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        actual = _scrypt(password, _unb64(salt), int(n), int(r), int(p))
    except ValueError:
        return False
    return hmac.compare_digest(actual, _unb64(digest))


def fingerprint(text: str) -> str:
    """A short digest of a hash, kept in sessions so that changing a password
    ends the sessions made with the old one."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# The files


def write_private(path: Path, text: str) -> None:
    """Write atomically, readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(name, 0o600)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def secret_key(path: Path) -> bytes:
    """The cookie signing key, made if missing."""
    try:
        text = path.read_text().strip()
    except FileNotFoundError:
        text = secrets.token_urlsafe(48)
        write_private(path, text + "\n")
        logger.info("Made a new session key in %s", path)
    if len(text) < 16:
        raise ValueError(f"{path}: the session key is too short")
    return text.encode()


class _Cached:
    """A file parsed again whenever its mtime changes."""

    def __init__(self, path: Path, parse):
        self.path = path
        self._parse = parse
        self._key: tuple[int, int] | None = None
        self._value: Any = None
        self._lock = threading.Lock()

    def get(self) -> Any:
        with self._lock:
            try:
                st = self.path.stat()
                key = (st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                key = None
            if key != self._key or self._value is None:
                self._value = self._parse(self.path) if key else self._parse(None)
                self._key = key
            return self._value


class User(BaseModel):
    hash: str
    name: str | None = None
    groups: list[str] = Field(default_factory=list)


class Token(BaseModel):
    sha256: str
    visits: list[str] | None = Field(
        default=None, description="the visits it may use; null for all"
    )
    role: Role = "view"
    created: float = 0


def _read_mapping(path: Path | None, model) -> dict:
    if path is None:
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping")
    return {str(k): model(**(v or {})) for k, v in data.items()}


def read_users(path: Path | None) -> dict[str, User]:
    return _read_mapping(path, User)


def read_tokens(path: Path | None) -> dict[str, Token]:
    return _read_mapping(path, Token)


def write_users(path: Path, users: dict[str, User]) -> None:
    write_private(
        path,
        yaml.safe_dump(
            {k: v.model_dump(exclude_none=True) for k, v in users.items()},
            sort_keys=True,
        ),
    )


def write_tokens(path: Path, tokens: dict[str, Token]) -> None:
    write_private(
        path,
        yaml.safe_dump({k: v.model_dump() for k, v in tokens.items()}, sort_keys=True),
    )


def read_password(path: Path | None) -> str | None:
    if path is None:
        return None
    return path.read_text().strip() or None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


# Signed values: sessions and the OIDC state


def sign(key: bytes, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = hmac.new(key, body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def unsign(key: bytes, value: str, now: float | None = None) -> dict | None:
    """The payload if the signature is good and it hasn't expired (`exp`)."""
    try:
        body, mac = value.split(".")
        expected = hmac.new(key, body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(mac)):
            return None
        payload = json.loads(_unb64(body))
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    if float(payload.get("exp", 0)) < (time.time() if now is None else now):
        return None
    return payload


# Who is asking


@dataclass(frozen=True)
class Identity:
    """Who a request comes from. `source`:

    - `open`: auth is off (mode none), or a trusted network
    - `password`: logged in with the shared password
    - `session`: logged in as a user (users or oidc mode)
    - `token`: an API token
    """

    source: Literal["open", "password", "session", "token"]
    username: str | None = None
    name: str | None = None
    groups: frozenset[str] = frozenset()
    token_visits: frozenset[str] | None = None
    token_role: Role | None = None

    @property
    def verified(self) -> bool:
        """Whether the server knows who it is (and so sets `who` itself)."""
        return self.source in ("session", "token")

    @property
    def who(self) -> str | None:
        """What changes are recorded as made by, if the server decides."""
        if self.source == "token":
            return f"token:{self.username}"
        if self.source == "session":
            return self.username
        return None


OPEN = Identity("open")


def _matches(identity: Identity, entries: list[str]) -> bool:
    for entry in entries:
        if entry.startswith("@"):
            if entry[1:] in identity.groups:
                return True
        elif identity.username is not None and entry == identity.username:
            return True
    return False


@dataclass
class Access:
    """What each identity may do, by the server file's lists. `visits` maps
    each visit's name to its lists (none for a plain path entry)."""

    config: AuthConfig
    visits: dict[str, VisitAccess | None]
    default_access: Role | None = None

    @property
    def default_role(self) -> Role | None:
        if self.config.mode == "password":
            return self.default_access or "edit"
        return self.default_access

    def is_admin(self, identity: Identity) -> bool:
        if identity.source == "open":
            return True
        return identity.source == "session" and _matches(identity, self.config.admins)

    def role(self, identity: Identity, visit: str) -> Role | None:
        if visit not in self.visits:
            return None
        if identity.source == "open":
            return "edit"
        if identity.source == "password":
            return self.default_role
        if identity.source == "token":
            if identity.token_visits is None or visit in identity.token_visits:
                return identity.token_role
            return None
        if _matches(identity, self.config.admins):
            return "edit"
        lists = self.visits[visit]
        if lists is None or not lists.listed:
            return self.default_role
        if _matches(identity, lists.editors):
            return "edit"
        if _matches(identity, lists.viewers):
            return "view"
        return None

    def groups_named(self) -> set[str]:
        """The groups the server file names (admins, visits' lists,
        require_group): all of a user's groups that matter just now."""
        lists = [self.config.admins]
        for entry in self.visits.values():
            if entry is not None:
                lists += [entry.viewers, entry.editors]
        named = {e[1:] for entries in lists for e in entries if e.startswith("@")}
        if self.config.oidc and self.config.oidc.require_group:
            named.add(self.config.oidc.require_group)
        return named

    def may_log_in(self, identity: Identity) -> str | None:
        """Why an OIDC user may not log in, or None if they may."""
        oidc = self.config.oidc
        if oidc is None:
            return None
        if oidc.allow == "any":
            if oidc.require_group and oidc.require_group not in identity.groups:
                return f"{identity.username} isn't in the group {oidc.require_group}"
            return None
        lists = [self.config.admins]
        for entry in self.visits.values():
            if entry is not None:
                lists += [entry.viewers, entry.editors]
        if any(_matches(identity, entries) for entries in lists):
            return None
        return f"{identity.username} isn't allowed to use pal"


def client_address(
    peer: str | None, forwarded_for: str | None, behind_proxy: bool | list[Network]
) -> str | None:
    """The client's address: the peer's, or behind a trusted proxy the last
    address in X-Forwarded-For (the one the proxy added)."""
    if not peer or not behind_proxy or not forwarded_for:
        return peer
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    trusted = (
        address.is_loopback
        if behind_proxy is True
        else any(address in net for net in behind_proxy)  # type: ignore[union-attr]
    )
    if not trusted:
        return peer
    last = forwarded_for.split(",")[-1].strip()
    return last or peer


def in_networks(address: str | None, networks: list[Network]) -> bool:
    if not address or not networks:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in networks)


class RateLimit:
    """At most `limit` failures per key in `window` seconds."""

    def __init__(self, limit: int = 10, window: float = 60):
        self.limit = limit
        self.window = window
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        times = self._failures.setdefault(key, deque())
        while times and times[0] < now - self.window:
            times.popleft()
        return times

    def blocked(self, *keys: str) -> bool:
        now = time.time()
        with self._lock:
            return any(len(self._recent(k, now)) >= self.limit for k in keys if k)

    def fail(self, *keys: str) -> None:
        now = time.time()
        with self._lock:
            for key in keys:
                if key:
                    self._recent(key, now).append(now)


# OIDC


class OidcError(Exception):
    """A login that can't go ahead, with a message for the login page."""


def safe_next(value: str | None) -> str:
    """A same-origin path to go to after logging in, else /."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(c) < 32 for c in value):
        return "/"
    return value


def _jwt_payload(token: str) -> dict:
    try:
        payload = json.loads(_unb64(token.split(".")[1]))
    except (IndexError, ValueError) as e:
        raise OidcError("The identity provider sent an unreadable ID token") from e
    if not isinstance(payload, dict):
        raise OidcError("The identity provider sent an unreadable ID token")
    return payload


def _loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_endpoint(name: str, url: object) -> str:
    """An endpoint from discovery: https, or http only to this host (a
    test IdP), since the ID token's signature isn't checked: TLS is what
    vouches for the token endpoint's answer."""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError(f"its {name} isn't a URL")
    if url.startswith("http://") and not _loopback(url):
        raise ValueError(f"its {name} isn't https: {url}")
    return url


def _json_object(response: httpx.Response, what: str) -> dict:
    try:
        data = response.json()
    except ValueError as e:
        raise OidcError(f"The identity provider sent an unreadable {what}") from e
    if not isinstance(data, dict):
        raise OidcError(f"The identity provider sent an unreadable {what}")
    return data


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


@dataclass
class LoggedIn:
    username: str
    name: str | None
    email: str | None
    groups: list[str]
    id_token: str


@dataclass
class OidcClient:
    """The authorization code flow with PKCE, as ssx-live's (services/oidc.rs).

    The ID token comes straight from the token endpoint over TLS, so (OIDC
    Core 3.1.3.7) its issuer is validated by TLS rather than its signature:
    its payload's iss, aud, exp and nonce are checked."""

    config: OidcConfig
    transport: httpx.BaseTransport | None = None
    timeout: float = 10
    metadata: dict | None = None
    error: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _http(self) -> httpx.Client:
        return httpx.Client(
            transport=self.transport, timeout=self.timeout, follow_redirects=False
        )

    def client_secret(self) -> str | None:
        path = self.config.client_secret_file
        return path.read_text().strip() if path else None

    def discover(self) -> dict:
        """The provider's metadata, fetched once (retried on each login until
        it works)."""
        with self._lock:
            if self.metadata is not None:
                return self.metadata
            url = f"{self.config.issuer}/.well-known/openid-configuration"
            try:
                with self._http() as http:
                    response = http.get(url)
                    response.raise_for_status()
                    metadata = response.json()
                if not isinstance(metadata, dict):
                    raise ValueError("not a JSON object")
                self._check_metadata(metadata)
            except Exception as e:  # noqa: BLE001
                self.error = f"Single sign-on unavailable: {url}: {e}"
                logger.warning(self.error)
                raise OidcError(
                    "The login service can't be reached just now; try again shortly"
                ) from e
            self.metadata = metadata
            self.error = None
            logger.info("Discovered the OIDC provider at %s", self.config.issuer)
            return metadata

    def _check_metadata(self, metadata: dict) -> None:
        # OIDC Discovery 4.3: the issuer it gives must be the one asked for
        issuer = metadata.get("issuer")
        if not isinstance(issuer, str) or issuer.rstrip("/") != self.config.issuer:
            raise ValueError(f"it says its issuer is {issuer!r}")
        for key in ("authorization_endpoint", "token_endpoint"):
            if key not in metadata:
                raise ValueError(f"no {key}")
            _check_endpoint(key, metadata[key])
        for key in ("userinfo_endpoint", "end_session_endpoint"):
            if key in metadata:
                _check_endpoint(key, metadata[key])
        methods = metadata.get("code_challenge_methods_supported")
        if isinstance(methods, list) and "S256" not in methods:
            raise ValueError("it doesn't support PKCE with S256")

    @property
    def issuer(self) -> str:
        """The issuer exactly as the provider spells it (ID tokens' iss)."""
        return (self.metadata or {}).get("issuer") or self.config.issuer

    def _client_auth(self, metadata: dict, data: dict) -> httpx.Auth | None:
        """Authenticate at the token endpoint (RFC 6749 2.3.1): HTTP Basic
        with form-encoded credentials, or in the body if that is all the
        provider supports; a public client just names itself."""
        secret = self.client_secret()
        if not secret:
            data["client_id"] = self.config.client_id
            return None
        methods = metadata.get("token_endpoint_auth_methods_supported")
        if (
            isinstance(methods, list)
            and "client_secret_basic" not in methods
            and "client_secret_post" in methods
        ):
            data["client_id"] = self.config.client_id
            data["client_secret"] = secret
            return None
        quote = urllib.parse.quote_plus
        return httpx.BasicAuth(quote(self.config.client_id), quote(secret))

    def start(self, redirect_uri: str, next_path: str) -> tuple[str, dict]:
        """The IdP's login URL, and the state to keep in a signed cookie."""
        metadata = self.discover()
        verifier, challenge = _pkce()
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": self.config.client_id,
                "redirect_uri": redirect_uri,
                "scope": " ".join(self.config.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        endpoint = metadata["authorization_endpoint"]
        sep = "&" if "?" in endpoint else "?"
        return f"{endpoint}{sep}{query}", {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "next": next_path,
            "exp": time.time() + STATE_SECONDS,
        }

    def finish(self, code: str, pending: dict, redirect_uri: str) -> LoggedIn:
        """Exchange the code for tokens and read who logged in."""
        metadata = self.discover()
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": pending["verifier"],
        }
        auth = self._client_auth(metadata, data)
        try:
            with self._http() as http:
                response = http.post(
                    metadata["token_endpoint"],
                    data=data,
                    auth=auth or httpx.USE_CLIENT_DEFAULT,
                    headers={"Accept": "application/json"},
                )
                if response.status_code != 200:
                    logger.warning(
                        "OIDC token exchange failed: %s %s",
                        response.status_code,
                        response.text[:500],
                    )
                    raise OidcError("The identity provider refused the login")
                tokens = _json_object(response, "token response")
                id_token = tokens.get("id_token")
                if not isinstance(id_token, str) or not id_token:
                    raise OidcError("The identity provider sent no ID token")
                claims = self._check(_jwt_payload(id_token), pending["nonce"])
                access_token = tokens.get("access_token")
                if (
                    self.config.username_claim not in claims
                    and metadata.get("userinfo_endpoint")
                    and isinstance(access_token, str)
                    and str(tokens.get("token_type", "Bearer")).lower() == "bearer"
                ):
                    info = http.get(
                        metadata["userinfo_endpoint"],
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Accept": "application/json",
                        },
                    )
                    if info.status_code == 200:
                        extra = _json_object(info, "userinfo answer")
                        # OIDC Core 5.3.2: only if it's about the same user
                        if extra.get("sub") == claims["sub"]:
                            claims = {**extra, **claims}
                    else:
                        logger.warning(
                            "OIDC userinfo failed: %s %s",
                            info.status_code,
                            info.text[:500],
                        )
        except httpx.HTTPError as e:
            logger.warning("OIDC token exchange failed: %s", e)
            raise OidcError("The login service can't be reached just now") from e
        username = claims.get(self.config.username_claim)
        if not isinstance(username, str) or not username:
            raise OidcError(
                f"The identity provider didn't say who you are: its answer has no "
                f"{self.config.username_claim!r} claim"
            )
        groups: list[str] = []
        if self.config.groups_claim:
            raw = claims.get(self.config.groups_claim) or []
            if isinstance(raw, str):
                raw = [raw]
            if isinstance(raw, list):
                groups = [g.lstrip("/") for g in raw if isinstance(g, str)]
        name = claims.get(self.config.name_claim)
        email = claims.get("email")
        return LoggedIn(
            username=username,
            name=name if isinstance(name, str) else None,
            email=email if isinstance(email, str) else None,
            groups=groups,
            id_token=id_token,
        )

    def _check(self, claims: dict, nonce: str) -> dict:
        """OIDC Core 3.1.3.7, but for the signature (see the class)."""
        if claims.get("iss") != self.issuer:
            raise OidcError("The ID token comes from another issuer")
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud
        if not isinstance(audiences, list) or self.config.client_id not in audiences:
            raise OidcError("The ID token is for another client")
        azp = claims.get("azp")
        if (azp is not None or len(audiences) > 1) and azp != self.config.client_id:
            raise OidcError("The ID token is for another client")
        exp = claims.get("exp")
        if not isinstance(exp, int | float) or isinstance(exp, bool):
            raise OidcError("The identity provider sent an unreadable ID token")
        if exp + CLOCK_LEEWAY < time.time():
            raise OidcError("The ID token has expired")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise OidcError("The identity provider sent an unreadable ID token")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError("The ID token doesn't match this login")
        return claims

    def check_response_issuer(self, iss: str | None) -> None:
        """RFC 9207: an authorization response that names its issuer must
        name this one (against mix-up with another provider)."""
        if iss is not None and iss != self.issuer:
            raise OidcError("That login came from another identity provider")

    def logout_url(self, id_token: str | None, after: str) -> str | None:
        """The IdP's end-session URL, if it has one (RP-Initiated Logout)."""
        try:
            # Not yet discovered if the session predates a restart
            metadata = self.discover()
        except OidcError:
            return None
        endpoint = metadata.get("end_session_endpoint")
        if not endpoint:
            return None
        params = {"client_id": self.config.client_id, "post_logout_redirect_uri": after}
        if id_token:
            params["id_token_hint"] = id_token
        sep = "&" if "?" in endpoint else "?"
        return f"{endpoint}{sep}{urllib.parse.urlencode(params)}"
