"""Offline tests: run_oneshot.py and run_tool_worker.py keep the same rules on a usage limit and on bad input.

Each test swaps claude for a small Python child process that counts its starts in a file and replies the
way the CLI does when the account's allowance runs out. No claude call.
Run with: python3 -m pytest -q test_launcher_parity.py
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ro = _load("run_oneshot")
tw = _load("run_tool_worker")

LIMIT_TEXT = "You've hit your usage limit"

# argv[1] is the file that counts starts. "json" mode prints the CLI's error reply on stdout;
# "stderr" mode prints the limit on stderr only and exits 1, with nothing on stdout.
CHILD = r"""
import json, sys
with open(sys.argv[1], "a", encoding="utf-8") as f:
    f.write("started\n")
if sys.argv[2] == "stderr":
    sys.stderr.write(%r)
    sys.exit(1)
print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": %r,
                  "usage": {"input_tokens": 1500}}))
""" % (LIMIT_TEXT, LIMIT_TEXT)


def child(counter: Path, mode: str) -> list[str]:
    # --max-turns and --output-format are here because run_tool_worker.py rewrites them for its probe.
    return [sys.executable, "-c", CHILD, str(counter), mode, "--max-turns", "5", "--output-format", "json"]


def starts(counter: Path) -> int:
    return counter.read_text(encoding="utf-8").count("started") if counter.exists() else 0


def run(mod, monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", argv)
    if hasattr(mod, "shutil"):
        monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/claude")
    try:
        code = mod.main()
    except SystemExit as exc:
        code = exc.code
    return code, capsys.readouterr().err


def oneshot_argv(tmp_path, n):
    packets = tmp_path / "packets"
    packets.mkdir()
    for i in range(n):
        (packets / f"p{i}.md").write_text("packet", encoding="utf-8")
    (tmp_path / "steps.md").write_text("Read it.", encoding="utf-8")
    return ["run_oneshot.py", "--prompt-file", str(tmp_path / "steps.md"), "--packets-dir", str(packets),
            "--model", "haiku", "--jobs", "1", "--budget-usd", "0.1"]


def doer_argv(tmp_path, n):
    (tmp_path / "t.md").write_text("Work in {DIR}", encoding="utf-8")
    dirs = []
    for i in range(n):
        (tmp_path / f"w{i}").mkdir()
        dirs.append(str(tmp_path / f"w{i}"))
    return ["run_tool_worker.py", "--prompt-file", str(tmp_path / "t.md"), "--dirs", *dirs, "--model", "sonnet",
            "--tools", "Bash", "--budget-usd", "1", "--jobs", "1"]


def pass_oneshot_probe(monkeypatch):
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 1500})


def pass_doer_probe(monkeypatch):
    monkeypatch.setattr(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0})


# Exit 11 means "a usage limit stopped the run": rerun the unfinished part later. Both launchers document it.

def test_oneshot_limit_stops_further_starts_and_exits_11(monkeypatch, capsys, tmp_path):
    counter = tmp_path / "starts.txt"
    pass_oneshot_probe(monkeypatch)
    monkeypatch.setattr(ro, "oneshot_cmd", lambda *a, **k: child(counter, "json"))
    code, err = run(ro, monkeypatch, capsys, oneshot_argv(tmp_path, 4))
    assert starts(counter) == 1, err
    assert code == 11, err


def test_reveals_bug_doer_limit_on_the_last_folder_exits_11(monkeypatch, capsys, tmp_path):
    counter = tmp_path / "starts.txt"
    pass_doer_probe(monkeypatch)
    monkeypatch.setattr(tw, "worker_cmd", lambda *a, **k: child(counter, "json"))
    code, err = run(tw, monkeypatch, capsys, doer_argv(tmp_path, 1))
    assert code == 11 and "stopped on a limit" in err, err


# The probe is the first worker. A limit it meets is a limit (exit 11), not a failed load check (exit 12).

def test_oneshot_probe_sees_a_limit_on_stderr(monkeypatch, capsys, tmp_path):
    counter = tmp_path / "starts.txt"
    monkeypatch.setattr(ro, "oneshot_cmd", lambda *a, **k: child(counter, "stderr"))
    code, err = run(ro, monkeypatch, capsys, oneshot_argv(tmp_path, 2))
    assert starts(counter) == 1, "only the probe should start"
    assert code == 11 and LIMIT_TEXT in err, err


def test_reveals_bug_doer_probe_misses_a_limit_on_stderr(monkeypatch, capsys, tmp_path):
    counter = tmp_path / "starts.txt"
    monkeypatch.setattr(tw, "worker_cmd", lambda *a, **k: child(counter, "stderr"))
    code, err = run(tw, monkeypatch, capsys, doer_argv(tmp_path, 2))
    assert starts(counter) == 1, "only the probe should start"
    assert code == 11 and LIMIT_TEXT in err, err


# Bad input is exit 4 with a message; the doer crashed with a traceback instead.

def test_reveals_bug_doer_crashes_on_a_missing_prompt_file(monkeypatch, capsys, tmp_path):
    argv = doer_argv(tmp_path, 1)
    argv[argv.index("--prompt-file") + 1] = str(tmp_path / "nope.md")
    code, err = run(tw, monkeypatch, capsys, argv)
    assert code == 4 and "nope.md" in err, err
