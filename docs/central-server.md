# Central server settings and authentication: build spec

Status: agreed requirements (2026-12-11). Step 1 is built (5a70305); step 2 is
built too (commits 9b0b5ff to the docs commit after a0c59c0). Differences from
the text below: `behind_proxy` also takes a list of the proxies' networks
(`true` means a proxy on this host); ssx-live needed no change for tokens, as
it already sends `DCSERVER_TOKEN`/`EXPEYE_TOKEN` as Bearer tokens. Build it in a
worktree, one commit per step below, following CLAUDE.md. Update README.md
("Several visits" and a new "Logging in" section), docs/deploy.md and
CLAUDE.md's Architecture section as each step lands.

## Why

The visits file (`visits.py`, `pal serve --visits`) only lists visits, plus a
shared job cap and host/port. Everything else is per visit, in each
`pal.yaml`. Two things never make sense per visit:

1. **The cluster scheduler.** The limits are about one cluster and one server
   machine, and they are already partly central (`max_in_flight`). Today each
   visit has its own `backend:` (kind, max_in_flight, local_workers, condor
   cpus/memory/avoid_hosts/extra) and `frontend:` (max_in_flight, nproc).
   Frontend jobs of different visits run on the same machine, yet nothing
   limits them together: two visits each with `frontend.max_in_flight: 1` run
   two at once.
2. **Authentication.** There is none. The header's name field
   (`frontend/src/who.tsx`, localStorage) is sent as `who` and is trusted
   as given. The server binds to 127.0.0.1 and people reach it through
   `ssh -L`.

The visits file becomes the *server file*: what one `pal serve` process
serves and how. Keep the name `visits.yaml`, `--visits` and `PAL_VISITS`, and
read every existing visits file unchanged.

## Step 1: central scheduler settings

### Server file

```yaml
# visits.yaml
visits:
  - /data/ue_261126_SFX/proc/pal.yaml
  - ../ue_250512_SFX/proc/pal.yaml
default: ue_261126_SFX
host: 0.0.0.0
port: 8000

backend:                    # same schema as pal.yaml's BackendConfig
  kind: condor
  max_in_flight: 200        # backend jobs of all the visits together
  local_workers: 2
  condor:
    request_cpus: {characterise: 4, integrate: 4, reduce: 20, downstream: 4}
    request_memory: {characterise: 32G, integrate: 16G, reduce: 250G, downstream: 20G}
    avoid_hosts: [pal-wn1005]
frontend:                   # same schema as FrontendConfig
  max_in_flight: 1          # frontend jobs of all the visits together
  nproc: 8
```

- `VisitsFile` gets `backend: BackendConfig | None` and
  `frontend: FrontendConfig | None`, reusing the config.py models.
- The top-level `max_in_flight` stays as a deprecated alias for
  `backend.max_in_flight`. Setting both is an error.
- With `backend:` in the server file, `backend.max_in_flight` is the one
  cap over all visits (`SharedLimit`). It is no longer a per-visit cap
  inside a shared one.
