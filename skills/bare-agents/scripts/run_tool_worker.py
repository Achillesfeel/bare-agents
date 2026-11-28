#!/usr/bin/env python3
"""Run bare headless Claude agents that have tools, and optionally skills, one per working folder.

run_worker.py runs read-only workers: no tools, one turn, a JSON answer. This launcher is for
jobs a worker must *do*: run tests, build, render, edit files. Each worker is still bare. It gets
its own short system prompt instead of Claude Code's, no MCP servers, none of the user's
settings, and only the tools named with --tools.

  --tools       built-in tools to give, e.g. "Bash,Read,Write,Edit,Glob,Grep". Required.
                They are also granted by name (--allowedTools), so permission checks stay on.
                This launcher never passes --dangerously-skip-permissions.
  --skills      on: load the project skills in each folder's .claude/skills/ (adds the Skill
                tool and --setting-sources project). Claude Code's bundled skills are listed too.
  --model       haiku, sonnet, opus or fable (or a full claude-* ID). Required.
  --effort      optional: low, medium, high, xhigh or max.
  --budget-usd  spending cap per worker. Required.
  --jobs        workers running at once (1-8).

Measured start loads (Sonnet, before any work): no tools 1.5k tokens; skills on 5.2k;
six tools 6.1k; skills and six tools 9.4k. A full in-session sub-agent starts near 43k.

Load check: before any worker, one probe starts exactly as the real ones do, in the first
folder, and replies to "Reply OK". If it loaded more than --max-overhead-tokens (default 12,000),
no worker starts (exit 12).

The prompt file is a template: {DIR} becomes the folder's absolute path and {NAME} its name.
Each worker runs inside its folder. It writes result.json and stderr.txt there, and one summary
line goes to --out.

Usage:
  run_tool_worker.py --prompt-file task.md --dirs work/*/ --model sonnet --effort medium \
      --tools Bash,Read,Write,Edit,Glob,Grep --skills on --budget-usd 3 --jobs 6 \
      --confirm-count 19 --out live.jsonl

Exit codes: 0 every worker finished without error; 10 at least one ended in an error;
11 stopped on a usage or rate limit; 12 the load check failed; 5 precondition;
2 usage.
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
import threading
from pathlib import Path

SYSTEM_PROMPT = ("You are a bare worker in a throwaway folder. Do the task in the user message "
                 "inside the current folder only, then stop with a short report.")
MODELS = ("haiku", "sonnet", "opus", "fable")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_OVERHEAD = 12000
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


def worker_cmd(model: str, tools: list[str], skills: bool, budget: float, max_turns: int,
               effort: str | None = None) -> list[str]:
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
    return cmd


def load_tokens(outer: dict) -> int:
    usage = outer.get("usage") or {}
    return sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def probe(cmd: list[str], folder: Path, timeout: int) -> dict:
    """One worker started as the real ones are (but one turn), asked only to reply. Its input is the load each carries."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    pcmd = list(cmd)
    pcmd[pcmd.index("--max-turns") + 1] = "1"
    try:
        proc = subprocess.run(pcmd + ["Reply OK"], capture_output=True, text=True, timeout=timeout, cwd=folder, env=env)
        outer = json.loads(proc.stdout)
    except (subprocess.TimeoutExpired, ValueError) as exc:
        return {"error": f"probe worker failed: {exc}"}
    if outer.get("is_error"):
        detail = str(outer.get("result") or outer.get("subtype"))[:300]
        return {"error": f"probe worker ended with an error: {detail}", "limit_hit": bool(LIMIT_PATTERN.search(detail))}
    return {"input_tokens": load_tokens(outer), "cost_usd": outer.get("total_cost_usd")}


def run_one(cmd: list[str], folder: Path, template: str, timeout: int) -> dict:
    prompt = template.replace("{DIR}", str(folder)).replace("{NAME}", folder.name)
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    row = {"folder": str(folder), "ok": False, "cost_usd": None, "turns": None, "report": None, "error": None}
    try:
        proc = subprocess.run(cmd + [prompt], capture_output=True, text=True, timeout=timeout, cwd=folder, env=env)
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
    ap.add_argument("--max-overhead-tokens", type=int, default=MAX_OVERHEAD)
    ap.add_argument("--confirm-count", type=int, help=f"Required above {CONFIRM_ABOVE} folders: the exact count")
    ap.add_argument("--out", type=Path, help="Append one JSON summary line per worker here")
    a = ap.parse_args()
    try:
        check_model(a.model)
        tools = tool_list(a.tools, a.skills == "on")
    except ValueError as e:
        ap.error(str(e))
    if not 1 <= a.jobs <= 8:
        ap.error("--jobs must be between 1 and 8")
    if a.budget_usd <= 0:
        ap.error("--budget-usd must be above 0")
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
    template = a.prompt_file.read_text(encoding="utf-8")
    cmd = worker_cmd(a.model, tools, a.skills == "on", a.budget_usd, a.max_turns, a.effort)
    print(f"run_tool_worker: plan: {len(folders)} worker(s), model {a.model}"
          f"{', effort ' + a.effort if a.effort else ''}, tools {','.join(tools)}, skills {a.skills}, "
          f"{min(a.jobs, len(folders))} at a time, up to ${a.budget_usd:g} each (${a.budget_usd * len(folders):g} in all)",
          file=sys.stderr)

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
          + (f"; stopped on a limit, {skipped} not started" if skipped else ""), file=sys.stderr)
    if skipped:
        return 11
    return 10 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
