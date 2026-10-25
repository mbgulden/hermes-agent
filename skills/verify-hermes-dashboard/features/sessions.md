# Sessions view

The Sessions page is where a user browses past agent conversations: a list of
sessions, a search box, and a per-session message reader. The SPA loads it from
the sessions API family (`/api/sessions*`), all token-gated. In this deployment
one endpoint in the family is known-broken (the session-DB "stale web server
holder" incident) — verifying that it 500s is part of the map, not a defect of
this recipe.

## Sub-features

- `sessions-list` the Sessions page body loads the session list (token-gated).
- `sessions-search` search by query string (the SPA calls
  `/api/sessions/search?q=...`).
- `session-messages` open one session and read its messages
  (`/api/sessions/<id>/messages`).
- `sessions-stats` aggregate counts the header/badges use
  (`/api/sessions/stats`) — **known 500 in this deployment** (stale-holder
  incident; see Gotchas).
- `sessions-empty` the empty/count endpoints that back the "no sessions" state
  and prune affordance.

## How to get to it (user POV)

- Click `Sessions` in the sidebar (route `/sessions`), or deep-link
  `http://127.0.0.1:9119/sessions`.
- Type into the session search box to filter.
- Click a session to open its transcript.

## Driving it with control-hermes-dashboard

Preconditions:

- `doctor` exits 0.
- The session token is loaded from the served `/` (see the map's baseline
  preconditions) and is only ever passed via the `X-Hermes-Session-Token`
  header through the control script.

- **Gated gate check.** Run `curl -s -o /dev/null -w '%{http_code}\n'
  http://127.0.0.1:9119/api/sessions/stats` with NO token. Expect `401`. This
  confirms the sessions family is behind the gate before you touch it with one.
- **List with token.** Run
  `python3 skills/verify-hermes-dashboard/scripts/control-hermes-dashboard.py
  api --path /api/sessions`. Expect `200` and a session collection (the exact
  shape is version-dependent; record the top-level keys you observe).
- **Search.** Run the control script `api --path
  "/api/sessions/search?q=dashboard"`. Expect `200` with a (possibly empty)
  match list. An empty list for a present word is a data finding, not a failure.
- **Per-session messages.** Take one session id from the list, run `api
  --path "/api/sessions/<id>/messages"`. Expect `200` with a message array.
- **Stats (expected 500 here).** Run `api --path /api/sessions/stats`. In this
  deployment record the observed status: on 2026-10-25 it returned HTTP 500
  (stale web-server holder on the quarantined session DB — the fix is the
  pending D-614-WEBSERVER decision, out of scope for this skill). Record the
  actual code and body head; a change from 500 to 200 after the web server
  restart is itself a verification signal.
- **Proof.** Save the untokened 401, one list body, one search body, and the
  stats response under `evidence/<date>-sessions/`.

## Gotchas

- The session-DB "file is not a database" 500s (observed in the web server log
  on `GET /api/sessions`) are a STALE HOLDER problem: the long-running web
  server holds open handles to a deleted/quarantined `state.db`. Every profile
  DB probes OK read-only. So a 500 here is an environment condition, not
  session-data corruption — do not "clean up" session data in response to it.
- Session ids are not stable across runs and are not secret, but do not paste
  long transcripts into evidence. Save the message array truncated (first/last
  N messages with `role` + timestamp) — the proof is "the reader returns
  messages," not "the transcript content matches."
- Deleting, pruning, bulk-deleting, or exporting sessions are mutations —
  `POST /api/sessions/prune`, `POST /api/sessions/bulk-delete`,
  `/api/sessions/<id>/export` are out of scope for this read-only skill.
- An empty sessions list (a fresh profile) means `session-messages` and
  `sessions-search` have no precondition data: report the feature as "list
  verified, sub-features untestable — no session data" rather than forcing a
  seed.
