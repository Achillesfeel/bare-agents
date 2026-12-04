#!/usr/bin/env python3
"""Run doers: bare headless Claude agents with the tools (and optionally skills) you name, one per folder.

Each doer runs in its own folder with the user's PreToolUse guard hooks, permission checks on, and its whole
process tree stopped on timeout or exit. One launch can run a wide wave (--key-file, --per-key, --control).

Usage:
  run_tool_worker.py --prompt-file task.md --dirs work/*/ --model sonnet --effort medium
      --tools Bash,Read,Write --budget-usd 3 --jobs 6 --confirm-count 19 --out live.jsonl

Flags, outputs and exit codes: references/commands.md
"""
from __future__ import annotations

import argparse
import collections
import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bare  # noqa: E402
from bare import CONFIRM_ABOVE, EFFORTS, LIMIT_PATTERN, MAX_JOBS, MODELS, check_model, load_tokens  # noqa: E402,F401

SYSTEM_PROMPT = ("You are a bare worker in a throwaway folder. Do the task in the user message "
                 "inside the current folder only, then stop with a short report.")
# Added when --skill names skills. The skills that ask before they start go on in a headless run
# only when the task names them, and a worker cannot see the launcher's options.
NAMED_SKILLS = (" The task names these skills: {names}. Start any of them that fits without asking first; "
                "every other question or limit in a skill still holds.")
PASS_ENV: list[str] = []   # from --pass-env


def worker_env(extra: list[str] | None = None) -> dict[str, str]:
    return bare.worker_env(PASS_ENV if extra is None else extra)


MAX_OVERHEAD = 12000
MAX_OVERHEAD_SKILLS = 15000   # skills on: Claude Code's own skill list alone is about 6,000 tokens
MAX_PULSE = 3600   # a very long wait overflows and would end the pulse
CONTROL_EVERY = 1.0   # seconds between two reads of the --control file


def tool_list(tools: str, skills: bool) -> list[str]:
    names = [t.strip() for t in tools.split(",") if t.strip()]
    if not names:
        raise ValueError("--tools must name at least one tool; for a tool-less agent use run_oneshot.py")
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
               effort: str | None = None, guards: Path | None = None, named: list[str] | None = None) -> list[str]:
    joined = ",".join(tools)
    system = SYSTEM_PROMPT + (NAMED_SKILLS.format(names=", ".join(named)) if named else "")
    cmd = [
        "claude", "-p",
        "--system-prompt", system,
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


def probe(cmd: list[str], folder: Path, timeout: int) -> dict:
    """One worker started as the real ones are (but one turn), asked only to reply."""
    pcmd = list(cmd)
    pcmd[pcmd.index("--max-turns") + 1] = "1"
    return bare.probe(pcmd, env=worker_env(), timeout=timeout, cwd=folder)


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
            if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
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
        raise ValueError(f"--skill names not found in the folder: {', '.join(missing)} (listed: {', '.join(listed)})")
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


class _JobLimits(ctypes.Structure):   # JOBOBJECT_BASIC_LIMIT_INFORMATION
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32)]


class _JobExtendedLimits(ctypes.Structure):   # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [("BasicLimitInformation", _JobLimits), ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


_kernel32 = None
_WARNED: set[str] = set()   # stderr warnings already given once


def warn_once(text: str) -> None:
    if text not in _WARNED:
        _WARNED.add(text)
        print(f"run_tool_worker: {text}", file=sys.stderr)


def _windows_job(pid: int):
    """A job object that holds this process, and every process it starts, and kills them all when its last handle
    closes: when the worker ends, when it is stopped, or when the launcher dies, even killed hard. None if it
    cannot be made (the caller falls back to taskkill /T)."""
    global _kernel32
    from ctypes import wintypes
    try:
        if _kernel32 is None:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateJobObjectW.restype = wintypes.HANDLE
            k.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
            k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
            k.OpenProcess.restype = wintypes.HANDLE
            k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            k.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
            k.CloseHandle.argtypes = (wintypes.HANDLE,)
            _kernel32 = k
        k = _kernel32
        job = k.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = _JobExtendedLimits()
            info.BasicLimitInformation.LimitFlags = 0x2000   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):   # extended limits
                raise ctypes.WinError(ctypes.get_last_error())
            # The launcher still holds the process (Popen keeps its handle), so this pid cannot belong to another.
            handle = k.OpenProcess(0x0001 | 0x0100, False, pid)   # PROCESS_TERMINATE | PROCESS_SET_QUOTA
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not k.AssignProcessToJobObject(job, handle):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                k.CloseHandle(handle)
        except OSError:
            k.CloseHandle(job)
            raise
        return job
    except (OSError, AttributeError) as exc:
        warn_once(f"could not put a worker in a Windows job object ({exc}); stopping worker trees with taskkill /T instead")
        return None


