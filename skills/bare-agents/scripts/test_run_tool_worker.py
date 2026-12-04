"""Offline tests for run_tool_worker.py. No worker is started.
Run with: python3 -m pytest -q test_run_tool_worker.py
"""
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("run_tool_worker", Path(__file__).with_name("run_tool_worker.py"))
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)


def test_command_is_bare_and_keeps_permission_checks():
    cmd = tw.worker_cmd("sonnet", ["Bash", "Read"], False, 2.0, 50, "medium")
    assert "--dangerously-skip-permissions" not in cmd and "--allow-dangerously-skip-permissions" not in cmd
    assert cmd[cmd.index("--tools") + 1] == cmd[cmd.index("--allowedTools") + 1] == "Bash,Read"
    assert cmd[cmd.index("--setting-sources") + 1] == "" and "--disable-slash-commands" in cmd
    assert cmd[cmd.index("--mcp-config") + 1] == '{"mcpServers":{}}' and "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--effort") + 1] == "medium" and cmd[cmd.index("--max-budget-usd") + 1] == "2.0"


def test_skills_on_loads_project_skills_and_adds_the_skill_tool():
    tools = tw.tool_list("Bash,Read", True)
    assert tools[0] == "Skill"
    cmd = tw.worker_cmd("haiku", tools, True, 1.0, 10)
    assert cmd[cmd.index("--setting-sources") + 1] == "project" and "--disable-slash-commands" not in cmd
    assert "--effort" not in cmd


GROUPS = [{"matcher": "Bash|PowerShell", "hooks": [{"type": "command", "command": 'pwsh -File "C:/a b/guard.ps1"'}]}]


def _settings(tmp_path, data) -> Path:
    p = tmp_path / "settings.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return p


def test_guard_hooks_reads_only_the_pretooluse_groups(tmp_path):
    assert tw.guard_hooks(_settings(tmp_path, {"hooks": {"PreToolUse": GROUPS, "Stop": [{"hooks": []}]}})) == GROUPS


@pytest.mark.parametrize("data", [{"model": "x"}, "{not json", {"hooks": {"PreToolUse": {"a": 1}}}, [1, 2], None])
def test_guard_hooks_is_empty_for_no_hooks_or_a_bad_file(tmp_path, data):
    assert tw.guard_hooks(tmp_path / "nope.json" if data is None else _settings(tmp_path, data)) == []


def test_guard_settings_file_holds_only_the_guards_and_none_without_hooks():
    out = tw.write_guard_settings(GROUPS)
    try:
        assert json.loads(out.read_text(encoding="utf-8")) == {"hooks": {"PreToolUse": GROUPS}}
    finally:
        out.unlink()
    assert tw.write_guard_settings([]) is None


def test_empty_tool_list_points_to_run_oneshot():
    with pytest.raises(ValueError, match="run_oneshot.py"):
        tw.tool_list(" , ", False)


def _main(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["run_tool_worker.py", *argv])
    monkeypatch.setattr(tw.shutil, "which", lambda name: "/usr/bin/claude")
    try:
        code = tw.main()
    except SystemExit as exc:
        code = exc.code
    return code, capsys.readouterr().err


def _base(tmp_path, n=1):
    (tmp_path / "t.md").write_text("Work in {DIR} ({NAME})")
    dirs = []
    for i in range(n):
        d = tmp_path / f"w{i}"
        d.mkdir()
        dirs.append(str(d))
    return ["--prompt-file", str(tmp_path / "t.md"), "--dirs", *dirs, "--model", "sonnet",
            "--tools", "Bash", "--budget-usd", "1", "--jobs", "2"]


def test_budget_and_model_are_required(monkeypatch, capsys, tmp_path):
    base = _base(tmp_path)
    no_budget = [x for i, x in enumerate(base) if x != "--budget-usd" and base[i - 1] != "--budget-usd"]
    assert _main(monkeypatch, capsys, *no_budget)[0] == 2
    code, err = _main(monkeypatch, capsys, *[("gpt-4" if x == "sonnet" else x) for x in base])
    assert code == 2 and "choose a worker model" in err


