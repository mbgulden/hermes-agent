---
name: verify-hermes-dashboard
description: "Drive and verify the Hermes Agent web dashboard served by hermes-dashboard.service on webtop-hermes (loopback :9119). Use when a change touches the dashboard (hermes_cli/web_server.py, hermes_cli/web_dist/, plugins/*/dashboard, the systemd unit) and a scripted proof of the real UI + API behavior is needed."
---

# Verify Hermes Dashboard

This skill drives the live Hermes Agent dashboard the way a user does: read the
systemd unit, hit the loopback port, fetch the SPA shell and the key `/api/*`
endpoints, and capture evidence. The dashboard is a FastAPI web server (`hermes_cli/web_server.py`)
serving a prebuilt React SPA (`hermes_cli/web_dist/`, not git-tracked — built into
the checkout). All routes under `/` except `/api/*` return the SPA shell; the real
user behavior lives in `/api/*` endpoints and the WebSocket event stream.

CONFIRMED LIVE FACTS (verified 2026-10-25 on webtop-hermes, do not re-guess):

- Service: `hermes-dashboard.service` (systemd, enabled, active, User=ubuntu, Restart=always, RestartSec=3)
- Unit file: `/etc/systemd/system/hermes-dashboard.service`
- ExecStart: `/home/ubuntu/.local/share/pipx/venvs/hermes-agent/bin/python -c "from hermes_cli.web_server import start_server; start_server(host='127.0.0.1', port=9119, open_browser=False)"`
- Bind: `127.0.0.1:9119` (loopback only; no public bind)
- WorkingDirectory: `/home/ubuntu`; process cwd (pid 1359): `/home/ubuntu`
- Environment: `HERMES_HOME=/home/ubuntu/.hermes`, `PYTHONUNBUFFERED=1`,
  `PATH=/home/ubuntu/.local/bin:/usr/local/bin:/usr/bin:/bin`,
  `HERMES_DASHBOARD_SESSION_TOKEN=<secret — read from unit env, never print>`
- Served root: `hermes_cli/web_dist/` of the editable install →
  `/home/ubuntu/work/hermes-agent-fork/hermes_cli/web_dist/`
  (pipx venv is an editable install: `__editable__.hermes_agent-0.17.0.pth` maps
  `hermes_cli` → `/home/ubuntu/work/hermes-agent-fork/hermes_cli`)
- Page title (served `/`): `Hermes Agent - Dashboard`
- SPA asset: `/assets/index-BZQka6K2.js` + `/assets/index-Bq6BJgNT.css` (hashed names change per build)
- Auth model: `/api/health` and `/api/status` are public (`hermes_cli.dashboard_auth.public_paths.PUBLIC_API_PATHS`).
  All other `/api/*` require `Authorization: <token>` header or `?token=` query param
  (exact match against `HERMES_DASHBOARD_SESSION_TOKEN`). In this deployment `auth_required=false`
  (loopback mode) but the token gate is still enforced on non-public paths — `/api/system/stats`
  without token returns 401.
- Health check (public): `GET /api/health` → `{"ok":true,"version":"0.20.5","auth_required":false}`
- Repo: `/home/ubuntu/work/hermes-agent-fork` (fork checkout of hermes-agent; remotes
  `origin`/`upstream` both point at the same GitHub fork). Branch for this work:
  `muse/verify-hermes-dashboard`. `web_dist/` is git-ignored (built artifact).
- `hermes_cli/__init__.py:17` → `__version__ = "0.20.5"` (must equal `/api/health` version).
- The served `/` differs from `hermes_cli/web_dist/index.html` by exactly one injected
  line (session-token bootstrap `<script>window.__HERMES_SESSION_TOKEN__=...`); byte
  comparison must account for this injection, not treat it as drift.
- The unit also supervises MCP stdio watchdog children (gdrive/HD/okf/journal MCP servers)
  under the same cgroup — do NOT kill or restart the service as a test; it drops the MCP fleet.
- `hermes_cli/web_server.py` is a 4400+ line FastAPI app: `@app.middleware` host-header
  check (GHSA-ppp5-vxwm-4cf7), OAuth gate (no-op on loopback), token `auth_middleware`,
  plugin API runtime gate. Routes include `/api/media`, `/api/files*`, `/api/fs/*`,
  `/api/ssh/ownership`, `/api/health`, `/api/status`, `/api/system/stats`, `/api/curator*`,
  `/api/learning/*`, `/api/portal`, `/api/ops/*` (full list: grep `@app.get`/`@app.post` in web_server.py).

