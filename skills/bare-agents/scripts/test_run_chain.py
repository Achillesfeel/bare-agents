"""Offline tests for run_chain.py: the cap, the pick check, the edit check, apply, and the bridge.

No model is called: --launcher points the chain at a stub that writes canned answers, and --bridge at a stub
bridge that logs what it was asked. Run with: python -m pytest -q test_run_chain.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CHAIN = HERE / "run_chain.py"

# The stub launcher: takes run_oneshot.py's flags, logs them, and writes one answer for each packet.
STUB = r'''
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
val = lambda f: a[a.index(f) + 1]
packets, out = Path(val("--packets-dir")), Path(val("--out-dir"))
stage = out.parent.name
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"stage": stage, "argv": a}) + "\n")
answers = json.loads(Path(os.environ["STUB_ANSWERS"]).read_text(encoding="utf-8"))
out.mkdir(parents=True, exist_ok=True)
for p in sorted(packets.glob("*.md")):
    (out / (p.stem + ".answer.md")).write_text(answers.get(stage + "/" + p.stem, "DONE 0"), encoding="utf-8")
    with open(out / "results.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"packet": str(p), "ok": True, "cost_usd": 0.01}) + "\n")
'''

# The stub bridge: logs its arguments; confirms only words holding "not on that line" (which the script's own
# check would throw out), so a pick that gets through proves the bridge ruled.
BRIDGE = r'''
import json, os, sys
with open(os.environ["STUB_BRIDGE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
print("CONFIRMED on that exact line: ok" if "not on that line" in sys.argv[-1] else "NOT CONFIRMED: no")
'''

PAGE = ("# A page\n"
        "Ask the user before you start because tokens cost money.\n"
        "same line\n"
        "same line\n"
        "The end of the page is here.\n")

GOOD_PICK = "PICK @@ pages/a.md @@ 2 @@ Ask the user before you start because @@ R1 @@ asks for no reason"
BAD_PICK = "PICK @@ pages/a.md @@ 2 @@ these words are not on that line at all @@ R1 @@ made up"


def edit(before, after, eid=None):
    head = f"id: {eid}\n" if eid else ""
    return f"=== EDIT\n{head}path: pages/a.md\nline: 2\nrule: R1\nwhy: because\n--- before\n{before}\n--- after\n{after}\n=== END\n"


ANSWERS = {
    "w1/A1-1": GOOD_PICK + "\n" + BAD_PICK + "\nDONE 2",
    "w2/A1": edit("Ask the user before you start because tokens cost money.", "Start.") + edit("same line", "other line")
             + "DONE 2 edits, 0 notes",
    "w3/A-1": "REVIEW @@ E-A1-01 @@ ACCEPT @@ fine\nDONE.",
    "w3/A-2": "REVIEW @@ E-A1-01 @@ ACCEPT @@ fine\nDONE.",
    "w4/A": edit("Ask the user before you start because tokens cost money.", "Start now.", "E-A1-01")
            + "\n=== FINAL\nkept 1, changed 1, dropped 1, added 0\n",
}


@pytest.fixture
def job(tmp_path):
    src = tmp_path / "source"
    (src / "pages").mkdir(parents=True)
    (src / "pages" / "a.md").write_text(PAGE, encoding="utf-8", newline="\n")
    (tmp_path / "RULES.md").write_text("R1. Do not ask before starting only because of cost.\n", encoding="utf-8")
    (tmp_path / "stub_launcher.py").write_text(STUB, encoding="utf-8")
    (tmp_path / "stub_bridge.py").write_text(BRIDGE, encoding="utf-8")
    (tmp_path / "answers.json").write_text(json.dumps(ANSWERS), encoding="utf-8")
    cfg = {
        "source_root": "source",
        "workflows": [{"name": "A", "files": ["pages"]}],
        "rules_file": "RULES.md",
        "tiers": {
            "readers": {"model": "haiku", "lenses": 2, "jobs": 2, "budget_usd": 0.1},
            "writers": {"model": "sonnet", "jobs": 1, "budget_usd": 0.1},
            "reviewers": {"model": "opus", "lenses": 2, "jobs": 2, "budget_usd": 0.1},
            "deciders": {"model": "opus", "jobs": 1, "budget_usd": 0.1, "effort": "medium"},
        },
        "output": "out",
    }
    (tmp_path / "chain.json").write_text(json.dumps(cfg), encoding="utf-8")
    return tmp_path


def run(job, *args, cfg_name="chain.json"):
    env = {**os.environ, "PYTHONUTF8": "1", "STUB_LOG": str(job / "launch.log"),
           "STUB_ANSWERS": str(job / "answers.json"), "STUB_BRIDGE_LOG": str(job / "bridge.log")}
    cmd = [sys.executable, str(CHAIN), *args[:1], str(job / cfg_name), *args[1:],
           "--launcher", str(job / "stub_launcher.py")]
    r = subprocess.run(cmd, check=False, capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
                       stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


def launches(job):
    p = job / "launch.log"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_help_has_two_examples():
    r = subprocess.run(check=False, args=[sys.executable, str(CHAIN), "--help"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    assert len(re.findall(r"(?m)^\s+python run_chain\.py ", r.stdout)) >= 2


def test_over_the_cap_starts_nothing_and_exits_3(job):
    cfg = json.loads((job / "chain.json").read_text(encoding="utf-8"))
    for t in cfg["tiers"].values():
        t["budget_usd"] = 1          # 2 + 1 + 2 + 1 agents at 1 each: 6, over the default cap of 5
    (job / "big.json").write_text(json.dumps(cfg), encoding="utf-8")
    code, out = run(job, "run", cfg_name="big.json")
    assert code == 3, out
    assert "cap" in out
    assert launches(job) == []
    assert not (job / "out" / "w1").exists()
    code, out = run(job, "run", "--over-cap-ok", cfg_name="big.json")
    assert code == 0, out
    assert [l["stage"] for l in launches(job)] == ["w1", "w2", "w3", "w4"]


def test_a_raised_cap_lets_it_run(job):
    cfg = json.loads((job / "chain.json").read_text(encoding="utf-8"))
    for t in cfg["tiers"].values():
        t["budget_usd"] = 1
    (job / "big.json").write_text(json.dumps(cfg), encoding="utf-8")
    code, out = run(job, "run", "--cap-usd", "6", cfg_name="big.json")
    assert code == 0, out


def test_every_agent_goes_through_the_launcher_with_low_effort_by_default(job):
    code, out = run(job, "run")
    assert code == 0, out
    rows = {l["stage"]: l["argv"] for l in launches(job)}
    assert set(rows) == {"w1", "w2", "w3", "w4"}
    for stage in ("w1", "w2", "w3"):
        assert rows[stage][rows[stage].index("--effort") + 1] == "low"
    assert rows["w4"][rows["w4"].index("--effort") + 1] == "medium"
    assert rows["w1"][rows["w1"].index("--model") + 1] == "haiku"
    assert rows["w1"][rows["w1"].index("--budget-usd") + 1] == "0.1"


def test_a_pick_with_wrong_words_is_thrown_out(job):
    code, out = run(job, "run")
    assert code == 0, out
    picks = json.loads((job / "out" / "w1" / "picks.json").read_text(encoding="utf-8"))
    assert [p["words"] for p in picks["A1"]] == ["Ask the user before you start because"]
    summary = (job / "out" / "final" / "SUMMARY.md").read_text(encoding="utf-8")
    assert "2 handed back, 1 confirmed" in summary


def test_an_edit_whose_before_is_there_twice_is_thrown_out(job):
    code, out = run(job, "run")
    assert code == 0, out
    edits = json.loads((job / "out" / "w2" / "edits.json").read_text(encoding="utf-8"))["A1"]
    assert [e["before"] for e in edits["edits"]] == ["Ask the user before you start because tokens cost money."]
    assert [e["before"] for e in edits["dropped"]] == ["same line"]
    assert "2 times" in edits["dropped"][0]["dropped"]


def test_apply_changes_the_target_and_reports(job):
    code, out = run(job, "run")
    assert code == 0, out
    target = job / "target"
    shutil.copytree(job / "source", target)
    code, out = run(job, "apply", "--target", str(target))
    assert code == 0, out
    assert (target / "pages" / "a.md").read_text(encoding="utf-8") == PAGE.replace(
        "Ask the user before you start because tokens cost money.", "Start now.")
    assert (job / "source" / "pages" / "a.md").read_text(encoding="utf-8") == PAGE
    report = (job / "out" / "final" / "APPLY.md").read_text(encoding="utf-8")
    assert "applied" in report and "E-A1-01" in report and "pages/a.md" in report
    assert "1 applied, 0 not" in out


def test_apply_reports_an_edit_that_no_longer_fits(job):
    code, out = run(job, "run")
    assert code == 0, out
    target = job / "target"
    shutil.copytree(job / "source", target)
    (target / "pages" / "a.md").write_text("changed since\n", encoding="utf-8")
    code, out = run(job, "apply", "--target", str(target))
    assert code == 1, out
    assert "NOT APPLIED" in (job / "out" / "final" / "APPLY.md").read_text(encoding="utf-8")


def test_the_bridge_is_used_when_given(job):
    live = job / "live"
    live.mkdir()
    code, out = run(job, "run", "w1", "--live-index", str(live), "--bridge", str(job / "stub_bridge.py"))
    assert code == 0, out
    calls = [json.loads(l) for l in (job / "bridge.log").read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    assert all(c[:3] == [str(live), "confirm", "pages/a.md"] and c[3] == "2" for c in calls)
    picks = json.loads((job / "out" / "w1" / "picks.json").read_text(encoding="utf-8"))
    # The stub bridge reverses the script's own verdict, so only its pick is kept.
    assert [p["words"] for p in picks["A1"]] == ["these words are not on that line at all"]


def test_the_bridge_needs_the_live_index_too(job):
    code, out = run(job, "run", "--bridge", str(job / "stub_bridge.py"))
    assert code == 2, out
    assert launches(job) == []


def test_dry_starts_nothing_and_names_the_launcher_beside_the_script(job):
    env = {**os.environ, "PYTHONUTF8": "1"}
    r = subprocess.run(check=False, args=[sys.executable, str(CHAIN), "dry", str(job / "chain.json")], capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert str(HERE / "run_oneshot.py") in r.stdout
    assert "6 agents" in r.stdout
    assert not (job / "out" / "w1").exists()


def test_no_person_or_home_path_in_the_script():
    text = CHAIN.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z]:[/\\]Users|/home/|/Users/", text)
    assert "Cameron" not in text
