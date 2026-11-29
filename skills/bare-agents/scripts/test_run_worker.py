"""Offline tests for run_worker.py: answer parsing, contract checks and citation bounds.
No worker is started; run with: python3 -m pytest -q test_run_worker.py
"""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("run_worker", Path(__file__).with_name("run_worker.py"))
rw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rw)

PACKET = {"slices": [{"file": "a.py", "start_line": 10, "end_line": 20}]}


def good(**over):
    obj = {"status": "complete", "answer": "x", "evidence": [], "proposed_edits": [],
           "missing_context": [], "uncertainties": []}
    obj.update(over)
    return obj


def test_valid_answer_passes():
    assert rw.validate(good(evidence=[{"claim": "c", "file": "a.py", "start_line": 12, "end_line": 15}]), PACKET) == []


def test_citation_outside_packet_is_a_warning_not_a_rejection():
    warns = []
    errs = rw.validate(good(evidence=[{"claim": "c", "file": "a.py", "start_line": 18, "end_line": 25}]), PACKET, warns)
    assert errs == [] and any("not inside any packet slice" in w for w in warns)


def test_citation_to_other_file_is_a_warning_not_a_rejection():
    warns = []
    errs = rw.validate(good(proposed_edits=[{"file": "b.py", "start_line": 12, "end_line": 12,
                                             "replacement": "", "rationale": ""}]), PACKET, warns)
    assert errs == [] and any("proposed_edits cites b.py" in w for w in warns)


def test_unreadable_answer_is_still_rejected():
    assert rw.validate(None, PACKET, []) == ["worker reply is not a single JSON object"]


def test_missing_field_and_bad_status_fail():
    obj = good(status="done")
    del obj["uncertainties"]
    errs = rw.validate(obj, PACKET)
    assert any("missing field 'uncertainties'" in e for e in errs)
    assert any("status must be one of" in e for e in errs)


def test_prose_reply_is_rejected():
    warnings = []
    assert rw.parse_worker_json('Here you go: {"status": "complete"}', warnings) is None
    assert rw.validate(None, PACKET) == ["worker reply is not a single JSON object"]


def test_fenced_json_is_accepted_with_warning():
    warnings = []
    obj = rw.parse_worker_json('```json\n{"status": "complete"}\n```', warnings)
    assert obj == {"status": "complete"}
    assert warnings and "code fence" in warnings[0]


