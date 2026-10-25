# Hermes Dashboard verification map

This directory is the maintained source for verifying the user-facing behavior of
the Hermes Agent dashboard (FastAPI server + React SPA served by
`hermes-dashboard.service` on loopback `127.0.0.1:9119`). Read this index before
driving the app, then use the matching feature file as the recipe.

## Baseline preconditions

- `hermes-dashboard.service` is `active` (systemd; it supervises the MCP fleet —
  never stop or restart it during verification).
- `GET http://127.0.0.1:9119/api/health` returns 200 with `{"ok":true,
  "version":"0.20.5","auth_required":false}` and the version equals
  `hermes_cli/__init__.__version__` in the repo.
- The process serving the checkout has cwd `/home/ubuntu` (MainPID check); the
  served root is `hermes_cli/web_dist/` of the editable fork checkout.
- For gated endpoints, the session token comes from the served `/` HTML
  (`window.__HERMES_SESSION_TOKEN__="..."`) — the unit's `Environment=` value may
  be stale relative to the 27-day-running process. Read it programmatically,
  pass it only via the `X-Hermes-Session-Token` header (or `Authorization: Bearer`),
  and never print or write it to a file.
- Run `python3 skills/verify-hermes-dashboard/scripts/control-hermes-dashboard.py
  doctor` first and require exit 0 before driving any feature.
- Drive read-only endpoints only. Every mutation endpoint (POST/PUT/DELETE on
  files, sessions, cron, config, gateway, pairing, learning) is out of scope for
  this skill.

## Driving conventions

- Start every recipe from the baseline state unless its preconditions say otherwise.
- Stable handles are route paths and JSON field names (`ok`, `version`,
  `gateway_running`, `profiles`, `jobs`) — not DOM coordinates, tab order, or
  element text.
- Treat every command as literal. Keep quoted names, flags, and paths unchanged.
- Fetch shell routes with `curl` or the control script's `pages` subcommand.
- Fetch gated API endpoints through the control script's `api` subcommand
  (token from environment only).
- A 200 on the SPA shell alone is not proof of a page: the shell is identical for
  every client-side route. The page's proof is the `/api/*` response the SPA
  loads for that route.

## Proof and skip reporting

- Capture the user action (route fetched / API called) and the resulting state
  (status code + JSON fields or shell markers), not only the final state.
- Shell proof: HTTP 200 + `<title>` `Hermes Agent - Dashboard` + a saved snapshot
  of the served `/` (token value redacted to `REDACTED`).
- API proof: the command, HTTP status, and the response body (truncated is fine;
  full body lives under `evidence/`).
- Mutation-free claims need a second read-only fetch after the drive showing the
  same state.
- Record the feature ID and the entry point (route or endpoint) used with every
  artifact.
- Report an unreachable path with the attempted command and the unmet
  precondition. A 404 or 500 endpoint is a reportable finding, not a failure of
  this map — say which one it is.
- Do not report a skipped entry point as verified through a different path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the
user-visible behavior. It then uses exactly four H2 sections in this order.

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with control-hermes-dashboard` starts with `Preconditions:` and
   uses labeled bullets that pair each user action with an exact command and
   observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

Keep implementation details out of the map. Name only user paths, stable
handles, required state, commands, and observable proof.

## Features

- [Shell and routes](./shell-routes.md) covers the SPA shell at every
  top-level client-side route, including the `/docs` Swagger-UI exception.
- [Health and status](./health-status.md) covers the public liveness endpoints
  and the portal status feed the SPA shows as its connection banner.
- [Sessions view](./sessions.md) covers the sessions list, search, and per-session
  messages — and the known 500 on the stats endpoint in this deployment.
- [Cron view](./cron.md) covers the cron job list, delivery targets, and
  blueprints that the Cron page loads.
- [Skills and MCP](./skills-mcp.md) covers the installed-skill list, the MCP
  server list with per-server test/toggle, and the catalog.
- [System, config, and ops](./system-ops.md) covers the system stats, portal
  session, profiles, models, config feed, curator, learning graph, tools, logs,
  and files browser endpoints.