def test_many_folders_need_a_confirmed_count(monkeypatch, capsys, tmp_path):
    code, err = _main(monkeypatch, capsys, *_base(tmp_path, 11))
    assert code == 5 and "--confirm-count 11" in err


def test_runs_each_folder_and_fills_the_template(monkeypatch, capsys, tmp_path):
    seen = []
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0.01})

    def fake_run(cmd, cwd=None, input="", **k):
        seen.append((input, Path(cwd).name))
        reply = {"is_error": False, "result": "VERDICT: WORKS", "num_turns": 3, "total_cost_usd": 0.5}
        return type("P", (), {"stdout": json.dumps(reply), "stderr": "", "returncode": 0})()

    # run_tree, not subprocess.run: since 1.2.0 a worker starts through run_tree, which can stop its whole tree.
    monkeypatch.setattr(tw, "run_tree", fake_run)
    out = tmp_path / "o.jsonl"
    code, err = _main(monkeypatch, capsys, *_base(tmp_path, 2), "--out", str(out))
    assert code == 0 and len(seen) == 2
    assert all(name in prompt and "{DIR}" not in prompt for prompt, name in seen)
    rows = [json.loads(l) for l in out.read_text().splitlines()]
    assert all(r["ok"] and r["report"] == "VERDICT: WORKS" for r in rows)
    assert (tmp_path / "w0" / "result.json").is_file()


def test_skills_to_hide_keeps_only_the_named():
    assert tw.skills_to_hide(["alpha", "beta", "dataviz"], ["alpha"]) == ["beta", "dataviz"]


def test_skills_to_hide_refuses_a_name_that_is_not_listed():
    with pytest.raises(ValueError, match="alpah"):
        tw.skills_to_hide(["alpha", "beta"], ["alpah"])


def test_hide_skills_merges_into_existing_settings(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"env": {"A": "1"}, "skillOverrides": {"x": "off"}}), encoding="utf-8")
    tw.hide_skills(tmp_path, ["beta"])
    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert data == {"env": {"A": "1"}, "skillOverrides": {"x": "off", "beta": "off"}}


def test_hide_skills_creates_the_settings_file(tmp_path):
    tw.hide_skills(tmp_path, ["beta"])
    assert json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")) == {"skillOverrides": {"beta": "off"}}


def _skill(tmp_path, name):
    folder = tmp_path / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n", encoding="utf-8")
    return str(folder)


def _system_prompt(monkeypatch, capsys, *argv):
    """The system prompt the launcher would start its workers with."""
    seen = []
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0})
    monkeypatch.setattr(tw, "listed_skills", lambda cmd, folder, timeout=120: ["retro", "deepread", "other"])
    monkeypatch.setattr(tw, "run_one", lambda cmd, *a: seen.append(cmd) or {"ok": True, "cost_usd": 0, "turns": 1})
    code, err = _main(monkeypatch, capsys, *argv)
    assert code == 0, err
    return seen[0][seen[0].index("--system-prompt") + 1]


def test_reveals_bug_a_skill_given_with_skill_is_named_to_the_worker(monkeypatch, capsys, tmp_path):
    # The df skills that ask first go on in a headless run only when the task names them, and a worker cannot
    # see the launcher's options. Without this it skips a skill the user gave it by name.
    prompt = _system_prompt(monkeypatch, capsys, *_base(tmp_path),
                            "--skill", _skill(tmp_path, "retro"), "--skill", _skill(tmp_path, "deepread"))
    assert prompt.startswith(tw.SYSTEM_PROMPT)
    assert "The task names these skills: retro, deepread." in prompt
    assert "other" not in prompt.split("The task names these skills:")[1].split(".")[0]


