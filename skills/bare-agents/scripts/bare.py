"""The parts every bare-agents launcher shares: the worker environment, the model check, the limit pattern,
the token count and the load-check probe. Imported by run_oneshot.py and run_tool_worker.py; not run by itself."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Callable

MODELS = ("haiku", "sonnet", "opus", "fable")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_JOBS = 16   # one laptop did best at 15 to 16 slim agents at once, and worse at 20
CONFIRM_ABOVE = 10
LIMIT_PATTERN = re.compile(r"usage limit|rate limit|rate_limit|429|overloaded|limit reached|quota|hit your \S+ limit", re.I)

# Environment passed to workers: only what claude needs to run and sign in (Windows and POSIX), plus
# ANTHROPIC_* settings. --pass-env NAME adds more names. Secrets such as GH_TOKEN stay out of the worker.
# CLAUDE_* is named one by one, because a session puts its own token, socket and ids there.
ENV_ALLOW = ("PATH", "SYSTEMROOT", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "COMSPEC", "PATHEXT",
             "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
             "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_GIT_BASH_PATH",
             # Windows facts about the machine, no secrets. Without them a tool in the worker expands
             # %SystemDrive% or %ProgramData% to the literal text and writes into a folder of that name.
             "SYSTEMDRIVE", "WINDIR", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
             "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH",
             "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")
ENV_PREFIXES = ("ANTHROPIC_",)
# The session's own variables: --pass-env does not add these. Without CLAUDECODE a worker does not think it is nested.
ENV_NEVER = re.compile(r"CLAUDECODE|CLAUDE_PID|CLAUDE_.*(MESSAGING|SESSION).*")


def worker_env(extra: list[str] | None = None) -> dict[str, str]:
    """The allow-listed part of os.environ, plus the names in extra (from --pass-env)."""
    wanted = {n.upper() for n in ENV_ALLOW} | {n.upper() for n in extra or []}
    return {k: v for k, v in os.environ.items()
            if not ENV_NEVER.fullmatch(k.upper()) and (k.upper() in wanted or k.upper().startswith(ENV_PREFIXES))}


def check_model(name: str) -> str:
    """Accept one of the four model families, or a full claude-* model ID."""
    if name in MODELS or re.fullmatch(r"claude-[a-z]+(?:-[0-9]+)+", name or ""):
        return name
    raise ValueError(f"choose a worker model: one of {', '.join(MODELS)}, or a full claude-* model ID (got {name!r})")


def load_tokens(outer: dict) -> int:
    """Every input token a reply counts, cached ones included: Claude Code reports most of a start load as cache."""
    usage = outer.get("usage") or {}
    return sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _json_object(stdout: str) -> dict | None:
    try:
        outer = json.loads(stdout)
    except ValueError:
        return None
    return outer if isinstance(outer, dict) else None


def probe(cmd: list[str], *, env: dict, timeout: float, cwd: Path | None = None, stdin: str = "Reply OK",
          read: Callable[[str], dict | None] = _json_object) -> dict:
    """Start one worker exactly as the real ones start, asked only to reply. Its input tokens are the load every
    worker carries before its task. Returns {input_tokens, cost_usd}, or {error, limit_hit} when it failed.
    read turns stdout into the final result object (None when there is none)."""
    try:
        proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired as exc:
        return {"error": f"probe worker failed: {exc}"}
    outer = read(proc.stdout or "")
    if outer is None:
        detail = ((proc.stderr or "").strip() or (proc.stdout or "").strip())[:300]
        return {"error": f"probe worker failed (exit {proc.returncode}): {detail}",
                "limit_hit": bool(LIMIT_PATTERN.search(detail))}
    if outer.get("is_error") or outer.get("subtype", "success") != "success":
        detail = str(outer.get("result") or outer.get("subtype"))[:300]
        return {"error": f"probe worker ended with an error: {detail}", "limit_hit": bool(LIMIT_PATTERN.search(detail))}
    return {"input_tokens": load_tokens(outer), "cost_usd": outer.get("total_cost_usd")}
