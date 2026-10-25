#!/usr/bin/env python3
"""control-hermes-dashboard.py — drive + verify the live Hermes Agent dashboard.

Drive harness for the verify-hermes-dashboard skill. Targets the loopback
dashboard served by hermes-dashboard.service (127.0.0.1:9119 by default).

Subcommands:
  doctor            Read-only health battery. JSON report; exit 0 iff all pass.
  pages             Fetch every key SPA route; report status + title per route.
  api --path P      One read-only API fetch; JSON {path,status,body(redacted,4KB)}.
  evidence --route --feature
                    Save served HTML (token redacted) + screenshot if a browser
                    binary is present. Artifacts land under the skill's
                    evidence/ directory.
  drive             Full read-only pass: pages + key public API endpoints +
                    repo build/gate tooling (ruff / py_compile / optional npm)
                    + one evidence capture. JSON summary; non-zero on failure.
  gates             Run the repo's existing build/gate tooling only.

Secrets:
  The session token comes ONLY from the environment:
    $HERMES_DASHBOARD_SESSION_TOKEN, or --token-env VAR (VAR holds the token),
    or the hermes-dashboard.service unit's Environment= (read via systemctl,
    never through a shell). It is never printed, never logged, and never
    written to any file. Any value equal to it is replaced by REDACTED in all
    output and saved artifacts.

Stdlib only (urllib, subprocess, argparse, json, re, pathlib).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9119
SERVICE = "hermes-dashboard.service"
UNIT_FILE = "/etc/systemd/system/hermes-dashboard.service"
EXPECTED_TITLE = "Hermes Agent - Dashboard"
# SPA client routes (non-/api) that must all serve the same shell.
# /docs is a live probe: it serves the standalone Swagger UI page (its own
# title), not the SPA shell — so it carries its own expected title.
KEY_ROUTES: dict[str, str] = {
    "": EXPECTED_TITLE,
    "chat": EXPECTED_TITLE,
    "sessions": EXPECTED_TITLE,
    "cron": EXPECTED_TITLE,
    "skills": EXPECTED_TITLE,
    "models": EXPECTED_TITLE,
    "profiles": EXPECTED_TITLE,
    "plugins": EXPECTED_TITLE,
    "system": EXPECTED_TITLE,
    "logs": EXPECTED_TITLE,
    "files": EXPECTED_TITLE,
    "config": EXPECTED_TITLE,
    "env": EXPECTED_TITLE,
    "mcp": EXPECTED_TITLE,
    "docs": "Hermes Agent - Swagger UI",
    "pairing": EXPECTED_TITLE,
    "webhooks": EXPECTED_TITLE,
    "analytics": EXPECTED_TITLE,
    "channels": EXPECTED_TITLE,
}
# Read-only API endpoints exercised by `drive` (all confirmed on this surface).
KEY_API_PATHS = [
    "/api/health",      # public
    "/api/status",      # public
    "/api/system/stats",  # gated (401 without token, 200 with)
    "/api/portal",      # gated
    "/api/curator",     # gated
]
# Mirrors hermes_cli/dashboard_auth/public_paths.py PUBLIC_API_PATHS — used
# only to annotate `api` output (auth_expected), never to bypass the gate.
PUBLIC_PATHS = frozenset({
    "/api/health",
    "/api/status",
    "/api/config/defaults",
    "/api/config/schema",
    "/api/model/info",
    "/api/dashboard/themes",
    "/api/dashboard/plugins",
    "/api/cron/fire",
})
TOKEN_ENV = "HERMES_DASHBOARD_SESSION_TOKEN"

# Repo root is derived relative to this file: <repo>/skills/verify-hermes-dashboard/scripts/
SCRIPT_PATH = Path(__file__).resolve()
SKILL_DIR = SCRIPT_PATH.parent.parent
REPO_ROOT = SKILL_DIR.parent.parent
EVIDENCE_DIR = SKILL_DIR / "evidence"


# ---------------------------------------------------------------- helpers ---

def out(obj, code: int) -> None:
    """Print the JSON report and exit."""
    print(json.dumps(obj, indent=2, default=str))
    sys.exit(code)


def http_get(url: str, token: str | None = None, timeout: int = 15) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url)
    req.add_header("Accept", "*/*")
    req.add_header("User-Agent", "control-hermes-dashboard/1.0 (read-only verification)")
    if token:
        # Live-verified 2026-10-25: the dashboard accepts the dedicated
        # session header (X-Hermes-Session-Token) or the legacy
        # "Authorization: Bearer <token>" form. A raw "Authorization: <token>"
        # (no Bearer) is REJECTED (401) by _has_valid_session_token — see
        # hermes_cli/web_server.py:655-671.
        req.add_header("X-Hermes-Session-Token", token)
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
    except urllib.error.URLError as e:
        raise ConnectionError(f"cannot reach {url}: {e.reason}") from e


def redact(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "REDACTED")
    return text


def sha256_of(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def repo_version() -> str:
    p = REPO_ROOT / "hermes_cli" / "__init__.py"
    m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', p.read_text())
    return m.group(1) if m else "unknown"


def run_cmd(cmd: list[str], timeout: int = 120) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"


def resolve_token(cli_token_env: str | None) -> tuple[str | None, str]:
    """Return (token, source). Never prints the token."""
    if cli_token_env:
        v = os.environ.get(cli_token_env)
        return (v if v else None), f"env:{cli_token_env}"
    v = os.environ.get(TOKEN_ENV)
    if v:
        return v, f"env:{TOKEN_ENV}"
    rc, stdout, _ = run_cmd(["systemctl", "show", "-p", "Environment", "--value", SERVICE])
    if rc == 0:
        for part in stdout.split():
            if part.startswith("HERMES_DASHBOARD_SESSION_TOKEN="):
                return part.split("=", 1)[1], "unit:systemctl show Environment"
    return None, "none"


def extract_title(html: str) -> str | None:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return m.group(1).strip() if m else None


def extract_asset_hash(html: str) -> str | None:
    m = re.search(r'src="/assets/(index-[A-Za-z0-9_-]+\.js)"', html)
    return m.group(1) if m else None


def check_token_gate(base: str, token: str | None) -> dict:
    """/api/system/stats: 401 without token; 200 with it. Reports gate liveness."""
    code_no, _, _ = http_get(base + "/api/system/stats")
    res: dict = {"path": "/api/system/stats", "status_no_token": code_no}
    if token:
        code_yes, _, _ = http_get(base + "/api/system/stats", token=token)
        res["status_with_token"] = code_yes
    else:
        res["status_with_token"] = None
        res["note"] = "no token resolvable; with-token leg skipped"
    return res


# ---------------------------------------------------------------- doctor ---

def cmd_doctor(args) -> None:
    base = f"http://{DEFAULT_HOST}:{args.port}"
    expected_version = args.expected_version or repo_version()
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    # 1. service active
    rc, stdout, stderr = run_cmd(["systemctl", "is-active", SERVICE])
    add("service_active", rc == 0 and stdout == "active",
        f"systemctl is-active {SERVICE} -> '{stdout.strip()}' (rc {rc})"
        + (f" [{stderr.strip()[:120]}]" if stderr.strip() and rc != 0 else ""))

    # 2. MainPID cwd
    rc, stdout, _ = run_cmd(["systemctl", "show", "-p", "MainPID", "--value", SERVICE])
    cwd_ok, cwd_detail = False, "no MainPID"
    if rc == 0 and stdout.strip().isdigit():
        pid = stdout.strip()
        try:
            link = os.readlink(f"/proc/{pid}/cwd")
            cwd_ok = link == "/home/ubuntu"
            cwd_detail = f"pid {pid} cwd -> {link}"
        except OSError as e:
            cwd_detail = f"pid {pid} unreadable: {e}"
    else:
        cwd_detail = f"systemctl show MainPID failed (rc {rc}): {stdout.strip()[:120]}"
    add("process_cwd", cwd_ok, cwd_detail)

    # 3. /api/health
    health: dict = {}
    try:
        code, body, _ = http_get(base + "/api/health")
        health = json.loads(body or b"{}")
        ver_ok = health.get("version") == expected_version
        add("api_health", code == 200 and health.get("ok") is True and ver_ok,
            f"GET /api/health -> {code}; ok={health.get('ok')}; "
            f"version={health.get('version')} (expected {expected_version})")
    except (ConnectionError, json.JSONDecodeError, ValueError) as e:
        add("api_health", False, f"GET /api/health failed: {e}")

    # 4. / title
    try:
        code, body, _ = http_get(base + "/")
        title = extract_title(body.decode("utf-8", "replace"))
        add("root_title", code == 200 and title == EXPECTED_TITLE,
            f"GET / -> {code}; <title>={title!r} (expected {EXPECTED_TITLE!r})")
        # 5. asset hash exists in web_dist
        asset = extract_asset_hash(body.decode("utf-8", "replace"))
        if asset:
            present = (REPO_ROOT / "hermes_cli" / "web_dist" / "assets" / asset).is_file()
            if args.expected_sha:
                actual = sha256_of(body)
                ok = present and actual == args.expected_sha
                verdict = "match" if ok else f"MISMATCH (got {actual[:16]}...)"
                add("asset_hash", ok,
                    f"served index JS {asset}; in web_dist/assets: {present}; "
                    f"root-page sha256 vs --expected-sha: {verdict}")
            else:
                add("asset_hash", present,
                    f"served index JS {asset}; present in hermes_cli/web_dist/assets: {present}")
        else:
            add("asset_hash", False, "no /assets/index-*.js reference found in served /")
    except ConnectionError as e:
        add("root_title", False, f"GET / failed: {e}")
        add("asset_hash", False, "skipped (root fetch failed)")

    # 6. /api/status public
    try:
        code, body, _ = http_get(base + "/api/status")
        st = json.loads(body or b"{}")
        ok = code == 200 and "version" in st and "gateway_running" in st
        add("api_status", ok,
            f"GET /api/status -> {code}; version={st.get('version')}; "
            f"gateway_running={st.get('gateway_running')}")
    except (ConnectionError, json.JSONDecodeError, ValueError) as e:
        add("api_status", False, f"GET /api/status failed: {e}")

    # 7. token gate live (401 without token)
    token, token_source = resolve_token(None)
    try:
        gate = check_token_gate(base, token)
    except ConnectionError as e:
        gate = {"status_no_token": None, "status_with_token": None,
                "note": str(e)}
    gate_ok = gate.get("status_no_token") == 401
    if token and gate.get("status_with_token") is not None:
        gate_ok = gate_ok and gate["status_with_token"] == 200
    add("token_gate", gate_ok,
        f"no-token {gate.get('status_no_token')}; with-token "
        f"{gate.get('status_with_token')} (token source: {token_source})")

    passed = all(c["ok"] for c in checks)
    report = {
        "command": "doctor",
        "base": base,
        "expected_version": expected_version,
        "repo_version": repo_version(),
        "ok": passed,
        "checks": checks,
    }
    if not passed:
        report["error"] = ("doctor FAILED: "
                           + "; ".join(f"{c['check']}: {c['detail']}"
                                       for c in checks if not c["ok"]))
    out(report, 0 if passed else 1)


# ----------------------------------------------------------------- pages ---

def cmd_pages(args) -> None:
    base = f"http://{DEFAULT_HOST}:{args.port}"
    results = []
    failures = 0
    for route, expected_title in KEY_ROUTES.items():
        entry = {"route": "/" + route, "expected_title": expected_title}
        try:
            code, body, _ = http_get(base + "/" + route)
            html = body.decode("utf-8", "replace")
            entry["status"] = code
            entry["title"] = extract_title(html)
            entry["title_ok"] = entry["title"] == expected_title
            entry["asset_hash"] = extract_asset_hash(html)
        except ConnectionError as e:
            entry.update(status=None, title=None, title_ok=False, asset_hash=None,
                         error=str(e))
        entry["ok"] = entry.get("status") == 200 and entry.get("title_ok")
        if not entry["ok"]:
            failures += 1
        results.append(entry)
    report = {
        "command": "pages", "base": base,
        "routes_total": len(results), "routes_failed": failures,
        "ok": failures == 0, "routes": results,
    }
    if failures:
        bad = [f"{r['route']}->{r.get('status')} (got title {r.get('title')!r}, "
               f"expected {r.get('expected_title')!r})"
               for r in results if not r["ok"]]
        report["error"] = (f"{failures}/{len(results)} routes failed: "
                           + "; ".join(bad))
    out(report, 0 if failures == 0 else 1)


# ------------------------------------------------------------------- api ---

def cmd_api(args) -> None:
    base = f"http://{DEFAULT_HOST}:{args.port}"
    if not args.path.startswith("/"):
        out({"command": "api", "ok": False,
             "error": "--path must start with '/' (e.g. /api/system/stats)"}, 2)
    path = args.path.rstrip("/") or "/"
    if not path.startswith("/api/"):
        out({"command": "api", "ok": False,
             "error": (f"refusing non-API path {path!r}: this harness is "
                       "read-only and only drives /api/* endpoints (SPA shell "
                       "routes belong to `pages`)")}, 2)
    method = args.method.upper()
    if method != "GET":
        out({"command": "api", "ok": False,
             "error": f"refusing method {method}: read-only harness (GET only)"}, 2)
    token, token_source = resolve_token(args.token_env)
    try:
        code, body, _ = http_get(base + path, token=token)
    except ConnectionError as e:
        out({"command": "api", "ok": False, "error": str(e), "path": path}, 1)
    expected_public = path in PUBLIC_PATHS
    token_used = token is not None
    body_text = redact(body.decode("utf-8", "replace"), [token] if token else [])
    entry = {
        "command": "api",
        "path": path,
        "status": code,
        "auth_expected": "public" if expected_public else "token-gated",
        "token_used": token_used,
        "token_source": token_source if token_used else "not-needed-or-unavailable",
        "public_allowlist_hit": expected_public,
        "body_chars": len(body_text),
        "body_truncated": len(body_text) > 4096,
        "body": body_text[:4096],
    }
    # Full body to evidence (redacted) so nothing is lost.
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", path.strip("/"))
        full = EVIDENCE_DIR / f"api-{ts}-{safe}.json"
        full.write_text(json.dumps({"path": path, "status": code,
                                    "body": body_text}, indent=2))
        entry["full_body_file"] = str(full)
    except OSError as e:
        entry["full_body_file"] = None
        entry["full_body_note"] = f"could not save full body: {e}"
    # A 401 here is a failure of this harness (missing token), not a pass.
    entry["ok"] = code == 200
    if not entry["ok"]:
        entry["error"] = (
            f"GET {path} -> {code}; expected 200"
            + ("" if code != 401
               else " (endpoint is token-gated; no token available — set "
                    f"{TOKEN_ENV} or pass --token-env)"))
    out(entry, 0 if entry["ok"] else 1)


# -------------------------------------------------------------- evidence ---

def find_browser() -> str | None:
    for name in ("chromium-browser", "chromium", "google-chrome",
                 "google-chrome-stable", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    return None


def take_screenshot(browser: str, url: str, dest: Path) -> dict:
    cmd = [browser, "--headless=new", "--no-sandbox", "--disable-gpu",
           "--window-size=1280,800", f"--screenshot={dest}", url]
    rc, _so, se = run_cmd(cmd, timeout=60)
    ok = rc == 0 and dest.exists()
    return {"ok": ok, "file": str(dest) if ok else None,
            "exit_code": rc,
            "stderr_tail": redact(se[-300:], []).replace("ERROR:gpu", "[gpu]")
                     if se else ""}


def cmd_evidence(args) -> None:
    base = f"http://{DEFAULT_HOST}:{args.port}"
    url = base + "/" + args.route.strip("/")
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    evdir = EVIDENCE_DIR / f"{stamp}-{args.feature}"
    evdir.mkdir(parents=True, exist_ok=True)
    token, token_source = resolve_token(None)
    try:
        code, body, _ = http_get(url)
    except ConnectionError as e:
        out({"command": "evidence", "ok": False, "error": str(e)}, 1)
    html = redact(body.decode("utf-8", "replace"), [token] if token else [])
    snap = evdir / "snapshot.html"
    snap.write_text(html)
    if token:
        redacted_ok = token not in html
    else:
        redacted_ok = True
    res = {
        "command": "evidence",
        "route": args.route, "feature": args.feature,
        "status": code,
        "snapshot": str(snap),
        "token_redacted_in_snapshot": redacted_ok,
        "token_source": token_source,
    }
    if args.screenshot:
        browser = find_browser()
        if browser:
            shot = evdir / "screenshot.png"
            r = take_screenshot(browser, url, shot)
            res["screenshot"] = r
            res["ok"] = code == 200 and r["ok"]
        else:
            res["screenshot"] = {"ok": False, "note": "no browser binary found"}
            res["ok"] = code == 200
    else:
        res["screenshot"] = {"ok": None, "note": "skipped (--screenshot not set)"}
        res["ok"] = code == 200
    if not res["ok"]:
        res["error"] = "evidence capture failed (see fields)"
    out(res, 0 if res["ok"] else 1)


# ----------------------------------------------------------------- gates ---

def cmd_gates(args) -> None:
    """Run the repo's existing build/gate tooling for the file we ship.

    Repo gates (from .github/workflows/lint.yml + pyproject [tool.ruff]):
      blocking: ruff check . ; advisory: ty diff.
    We gate the specific artifact (this script) + a python compile check,
    and optionally the web workspace build with --full.
    """
    results = []

    def run(name: str, cmd: list[str], timeout: int = 120) -> None:
        rc, so, se = run_cmd(cmd, timeout=timeout)
        results.append({"tool": name, "command": " ".join(cmd), "exit_code": rc,
                        "stdout_tail": redact(so[-400:], []) if so else "",
                        "stderr_tail": redact(se[-400:], []) if se else ""})

    run("py_compile", [sys.executable, "-m", "py_compile", str(SCRIPT_PATH)])
    ruff = shutil.which("ruff")
    if ruff:
        run("ruff", [ruff, "check", str(SCRIPT_PATH)])
    else:
        results.append({"tool": "ruff", "exit_code": None,
                        "note": "ruff not on PATH; skipped (repo gate, see lint.yml)"})
    if args.full:
        web = REPO_ROOT / "web"
        if (web / "node_modules").exists():
            run("web:build", ["npm", "--workspace", "web", "run", "build"], timeout=900)
        else:
            results.append({"tool": "web:build", "exit_code": None,
                            "note": "web/node_modules missing; skipped (would need "
                                    "npm install:web first)"})
    failed = [r for r in results if r.get("exit_code") not in (0, None)]
    report = {"command": "gates", "ok": not failed, "results": results}
    if failed:
        report["error"] = ("gate failures: "
                           + "; ".join(f"{r['tool']} (exit {r['exit_code']})"
                                       for r in failed))
    out(report, 0 if not failed else 1)


# ----------------------------------------------------------------- drive ---

def cmd_drive(args) -> None:
    base = f"http://{DEFAULT_HOST}:{args.port}"
    section_results: dict = {}
    failures: list[str] = []

    # 1) pages
    ns_pages = argparse.Namespace(port=args.port)
    old_argv = sys.argv
    # Reuse page logic inline (call the same helper via a mini-report).
    routes_report = _pages_collect(base)
    section_results["pages"] = routes_report
    if not routes_report["ok"]:
        failures.append("pages: " + routes_report.get("error", "failed"))

    # 2) key API endpoints (read-only, public + one gated with token)
    token, token_source = resolve_token(None)
    api_entries = []
    for p in KEY_API_PATHS:
        try:
            code, body, _ = http_get(base + p, token=token if p not in PUBLIC_PATHS else None)
            text = redact(body.decode("utf-8", "replace"), [token] if token else [])
            api_entries.append({"path": p, "status": code,
                                "public": p in PUBLIC_PATHS,
                                "body_head": text[:200]})
        except ConnectionError as e:
            api_entries.append({"path": p, "status": None, "error": str(e)})
    api_ok = all(e.get("status") == 200 or
                 (e.get("status") == 401 and not e.get("public") and token is None)
                 for e in api_entries)
    section_results["api"] = {"ok": api_ok, "endpoints": api_entries,
                              "token_source": token_source}
    if not api_ok:
        failures.append("api: " + ", ".join(
            f"{e['path']}->{e.get('status')}" for e in api_entries if e.get("status") != 200
            and not (e.get("status") == 401 and token is None)))

    # 3) repo build/gate tooling
    if not args.skip_gates:
        gates_report = _gates_collect(full=args.full_gates)
        section_results["gates"] = gates_report
        if not gates_report["ok"]:
            failures.append("gates: " + gates_report.get("error", "failed"))
    else:
        section_results["gates"] = {"ok": None, "note": "skipped (--skip-gates)"}

    # 4) evidence capture (one HTML snapshot + screenshot if available)
    if not args.no_evidence:
        evdir = EVIDENCE_DIR / f"{_dt.datetime.now(_dt.timezone.utc).strftime('%Y-%m-%d')}-drive"
        evdir.mkdir(parents=True, exist_ok=True)
        try:
            code, body, _ = http_get(base + "/")
            html = redact(body.decode("utf-8", "replace"), [token] if token else [])
            snap = evdir / "snapshot.html"
            snap.write_text(html)
            ev_res: dict = {"status": code, "snapshot": str(snap)}
            if not args.no_screenshot:
                browser = find_browser()
                if browser:
                    shot = evdir / "screenshot.png"
                    ev_res["screenshot"] = take_screenshot(browser, base + "/", shot)
                else:
                    ev_res["screenshot"] = {"ok": False, "note": "no browser binary found"}
            ev_res["ok"] = code == 200
            if not ev_res["ok"]:
                failures.append("evidence: " + json.dumps(ev_res))
            section_results["evidence"] = ev_res
        except ConnectionError as e:
            section_results["evidence"] = {"ok": False, "error": str(e)}
            failures.append("evidence: " + str(e))
    else:
        section_results["evidence"] = {"ok": None, "note": "skipped (--no-evidence)"}

    ok = not failures
    report = {"command": "drive", "base": base, "ok": ok,
              "expected_version": args.expected_version or repo_version(),
              "sections": section_results, "failures": failures}
    if not ok:
        report["error"] = "drive FAILED: " + " | ".join(failures)
    out(report, 0 if ok else 1)


def _pages_collect(base: str) -> dict:
    results = []
    failures = 0
    for route, expected_title in KEY_ROUTES.items():
        entry: dict = {"route": "/" + route, "expected_title": expected_title}
        try:
            code, body, _ = http_get(base + "/" + route)
            html = body.decode("utf-8", "replace")
            entry["status"] = code
            entry["title"] = extract_title(html)
            entry["title_ok"] = entry["title"] == expected_title
            entry["asset_hash"] = extract_asset_hash(html)
        except ConnectionError as e:
            entry.update(status=None, title=None, title_ok=False,
                         asset_hash=None, error=str(e))
        entry["ok"] = entry.get("status") == 200 and entry.get("title_ok")
        if not entry["ok"]:
            failures += 1
        results.append(entry)
    return {"ok": failures == 0, "routes_total": len(results),
            "routes_failed": failures, "routes": results,
            **({"error": f"{failures}/{len(results)} routes failed"} if failures else {})}


def _gates_collect(full: bool) -> dict:
    results = []

    def run(name: str, cmd: list[str], timeout: int = 120) -> None:
        rc, so, se = run_cmd(cmd, timeout=timeout)
        results.append({"tool": name, "command": " ".join(cmd), "exit_code": rc,
                        "stdout_tail": redact(so[-400:], []) if so else "",
                        "stderr_tail": redact(se[-400:], []) if se else ""})

    run("py_compile", [sys.executable, "-m", "py_compile", str(SCRIPT_PATH)])
    ruff = shutil.which("ruff")
    if ruff:
        run("ruff", [ruff, "check", str(SCRIPT_PATH)])
    else:
        results.append({"tool": "ruff", "exit_code": None, "note": "ruff not on PATH; skipped"})
    if full:
        web = REPO_ROOT / "web"
        if (web / "node_modules").exists():
            run("web:build", ["npm", "--workspace", "web", "run", "build"], timeout=900)
        else:
            results.append({"tool": "web:build", "exit_code": None,
                            "note": "web/node_modules missing; skipped"})
    failed = [r for r in results if r.get("exit_code") not in (0, None)]
    return {"ok": not failed, "results": results,
            **({"error": "gate failures: " + "; ".join(f"{r['tool']} (exit {r['exit_code']})"
                                                        for r in failed)} if failed else {})}


# ------------------------------------------------------------------ main ---

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="control-hermes-dashboard.py",
        description=(
            "Read-only drive + verification harness for the live Hermes Agent "
            "dashboard (hermes-dashboard.service, loopback 127.0.0.1:9119). "
            "All output is JSON; non-zero exit on any failure. "
            "Secrets only via env (HERMES_DASHBOARD_SESSION_TOKEN or "
            "--token-env VAR); never printed or written."
        ),
        epilog=(
            "examples:\n"
            "  control-hermes-dashboard.py doctor\n"
            "  control-hermes-dashboard.py doctor --port 9119 --expected-version 0.20.5\n"
            "  control-hermes-dashboard.py pages\n"
            "  control-hermes-dashboard.py api --path /api/system/stats\n"
            "  control-hermes-dashboard.py evidence --route / --feature drive --screenshot\n"
            "  control-hermes-dashboard.py drive\n"
            "  control-hermes-dashboard.py gates\n"
            "\nexit codes: 0 = all checks passed, 1 = a check failed, 2 = usage error.\n"
            "adversarial flags on doctor (--port, --expected-version, --expected-sha) "
            "force a failure for the negative proof."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd", required=True, metavar="SUBCOMMAND")

    d = sub.add_parser("doctor", help="read-only health battery (JSON; exit 0 iff all pass)")
    d.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help=f"dashboard port (default {DEFAULT_PORT})")
    d.add_argument("--expected-version", default=None,
                   help="override the repo version to expect (adversarial flag)")
    d.add_argument("--expected-sha", default=None,
                   help="expected sha256 of the served / page (adversarial flag)")
    d.set_defaults(func=cmd_doctor)

    pg = sub.add_parser("pages", help="fetch every key SPA route: status + title")
    pg.add_argument("--port", type=int, default=DEFAULT_PORT)
    pg.set_defaults(func=cmd_pages)

    a = sub.add_parser("api", help="one read-only API fetch (GET only, /api/* only)")
    a.add_argument("--path", required=True, help="API path, e.g. /api/system/stats")
    a.add_argument("--port", type=int, default=DEFAULT_PORT)
    a.add_argument("--method", default="GET",
                   help="GET only; anything else is refused")
    a.add_argument("--token-env", default=None, metavar="VAR",
                   help="name of an env var holding the session token")
    a.set_defaults(func=cmd_api)

    e = sub.add_parser("evidence",
                       help="save served HTML (token redacted) + optional screenshot")
    e.add_argument("--route", default="/", help="route to capture (default /)")
    e.add_argument("--feature", required=True, help="evidence folder name, e.g. drive")
    e.add_argument("--port", type=int, default=DEFAULT_PORT)
    e.add_argument("--screenshot", action="store_true",
                   help="also capture a headless-browser screenshot when a "
                        "browser binary is present")
    e.set_defaults(func=cmd_evidence)

    dr = sub.add_parser("drive",
                        help="full read-only pass: pages + key API + gates + evidence")
    dr.add_argument("--port", type=int, default=DEFAULT_PORT)
    dr.add_argument("--expected-version", default=None)
    dr.add_argument("--no-evidence", action="store_true")
    dr.add_argument("--no-screenshot", action="store_true")
    dr.add_argument("--skip-gates", action="store_true")
    dr.add_argument("--full-gates", action="store_true",
                    help="also run the web workspace npm build (slow)")
    dr.set_defaults(func=cmd_drive)

    g = sub.add_parser("gates", help="run the repo's existing build/gate tooling")
    g.add_argument("--full", action="store_true",
                   help="also run the web workspace npm build (slow)")
    g.set_defaults(func=cmd_gates)

    return p


def main() -> None:
    args = build_parser().parse_args()
    try:
        args.func(args)
    except SystemExit:
        raise
    except Exception as e:  # descriptive error, non-zero exit
        out({"command": getattr(args, "cmd", "unknown"), "ok": False,
             "error": f"{type(e).__name__}: {e}"}, 1)


if __name__ == "__main__":
    main()
