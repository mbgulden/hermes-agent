"""STATE tenant stamping contract for kanban task creation.

Single source of truth for tenant derivation at write time. Mirrors the
proven contract in /tmp/state-tenant-stamp.py (Dec 25 2026 shadow proof:
8/8 fixtures, replay 0/500 blocked stamped, restore drill ok).

Priority (do not re-derive; shadow proof is the contract):
  1. Goal-fed line in body -> GOAL_MAP (business lanes separate, never pooled;
     Sentinel and BeyondSaaS are distinct businesses).
  2. Else title + body[:400] lane markers (LANES regex, first match wins).
  3. HD lane with a non-muse/None assignee -> quarantine flag sentinel
     (humandesignengine-nonmuse-assignee(flag)); never blind-backfilled.
  4. Else legacy-unmapped quarantine sentinel.

Quarantine sentinels are written to tasks.tenant as-is so the enforce trigger
(QUARANTINE list below) accepts them; they are identifiable rows, not NULLs.
"""
import re

# Business-lane priority — lanes never pooled.
LANES = [
    ("active-oahu", r"active.?oahu|POOL-AO|kayak|kailua|oahu"),
    ("sentinel", r"sentinel|POOL-SEN|itad"),
    ("beyondsaas", r"beyondsaas|POOL-BS"),
    ("your-hawaii-guide", r"your.?hawaii.?guide|POOL-YHG|\bYHG\b"),
    ("she-planted", r"she.?planted"),
    ("humandesignengine", r"human.?design|POOL-HD|\bHD\b|humandesignengine"),
    ("prismatic", r"prismatic|POOL-PRISM"),
    ("fleet", r"fleet|kanban|stocking|bridge-checker|exactcopy|state-0"),
]

GOAL_RE = re.compile(r"Goal-fed:\s*([A-Za-z0-9 _\-/]+)", re.I)
GOAL_MAP = {
    "active oahu": "active-oahu",
    "sentinel": "sentinel",
    "beyondsaas": "beyondsaas",
    "human design": "humandesignengine",
    "prismatic": "prismatic",
    "fleet": "fleet",
    "your hawaii guide": "your-hawaii-guide",
    "she planted": "she-planted",
}

# Quarantine sentinels: rows carrying these are identifiable quarantine rows,
# never blind-backfilled. The enforce trigger accepts them (not NULL, not '').
QUARANTINE = (
    "legacy-unmapped",
    "humandesignengine-nonmuse-assignee(flag)",
)

HD_NONMUSE_FLAG = "humandesignengine-nonmuse-assignee(flag)"


def stamp_task_tenant(title, body, assignee):
    """Return the tenant string to write for a new task. Never returns None."""
    return stamp(title, body, assignee)[0]


def stamp(title, body, assignee):
    """(tenant, how) — the full contract. how in goal-fed/title/title-flag/quarantine."""
    m = GOAL_RE.search(body or "")
    if m:
        g = m.group(1).strip().lower()
        for k, v in GOAL_MAP.items():
            if k in g:
                return v, "goal-fed"
    text = f"{title or ''}\n{(body or '')[:400]}"
    for tenant, pat in LANES:
        if re.search(pat, text, re.I):
            if tenant == "humandesignengine" and assignee not in ("muse", None):
                return HD_NONMUSE_FLAG, "title-flag"
            return tenant, "title"
    return "legacy-unmapped", "quarantine"