"""Offline tests for run_oneshot.py: the command line, joining a streamed answer, naming and refusals.
No agent is started; run with: python -m pytest -q test_run_oneshot.py
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
spec = importlib.util.spec_from_file_location("run_oneshot", Path(__file__).with_name("run_oneshot.py"))
ro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ro)


def stream(*events):
    return "\n".join(json.dumps(e) for e in events)


def said(*texts):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": t} for t in texts]}}


RESULT = {"type": "result", "is_error": False, "result": "last piece", "num_turns": 1, "total_cost_usd": 0.5,
          "usage": {"input_tokens": 10, "cache_creation_input_tokens": 200, "cache_read_input_tokens": 3, "output_tokens": 40}}


def test_command_has_no_tools_one_turn_and_a_plain_system_prompt():
    cmd = ro.oneshot_cmd("haiku", 0.5, "medium", "Be careful.")
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--max-turns") + 1] == "1"
    assert cmd[cmd.index("--system-prompt") + 1] == "Be careful."
    assert "JSON" not in " ".join(cmd)
    assert cmd[cmd.index("--output-format") + 1] == "stream-json" and "--verbose" in cmd
    assert "--dangerously-skip-permissions" not in cmd


def test_answer_is_every_piece_joined_not_the_result_field():
    text, result = ro.read_stream(stream(said("first piece, "), said("second piece, "), said("last piece"), RESULT))
    assert text == "first piece, second piece, last piece"
    assert result["num_turns"] == 1


def test_thinking_blocks_and_junk_lines_are_left_out():
    thinking = {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "A"}]}}
    text, _ = ro.read_stream("not json\n" + stream({"type": "system"}, thinking, RESULT) + "\n[1, 2]\n")
    assert text == "A"


def test_result_field_is_the_fallback_when_no_piece_was_streamed():
    text, _ = ro.read_stream(stream(RESULT))
    assert text == "last piece"


def test_no_result_event_gives_none():
    assert ro.read_stream(stream(said("half an answer"))) == ("half an answer", None)


def test_input_tokens_count_cached_tokens_too():
    assert ro.tokens_in(RESULT) == 213


def test_same_named_packets_get_different_answer_files(tmp_path):
    a, b, c = tmp_path / "x" / "PACKET.md", tmp_path / "y" / "PACKET.md", tmp_path / "y" / "other.md"
    names = ro.answer_names([a, b, c])
    assert names == {a: "x-PACKET.answer.md", b: "y-PACKET.answer.md", c: "other.answer.md"}


def test_steps_come_before_the_packet():
    assert ro.build_prompt("Do this.\n\n", "# Packet") == "Do this.\n\n# Packet"


def run(tmp_path, *extra):
    (tmp_path / "steps.md").write_text("Summarise.", encoding="utf-8")
    return ro.main(["--prompt-file", str(tmp_path / "steps.md"), "--model", "haiku", "--budget-usd", "0.1", *extra])


def test_more_than_one_packet_needs_jobs(tmp_path, capsys):
    for n in "ab":
        (tmp_path / f"{n}.md").write_text("p", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        run(tmp_path, "--packets-dir", str(tmp_path), "--glob", "[ab].md")
    assert exc.value.code == 2 and "--jobs is required" in capsys.readouterr().err


def test_a_big_run_needs_its_count_confirmed(tmp_path, capsys):
    d = tmp_path / "p"
    d.mkdir()
    for n in range(11):
        (d / f"{n}.md").write_text("p", encoding="utf-8")
    with pytest.raises(SystemExit):
        run(tmp_path, "--packets-dir", str(d), "--jobs", "4")
    assert "--confirm-count 11" in capsys.readouterr().err


def test_missing_packet_is_refused_before_anything_starts(tmp_path, capsys):
    with pytest.raises(SystemExit):
        run(tmp_path, "--packet", str(tmp_path / "nope.md"))
    assert "no such packet" in capsys.readouterr().err


def test_a_heavy_start_stops_the_run(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.md").write_text("p", encoding="utf-8")
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 9000})
    monkeypatch.setattr(ro, "run_one", lambda *a, **k: pytest.fail("an agent started after a failed load check"))
    assert run(tmp_path, "--packet", str(tmp_path / "a.md")) == 12
    assert "load check failed: 9000" in capsys.readouterr().err


def test_answer_and_row_are_written(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("the packet", encoding="utf-8")
    seen = {}

    def fake_run(cmd, input, env, cwd, **kw):
        seen["prompt"], seen["max_out"] = input, env.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS")
        return subprocess.CompletedProcess(cmd, 0, stream(said("part one. "), said("part two."), RESULT), "")
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", fake_run)
    assert run(tmp_path, "--packet", str(tmp_path / "a.md"), "--max-output-tokens", "5000") == 0
    assert seen == {"prompt": "Summarise.\n\nthe packet", "max_out": "5000"}
    out = tmp_path / "answers"
    assert (out / "a.answer.md").read_text(encoding="utf-8") == "part one. part two."
    row = json.loads((out / "results.jsonl").read_text(encoding="utf-8"))
    assert row["ok"] and row["input_tokens"] == 213 and row["output_tokens"] == 40 and row["cost_usd"] == 0.5


def test_a_usage_limit_stops_the_run_with_exit_11(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("p", encoding="utf-8")
    limit = {"type": "result", "is_error": True, "result": "You hit your usage limit", "usage": {}}
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stream(limit), ""))
    assert run(tmp_path, "--packet", str(tmp_path / "a.md")) == 11


def test_timeout_is_a_failed_row_not_a_crash(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("p", encoding="utf-8")

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", slow)
    assert run(tmp_path, "--packet", str(tmp_path / "a.md"), "--timeout", "5") == 10
    row = json.loads((tmp_path / "answers" / "results.jsonl").read_text(encoding="utf-8"))
    assert row["error"] == "timed out after 5s" and not row["ok"]


def test_a_packet_that_cannot_fit_is_not_sent(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("x" * (ro.CANNOT_FIT_BYTES + 10), encoding="utf-8")
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", lambda *a, **k: pytest.fail("a packet that cannot fit was sent"))
    assert run(tmp_path, "--packet", str(tmp_path / "a.md")) == 10
    row = json.loads((tmp_path / "answers" / "results.jsonl").read_text(encoding="utf-8"))
    assert "cannot fit" in row["error"] and "split" in row["error"]


def test_a_dense_packet_gets_a_warning_before_the_run(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.md").write_text("x" * (ro.WARN_BYTES + 10), encoding="utf-8")
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stream(said("ok"), RESULT), ""))
    assert run(tmp_path, "--packet", str(tmp_path / "a.md")) == 0
    assert "may be refused as too long" in capsys.readouterr().err


def test_too_long_from_the_model_says_to_split(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("p", encoding="utf-8")
    refused = {"type": "result", "is_error": True, "result": "Prompt is too long: the request is ~1125051 tokens (limit 1000000)", "usage": {}}
    monkeypatch.setattr(ro, "probe", lambda cmd, env, timeout: {"input_tokens": 700})
    monkeypatch.setattr(ro.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stream(refused), ""))
    assert run(tmp_path, "--packet", str(tmp_path / "a.md")) == 10
    row = json.loads((tmp_path / "answers" / "results.jsonl").read_text(encoding="utf-8"))
    assert row["error"].startswith("too long for one agent") and "split this packet in two" in row["error"]


def test_default_time_limit_is_fifteen_minutes():
    assert ro.DEFAULT_TIMEOUT == 900
