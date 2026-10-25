# Cron view

The Cron page lists scheduled jobs (with their schedule, prompt/description,
delivery target, last/next run and enabled state), lets a user pick which
profile's jobs to view, and offers blueprint presets and the list of valid
delivery targets for the "new job" form. The SPA loads it from the cron
API family; all token-gated. This feature verifies the read side only: listing jobs,
blueprints, and delivery targets. Creating, pausing, resuming, or triggering
jobs are mutations and out of scope.

## Sub-features

- `cron-jobs` the job list per profile (`/api/cron/jobs?profile=<name>`) — the
  page body.
- `cron-blueprints` preset job definitions for the "new job" form
  (`/api/cron/blueprints`).
- `cron-delivery-targets` the list of places a job can deliver (local, telegram,
  home channel, etc.) that populates the delivery dropdown
  (`/api/cron/delivery-targets`).
- `cron-schedule-fields` each job entry carries the fields the page renders:
  name, schedule, prompt/description, delivery, enabled, last/next run.

## How to get to it (user POV)

- Click `Cron` in the sidebar (route `/cron`), or deep-link
  `http://127.0.0.1:9119/cron`.
- Use the profile selector to view a different profile's jobs.
- Click "New job" to open the form, which is pre-populated from the blueprints
  and delivery-targets endpoints.

## Driving it with control-hermes-dashboard

Preconditions:

- `doctor` exits 0.
- The session token is loaded from the served `/` and passed only via the
  `X-Hermes-Session-Token` header through the control script.

- **Gate check.** Run `curl -s -o /dev/null -w '%{http_code}\n'
  http://127.0.0.1:9119/api/cron/jobs?profile=default` with NO token. Expect
  `401`.
- **Job list.** Run `python3 skills/verify-hermes-dashboard/scripts/
  control-hermes-dashboard.py api --path "/api/cron/jobs?profile=default"`.
  Expect `200` with a JSON array. In this deployment the default profile's
  list is `[]` (jobs live on other profiles, e.g. the orchestrator profile) —
  an empty array is a valid pass; the proof is the 200 + array type, not a
  non-empty count. If another profile is known to have jobs, repeat the call
  with that profile name and record the count.
- **Blueprints.** Run `api --path /api/cron/blueprints`. Expect `200` with a
  `blueprints` array (observed: presets like `morning-brief` with `key`,
  `title`, `description`).
- **Delivery targets.** Run `api --path /api/cron/delivery-targets`. Expect
  `200` with a `targets` array (observed: `local`, `telegram`, …) and a
  `home_target_set` flag per target.
- **Proof.** Save the three bodies under
  `evidence/<date>-cron/` (`jobs.json`, `blueprints.json`,
  `delivery-targets.json`).

## Gotchas

- Cron state is per-profile. The dashboard web server runs as a specific
  profile, but the jobs endpoint takes a `?profile=` parameter — a 200 with
  `[]` does not mean "cron is broken," it means "that profile has no jobs."
  Always record which profile the list was for.
- `POST /api/cron/jobs`, the pause/resume/trigger-now endpoints, and
  `/api/cron/fire` are mutations (or carry their own JWT auth). Never call them
  from this skill — "trigger now" fires a real job.
- The `enabled` count of cron jobs on this host is tracked by a separate
  governance baseline (the cron drift checks); a diff between what the API
  lists and that baseline is a finding to record, not something to "fix" from
  inside this verification.
- Blueprint contents include full prompt text that can be long. Save the full
  body to evidence, but in the report quote only `key`/`title` per blueprint.
