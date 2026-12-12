# Deploying at PAL

## First hour

1. Find out how files arrive: the rsync mode, whether a run is written
   before or during transfer, and whether any completion marker or checksum
   list exists. Set `readiness` accordingly. If the h5 header records the
   number of images, set `readiness.expected_frames_path`.
2. Run `pal check` and fix every warning.
3. Copy one real h5 somewhere private and test conversion and processing:
   ```sh
   uv run pal rayonix2nxs 0000001.h5 -o 0000001.nxs
   dials.import 0000001.nxs && dials.image_viewer imported.expt
   ```
   The converter prints the pixel size, distance and beam centre it used.
   The file's distance is not trusted: set the measured one in
   `nexus.distance` (mm, by run range; the web UI's Config → Distance page),
   which jobs give to dials.import (`geometry.detector.distance`) unless a
   refined `geometry` covers the run. pal makes each run's .nxs once, as
   soon as the run is ready, with the best values known then (refined geometry, else
   `nexus.distance`, else the file's); `pal nexus RUNS` makes it now, to check
   before confirming anything.
   To try another beam centre, `-b FAST,SLOW` sets it in pixels and
   `--beam-shift=DF,DS` moves it from the stored one (`--shift-from panel`
   to move it from the image centre instead).
4. Start with `backend.kind: dry-run`, confirm one run, and read its script
   with `pal render integrate run:N`. Switch to `condor` (or `slurm`) when it looks right.

## Running pal

pal needs Python 3.12+ and `uv`:

```sh
git clone --recurse-submodules <repo> /pal/data/orville/SOFTWARE/pal-beamtime
cd /pal/data/orville/SOFTWARE/pal-beamtime && uv sync --extra rabbitmq
cd frontend && npm ci && npm run build      # the web UI, into src/pal/web/dist/
```

The web UI needs Node 20+ and npm registry access to build (both checked on
the analysis machine, 2026-11). The image viewer, diffrant, is a git
submodule (`frontend/lib/diffrant`), so cloning needs GitHub access; without
it, copy the submodule's files across. After each `git pull`, run
`git submodule update --init` too, and rebuild if either touched `frontend/`; the server picks up a new build without a restart. If a build
isn't possible on site, build it elsewhere and copy `src/pal/web/dist/` across:
nothing at runtime needs Node.

Characterise runs `quicken screen` (../quickening). Build it there
(`pixi run build`, which links HDF5 statically for RHEL 7) and point
`software.quicken` at it, e.g. `../quickening/target/release/quicken`
(relative to `pal.yaml`). Because that path is under a `target/<something>`
directory, which every rebuild replaces, pal doesn't run it directly: before
submitting a job it copies it to `proc/.pal-bin/quicken-<hash>` (once per
build, logged), waits while the file is still changing (a build under way),
and checks the copy runs. Running jobs keep their copy, so quicken can be
rebuilt at any time. Delete old copies there by hand when no job uses them.
A quicken anywhere else is run as it is. Each job records its build
(`inputs.quicken`) and version (`quicken_version.txt`).

Keep `pal.yaml` in git and the SQLite database on local disk (not NFS/GPFS).
Run the server in tmux or under supervisord:

```ini
[program:pal]
command=/pal/data/orville/SOFTWARE/pal-beamtime/.venv/bin/pal serve -c /path/to/pal.yaml
autorestart=true
redirect_stderr=true
stdout_logfile=%(here)s/logs/pal.log
```

It binds to 127.0.0.1; reach it with `ssh -L 8000:localhost:8000 <host>`.

If a long-running process isn't possible, run `pal tick -c pal.yaml` from cron
every minute instead (condor or slurm backend only) and use the CLI for everything
else. Frontend jobs (`characterise.cluster: frontend`) work there too: a tick
starts them detached and a later tick on the same host picks up the result.

Restarting the server is safe: condor, slurm and frontend jobs keep running and are
picked up again. Jobs of the `local` backend are marked failed on restart.

The visit's pages are at `/<visit name>/`; `/` lists the visits served. When the
visit ends, turn off file watching in Settings (`server.watch: false`), and
once its runs are settled, lock them there (`server.runs_locked: true`) so
nobody changes their samples, tags, marks or confirmation by mistake.
To serve several visits from one server, list their configs in a visits
file and run `pal serve --visits visits.yaml` (README, "Several visits").
Put the cluster settings (`backend:`, `frontend:`) in the visits file rather
than each `pal.yaml`, so one cap covers every visit's jobs; edits to it are
picked up without a restart. With cron, use `pal tick --visits visits.yaml`.

### Logging in

To make people log in, add an `auth` section to the visits file (README,
"Logging in"); serve even a single visit that way. With local users:

```sh
pal user add abc12345 --display "Ann Example" --visits visits.yaml   # asks for the password
pal user add def45678 --group sfx-team --visits visits.yaml
```

and list them under `admins` or each visit's `viewers`/`editors`. The keys
and hashes go in `auth/` next to the visits file (mode 0600); keep that out of
git, and keep the visits file free of secrets, as it may be shown or copied.

With Keycloak (`mode: oidc`), register a confidential client with the
standard flow and PKCE (S256), the redirect URI `<public_url>/auth/callback`,
and `<public_url>/` as a valid post-logout redirect URI; put its secret in
`auth/oidc-secret`. The facility's realm gives the username as `fedid`; a
stock Keycloak needs a "User Attribute" protocol mapper adding the
attribute to the ID token and userinfo (tests/keycloak/pal-realm.json is a
working example), or `username_claim: preferred_username`. If the
provider can't be reached at startup, a banner says so and each login
tries again.

Set `public_url` to the address in people's browsers. Behind a reverse proxy
on this host, set `behind_proxy: true` as well; the client address is then
read from X-Forwarded-For. **Don't put 127.0.0.1 in `trusted_networks`**
while people use `ssh -L` or a proxy on the same host: their connections
come from 127.0.0.1 and would skip the login.

## In a container or on Kubernetes

The `Dockerfile` builds an image with the web UI built in (a 381 MB image on
Python 3.14 slim, as uid 10001, with tini as init):

```sh
git submodule update --init
git describe --tags --always --dirty | sed -E 's/-([0-9]+)-g/.\1-g/' > APP_VERSION   # optional
podman build -t pal .                       # or docker build
```

GitHub Actions (`.github/workflows/image.yml`) builds it on every push and
pull request and publishes it to `ghcr.io/ndevenish/pal-beamtime`: `latest`
and `main` from main, `X.Y.Z` and `X.Y` from a `vX.Y.Z` tag, and
`sha-<commit>` for each. The package is private until made public in its
GitHub settings; otherwise give the cluster an `imagePullSecrets` entry.

It runs `pal serve --visits /etc/pal/visits.yaml` on port 8000. The image
has no processing software and no HTCondor client: jobs run on the backend
(`condor` needs `condor_submit` and its config, so build on top of this
image for that), and characterise's frontend jobs need quicken mounted at
the path the config names.

`chart/` deploys it with Helm. The visits file goes in `values.yaml` under
`visitsFile` and the visits' directories come in through `extraVolumes`, at
the paths the visits file uses; the pod's user (`podSecurityContext`) must be
one that can write them. Put the OIDC client secret in a Secret and name it:

```sh
kubectl create secret generic pal-oidc --from-file=client-secret=./oidc-secret
helm install pal ./chart -f my-values.yaml --set oidc.existingSecret=pal-oidc
```

The chart points `auth.oidc.client_secret_file` at the mounted Secret, and
the session key, users and tokens files at a small persistent volume (the
session key can come from a Secret too: `sessionKey.existingSecret`). Make
tokens with `kubectl exec deploy/pal -- pal token create ... --visits
/etc/pal/visits.yaml`. Behind the ingress, set `behind_proxy` to the ingress
controller's pod network. There is only ever one replica, replaced rather
than rolled on upgrade, and a change to the visits file restarts it.

## ssx-live (optional)

ssx-live needs the `pal-support` branch, which adds:

| Variable | Purpose |
| --- | --- |
| `SSX_LIVE_BEAMLINE=pal` | Subscribe to `beamlines.pal.#` (matches `features.beamline`) |
| `HITFIND_ROOT=<visit root>/processed/hitfind_results` | Where results files are (matches `visit.hitfind_results`) |
| `SSX_LIVE_NO_ZOCALO=1` | Run without RabbitMQ: pages update on reload, not live |

and lets full-access (e.g. `--anonymous`) users read sessions not named in
Diamond's scheme. Point it at pal (without `auth` in the visits file, the
tokens below are ignored):

```sh
SSX_LIVE_NO_ZOCALO=1 SSX_LIVE_BEAMLINE=pal \
HITFIND_ROOT=/pal/data/.../processed/hitfind_results \
DCSERVER_URL=http://127.0.0.1:8000/dcserver/ DCSERVER_TOKEN=unused \
EXPEYE_URL=http://127.0.0.1:8000/expeye/ EXPEYE_TOKEN=unused \
COOKIE_KEY=$(openssl rand -base64 64 | tr -d '\n') CLIENT_SECRET=unused \
ROOT_URL=http://127.0.0.1:3000/ BIND_ADDR=127.0.0.1:3000 \
ssx-live --anonymous
```

When pal needs a login, give ssx-live an API token: it sends `DCSERVER_TOKEN`
and `EXPEYE_TOKEN` as `Authorization: Bearer ...`, which is what pal expects.
Its sample picker changes annotations, so it needs edit rights on the visit:

```sh
pal token create ssx-live --visit ue_261126_SFX --role edit --visits visits.yaml > ssx-live.token
# then DCSERVER_TOKEN_FILE=ssx-live.token EXPEYE_TOKEN_FILE=ssx-live.token
```

Its `/dcserver` and `/expeye` URLs are the default visit's; another visit's
are `/<visit>/dcserver/` and `/<visit>/expeye/`.

Building ssx-live needs HDF5 with the bitshuffle/lz4 plugins: either the
container image, or `HDF5_DIR` pointing at a conda environment that has them
(the DIALS environment does).

For live updates, run RabbitMQ, set `features.rabbitmq.enabled: true` with a
`url_file`, and give ssx-live a `ZOCALO_CONFIG` whose RabbitMQ section points
at the same broker instead of `SSX_LIVE_NO_ZOCALO`.

The broker needs no setup: pal publishes to the built-in `amq.topic` exchange
and ssx-live declares its own queue. A stock `rabbitmq-server` with its data
kept in a directory you own is enough:

```ini
[program:rabbitmq]
command=rabbitmq-server
environment=RABBITMQ_MNESIA_BASE=%(here)s/rabbitmq,RABBITMQ_LOG_BASE=%(here)s/logs,RABBITMQ_CONFIG_FILE=%(here)s/rabbitmq.conf
autorestart=true
```

with `rabbitmq.conf` containing `listeners.tcp.default = 127.0.0.1:5672`. The
default `guest` user can then connect, but only from the same host. If
ssx-live runs on another machine, create a user instead of opening up `guest`.
Add `rabbitmq_management` to the enabled plugins only if you want its web UI.

Sample names in ssx-live come from `samples` in `pal.yaml`. Choosing a sample
in ssx-live sets that run's annotation in pal; creating new proteins or
crystals in ssx-live is refused (add them to the config).