def test_worker_command_is_stripped():
    cmd = rw.worker_cmd("haiku")
    for flag in ("--system-prompt", "--disable-slash-commands", "--strict-mcp-config", "--setting-sources"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--model") + 1] == "haiku"


def test_worker_is_bare_and_budget_flag_passes():
    cmd = rw.worker_cmd("haiku", 0.05)
    assert cmd[cmd.index("--system-prompt") + 1] == rw.SYSTEM_PROMPT
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.05"
    assert "--max-budget-usd" not in rw.worker_cmd("haiku")


def test_limit_messages_are_recognised():
    for text in ("Claude usage limit reached", "429 Too Many Requests", "rate_limit_error"):
        assert rw.LIMIT_PATTERN.search(text)
    assert not rw.LIMIT_PATTERN.search("worker timed out")


def test_model_specific_limit_message_is_recognised():
    # The exact reply a worker got when the account's Fable allowance ran out.
    msg = "You've hit your Fable limit · resets Dec 2, 3pm (UTC). Switch to another model to continue."
    assert rw.LIMIT_PATTERN.search(msg)


def test_worker_model_must_be_chosen():
    for ok in ("haiku", "sonnet", "opus", "fable", "claude-opus-5-5", "claude-haiku-5-5"):
        assert rw.check_model(ok) == ok
    for bad in ("", "gpt-5", "best", "opusplan", "sonnet[1m]"):
        try:
            rw.check_model(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was accepted")


def _run_main(monkeypatch, capsys, *args, claude="/usr/bin/claude"):
    # main() refuses to start when `claude` is not on PATH. No test here starts a
    # real worker, so the CLI is stood in for: these tests must not pass only on a
    # machine that has Claude Code installed (GitHub's runner does not).
    import sys
    monkeypatch.setattr(rw.shutil, "which", lambda name: claude if name == "claude" else None)
    monkeypatch.setattr(sys, "argv", ["run_worker.py", *args])
    try:
        code = rw.main()
    except SystemExit as e:
        code = e.code
    return code, capsys.readouterr().err


def test_run_needs_model_and_worker_count(monkeypatch, capsys, tmp_path):
    (tmp_path / "a.json").write_text("{}")
    base = ["--task", "t", "--packets-dir", str(tmp_path)]
    code, err = _run_main(monkeypatch, capsys, *base, "--jobs", "2")
    assert code == 2 and "--model" in err
    code, err = _run_main(monkeypatch, capsys, *base, "--model", "haiku")
    assert code == 2 and "--jobs" in err


def test_no_worker_starts_without_the_claude_cli(monkeypatch, capsys, tmp_path):
    (tmp_path / "a.json").write_text("{}")
    monkeypatch.setattr(rw, "probe_overhead", lambda *a, **k: (_ for _ in ()).throw(AssertionError("probe ran")))
    code, err = _run_main(monkeypatch, capsys, "--task", "t", "--packets-dir", str(tmp_path),
                          "--model", "haiku", "--jobs", "1", claude=None)
    assert code == 5 and "claude CLI is not on PATH" in err


def _fake_result(path, leak=False):
    errors = ["context leak: worker started with 40000 input tokens"] if leak else []
    return {"task": "t", "packet": str(path), "model": "haiku", "worker": None,
            "validation": {"ok": not leak, "errors": errors, "warnings": []},
            "usage": {"input_tokens": 1800, "cost_usd": 0.001}, **({"context_leak": True} if leak else {})}


def test_no_worker_starts_when_probe_overhead_is_too_high(monkeypatch, capsys, tmp_path):
    (tmp_path / "a.json").write_text("{}")
    started = []
    monkeypatch.setattr(rw, "probe_overhead", lambda model, timeout, effort=None: {"input_tokens": 41000, "cost_usd": 0.01})
    monkeypatch.setattr(rw, "run_one", lambda *a, **k: started.append(a) or _fake_result(a[1]))
    code, err = _run_main(monkeypatch, capsys, "--task", "t", "--packets-dir", str(tmp_path),
                          "--model", "haiku", "--jobs", "2")
    assert code == 12 and not started and "41000" in err


def test_workers_start_when_probe_overhead_is_small(monkeypatch, capsys, tmp_path):
    for n in "ab":
        (tmp_path / f"{n}.json").write_text("{}")
    started = []
    monkeypatch.setattr(rw, "probe_overhead", lambda model, timeout, effort=None: {"input_tokens": 1500, "cost_usd": 0.001})
    monkeypatch.setattr(rw, "run_one", lambda *a, **k: started.append(a) or _fake_result(a[1]))
    code, err = _run_main(monkeypatch, capsys, "--task", "t", "--packets-dir", str(tmp_path),
                          "--model", "haiku", "--jobs", "1")
    assert code == 0 and len(started) == 2 and "1500" in err


def test_no_budget_options_and_effort_is_optional(monkeypatch, capsys, tmp_path):
    (tmp_path / "a.json").write_text("{}")
    base = ["--task", "t", "--packets-dir", str(tmp_path), "--model", "haiku", "--jobs", "1"]
    for extra in (["--output-token-budget", "1000"], ["--total-budget-usd", "1"], ["--max-budget-usd", "1"],
                  ["--effort", "huge"]):
        code, err = _run_main(monkeypatch, capsys, *base, *extra)
        assert code == 2 and ("unrecognized" in err or "invalid choice" in err)
    assert "--effort" not in rw.worker_cmd("opus")
    cmd = rw.worker_cmd("opus", None, "medium")
    assert cmd[cmd.index("--effort") + 1] == "medium"


def test_input_over_the_estimate_is_a_warning_not_a_rejection(monkeypatch, tmp_path):
    pkt = tmp_path / "p.json"
    pkt.write_text(json.dumps({"slices": [{"file": "a.py", "start_line": 10, "end_line": 20, "text": "x"}],
                               "budget": {"used_estimated_tokens": 10}}))
    reply = json.dumps({"type": "result", "subtype": "success", "result": json.dumps(good()),
                        "usage": {"input_tokens": 90000, "output_tokens": 5}, "total_cost_usd": 0.01})
    monkeypatch.setattr(rw.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": reply, "stderr": "", "returncode": 0})())
    monkeypatch.setattr(rw, "load_packet", lambda p: (pkt.read_text(), json.loads(pkt.read_text())))
    r = rw.run_one("t", pkt, "haiku", None, 30)
    assert r["validation"]["ok"] and any("context leak?" in w for w in r["validation"]["warnings"])


# A stand-in for claude: counts each start in a file named by the last argument and replies with a
# usage-limit error, as the CLI does when the account's allowance runs out.
LIMIT_CHILD = r"""
import json, sys
sys.stdin.read()
with open(sys.argv[-1], "a", encoding="utf-8") as f:
    f.write("started\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                  "result": "You've hit your usage limit", "usage": {"input_tokens": 1500}}))
"""


def test_reveals_bug_a_usage_limit_stops_further_reader_starts(monkeypatch, capsys, tmp_path):
    import sys
    packets = tmp_path / "packets"
    packets.mkdir()
    for n in "abcd":
        (packets / f"{n}.json").write_text(json.dumps({"slices": []}))
    starts = tmp_path / "starts.txt"
    monkeypatch.setattr(rw, "probe_overhead", lambda model, timeout, effort=None: {"input_tokens": 1500, "cost_usd": 0})
    monkeypatch.setattr(rw, "worker_cmd", lambda *a, **k: [sys.executable, "-c", LIMIT_CHILD, str(starts)])
    code, err = _run_main(monkeypatch, capsys, "--task", "t", "--packets-dir", str(packets),
                          "--model", "haiku", "--jobs", "1", "--out", str(tmp_path / "r.jsonl"))
    assert starts.read_text().count("started") == 1, "workers kept starting after the usage limit"
    assert "3 not started" in err
