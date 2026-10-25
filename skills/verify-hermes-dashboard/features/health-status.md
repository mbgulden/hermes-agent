# Health and status

These two endpoints are public (no token) and are the dashboard's liveness
contract: `/api/health` is a minimal process boot probe, and `/api/status` is
the richer feed the SPA uses for its top connection banner (version, gateway
state, active sessions, auth-gate shape). The NAS portal probes `/api/status`
without a cookie as its only signal that an agent is up, so both must stay
public and stable.

## Sub-features

- `health-probe` returns `{"ok":true,"version":...,"auth_required":false}` — the
  minimal "the server answered" signal.
- `status-feed` returns version, `release_date`, `config_version`,
  `latest_config_version`, `gateway_running`, `gateway_state`, and per-platform
  gateway state (webhook/telegram/autobot) with connection detail.
- `auth-gate-shape` the public responses expose the shape of the auth gate
  (which endpoints are public vs. token-gated) so a client can plan its
  bootstrap.
- `version-consistency` the version reported by `/api/health` and `/api/status`
  equals `hermes_cli/__init__.__version__` in the repo.

## How to get to it (user POV)

- The SPA calls these on load to render the header banner ("Hermes Agent 0.20.5,
  gateway running, N platforms connected").
- An operator curls them directly from the loopback to answer "is the dashboard
  up and is the gateway alive?"
- External uptime probes (the NAS portal) hit `/api/status` on the public URL.

## Driving it with control-hermes-dashboard

Preconditions:

- Service is active (read-only check: `systemctl is-active
  hermes-dashboard.service` → `active`).

- **Health probe.** Run `curl -s -w '\n%{http_code}\n'
  http://127.0.0.1:9119/api/health`. Expect HTTP `200` and a body with
  `"ok":true` and a `version` string.
- **Status feed.** Run `curl -s -w '\n%{http_code}\n'
  http://127.0.0.1:9119/api/status`. Expect HTTP `200` with `version`,
  `gateway_running` (boolean), `gateway_state`, and a `gateway_platforms`
  object. Record the platform states (e.g. webhook/telegram/autobot →
  `state: connected`).
- **Version consistency.** Read `hermes_cli/__init__.py` `__version__` and
  confirm it equals the version field in both responses. On this deployment the
  expected value is `0.20.5`.
- **Auth-gate shape sanity.** Confirm a non-public endpoint is NOT reachable
  without a token: `curl -s -o /dev/null -w '%{http_code}\n'
  http://127.0.0.1:9119/api/system/stats` → expect `401`. (This proves the
  public/gated split is live, i.e. you have not accidentally opened the gate.)
- **Proof.** Save both public bodies as JSON under
  `evidence/<date>-health-status/` (`health.json`, `status.json`). Capture the
  untokened `/api/system/stats` 401 as `gated-401.json`.

## Gotchas

- These are the only endpoints that must stay public. If a future change pulls
  `/api/status` behind the token gate, the NAS portal's liveness probe 401s and
  every healthy agent shows as down — a silent, fleet-wide false negative.
  Verify the 401-on-gated check too, or you will have "passed" while the public
  contract quietly broke.
- `gateway_running` / `gateway_state` reflect the gateway subsystem, which is
  separate from the dashboard HTTP server. The dashboard can be `active` and
  healthy while the gateway is `stopping` or `drained`. Do not conflate "server
  up" with "gateway up."
- In this deployment `auth_required` is `false` (loopback mode), but the token
  gate is still enforced on non-public paths — `/api/system/stats` untokened is
  401, not 200. Do not read `auth_required:false` as "no auth anywhere."
- The status feed includes platform `updated_at` timestamps. A stale
  `updated_at` with `state: connected` can mean the probe is not refreshing —
  note it, but it is a data-freshness finding, not a pass/fail of this feature.
