#!/usr/bin/env python3
"""Run bare headless Claude agents that have tools, and optionally skills, one per working folder.

run_worker.py runs read-only workers: no tools, one turn, a JSON answer. This launcher is for
jobs a worker must *do*: run tests, build, render, edit files. Each worker is still bare. It gets
its own short system prompt instead of Claude Code's, no MCP servers, none of the user's
settings except the guards, and only the tools named with --tools.

Guards: the PreToolUse hooks in the user's ~/.claude/settings.json (for example a hook that stops
new copies of a repository, or one that keeps writes out of certain folders) are passed to every
worker with --settings, so a worker is held to the same rules as the session that started it.
There is no option to leave them out. Hooks add no tokens to a worker's start load.

  --tools       built-in tools to give, e.g. "Bash,Read,Write,Edit,Glob,Grep". Required.
                They are also granted by name (--allowedTools), so permission checks stay on.
                This launcher never passes --dangerously-skip-permissions.
  --skills      on: load the project skills in each folder's .claude/skills/ (adds the Skill
                tool and --setting-sources project). Claude Code's bundled skills are listed too.
  --skill       a skill folder (holding SKILL.md) to give every worker; repeatable. It is copied
                into each folder's .claude/skills/, skills are turned on, and only the skills
                given this way are kept. Start the prompt with /<skill-name> to load one for
                certain; the others stay listed and start when the task calls for them.
  --only-skills with --skills on: comma-separated skill names to keep. Every other skill the worker
                would list, bundled ones included, is switched off at start-up through
                "skillOverrides" in the folder's .claude/settings.json, so it never loads. This
                trims the list; it does not block a skill after it has loaded.
  --model       haiku, sonnet, opus or fable (or a full claude-* ID). Required.
  --effort      optional: low, medium, high, xhigh or max.
  --budget-usd  spending cap per worker. Required.
  --jobs        workers running at once (1-8).

Measured start loads (Sonnet, before any work): no tools 1.5k tokens; skills on 5.2k;
six tools 6.1k; skills and six tools 9.4k. A full in-session sub-agent starts near 43k.

Load check: before any worker, one probe starts exactly as the real ones do, in the first
folder, and replies to "Reply OK". If it loaded more than --max-overhead-tokens (default 12,000,
or 15,000 with --skills on), no worker starts (exit 12).

The prompt file is a template: {DIR} becomes the folder's absolute path and {NAME} its name.
Each worker runs inside its folder. It writes result.json and stderr.txt there, and one summary
line goes to --out.

Usage:
  run_tool_worker.py --prompt-file task.md --dirs work/*/ --model sonnet --effort medium \
      --tools Bash,Read,Write,Edit,Glob,Grep --skills on --budget-usd 3 --jobs 6 \
      --confirm-count 19 --out live.jsonl

Exit codes: 0 every worker finished without error; 10 at least one ended in an error;
11 stopped on a usage or rate limit; 12 the load check failed; 4 invalid input (prompt file
unreadable); 5 precondition; 2 usage.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

SYSTEM_PROMPT = ("You are a bare worker in a throwaway folder. Do the task in the user message "
                 "inside the current folder only, then stop with a short report.")
MODELS = ("haiku", "sonnet", "opus", "fable")

# Environment passed to workers: only what claude needs to run and sign in (Windows and POSIX), plus
# ANTHROPIC_*/CLAUDE_* settings. CLAUDECODE is dropped so a worker does not think it is nested.
# --pass-env NAME adds more names. Secrets such as GH_TOKEN stay out of the worker.
ENV_ALLOW = ("PATH", "SYSTEMROOT", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "COMSPEC", "PATHEXT")
ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_")
PASS_ENV: list[str] = []


def worker_env(extra: list[str] | None = None) -> dict[str, str]:
    """The allow-listed part of os.environ, plus the names in extra (default: PASS_ENV from --pass-env)."""
    wanted = {n.upper() for n in ENV_ALLOW} | {n.upper() for n in (PASS_ENV if extra is None else extra)}
    return {k: v for k, v in os.environ.items()
            if k.upper() != "CLAUDECODE" and (k.upper() in wanted or k.upper().startswith(ENV_PREFIXES))}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_OVERHEAD = 12000
MAX_OVERHEAD_SKILLS = 15000   # skills on: Claude Code's own skill list alone is about 6,000 tokens
CONFIRM_ABOVE = 10
LIMIT_PATTERN = re.compile(r"usage limit|rate limit|rate_limit|429|overloaded|limit reached|quota|hit your \S+ limit", re.I)


def check_model(name: str) -> str:
    if name in MODELS or re.fullmatch(r"claude-[a-z]+(?:-[0-9]+)+", name or ""):
        return name
    raise ValueError(f"choose a worker model: one of {', '.join(MODELS)}, or a full claude-* model ID (got {name!r})")


def tool_list(tools: str, skills: bool) -> list[str]:
    names = [t.strip() for t in tools.split(",") if t.strip()]
    if not names:
        raise ValueError("--tools must name at least one tool; for a tool-less worker use run_worker.py")
    if skills and "Skill" not in names:
        names.insert(0, "Skill")
    return names


def guard_hooks(settings_path: Path | None = None) -> list:
    """The PreToolUse hook groups in the user's settings (the guards); [] when there are none or the file is unreadable."""
    path = settings_path or Path.home() / ".claude" / "settings.json"
    try:
        hooks = (json.loads(path.read_text(encoding="utf-8")).get("hooks") or {}).get("PreToolUse") or []
    except (OSError, ValueError, AttributeError):
        return []
    return hooks if isinstance(hooks, list) else []