- With `frontend:`, add the same kind of shared limit for frontend jobs
  (generalise `SharedLimit`, or add a second instance that counts each
  scheduler's active frontend jobs). `Scheduler.submit_queued` takes frontend
  slots from it under its lock, as it does for backend slots now.

### Precedence

- **Served from a server file that sets `backend`/`frontend`:** those
  sections replace each visit's own. If a visit's pal.yaml also sets them,
  it gets a warning banner ("backend: set centrally in visits.yaml;
  this file's is ignored"), not an error, so an old config still loads.
  Apply this in one place: a function such as
  `visits.apply_central(config, spec)` that `Engine` calls after every load
  and every config reload (`Engine.step` reloads on mtime).
- **Without a server file** (`pal serve -c pal.yaml`, `pal tick -c`): the
  visit's own sections apply, as now.
- `--backend` on the command line still overrides `kind` (dry-run testing).
- `characterise.max_in_flight` / `max_per_group` stay per visit: they
  are policy about one visit's runs, not about the cluster.

### Reloading the server file

Today the server reads the visits file once, at startup. Re-read it on mtime
change in the background loop (as `Engine` does for pal.yaml) and apply the
scheduler settings and, later, the auth settings live. A change to the
`visits` list, `default`, `host` or `port` needs a restart: show a banner
saying so rather than acting on it. An invalid edit is ignored, the old
settings are kept, and a banner shows the error, as for pal.yaml.

### CLI

- `pal tick --visits FILE` uses the central settings. It should also skip a
  visit whose config won't load, listing it as unavailable, as
  `serve` already does (`cli.py` currently stops at the first bad config).
- Commands that take `-c` and touch the backend (`tick`, anything that
  submits or renders a submit file) take an optional `--visits` (or
  `PAL_VISITS`) to pick up the central settings for that visit.

### UI

- Wherever the UI shows backend settings (config Overview, Jobs, Stale,
  Visits pages; `max_in_flight` in api.py's status models), show the central
  values and say they come from the server file.
- The raw config editor keeps editing pal.yaml only. Optionally, an admin
  (step 2) edits the server file's `backend.condor.avoid_hosts` and limits
  from the Visits page. That part can wait.

### Tests

- A visit's `backend` is overridden, with a banner, when the server file sets one.
- The frontend limit is shared across two visits (two engines with
  `frontend.max_in_flight: 1` submit one frontend job between them).
- The old top-level `max_in_flight` still works; setting both it and
  `backend.max_in_flight` is an error.
- A live reload of the server file changes the limits; a change to the
  visits list gives a restart banner.
- `pal tick --visits` with one broken config ticks the others.

## Step 2: authentication and per-visit access

### Requirements (decided)

- Auth is set once, in the server file, for every visit.
- Modes, in order of building:
  1. `none`: as now, with the typed name and no login. This is the default,
     so existing setups and `pal demo` are unchanged.
  2. `password`: one shared password. The login asks only for the
     password. Names work as now: the header's editable name field
     (`who.tsx`) is sent as `who` and recorded as given, and people can
     change it at any time.
  3. `users`: a local users file with per-user hashed passwords. The login
     asks for username and password; the username is what `who` records.
  4. `oidc`: single sign-on (Keycloak for testing; the facility's IdP in
     production, which returns a unique username in the claim `fedid`).
     Who may use pal is either anyone the IdP authenticates (optionally
     limited to a group), or a local list of approved usernames matched
     against a configured claim.
- When auth is on, everything needs a login: pages, `/api`, `/dcserver`,
  `/expeye`, the structure viewers, image data and job logs. The login
  page and the static assets it needs are the only exceptions.
- Access is per visit: lists of who may view and who may edit each visit,
  plus admins for all visits (users and oidc modes; see below for
  password mode).
- Non-browser clients (ssx-live, scripts) use API tokens. In addition,
  requests from configured trusted networks may skip auth (see the
  warning below).

### Server file

```yaml
auth:
  mode: oidc                     # none | password | users | oidc
  secret_file: auth/secret       # HMAC key for session cookies; made (0600) if missing
  session_hours: 12
  public_url: https://pal.example.org   # for OIDC redirects and Secure cookies; needed behind a proxy or tunnel
  admins: [abc12345]             # usernames (or @group) with every right on every visit

  # mode: password
  password_file: auth/password   # one scrypt hash, written by `pal auth set-password`

  # mode: users
  users_file: auth/users.yaml    # written by `pal user add/passwd/remove`

  # mode: oidc
  oidc:
    issuer: https://keycloak.example.org/realms/pal   # discovery: {issuer}/.well-known/openid-configuration
    client_id: pal
    display_name: Keycloak       # login button: "Log in with <display_name>"
    client_secret_file: auth/oidc-secret
    scopes: [openid, profile, email]
    username_claim: fedid        # unique, stable username; preferred_username for stock Keycloak
    name_claim: name             # display name
    groups_claim: groups         # optional; enables @group entries in the lists
    allow: listed                # any | listed: listed = only usernames/@groups named somewhere in auth
    require_group: null          # with allow: any, optionally only members of this group

  tokens_file: auth/tokens.yaml  # API tokens, hashed; written by `pal token create/revoke`
  trusted_networks: []           # CIDRs that skip auth entirely, e.g. [10.1.2.3/32]; empty by default
  behind_proxy: false            # trust X-Forwarded-For/-Proto from the proxy's address

visits:
  - config: /data/ue_261126_SFX/proc/pal.yaml
    viewers: ["@sfx-team", xyz98765]
    editors: [abc12345, def45678]
  - ../ue_250512_SFX/proc/pal.yaml   # plain path: only admins (or auth.default_access)
default_access: null             # null | view | edit: what any logged-in user gets on a visit with no lists
```

- A `visits` entry is either a path (as now) or a mapping with `config` and
  optional `viewers` / `editors` lists. An editor can also view.
- Secrets never go in the server file itself: hashes, the cookie key and the
  OIDC client secret live in files referenced from it. The UI may show the
  server file, and config history may keep copies, as with
  `RabbitMQConfig.url_file`. Relative paths are relative to the server file.
- The users, tokens and password files are re-read on mtime change. A change
  of `mode` or `oidc` needs a restart: show the banner from step 1.
- In `password` mode there is no verified identity, so `admins` and the
  `viewers`/`editors` lists can't apply: everyone with the password gets
  `default_access` on every visit, which defaults to `edit` in this mode
  (`view` makes the password a read-only gate; the server-wide admin
  features are unavailable). Lists or `admins` in password mode are a
  config error. API tokens keep their own visits and role.
- Auth needs a server file. Plain `pal serve -c pal.yaml` is always
  `none`; serve one visit through a one-entry server file to protect it.

### Roles

- **view:** every GET (and HEAD) under that visit, including the unprefixed
  routes when it is the default visit, its `/dcserver` and `/expeye` GETs,
  logs, images, structure files and the log stream.
- **edit:** everything else on that visit: annotate, confirm, mark, config
  edits and commits, notes, reprocess/resubmit, hold/promote/boost, XES
  calibrate/apply/drop, settings switches (watch, runs_locked), and the
  DCServer sample PATCH.
- **admin:** edit on every visit, plus anything server-wide (step 1's
  optional central-settings editing, and viewing the users and tokens).
- `/api/visits` (the visits list at `/`) lists only the visits the user can
  view. A visit you can't view returns 404 rather than 403, so its name
  isn't revealed.

Enforce this in one dependency or middleware that knows each route's visit
(the prefix, or the default visit for unprefixed routes) and method. Don't
add checks inside handlers. Test it by walking `app.routes`: every non-GET
route must need edit, and every route must need at least view, except an
explicit allowlist (`/auth/*`, `/api/version`, assets). That way a route added
later can't slip through unprotected.

### Identity and `who`

- When auth is on, the server sets `who` to the authenticated username for
  every change it records (annotation log, config history, jobs' held-by,
  notes, ...) and ignores the `who` in the request body. For a token it is
  `token:<name>`.
- The exception is `password` mode: the session only proves someone knows
  the password, so the server takes `who` from the request body as in
  `none` mode.
- New `GET /api/me` returns the mode, username, display name, whether the
  user is an admin, and, per visit, `can_view` / `can_edit`, plus the logout
  URL. In `none` and `password` modes it has no username, and the frontend
  uses the typed name as now (password mode adds the Log out item).

### Sessions

- A session is a signed cookie (`pal_session`): HMAC-SHA256 with the key in
  `auth.secret_file`, holding username, display name, groups, issued-at and
  expiry. The cookie is HttpOnly and SameSite=Lax, and Secure when
  `public_url` is https. There is no server-side session store. Use the
  standard library (`hmac`, `hashlib`, `secrets`, `base64`, `json`);
  itsdangerous isn't a dependency.
- CSRF: rely on SameSite=Lax, and also require
  `Content-Type: application/json` on non-GET API requests, which a
  cross-site form can't send without a CORS preflight that pal never
  approves. Check which endpoints take other content types (file uploads, if
  any) and give those an explicit header check.
- The OIDC state, nonce and PKCE verifier live in a short-lived signed cookie
  of their own.

### Endpoints

- `GET /auth/login?next=...`: the login page (below). `next` must be a
  same-origin path (starts with `/`, not `//`), else it is dropped for `/`.
  In password and users modes `POST /auth/login` checks the credentials.
- `GET /auth/oidc/start?next=...`: oidc mode only. Sets the state cookie and
  redirects to the IdP. The login page's button points here; nothing
  redirects to the IdP without a click.
- `GET /auth/callback`: the OIDC code exchange (code flow + PKCE).
- `POST /auth/logout`: clears the cookie, and in oidc mode redirects to the
  IdP's `end_session_endpoint` with `client_id`, `id_token_hint` and
  `post_logout_redirect_uri` (`public_url` + `/`) if the provider has one.
- Unauthenticated requests: pages redirect to `/auth/login?next=<path>`;
  `/api`, `/dcserver` and `/expeye` get 401 JSON. The frontend's
  openapi-fetch client (`api/client.ts`) sends a 401 to the login page,
  keeping the current path in `next`.

### Login page

The front page anyone not logged in lands on, modelled on ssx-live's
`LoginScreen` (`ssx/live/frontend/src/AppContent.tsx`): a centred card on a
dark diagonal gradient (`linear-gradient(135deg, #2c3e50, #34495e)`), the
logo at the top of the card at its full width, and below it the login
controls.

- **Logo:** Marv (`~/Marv_wide.jpg`, 1376×768, 770 KB). Check in a resized
  copy, as ssx-live does with `frontend/public/logo-large.webp`: about 800 px
  wide, WebP (or JPEG if WebP is a nuisance), well under 100 KB, as
  `src/pal/web/auth_static/marv.webp`, served at
  `/auth/static/marv.webp`. Alt text "PAL Marv". Make sure the wheel
  includes it (it is package data, like `jobtools/`). Don't put it in the
  Vite build: the page must work without the frontend built.
- **Server-rendered**, one small HTML template with inline CSS: no SPA, no
  MUI, no external fonts or scripts. `/auth/static/*` and `/auth/login` are
  on the route walk's allowlist.
- **oidc mode:** a single large "Log in with Keycloak" button (the label
  follows a configurable `oidc.display_name`, default "Keycloak", so
  production can say the facility's name) linking to
  `/auth/oidc/start?next=...`. This is the landing page; pages don't jump
  straight to the IdP, so people see where they are first, as in ssx-live.
- **users mode:** username and password fields and a Log in button in the
  same card. A failed login re-renders the page with an error under the
  logo and the username kept.
- **password mode:** just the password field and a Log in button. The name
  is set afterwards, as now, in the header's name field (it is still
  prompted for there if empty, as in `none` mode).
- **Errors:** a callback failure (state mismatch, IdP `error=`, missing
  username claim, not allowed) comes back to this page with a short message
  in the card, not a bare error response, and never auto-retries. ssx-live
  redirects a failed exchange straight back to `/auth/login`; with an
  automatic redirect that would loop silently.
- When already logged in, `/auth/login` redirects to `next`.
- Below the button, the visit names are *not* shown (they'd reveal visits
  to anonymous users); a footer line with the pal version is fine.

### Passwords

- Hash with `hashlib.scrypt` (n=2**15, r=8, p=1, 16-byte salt), stored as
  `scrypt$n$r$p$salt$hash`. Compare with `hmac.compare_digest`.
- Users file: a YAML mapping
  `username: {hash: ..., name: Display Name, groups: [..]}`, written
  atomically by `pal user add NAME [--display ...] [--group ...]` (prompts
  twice), `pal user passwd NAME` and `pal user remove NAME`, with
  `--visits FILE` to find it.
- Rate-limit failed logins per username (users mode) and per address in memory (for
  example 10 a minute), and log failures.

### OIDC

ssx-live is the reference for how our Keycloak behaves; pal's flow should
match it except where noted. Its code is in `ssx/live/backend/src/`:
`services/oidc.rs` (client, discovery, token exchange, logout URL) and
`routes/auth.rs` (`/auth/login`, `/auth/callback`, `/auth/logout`,
`/api/auth/me`). What it does:

- `KEYCLOAK_URL` is the realm URL (e.g. `http://localhost:8080/realms/master/`
  in its dev `.env`), with the trailing `/` trimmed, used as the issuer for
  discovery. pal's `oidc.issuer` is the same value; trim it the same way.
- Confidential client (`CLIENT_ID`/`CLIENT_SECRET`, client `ssx-live`),
  redirect URI `ROOT_URL` + `auth/callback`. pal: `public_url` +
  `/auth/callback`; register it on the Keycloak client.
- Authorization code flow with PKCE S256, a random state (CSRF token) and
  nonce, scopes `openid profile email`. State, nonce and verifier go in a
  5-minute HttpOnly SameSite=Lax cookie (`auth`), the `redirect_to` path in
  another; the callback checks the returned state against the cookie and
  removes it. pal keeps `next` in the same signed state cookie.
- The facility's realm returns the username as a top-level `fedid` claim in
  the ID token (ssx-live's `DiamondClaims`). ssx-live falls back to
  `preferred_username`, then `email`, then `sub`. pal does *not* fall back
  (see below): usernames are matched against the access lists, and a
  fallback value could look like someone else's fedid.
- Display name from `name`; email kept too.
- It verifies the ID token's signature (openidconnect crate, JWKS) and the
  `at_hash`. pal may rely on TLS instead (next point), but this is what
  "matches ssx-live" would add if a JWT library becomes acceptable.
- It keeps the raw ID token in its own cookie, path `/auth/logout`, solely
  as the `id_token_hint` for logout. pal does the same (a separate
  `pal_id_token` cookie with that path), rather than bloating `pal_session`.
- Logout clears the cookies and redirects to the discovered
  `end_session_endpoint` with `client_id`, `post_logout_redirect_uri` =
  `ROOT_URL` and `id_token_hint`, or to `/` if the provider has none. Add
  pal's `public_url` + `/` to the client's valid post-logout redirect URIs.
- Its front page shows a "Log in with Keycloak" button when `/api/auth/me`
  returns null (see Login page).

pal's own rules:

- Discover endpoints from `{issuer}/.well-known/openid-configuration` at
  startup, with httpx (already a dependency). If the issuer is unreachable,
  retry on the next login rather than failing startup, and show a banner.
- After the code exchange, the ID token comes straight from the token
  endpoint over TLS, so per OIDC Core 3.1.3.7 the issuer may be validated by
  TLS instead of by the signature. Decode its payload and check `iss`,
  `aud` (contains client_id), `exp` and `nonce`. If a JWT library is added
  later, verify the signature against `jwks_uri` as well.
- Take the username from `username_claim`, from the ID token or else the
  userinfo endpoint. Keycloak only puts custom attributes such as `fedid`
  into tokens through a protocol mapper (see below). If the claim is
  missing, refuse the login and say which claim is missing.
- `allow: listed`: the username, or one of its groups, must be in
  `admins` or in some visit's `viewers` or `editors`. `allow: any`: any
  authenticated user (who still sees only visits whose lists include them,
  or `default_access`).

### API tokens

- `pal token create NAME [--visit V ...] [--role view|edit]` prints a
  random token once (`secrets.token_urlsafe(32)`) and stores only its
  SHA-256 in `tokens_file` with name, visits, role and created time.
  `pal token list` and `pal token revoke NAME`.
- Clients send `Authorization: Bearer <token>`. ssx-live (its pal-support
  branch) needs a setting for it: update ssx-live's README/env table
  in docs/deploy.md (`PAL_TOKEN` or similar). Its contract tests against
  `pal fixtures` are unaffected.

### Trusted networks: a warning to document

Requests from `trusted_networks` skip auth. **Never list 127.0.0.1 while
people reach pal through `ssh -L`**: a tunnelled connection arrives from
127.0.0.1, so it would bypass auth. The same applies to a reverse proxy on
the same host. Behind a proxy, set `behind_proxy` and take the client
address from X-Forwarded-For, but only when the immediate peer is the
proxy. For ssx-live on the same host, prefer a token.

### Frontend

- In users and oidc modes, the header shows the user's display name and a
  Log out item instead of the editable name field (`who.tsx`). `who` is
  still sent; the server ignores it.
- In password mode, the header keeps the editable name field exactly as in
  `none` mode, plus a Log out item.
- Hide edit controls on visits where `can_edit` is false, as
  `components/RunsLocked.tsx` does for locked runs, with a short "view
  only" note. The server enforces it regardless.
- The visits list (`pages/Visits.tsx`) and the header's visit switcher show
  only the visits the user can view.
- localStorage keys that hold per-user state (`datasetFavorites.ts` keys by
  `who`) should key by the authenticated username in users and oidc modes,
  and by the typed name as now in none and password modes.
- EventSource/stream endpoints and the molview/moorhen iframes are
  same-origin, so the cookie covers them. Check that each one still works
  after login.

### Testing

Unit and API tests (TestClient) for each mode, with no network:

- Session signing: a tampered or expired cookie is rejected.
- The scrypt hash format round-trips.
- Password mode records the `who` from the request body, and changing it
  between requests is honoured; users mode ignores the body's `who`.
- Login, logout and the `next` redirect, including refusing an off-site
  `next`.
- The route walk described under Roles.
- 404 for a visit the user can't view; `/api/visits` filtered.
- Tokens: a revoked token, the wrong visit and a view-only token on a POST
  are all refused.
- Trusted networks, and X-Forwarded-For handled only with `behind_proxy`.
- OIDC against a fake IdP: a small in-process app mounted with
  `httpx.MockTransport` that serves discovery, token and userinfo, with
  checks for a wrong nonce, the wrong aud, an expired token and a missing
  `fedid`.

An end-to-end test against a real Keycloak, skipped without an env var such as
`PAL_TEST_KEYCLOAK=http://localhost:8080`:

```sh
docker run -d --name pal-kc -p 8080:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \
  -v "$PWD/tests/keycloak:/opt/keycloak/data/import" \
  quay.io/keycloak/keycloak:26.0 start-dev --import-realm
```

`tests/keycloak/pal-realm.json` (checked in) holds:

- realm `pal` and a confidential client `pal` with standard flow and PKCE
  S256, redirect URI `http://127.0.0.1:8000/auth/callback`, and a known test
  secret;
- a user profile attribute `fedid`, with a "User Attribute" protocol mapper
  putting it into the ID token and userinfo as `fedid`;
- a "Group Membership" mapper as `groups` (full path off);
- users `alice` (fedid `abc12345`, group `sfx-team`) and `bob` (fedid
  `def45678`, no group), with known passwords.

The test drives the login with httpx: GET `/auth/oidc/start`, follow the
redirect to Keycloak, post
the login form, follow back to `/auth/callback`, and then check `/api/me`
and the per-visit access for alice and bob. Do the same by hand in a browser
once, with `pal serve --visits` and a two-visit `pal demo` setup, checking
logout too.

## Constraints

- **The PAL host** (CentOS 7, glibc 2.17) can't re-lock: any non-frozen uv
  command there rewrites uv.lock. Do any `uv lock` on the build machine.
  Prefer no new Python dependencies: everything above needs only the
  standard library and httpx. If one is added after all (for example a JWT
  library), it must install on the PAL host with
  `uv sync --frozen --no-install-package gemmi --no-install-package h5py --no-install-package numpy`.
  That means a pure-Python wheel, or a manylinux2014 one at most.
- `ty` is pinned; keep `uv run ty check --error-on-warning src tests`, mypy
  and ruff clean, and regenerate `frontend/src/api/schema.d.ts`
  (`npm run gen:api`) after API changes.
- In `none` mode, with a visits file that sets neither `backend` nor
  `auth`, behaviour must be unchanged: existing tests pass without edits,
  `pal demo` works as before, and ssx-live's unauthenticated access keeps
  working.

## Order of commits

1. `VisitsFile` with `backend`/`frontend`, `apply_central`, banners, and
   the `max_in_flight` alias.
2. A shared frontend limit.
3. Live reload of the server file, and the restart banner.
4. `pal tick --visits` skips broken configs; `--visits` on the backend commands.
5. UI shows central backend settings.
6. The auth config model, the `visits` entry mapping form, and the
   secret/password/users/tokens files with their CLI commands.
7. Sessions, `/auth/*` and the login page with the Marv logo for the
   password and users modes, the access
   dependency with the route-walk test, and `/api/me`.
8. Frontend: login redirect on 401, user display and logout, view-only mode,
   and filtered visits.
9. API tokens and trusted networks; the ssx-live notes.
10. OIDC, with a fake-IdP test, the Keycloak realm and the e2e test.
11. README, deploy.md and CLAUDE.md.