def test_without_skill_no_skill_is_named(monkeypatch, capsys, tmp_path):
    assert _system_prompt(monkeypatch, capsys, *_base(tmp_path), "--skills", "on") == tw.SYSTEM_PROMPT


def _pulse_run(monkeypatch, capsys, tmp_path, *extra, hold="w0"):
    """Two workers, one after the other; one is held until a pulse was printed (or one second passed)."""
    beat, real_print = threading.Event(), print

    def spy(*args, **kw):
        real_print(*args, **kw)
        if args and "still running" in str(args[0]):
            beat.set()

    monkeypatch.setattr(tw, "print", spy, raising=False)
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0})

    def held(cmd, folder, *a):
        if folder.name == hold:
            beat.wait(1)
        return {"ok": True, "cost_usd": 0.5, "turns": 1}

    monkeypatch.setattr(tw, "run_one", held)
    base = _base(tmp_path, 2)
    base[base.index("--jobs") + 1] = "1"
    code, err = _main(monkeypatch, capsys, *base, *extra)
    assert code == 0, err
    return [line for line in err.splitlines() if "still running" in line]


def test_reveals_bug_a_long_run_gives_no_pulse(monkeypatch, capsys, tmp_path):
    lines = _pulse_run(monkeypatch, capsys, tmp_path, "--pulse-seconds", "0.05")
    assert lines and lines[0].startswith("run_tool_worker: still running: w0 0m")
    assert lines[0].endswith("; 0 of 2 finished, $0.00 so far")


def test_the_pulse_drops_a_finished_worker_and_counts_it(monkeypatch, capsys, tmp_path):
    lines = _pulse_run(monkeypatch, capsys, tmp_path, "--pulse-seconds", "0.05", hold="w1")
    assert lines and lines[-1] == "run_tool_worker: still running: w1 0m; 1 of 2 finished, $0.50 so far"


def test_pulse_seconds_0_turns_the_pulse_off(monkeypatch, capsys, tmp_path):
    assert _pulse_run(monkeypatch, capsys, tmp_path, "--pulse-seconds", "0") == []


def test_a_negative_pulse_is_refused(monkeypatch, capsys, tmp_path):
    code, err = _main(monkeypatch, capsys, *_base(tmp_path), "--pulse-seconds", "-1")
    assert code == 2 and "--pulse-seconds must be 0 or more" in err


@pytest.mark.parametrize("seconds, code", [("3600", 12), ("3601", 2), ("1e300", 2), ("inf", 2)])
def test_reveals_bug_a_pulse_too_long_to_wait_for_is_accepted(monkeypatch, capsys, tmp_path, seconds, code):
    # Exit 12 is the stubbed load check, which keeps a real worker from starting when the value is accepted.
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 43000, "cost_usd": 0})
    got, err = _main(monkeypatch, capsys, *_base(tmp_path), "--pulse-seconds", seconds)
    assert got == code and ("--pulse-seconds must be 0 or more" in err) == (code == 2), err


def test_starts_under_isolated_python():
    # -I leaves the script's own folder off sys.path, so the launcher has to add it before importing bare.
    script = Path(__file__).resolve().parent / "run_tool_worker.py"
    proc = subprocess.run([sys.executable, "-I", str(script), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_limit_hit_stops_further_starts(monkeypatch, capsys, tmp_path):
    started = []
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0.01})
    reply = {"is_error": True, "subtype": "error", "result": "You've hit your usage limit"}

    def fake_run(*a, **k):
        started.append(1)
        return type("P", (), {"stdout": json.dumps(reply), "stderr": "", "returncode": 1})()

    monkeypatch.setattr(tw, "run_tree", fake_run)
    base = _base(tmp_path, 3)
    base[base.index("--jobs") + 1] = "1"
    code, err = _main(monkeypatch, capsys, *base)
    assert code == 11 and len(started) == 1 and "stopped on a limit, 2 not started" in err, err
