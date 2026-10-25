# System, config, and ops

The "back office" of the dashboard: the System page's stats block, the portal
account/session panel, the Profiles and Models pages, the Config and Env
pages' feeds, the Curator status, the learning graph, the toolset list, the
log viewer, and the Files browser. All token-gated. This feature verifies the
read side of each; every mutation in this family (`POST /api/ops/*`,
`PUT/DELETE /api/learning/node`, `POST /api/files*`, `POST /api/fs/write-text`,
`POST /api/model/set`, gateway start/stop/restart) is out of scope.

## Sub-features

- `system-stats` OS/platform/usage block behind the System page
  (`/api/system/stats`).
- `portal-session` account + subscription state the portal panel shows
  (`/api/portal`).
- `profiles-list` the profile list with per-profile model/provider and the
  active profile (`/api/profiles`, `/api/profiles/active`).
- `model-info` resolved model metadata — model, provider, context lengths,
  capabilities (`/api/model/info`, public).
- `config-feed` the effective config the Config page renders
  (`/api/config`) plus the public defaults/schema feeds
  (`/api/config/defaults`, `/api/config/schema`).
- `env-redacted` the Env page's variable list with redacted values
  (`/api/env`).
- `curator-status` the auto-curator's enabled/interval/last-run state
  (`/api/curator`).
- `learning-graph` the skill/tool usage graph (`/api/learning/graph`).
- `toolsets` the toolset catalog with enabled/available state
  (`/api/tools/toolsets`).
- `logs-tail` the agent log tail the Logs page shows (`/api/logs`).
- `files-browse` the directory listing the Files page shows
  (`/api/files?path=<dir>`).

## How to get to it (user POV)

- `System` (route `/system`) for the stats block and the portal panel.
- `Profiles` / `Models` (routes `/profiles`, `/models`) for the profile list
  and the current model's context info.
- `Config` / `Env` (routes `/config`, `/env`) for the effective config and the
  redacted environment variable list.
- `Logs` (route `/logs`) for the live log tail.
- `Files` (route `/files`) for the file browser rooted at the working
  directory.

## Driving it with control-hermes-dashboard

Preconditions:

- `doctor` exits 0.
- The session token is loaded from the served `/` and passed only via the
  `X-Hermes-Session-Token` header through the control script.

- **Gate check.** Run `curl -s -o /dev/null -w '%{http_code}\n'
  http://127.0.0.1:9119/api/system/stats` with NO token. Expect `401`.
- **System stats.** Run `python3 skills/verify-hermes-dashboard/scripts/
  control-hermes-dashboard.py api --path /api/system/stats`. Expect `200` with
  `os`, `os_release`, `platform`, … (record the top-level keys).
- **Portal.** Run `api --path /api/portal`. Expect `200` with `logged_in`
  (boolean) and `provider`. In this deployment `logged_in` is `false`
  (local-model mode) — that is the expected value, not a failure.
- **Profiles.** Run `api --path /api/profiles` and `api --path
  /api/profiles/active`. Expect `200` with a `profiles` array (name, path,
  model, provider, has_env) and the active profile name.
- **Model info (public).** Run
  `curl -s http://127.0.0.1:9119/api/model/info`. Expect `200` with `model`,
  `provider`, `auto_context_length`, `effective_context_length`. No token
  needed — it is on the public allowlist.
- **Config feed.** Run `api --path /api/config`. Expect `200` with the
  effective config (model, providers, …). Also run `curl -s
  http://127.0.0.1:9119/api/config/defaults` and
  `http://127.0.0.1:9119/api/config/schema` (both public, no token) and
  confirm 200.
- **Env (redacted).** Run `api --path /api/env`. Expect `200` with an object
  per variable: `{is_set, redacted_value, description, is_password, ...}`.
  Confirm `redacted_value` is null or masked for password-class vars — the
  endpoint must not return raw secrets; if it does, that is a security
  finding, not a pass.
- **Curator / learning / toolsets.** Run `api --path /api/curator` (expect
  `enabled`, `interval_hours`, `last_run_at`), `api --path
  /api/learning/graph` (expect a `nodes` array with `id`, `kind`, `useCount`),
  and `api --path /api/tools/toolsets` (expect an array with `name`,
  `enabled`, `available`).
- **Logs.** Run `api --path /api/logs`. Expect `200` with a `file` and a
  `lines` array. Record the tail's last line's timestamp; the log content is
  proof of the endpoint, not of any specific message.
- **Files.** Run `api --path "/api/files?path=/tmp"`. Expect `200` with
  `path`, `parent`, and an `entries` array of `{name, is_directory, size,
  mtime, ...}`.
- **Proof.** Save each body under
  `evidence/<date>-system-ops/` (one file per endpoint, named after the
  endpoint path with `/` → `_`). Truncate `lines`/`entries` in the report to
  the first/last items.

## Gotchas

- The `/api/config` body can contain provider API keys. Save it to evidence
  and redact every `api_key`/`token`/`key`-suffixed value to `REDACTED` before
  it is committed; the pre-commit grep in the Evidence section catches leaks.
  Never quote config bodies in the report.
- `/api/ops/*` is the trap cluster: `POST /api/ops/dump`,
  `POST /api/ops/config-migrate`, `POST /api/ops/backup`,
  `POST /api/ops/import`, `POST /api/ops/checkpoints/prune` all mutate host
  state. This feature is read-only and must not enumerate them as drive steps.
- Some bundle-referenced endpoints are not present in the running build
  (observed 2026-10-25: `GET /api/gateway` and `GET /api/ops/doctor` both
  404). A 404 on a bundle-referenced path is a drift finding — record it in
  the report as "bundle references X, server 404s" — and do not treat it as a
  failed proof of the endpoints that do exist.
- The gateway is separate from the dashboard: `POST /api/gateway/start|stop|
  restart|drain` are destructive to every agent on this host. Never call them;
  the gateway's state is observable read-only via the public `/api/status`.
- `/api/logs` returns whatever the current log tail is, which can include
  stack traces from live incidents (e.g. the session-DB 500 storm). That is
  expected log content; do not interpret log content as pass/fail of this
  feature.
