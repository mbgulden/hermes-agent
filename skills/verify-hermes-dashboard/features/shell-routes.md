# Shell and routes

The dashboard is a single-page React app: every top-level URL returns the same
SPA shell (HTML with the hashed asset bundle), and the client router swaps the
visible page. A user can land on any route directly (deep link) or navigate from
the sidebar. The one exception is `/docs`, which is not the SPA at all — it
serves FastAPI's Swagger UI for the OpenAPI schema.

## Sub-features

- `shell-root` loads the SPA at `/` with the app title and hashed JS/CSS assets.
- `shell-deep-link` loads the same shell at any top-level route (client-side
  routes, all 200 + title).
- `shell-asset-consistency` the asset hash referenced by the served `/` matches a
  file actually present in `hermes_cli/web_dist/assets/` (no dangling bundle).
- `docs-swagger` `/docs` serves the Swagger UI page (distinct title, not the SPA).
- `unknown-route-fallback` any non-`/api/*` path returns the SPA shell (200), so
  unknown deep links land in the app and the client router 404s in-app.

## How to get to it (user POV)

- Open the dashboard in a browser at `http://127.0.0.1:9119/` (loopback only).
- Click any sidebar entry (Chat, Sessions, Cron, Skills, Models, Profiles,
  Plugins, System, Logs, Files, Config, Env, MCP, Pairing, Webhooks, Analytics,
  Channels) — each changes the URL, not the shell.
- Paste a deep link like `http://127.0.0.1:9119/sessions` directly.
- Open `http://127.0.0.1:9119/docs` for the API reference (Swagger UI).

## Driving it with control-hermes-dashboard

Preconditions:

- `doctor` exits 0 (service active, version matches, shell reachable).
- No browser required — the shell is plain HTTP.

- **Shell at root.** Run `curl -s -o /tmp/dash_root.html -w '%{http_code}\n'
  http://127.0.0.1:9119/`. Expect `200` and exactly one occurrence of
  `Hermes Agent - Dashboard` in the HTML.
- **Shell at every top-level route.** Run the route sweep:
  `python3 skills/verify-hermes-dashboard/scripts/control-hermes-dashboard.py
  pages`. Expect JSON with one entry per key route, each `status: 200` and
  `title_ok: true`. The key routes observed in the SPA bundle are: `/`,
  `/chat`, `/sessions`, `/cron`, `/skills`, `/models`, `/profiles`, `/plugins`,
  `/system`, `/logs`, `/files`, `/config`, `/env`, `/mcp`, `/docs` (exception —
  see `docs-swagger`), `/pairing`, `/webhooks`, `/analytics`, `/channels`.
- **Asset consistency.** From the served `/` HTML, extract the `assets/` script
  src (e.g. `index-BZQka6K2.js`) and confirm
  `hermes_cli/web_dist/assets/<that-file>` exists in the repo. A served asset
  that is not on disk means the checkout being served differs from the one you
  audited.
- **Docs exception.** Run `curl -s http://127.0.0.1:9119/docs | grep -o
  '<title>[^<]*</title>'`. Expect `Hermes Agent - Swagger UI` (not the SPA
  title) — this is a different served page, not the SPA shell.
- **Proof.** Save the served `/` with the token value redacted:
  `python3 skills/verify-hermes-dashboard/scripts/control-hermes-dashboard.py
  evidence --route / --feature shell-routes` writes
  `evidence/<date>-shell-routes/index.html.redacted`. Re-open it and confirm
  `window.__HERMES_SESSION_TOKEN__="REDACTED"` and the title are present.

## Gotchas

- A 200 on a route proves the shell, not the page. The shell is byte-identical
  (mod the injected token line) across all routes — proving a "page works"
  requires the `/api/*` call the page makes (see the feature file for that page).
- The served `/` differs from `hermes_cli/web_dist/index.html` by exactly one
  injected line (the session-token bootstrap script). A naive byte comparison
  reports drift where there is none — compare after stripping that line, or use
  the redacted-snapshot approach.
- Hashed asset names change per build. Never hard-code `index-BZQka6K2.js`;
  read the current hash from the served HTML each run.
- `/docs` is served by FastAPI's built-in docs, not the SPA. Asserting the SPA
  title there is a false positive for "shell at every route."
- The token bootstrap line contains the live session token. Never save the
  un-redacted `/` to evidence or print it — it authenticates every gated
  endpoint.