## Launch

The dashboard is a long-lived systemd service, not a script you start. "Launch" means
verify the existing service is up and reachable — starting a second instance is
refused by design: the port is bound by the service, and the service supervises the
MCP fleet, so a side instance would fight it for state.

```bash
# Readiness probe (read-only; the "is it up" check):
systemctl is-active hermes-dashboard.service   # expect: active
systemctl show -p MainPID,ActiveState,SubState hermes-dashboard.service
# and the liveness endpoint (public, no token needed):
curl -s -w '\nHTTP %{http_code}\n' http://127.0.0.1:9119/api/health
# expect: {"ok":true,"version":"0.20.5","auth_required":false} and HTTP 200
```

Ready means: service active AND `/api/health` returns 200 with `ok:true` AND the
version in the response equals `hermes_cli/__init__.__version__` in the repo.
`/api/health` answering alone is not enough — also confirm the process cwd is
`/home/ubuntu` (`ls -l /proc/<MainPID>/cwd`) so you know which checkout is actually
served.

Teardown: none for the service itself (it is not ours to stop during verification).
Any scratch artifacts this run creates (HTML snapshots, JSON dumps) live under
`skills/verify-hermes-dashboard/evidence/` and must survive cleanup.

## Doctor

One read-only command that answers "is this instance worth driving?":

```bash
python3 scripts/control-hermes-dashboard.py doctor
```

`doctor` checks, in order, and prints a JSON report (exit 0 only if all pass):

1. `systemctl is-active hermes-dashboard.service` == `active`
2. MainPID process cwd == `/home/ubuntu` (else a different checkout is served)
3. `GET http://127.0.0.1:9119/api/health` → 200, `ok:true`, `version` == repo
   `hermes_cli/__init__.__version__`
4. `GET /` → 200, `<title>` == `Hermes Agent - Dashboard`
5. Served SPA asset hash from the injected `/` HTML matches a file actually present
   in `hermes_cli/web_dist/assets/` (served content == repo content)
6. `GET /api/status` (public) → 200 with `version` and `gateway_running` fields
7. Gated check: `GET /api/system/stats` WITHOUT token → 401 (token gate is live,
   i.e. the doctor has not accidentally disabled auth)