LIVE_TREES: set = set()   # WorkerTree objects whose worker has not ended
_LIVE_LOCK = threading.Lock()
STOPPING = threading.Event()   # set by kill_all_trees: a worker that starts after it is stopped at once


class WorkerTree:
    """One worker process and every process it starts, so the whole tree can be stopped at once.

    Windows: the worker goes into its own kill-on-close job object. POSIX: it leads its own session, and its
    process group is killed. A timed-out agent's scripts kept running for hours without this."""

    def __init__(self, args: list[str], cwd: Path, env: dict):
        extra = {} if os.name == "nt" else {"start_new_session": True}
        self.lock = threading.Lock()
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", cwd=cwd, env=env, **extra)
        self.job = _windows_job(self.proc.pid) if os.name == "nt" else None
        with _LIVE_LOCK:
            LIVE_TREES.add(self)
        if STOPPING.is_set():   # the launcher began stopping while this worker was being started
            self.kill()

    def kill(self) -> None:
        """Stop the worker and everything it started."""
        with self.lock:
            if os.name != "nt":
                self._killpg()
            elif self.job:
                _kernel32.TerminateJobObject(self.job, 1)
            elif self.proc.poll() is None:
                # The worker still runs, so its pid is its own; taskkill walks its children from it.
                subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
            try:
                self.proc.kill()
            except OSError:
                pass

    def close(self) -> None:
        """After the worker ended: stop anything it left running and let go of the tree."""
        with _LIVE_LOCK:
            LIVE_TREES.discard(self)
        with self.lock:
            if os.name != "nt":
                self._killpg()
            elif self.job:
                _kernel32.CloseHandle(self.job)   # kill on close: whatever the worker left behind stops here
                self.job = None

    def _killpg(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _exit_on_signal(signum, frame):
    raise SystemExit(128 + signum)


def kill_all_trees() -> None:
    """Stop every live worker tree (the launcher was interrupted or is exiting)."""
    STOPPING.set()
    with _LIVE_LOCK:
        trees = list(LIVE_TREES)
    for tree in trees:
        tree.kill()


def run_tree(args: list[str], *, cwd: Path, env: dict, timeout: float, input: str = "") -> subprocess.CompletedProcess:
    """Like subprocess.run(capture_output=True, text=True), but a timeout stops the worker's whole process tree,
    and whatever the worker left running is stopped when it ends."""
    tree = WorkerTree(args, cwd, env)
    try:
        try:
            out, err = tree.proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            tree.kill()
            tree.proc.communicate()
            raise subprocess.TimeoutExpired(args, timeout) from None
        return subprocess.CompletedProcess(args, tree.proc.returncode, out, err)
    finally:
        tree.close()


def folder_key(folder: Path, name: str) -> str:
    """The first line of <folder>/name, stripped; a folder without it (or with an empty first line) is its own key."""
    try:
        with (folder / name).open(encoding="utf-8-sig", errors="replace") as f:
            key = f.readline().strip()
    except OSError:
        key = ""
    return key or str(folder)


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


CONTROL_RULES = {   # key: (test of a good value, what a good value is)
    "jobs": (lambda v: _number(v) and v == int(v) and 1 <= v <= MAX_JOBS, f"a whole number from 1 to {MAX_JOBS}"),
    "per_key": (lambda v: _number(v) and v == int(v) and v >= 1, "a whole number, 1 or more"),
    "stagger": (lambda v: _number(v) and 0 <= v <= MAX_PULSE, f"seconds, 0 or more and at most {MAX_PULSE}"),
    "pause": (lambda v: isinstance(v, bool), "true or false"),
}


def _shown(v) -> str:
    return json.dumps(v) if isinstance(v, bool) or v is None else f"{v:g}"


def read_control(path: Path, live: dict, has_keys: bool) -> None:
    """Apply the good values in the control file to live, printing one line for each change. A missing file, bad
    JSON or a bad value changes nothing and gets one stderr warning per distinct problem; the last good values stay."""
    keep = "; keeping the last good values"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        warn_once(f"control file {path}: not found{keep}")
        return
    except (OSError, ValueError) as exc:
        warn_once(f"control file {path}: not readable as JSON ({exc}){keep}")
        return
    if not isinstance(data, dict):
        warn_once(f"control file {path}: not a JSON object{keep}")
        return
    for key, value in data.items():
        if key not in CONTROL_RULES:
            warn_once(f"control file {path}: {key} is not a setting (jobs, per_key, stagger, pause); ignored")
            continue
        good, wanted = CONTROL_RULES[key]
        if not good(value):
            warn_once(f"control file {path}: {key} {json.dumps(value)} ignored: it must be {wanted}{keep}")
            continue
        if key == "per_key" and not has_keys:
            warn_once(f"control file {path}: per_key needs --key-file; ignored")
            continue
        if key in ("jobs", "per_key"):
            value = int(value)
        if live[key] != value:
            print(f"run_tool_worker: control: {key} {_shown(live[key])} -> {_shown(value)}", file=sys.stderr)
            live[key] = value


def run_one(cmd: list[str], folder: Path, template: str, timeout: int) -> dict:
    prompt = template.replace("{DIR}", str(folder)).replace("{NAME}", folder.name)
    env = worker_env()
    row = {"folder": str(folder), "ok": False, "cost_usd": None, "turns": None, "report": None, "error": None}
    try:
        proc = run_tree(cmd, input=prompt, cwd=folder, env=env, timeout=timeout)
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
    ap.add_argument("--jobs", type=int, required=True, help=f"Workers running at once (1-{MAX_JOBS})")
    ap.add_argument("--key-file", metavar="NAME",
                    help="A folder's key is the first line of <folder>/NAME; a folder without it is its own key")
    ap.add_argument("--per-key", type=int, help="With --key-file: at most this many workers of one key at once")
    ap.add_argument("--control", type=Path, metavar="FILE",
                    help="JSON file read about once a second while the wave runs: jobs, per_key, stagger, pause")
    ap.add_argument("--max-turns", type=int, default=100)
    ap.add_argument("--timeout", type=int, default=2700, help="Seconds per worker (default 2700)")
    ap.add_argument("--pulse-seconds", type=float, default=120,
                    help="Print a progress line this often while workers run (default 120, at most 3600; 0 = off)")
    ap.add_argument("--skill", type=Path, action="append", default=[],
                    help="Skill folder to copy into every working folder and keep (repeatable); turns skills on")
    ap.add_argument("--confirm-count", type=int, help=f"Required above {CONFIRM_ABOVE} folders: the exact count")
    ap.add_argument("--out", type=Path, help="Append one JSON summary line per worker here")
    ap.add_argument("--pass-env", metavar="NAME", action="append", default=[],
                    help="Also pass this environment variable to workers (repeatable); others are not passed, "
                    "and the session's own never are")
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
    if not 1 <= a.jobs <= MAX_JOBS:
        ap.error(f"--jobs must be between 1 and {MAX_JOBS}")
    if a.per_key is not None and a.per_key < 1:
        ap.error("--per-key must be 1 or more")
    if a.per_key is not None and not a.key_file:
        print("run_tool_worker: --per-key needs --key-file: name the file in each folder whose first line is its key",
              file=sys.stderr)
        return 4
    if a.budget_usd <= 0:
        ap.error("--budget-usd must be above 0")
    if not 0 <= a.pulse_seconds <= MAX_PULSE:
        ap.error(f"--pulse-seconds must be 0 or more and at most {MAX_PULSE}")
    named = list(dict.fromkeys(s.resolve().name for s in a.skill))
    keep = named   # --skill: only the skills given are kept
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
    cmd = worker_cmd(a.model, tools, a.skills == "on", a.budget_usd, a.max_turns, a.effort, guards, named)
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
    running: dict[Path, float] = {}   # folder -> when its worker started
    over = threading.Event()
    out = a.out.open("a", encoding="utf-8") if a.out else None

    def pulse():
        while not over.wait(a.pulse_seconds):
            with lock:
                if not running:
                    continue
                now = time.monotonic()
                names = ", ".join(f"{f.name} {int((now - start) // 60)}m" for f, start in running.items())
                print(f"run_tool_worker: still running: {names}; {len(rows)} of {len(folders)} finished, "
                      f"${state['cost']:.2f} so far", file=sys.stderr)

    changed = threading.Condition(lock)   # notified when a worker starts or finishes
    waiting = list(folders)
    busy: set[Path] = set()   # folders holding a slot: from the scheduler's start until their row is written
    keys = {f: folder_key(f, a.key_file) if a.key_file else str(f) for f in folders}
    live = {"jobs": a.jobs, "per_key": a.per_key, "stagger": 0, "pause": False}   # --control may change these
    last_start = [float("-inf")]   # when the last worker really started

    def job(folder: Path):
        with lock:
            running[folder] = last_start[0] = time.monotonic()
            changed.notify_all()
        try:
            r = run_one(cmd, folder, template, a.timeout)
        except BaseException as exc:   # raised again in the main thread, as the thread pool used to
            with lock:
                state.setdefault("crash", exc)
                running.pop(folder, None)
                busy.discard(folder)
                changed.notify_all()
            return
        if a.key_file:
            r["key"] = keys[folder]
        with lock:
            running.pop(folder, None)
            state["cost"] += float(r.get("cost_usd") or 0)
            if r.get("limit_hit"):
                state["stop"] = True
            rows.append(r)
            print(f"run_tool_worker: {folder.name}: {'done' if r['ok'] else 'ERROR ' + str(r['error'])}"
                  f" ({r.get('turns')} turns, ${float(r.get('cost_usd') or 0):.2f})", file=sys.stderr)
            if out and not out.closed:   # closed only if the launcher gave up waiting for this worker on its way out
                out.write(json.dumps(r, ensure_ascii=False) + "\n")
                out.flush()
            # The slot frees only now, so a limit this worker hit stops the next start, and the row is counted.
            busy.discard(folder)
            changed.notify_all()

    # Without a pulse a long run printed nothing until its first worker finished.
    beat = threading.Thread(target=pulse, daemon=True) if a.pulse_seconds else None
    if beat:
        beat.start()

    def next_folder() -> Path | None:
        """The first waiting folder whose key is under its cap, taken off the queue; None when none may start."""
        if live["pause"] or len(busy) >= live["jobs"]:
            return None
        # A stagger counts from when the last worker really started, so it waits for that start first.
        if live["stagger"] and (len(busy) > len(running) or time.monotonic() - last_start[0] < live["stagger"]):
            return None
        cap = live["per_key"]
        held = collections.Counter(keys[f] for f in busy)
        for i, folder in enumerate(waiting):
            if cap is None or held[keys[folder]] < cap:
                return waiting.pop(i)
        return None

    threads: list[threading.Thread] = []
    STOPPING.clear()
    _WARNED.clear()
    read_at = float("-inf")
    # POSIX: each worker leads its own session, so a terminal's hang-up or a plain `kill` no longer reaches it.
    # Those signals become a normal exit here, which stops every worker's tree on the way out.
    old_handlers = {}
    if os.name != "nt" and threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGHUP):
            old_handlers[sig] = signal.signal(sig, _exit_on_signal)
    try:
        # The scheduler runs here, in the main thread, and never blocks for long, so Ctrl+C reaches it at once.
        with lock:
            while waiting or busy:
                if "crash" in state:
                    raise state["crash"]
                if state["stop"]:
                    waiting.clear()
                if a.control and time.monotonic() - read_at >= CONTROL_EVERY:
                    read_control(a.control, live, bool(a.key_file))
                    read_at = time.monotonic()
                folder = next_folder()
                if folder:
                    busy.add(folder)
                    t = threading.Thread(target=job, args=(folder,), daemon=True)
                    threads.append(t)
                    t.start()
                    continue
                stagger_left = live["stagger"] - (time.monotonic() - last_start[0])
                changed.wait(min(0.1, max(0.005, stagger_left)))
    except BaseException:   # interrupted, or exiting on an error: stop every running worker's whole tree
        kill_all_trees()
        raise
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        for t in threads:   # each ends soon: its worker finished or was just stopped
            t.join(30)
        over.set()
        if beat:
            beat.join()
        if out:
            with lock:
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
