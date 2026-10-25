# Skills and MCP

Two related management surfaces: the Skills page lists the agent's installed
skills (name + description) and opens a skill's full SKILL.md content, plus
hub install/uninstall/update; the MCP page lists configured MCP servers with
per-server test and enabled toggles, and a catalog of installable servers.
Both API families are token-gated. This feature verifies the read side: the
installed-skill list, one skill's content, the server list, and the catalog.
Toggling a server, testing a server connection, or installing from the hub
are state-changing and out of scope.

## Sub-features

- `skills-list` the installed-skill list (name + description) the Skills page
  renders (`/api/skills`).
- `skills-content` one skill's full markdown content (`/api/skills/content?name=<skill>`).
- `mcp-servers` the configured MCP server list (`/api/mcp/servers`) with
  transport, command, and enabled state per server.
- `mcp-catalog` the installable-server catalog (`/api/mcp/catalog`).

## How to get to it (user POV)

- Click `Skills` (route `/skills`) to browse installed skills and open one to
  read its content.
- Click `MCP` (route `/mcp`) to see configured servers (stdio or HTTP), their
  enabled state, and the catalog of servers that can be installed.

## Driving it with control-hermes-dashboard

Preconditions:

- `doctor` exits 0.
- The session token is loaded from the served `/` and passed only via the
  `X-Hermes-Session-Token` header through the control script.

- **Gate check.** Run `curl -s -o /dev/null -w '%{http_code}\n'
  http://127.0.0.1:9119/api/skills` with NO token. Expect `401`.
- **Skill list.** Run `python3 skills/verify-hermes-dashboard/scripts/
  control-hermes-dashboard.py api --path /api/skills`. Expect `200` with a JSON
  array of `{name, description, ...}` objects. Record the count.
- **Skill content.** Pick one skill name from the list (e.g. `hermes-agent`),
  run `api --path "/api/skills/content?name=hermes-agent"`. Expect `200` with a
  `content` string whose value starts with the skill's YAML frontmatter
  (`---\nname: ...`). A 404/400 for an unknown name is the expected negative
  case — test it with a name not in the list and record the code.
- **MCP server list.** Run `api --path /api/mcp/servers`. Expect `200` with a
  `servers` array; each entry carries `name`, `transport`, `command` (for
  stdio) or `url` (for HTTP). In this deployment the expected configured set
  is gdrive, hd, journal, okf (stdio via local wrappers).
- **MCP catalog.** Run `api --path /api/mcp/catalog`. Expect `200` with an
  `entries` array (observed: entries like `linear` with `name`, `description`,
  `source`).
- **Proof.** Save the four bodies under
  `evidence/<date>-skills-mcp/` (`skills.json`, `skills-content.json`,
  `mcp-servers.json`, `mcp-catalog.json`). Truncate skill content in the
  report to the frontmatter block.

## Gotchas

- Do NOT call `POST /api/skills/toggle`, `/api/skills/hub/install|uninstall|
  update`, `/api/mcp/servers/<name>/test`, `/api/mcp/servers/<name>/enabled`,
  or `/api/mcp/catalog/install`. "Test server" spawns a real stdio child and
  can hang on a misconfigured transport; install/toggle mutate the fleet the
  dashboard service supervises.
- The MCP stdio servers (gdrive/HD/okf/journal) run as children supervised by
  the same `hermes-dashboard.service`. A hung "test" or a toggle-off during
  verification leaves the fleet degraded for every agent on this host — the
  blast radius is shared, which is why the read-only boundary is hard here.
- Skill list content can be large (hundreds of skills with long descriptions).
  Save the full body to evidence; in the report quote only the count and two
  example `name` values.
- `/api/skills/content?name=` expects the exact skill name including any
  `plugin:` qualifier for plugin-provided skills. A name mismatch returns an
  error, not a fallback to the closest skill — use names verbatim from the
  list.
