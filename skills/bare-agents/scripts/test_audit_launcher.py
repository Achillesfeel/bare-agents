"""Offline tests for launcher breaks that the suite did not notice when bugs were planted on 3 Dec 2026.

Each test names the planted bug it catches. The launcher runs end to end through main(); claude is swapped for
a small Python child that receives the real command line, so a flag that is dropped on the way is seen here.
No claude call. Run with: python3 -m pytest -q test_audit_launcher.py
"""
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tw = _load("run_tool_worker")
ro = _load("run_oneshot")

# argv[1] is the mode; the rest is the real claude command line. The prompt comes on stdin, and
# "Reply OK" marks the load check. The report of a worker is what it found in its --settings file.
CHILD = r"""
import json, pathlib, sys, time
mode, args = sys.argv[1], sys.argv[2:]
here = pathlib.Path.cwd()
prompt = "" if "stream-json" in args else sys.stdin.read()
probe = prompt == "Reply OK"
if "stream-json" in args:
    skills = sorted(p.name for p in (here / ".claude" / "skills").iterdir()) + ["dataviz"]
    print(json.dumps({"type": "system", "subtype": "init", "skills": skills}))
    sys.exit(0)
if mode == "broken":
    sys.exit("boom")
if mode == "slow" and not probe:
    time.sleep(6)
usage = {"input_tokens": 6000}
if mode == "cached":
    usage = {"input_tokens": 4, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 40000}
report = "no settings"
if "--settings" in args:
    report = pathlib.Path(args[args.index("--settings") + 1]).read_text(encoding="utf-8")
failed = mode == "error" and not probe and here.name == "w1"
print(json.dumps({"is_error": failed, "subtype": "error_during_execution" if failed else "success",
                  "result": report, "usage": usage, "num_turns": 1, "total_cost_usd": 0.01}))
"""


def run_doer(monkeypatch, capsys, tmp_path, mode, *extra, folders=1, guards=None):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    settings = {"hooks": {"PreToolUse": guards}} if guards else {}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))          # Path.home() on POSIX
    monkeypatch.setenv("USERPROFILE", str(home))   # Path.home() on Windows
    real = tw.worker_cmd
    monkeypatch.setattr(tw, "worker_cmd", lambda *a, **k: [sys.executable, "-c", CHILD, mode, *real(*a, **k)[1:]])
    monkeypatch.setattr(tw.shutil, "which", lambda name: "/usr/bin/claude")
    (tmp_path / "t.md").write_text("Work in {DIR}", encoding="utf-8")
    dirs = [tmp_path / f"w{i}" for i in range(folders)]
    for d in dirs:
        d.mkdir(exist_ok=True)
    out = tmp_path / "out.jsonl"
    monkeypatch.setattr(sys, "argv", ["run_tool_worker.py", "--prompt-file", str(tmp_path / "t.md"), "--dirs",
                                      *map(str, dirs), "--model", "sonnet", "--tools", "Read", "--budget-usd", "1",
                                      "--jobs", "1", "--out", str(out), *extra])
    code = tw.main()
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
    return code, rows, capsys.readouterr().err


def test_load_check_counts_cached_tokens(monkeypatch, capsys, tmp_path):
    # Claude Code reports most of a heavy start load as cache tokens: 4 + 3,000 + 40,000 = 43,004.
    code, rows, err = run_doer(monkeypatch, capsys, tmp_path, "cached")
    assert code == 12 and rows == [] and "43004" in err, err


def test_probe_failure_that_is_not_a_limit_exits_12(monkeypatch, capsys, tmp_path):
    # Exit 11 tells the caller to wait and rerun; a broken probe is a failed load check, exit 12.
    code, rows, err = run_doer(monkeypatch, capsys, tmp_path, "broken")
    assert code == 12 and rows == [] and "boom" in err, err


def test_oneshot_load_limit_is_the_documented_3000(monkeypatch, capsys, tmp_path):
    (tmp_path / "p.md").write_text("packet", encoding="utf-8")
    (tmp_path / "steps.md").write_text("Read it.", encoding="utf-8")
    started = []
    monkeypatch.setattr(ro.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(ro, "probe", lambda *a, **k: {"input_tokens": 3001})
    monkeypatch.setattr(ro, "run_one", lambda *a, **k: started.append(a) or {"ok": True})
    code = ro.main(["--prompt-file", str(tmp_path / "steps.md"), "--packet", str(tmp_path / "p.md"), "--model", "haiku",
                    "--budget-usd", "0.1"])
    assert code == 12 and started == [], capsys.readouterr().err
    monkeypatch.setattr(ro, "probe", lambda *a, **k: {"input_tokens": 3000})
    monkeypatch.setattr(ro, "run_one", lambda *a, **k: started.append(a) or
                        {"ok": True, "seconds": 0, "input_tokens": 3000, "output_tokens": 1, "cost_usd": 0})
    code = ro.main(["--prompt-file", str(tmp_path / "steps.md"), "--packet", str(tmp_path / "p.md"), "--model", "haiku",
                    "--budget-usd", "0.1"])
    assert code == 0 and len(started) == 1, capsys.readouterr().err


def test_guard_hooks_reach_the_started_agent(monkeypatch, capsys, tmp_path):
    guards = [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}]
    code, rows, err = run_doer(monkeypatch, capsys, tmp_path, "plain", guards=guards)
    assert code == 0, err
    assert [r["report"] for r in rows] == [json.dumps({"hooks": {"PreToolUse": guards}})]


def test_one_failed_agent_makes_the_run_exit_10(monkeypatch, capsys, tmp_path):
    code, rows, err = run_doer(monkeypatch, capsys, tmp_path, "error", folders=2)
    assert [r["ok"] for r in rows] == [True, False], err
    assert code == 10, err


def test_stuck_agent_is_stopped_at_the_timeout(monkeypatch, capsys, tmp_path):
    code, rows, err = run_doer(monkeypatch, capsys, tmp_path, "slow", "--timeout", "1")
    assert [r["error"] for r in rows] == ["timed out after 1s"], err
    assert code == 10, err


def test_skill_option_switches_every_other_skill_off(monkeypatch, capsys, tmp_path):
    given = tmp_path / "given"
    given.mkdir()
    (given / "SKILL.md").write_text("given", encoding="utf-8")
    other = tmp_path / "w0" / ".claude" / "skills" / "other"
    other.mkdir(parents=True)
    code, _, err = run_doer(monkeypatch, capsys, tmp_path, "plain", "--skill", str(given))
    assert code == 0, err
    assert (tmp_path / "w0" / ".claude" / "skills" / "given" / "SKILL.md").is_file()
    data = json.loads((tmp_path / "w0" / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert data["skillOverrides"] == {"dataviz": "off", "other": "off"}