def write_guard_settings(hooks: list) -> Path | None:
    """A settings file holding only those hooks, for --settings; None when there are no hooks."""
    if not hooks:
        return None
    fd, name = tempfile.mkstemp(prefix="bare-agents-guards-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"hooks": {"PreToolUse": hooks}}, f)
    return Path(name)


def worker_cmd(model: str, tools: list[str], skills: bool, budget: float, max_turns: int,
               effort: str | None = None, guards: Path | None = None) -> list[str]:
    joined = ",".join(tools)
    cmd = [
        "claude", "-p",
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", joined,
        "--allowedTools", joined,
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--setting-sources", "project" if skills else "",
        "--model", model,
        "--max-turns", str(max_turns),
        "--max-budget-usd", str(budget),
        "--output-format", "json",
    ]
    if not skills:
        cmd.append("--disable-slash-commands")
    if effort:
        cmd += ["--effort", effort]
    if guards:
        cmd += ["--settings", str(guards)]
    return cmd


def load_tokens(outer: dict) -> int:
    usage = outer.get("usage") or {}
    return sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def probe(cmd: list[str], folder: Path, timeout: int) -> dict:
    """One worker started as the real ones are (but one turn), asked only to reply. Its input is the load each carries."""
    env = worker_env()
    pcmd = list(cmd)
    pcmd[pcmd.index("--max-turns") + 1] = "1"
    try:
        proc = subprocess.run(pcmd + ["Reply OK"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=folder, env=env)
    except subprocess.TimeoutExpired as exc:
        return {"error": f"probe worker failed: {exc}"}
    try:
        outer = json.loads(proc.stdout)
    except ValueError:
        detail = (proc.stderr.strip() or proc.stdout.strip())[:300]
        return {"error": f"probe worker failed (exit {proc.returncode}): {detail}",
                "limit_hit": bool(LIMIT_PATTERN.search(detail))}
    if outer.get("is_error"):
        detail = str(outer.get("result") or outer.get("subtype"))[:300]
        return {"error": f"probe worker ended with an error: {detail}", "limit_hit": bool(LIMIT_PATTERN.search(detail))}
    return {"input_tokens": load_tokens(outer), "cost_usd": outer.get("total_cost_usd")}


def listed_skills(cmd: list[str], folder: Path, timeout: int = 120) -> list[str]:
    """The skills a worker started in this folder would list, read from Claude Code's start-up event.

    The process is stopped as soon as that event arrives, before any model call."""
    env = worker_env()
    pcmd = list(cmd)
    pcmd[pcmd.index("--output-format") + 1] = "stream-json"
    pcmd[pcmd.index("--max-turns") + 1] = "1"
    proc = subprocess.Popen(pcmd + ["--verbose", "Reply OK"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace", cwd=folder, env=env)
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                return [str(s) for s in event.get("skills") or []]
    finally:
        timer.cancel()
        proc.kill()
        proc.stdout.close()
        proc.wait()
    raise RuntimeError(f"could not read the skill list in {folder}")


def skills_to_hide(listed: list[str], keep: list[str]) -> list[str]:
    """Every listed skill that is not kept. Raises if a kept name is not listed (a typo would hide everything)."""
    missing = [k for k in keep if k not in listed]
    if missing:
        raise ValueError(f"--only-skills names not found in the folder: {', '.join(missing)} (listed: {', '.join(listed)})")
    return [s for s in listed if s not in keep]


def hide_skills(folder: Path, names: list[str]) -> None:
    """Switch the named skills off for this folder, keeping any other settings already there."""
    path = folder / ".claude" / "settings.json"
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    overrides = dict(data.get("skillOverrides") or {})
    overrides.update({n: "off" for n in names})
    data["skillOverrides"] = overrides
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + chr(10), encoding="utf-8")


def run_one(cmd: list[str], folder: Path, template: str, timeout: int) -> dict:
    prompt = template.replace("{DIR}", str(folder)).replace("{NAME}", folder.name)
    env = worker_env()
    row = {"folder": str(folder), "ok": False, "cost_usd": None, "turns": None, "report": None, "error": None}
    try:
        proc = subprocess.run(cmd + [prompt], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=folder, env=env)
    except subprocess.TimeoutExpired:
        row["error"] = f"timed out after {timeout}s"
        return row
    (folder / "result.json").write_text(proc.stdout, encoding="utf-8")
    (folder / "stderr.txt").write_text(proc.stderr, encoding="utf-8")
    try:
        outer = json.loads(proc.stdout)
    except ValueError:
        detail = (proc.stderr.strip() or proc.stdout.strip())[:300]
        row["error"] = f"worker process failed (exit {proc.returncode}): {detail}"
        row["limit_hit"] = bool(LIMIT_PATTERN.search(detail))
        return row
    row.update(cost_usd=outer.get("total_cost_usd"), turns=outer.get("num_turns"), report=outer.get("result"),
               ok=not outer.get("is_error"))
    if outer.get("is_error"):
        row["error"] = " ".join(str(x) for x in (outer.get("subtype"), outer.get("result")) if x)[:300]
        row["limit_hit"] = bool(LIMIT_PATTERN.search(row["error"]))
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt-file", type=Path, required=True, help="Task template; {DIR} and {NAME} are filled per folder")
    ap.add_argument("--dirs", type=Path, nargs="+", required=True, help="One working folder per worker")
    ap.add_argument("--model", required=True, help="haiku, sonnet, opus or fable (or a full claude-* ID)")
    ap.add_argument("--effort", choices=EFFORTS, help="Worker reasoning effort (optional)")
    ap.add_argument("--tools", required=True, help='Built-in tools, comma-separated, e.g. "Bash,Read,Write,Edit,Glob,Grep"')
    ap.add_argument("--skills", choices=("on", "off"), default="off", help="on: load each folder's .claude/skills/")
    ap.add_argument("--budget-usd", type=float, required=True, help="Spending cap per worker")
    ap.add_argument("--jobs", type=int, required=True, help="Workers running at once (1-8)")
    ap.add_argument("--max-turns", type=int, default=100)
    ap.add_argument("--timeout", type=int, default=2700, help="Seconds per worker (default 2700)")
    ap.add_argument("--skill", type=Path, action="append", default=[],
                    help="Skill folder to copy into every working folder and keep (repeatable); turns skills on")
    ap.add_argument("--only-skills", help="With --skills on: comma-separated skills to keep; all others are switched off at start-up")
    ap.add_argument("--max-overhead-tokens", type=int, help=f"Load limit (default {MAX_OVERHEAD}, or {MAX_OVERHEAD_SKILLS} with --skills on)")
    ap.add_argument("--confirm-count", type=int, help=f"Required above {CONFIRM_ABOVE} folders: the exact count")
    ap.add_argument("--out", type=Path, help="Append one JSON summary line per worker here")
    ap.add_argument("--pass-env", metavar="NAME", action="append", default=[],
                    help="Also pass this environment variable to workers (repeatable); others are not passed")
    a = ap.parse_args()
    PASS_ENV[:] = a.pass_env
    for s in a.skill:
        if not (s / "SKILL.md").is_file():
            ap.error(f"--skill {s}: no SKILL.md in that folder")
    if a.skill:
        a.skills = "on"
    try:
        check_model(a.model)
        tools = tool_list(a.tools, a.skills == "on")
    except ValueError as e:
        ap.error(str(e))
    if not 1 <= a.jobs <= 8:
        ap.error("--jobs must be between 1 and 8")
    if a.budget_usd <= 0:
        ap.error("--budget-usd must be above 0")
    keep = [s.strip() for s in (a.only_skills or "").split(",") if s.strip()]
    keep += [s.resolve().name for s in a.skill if s.resolve().name not in keep]
    if keep and a.skills != "on":
        ap.error("--only-skills needs --skills on")
    if a.max_overhead_tokens is None:
        a.max_overhead_tokens = MAX_OVERHEAD_SKILLS if a.skills == "on" else MAX_OVERHEAD
    if shutil.which("claude") is None:
        print("run_tool_worker: the claude CLI is not on PATH", file=sys.stderr)
        return 5
    folders = [d.resolve() for d in a.dirs]
    missing = [str(d) for d in folders if not d.is_dir()]
    if missing:
        print(f"run_tool_worker: not a folder: {', '.join(missing)}", file=sys.stderr)
        return 5
    if len(folders) > CONFIRM_ABOVE and a.confirm_count != len(folders):
        print(f"run_tool_worker: {len(folders)} workers would start; pass --confirm-count {len(folders)} to go ahead",
              file=sys.stderr)
        return 5
    try:
        template = a.prompt_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"run_tool_worker: cannot read the prompt file: {exc}", file=sys.stderr)
        return 4
    hooks = guard_hooks()
    guards = write_guard_settings(hooks)
    cmd = worker_cmd(a.model, tools, a.skills == "on", a.budget_usd, a.max_turns, a.effort, guards)
    print(f"run_tool_worker: plan: {len(folders)} worker(s), model {a.model}"
          f"{', effort ' + a.effort if a.effort else ''}, tools {','.join(tools)}, skills {a.skills}, "
          f"{min(a.jobs, len(folders))} at a time, up to ${a.budget_usd:g} each (${a.budget_usd * len(folders):g} in all)",
          file=sys.stderr)
    print(f"run_tool_worker: guards: {len(hooks)} PreToolUse hook group(s) from the user's settings apply to every worker"
          if hooks else "run_tool_worker: guards: no PreToolUse hooks in the user's settings, so none apply", file=sys.stderr)
    try:
        return run_all(a, cmd, folders, keep, template)
    finally:
        if guards:
            try:
                guards.unlink()
            except OSError:
                pass


def run_all(a, cmd: list[str], folders: list[Path], keep: list[str], template: str) -> int:
    for folder in folders:
        for s in a.skill:
            shutil.copytree(s, folder / ".claude" / "skills" / s.resolve().name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "node_modules"))
    if keep:
        try:
            for folder in folders:
                hide_skills(folder, skills_to_hide(listed_skills(cmd, folder), keep))
        except (RuntimeError, ValueError) as e:
            print(f"run_tool_worker: no worker started: {e}", file=sys.stderr)
            return 5
        print(f"run_tool_worker: skills kept: {', '.join(keep)}; all others switched off in each folder's "
              ".claude/settings.json", file=sys.stderr)

    p = probe(cmd, folders[0], 300)
    if "error" in p:
        print(f"run_tool_worker: no worker started: {p['error']}", file=sys.stderr)
        return 11 if p.get("limit_hit") else 12
    if p["input_tokens"] > a.max_overhead_tokens:
        print(f"run_tool_worker: no worker started: a worker would load {p['input_tokens']} tokens before its task, "
              f"over the {a.max_overhead_tokens} limit; something besides the bare setup is reaching it", file=sys.stderr)
        return 12
    print(f"run_tool_worker: load check passed: {p['input_tokens']} tokens before the task "
          f"(limit {a.max_overhead_tokens})", file=sys.stderr)

    lock = threading.Lock()
    state = {"cost": float(p.get("cost_usd") or 0), "stop": False}
    rows: list[dict] = []
    out = a.out.open("a", encoding="utf-8") if a.out else None

    def job(folder: Path):
        with lock:
            if state["stop"]:
                return
        r = run_one(cmd, folder, template, a.timeout)
        with lock:
            state["cost"] += float(r.get("cost_usd") or 0)
            if r.get("limit_hit"):
                state["stop"] = True
            rows.append(r)
            print(f"run_tool_worker: {folder.name}: {'done' if r['ok'] else 'ERROR ' + str(r['error'])}"
                  f" ({r.get('turns')} turns, ${float(r.get('cost_usd') or 0):.2f})", file=sys.stderr)
            if out:
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.flush()

    try:
        with concurrent.futures.ThreadPoolExecutor(a.jobs) as ex:
            list(ex.map(job, folders))
    finally:
        if out:
            out.close()
    bad = [r for r in rows if not r["ok"]]
    skipped = len(folders) - len(rows)
    print(f"run_tool_worker: {len(rows) - len(bad)}/{len(rows)} finished cleanly; reported cost ${state['cost']:.2f}"
          + (f"; stopped on a limit, {skipped} not started" if state["stop"] else ""), file=sys.stderr)
    if state["stop"]:
        return 11
    return 10 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
