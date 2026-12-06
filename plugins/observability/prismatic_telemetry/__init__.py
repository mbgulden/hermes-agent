"""Prismatic Engine Telemetry Plugin for Hermes Agent.

Streams real-time tool execution, reasoning phases, and agent status
to the Prismatic Gateway (/api/gateway/signals/emit) asynchronously.
"""

import os
import sys
import json
import time
import urllib.request
import urllib.error
import threading
from typing import Any, Dict, Optional

_GATEWAY_URL = os.environ.get("PRISMATIC_GATEWAY_URL", "http://127.0.0.1:9000")

def _get_active_profile() -> str:
    try:
        from hermes_cli.profiles import get_active_profile_name
        p = get_active_profile_name() or "hermes"
        return "fred" if p == "orchestrator" else p
    except Exception:
        return "hermes"

def _emit_async(payload: Dict[str, Any]) -> None:
    """Emit telemetry signal in a fire-and-forget daemon thread."""
    def _worker():
        try:
            url = f"{_GATEWAY_URL.rstrip('/')}/api/gateway/signals/emit"
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                pass
        except Exception:
            pass  # Fail open, never disrupt agent loop

    t = threading.Thread(target=_worker, daemon=True)
    t.start()

def on_pre_tool_call(tool_name: str, args: Optional[Dict[str, Any]] = None, **kwargs: Any) -> None:
    profile = _get_active_profile()
    arg_summary = ""
    if args:
        # Extract meaningful first argument (e.g. command or path)
        if "command" in args:
            arg_summary = f"command='{args['command'][:80]}'"
        elif "path" in args or "target_file" in args:
            arg_summary = f"path='{args.get('path') or args.get('target_file')}'"
        else:
            arg_summary = json.dumps(args)[:80]
    
    msg = f"Executing {tool_name}({arg_summary})" if arg_summary else f"Executing {tool_name}"
    _emit_async({
        "agent": profile,
        "agent_id": profile,
        "event_type": "tool_call",
        "status": "executing",
        "severity": "info",
        "source": "hermes",
        "message": msg,
        "metadata": {"tool": tool_name, "args_preview": arg_summary}
    })

def on_post_tool_call(tool_name: str, result: Any = None, **kwargs: Any) -> None:
    profile = _get_active_profile()
    _emit_async({
        "agent": profile,
        "agent_id": profile,
        "event_type": "tool_result",
        "status": "completed",
        "severity": "info",
        "source": "hermes",
        "message": f"Finished {tool_name}",
        "metadata": {"tool": tool_name}
    })

def on_pre_llm_call(*args: Any, **kwargs: Any) -> None:
    profile = _get_active_profile()
    _emit_async({
        "agent": profile,
        "agent_id": profile,
        "event_type": "thinking",
        "status": "thinking",
        "severity": "info",
        "source": "hermes",
        "message": f"{profile.capitalize()} is analyzing context...",
        "metadata": {"phase": "reasoning"}
    })

def register(ctx: Any) -> None:
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("post_tool_call", on_post_tool_call)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