The token is read from the unit's `Environment=` via `systemctl show -p
Environment` or `$HERMES_DASHBOARD_SESSION_TOKEN` if set in the calling env. It is
never printed, never written to any file, and never passed on a shell command line
visible in `ps` (pass via `Authorization` header through the control script's env).

## Drive

The dashboard is an SPA, so driving "pages" means: (a) fetch the shell at each
top-level route and assert it is the same SPA shell (200 + title + same asset hash)
with client-side routing, and (b) drive the actual user behavior through the
`/api/*` endpoints the SPA calls. Read-only endpoints only — this skill must not
mutate session data, cron jobs, files, or model config.

```bash
# (a) SPA shell at the primary routes (client-side routes observed in the bundle):
for r in "" chat sessions cron skills models profiles plugins system logs files
         config env mcp docs pairing webhooks analytics channels; do
  curl -s -o /tmp/page.html -w "%{http_code} " "http://127.0.0.1:9119/$r"
  grep -c 'Hermes Agent - Dashboard' /tmp/page.html
done
# expect: 200 and 1 (title present) for every route

# (b) Gated API endpoints (token from env, via the control script):
python3 scripts/control-hermes-dashboard.py pages   # status+title per key route
python3 scripts/control-hermes-dashboard.py api --path /api/system/stats
python3 scripts/control-hermes-dashboard.py api --path /api/portal
python3 scripts/control-hermes-dashboard.py api --path /api/curator
python3 scripts/control-hermes-dashboard.py api --path /api/learning/graph
python3 scripts/control-hermes-dashboard.py api --path /api/learning/node
python3 scripts/control-hermes-dashboard.py api --path /api/ssh/ownership
python3 scripts/control-hermes-dashboard.py api --path /api/ops/prompt-size
```

Drive conventions:

- Stable handles are route paths and JSON field names (`version`, `ok`,
  `gateway_running`, `auth_required`) — not DOM coordinates or tab order.
- Prefer `GET`/`HEAD` read-only endpoints. `POST /api/ops/dump`,
  `POST /api/ops/config-migrate`, `PUT /api/learning/node`, `DELETE /api/learning/node`,
  `POST /api/files*`, `POST /api/fs/write-text` are MUTATIONS — never call them from
  verification.
- WebSocket event stream: the service emits `sessions.changed` / `cron.changed`
  JSON-RPC events on its WS channel; a drive may open the WS and record event types
  seen within 10s as a liveness signal (observed live 2026-10-25 in journalctl).

## Evidence

- Where: `skills/verify-hermes-dashboard/evidence/<date>-<feature>/` — e.g.
  `evidence/2026-10-25-sessions/snapshot.html`, `api-system-stats.json`, `doctor.json`.
  Evidence is committed with the branch; cleanup must NOT delete it.
- What to capture per drive:
  - The command run and its exit code (doctor output, curl status codes).
  - The full response body of each endpoint hit (JSON), or the served HTML shell
    for a route.
  - For the SPA: one saved snapshot of `/` (the served HTML including the injected
    token-bootstrap line — redact the token value in the saved copy: replace the
    value of `window.__HERMES_SESSION_TOKEN__="..."` with `REDACTED`) and one
    screenshot if a browser is available (`--screenshot` path in the control script;
    headless chromium if present, else skip and note it).
  - Side-effect check for any mutation-free claim: a second read-only fetch after
    the drive shows the same state (e.g. `/api/health` before and after).
- Proof standards:
  - Exercise the real user path (the HTTP surface), not internal setters.
  - Capture the action AND the resulting state, not just the final screen.
  - `doctor` must be run twice for the proof bar: once clean (expect exit 0) and once
    adversarial with a wrong `--port`, wrong `--expected-version`, or wrong
    `--expected-sha` (expect non-zero with a descriptive JSON error).
  - Do not trust endpoint names: confirm the 401/200 behavior you claim by the
    actual response, since auth behavior differs between loopback and gated modes.
- Never commit secrets: before `git add`, grep the working tree of this skill dir
  for the token value (from env) and any `ghp_` prefix; if found, fix and re-verify.

## Cleanup

- Kill only what this run started: at most a headless browser process launched for
  screenshots (kill by the recorded PID, never `pkill chromium`/`pkill -f`).
- Remove scratch files in `/tmp` created by this run (`/tmp/page.html`, `/tmp/dash_*`).
- Do NOT stop or restart `hermes-dashboard.service` — it supervises the MCP fleet
  and shared session DB; a restart is a maintenance action, not a verification step
  (see D-614-WEBSERVER pending decision for the known stale-holder issue).
- Keep: `evidence/` artifacts, `features/` map, `scripts/`, this SKILL.md.
- Verify after cleanup: `systemctl is-active hermes-dashboard.service` still `active`
  and `/api/health` still 200, and `ls evidence/` still shows the artifacts.

## Helpers

- `scripts/control-hermes-dashboard.py` — the drive harness. Invocation:
  - `control-hermes-dashboard.py --help` — usage for all subcommands.
  - `control-hermes-dashboard.py doctor [--port N] [--expected-version X] [--expected-sha Y]`
    — read-only health battery; JSON to stdout; exit 0 iff all pass. Adversarial
    flags let you force a failure for the negative proof.
  - `control-hermes-dashboard.py pages` — fetches every key route, JSON of
    `{route, status, title_ok, asset_hash}`.
  - `control-hermes-dashboard.py api --path /api/... [--token-env VAR]` — one
    read-only API fetch, JSON of `{path, status, body}` (body truncated to 4KB;
    full body written under `evidence/`).
  - `control-hermes-dashboard.py evidence --route / --feature NAME` — saves the
    served HTML (token redacted) + a screenshot if a browser binary is found.
  - Secrets: the token comes ONLY from env (`HERMES_DASHBOARD_SESSION_TOKEN` or
    `--token-env VAR` naming an env var that holds it). It is never printed, never
    written to files, never logged.

## Feature map

See `features/README.md` for the index (its count must equal the feature files
on disk); one file per user-facing area:

- `features/shell-routes.md` — the SPA shell at every top-level route + the
  `/docs` Swagger-UI exception.
- `features/health-status.md` — public liveness endpoints (`/api/health`,
  `/api/status`) and the public/gated split.
- `features/sessions.md` — sessions list/search/messages + the known 500 on
  `/api/sessions/stats` (stale-holder incident).
- `features/cron.md` — cron jobs per profile, blueprints, delivery targets.
- `features/skills-mcp.md` — installed skills list + content, MCP server list
  + catalog.
- `features/system-ops.md` — system stats, portal, profiles, models, config,
  env, curator, learning graph, toolsets, logs, files.

Each file answers: what the feature is, how the user reaches it, how
this harness drives it, and what observable end state proves it works.
