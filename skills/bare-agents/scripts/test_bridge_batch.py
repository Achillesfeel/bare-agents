"""Offline tests for bridge_batch.py: many bridge requests in one run, so a doer spends one turn, not one a request.

The fake holder and fake bridge come from test_chain_bridge.py. No model is called and nothing is spent.
Run with: python -m pytest -q test_bridge_batch.py
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_chain_bridge import FAKE_BRIDGE, REAL_BRIDGE, Holder

HERE = Path(__file__).resolve().parent
BATCH = HERE / "bridge_batch.py"

REQUESTS = [
    {"do": "confirm", "path": "pages/a.md", "line": 2, "quote": "Ask the user before you start because"},
    {"do": "confirm", "path": "pages/a.md", "line": 3, "quote": "Ask the user before you start because"},
    {"do": "lines", "path": "pages/a.md", "first": 1, "last": 2},
    {"do": "find", "text": "arrow", "limit": 5},
    {"do": "delete", "path": "pages/a.md"},
    {"do": "confirm", "path": "refused/x.md", "line": 1, "quote": "the holder refuses to answer for this"},
    {"do": "confirm", "path": "pages/a.md"},
]


@pytest.fixture
def holder(tmp_path):
    h = Holder(tmp_path / "live")
    yield h
    h.close()


def bridges(tmp_path):
    fake = tmp_path / "bridge.py"
    fake.write_text(FAKE_BRIDGE, encoding="utf-8")
    return [fake] + ([REAL_BRIDGE] if REAL_BRIDGE.is_file() else [])


def batch(tmp_path, bridge, requests, live=None):
    req = tmp_path / "requests.json"
    req.write_text(json.dumps(requests) if not isinstance(requests, str) else requests, encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "1", "STUB_BRIDGE_LOG": str(tmp_path / "bridge.log")}
    r = subprocess.run([sys.executable, str(BATCH), "--bridge", str(bridge), str(live or tmp_path / "live"), str(req)],
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
                       stdin=subprocess.DEVNULL, check=False)
    return r.returncode, r.stdout, r.stderr


def sections(out):
    parts = out.split("## Request ")[1:]
    return [p.split("\n", 1)[1] if "\n" in p else "" for p in parts]


def test_one_run_answers_every_request_in_order(tmp_path, holder):
    for bridge in bridges(tmp_path):
        holder.asked.clear()
        code, out, err = batch(tmp_path, bridge, REQUESTS)
        assert code == 0, out + err
        s = sections(out)
        assert len(s) == len(REQUESTS)
        assert s[0].startswith("CONFIRMED")
        assert s[1].startswith("NOT CONFIRMED")
        assert "Ask the user before you start because tokens cost money." in s[2]
        assert "pages/b.md:1" in s[3]
        assert s[4].startswith("REFUSED") and "delete" in s[4]
        assert s[5].startswith("REFUSED")
        assert s[6].startswith("REFUSED") and "quote" in s[6]
        # only the five well-formed requests reach the holder; the bad ones are refused before
        assert len(holder.asked) == 5


def test_no_bridge_process_is_started_when_the_bridge_can_be_loaded(tmp_path, holder):
    bridge = bridges(tmp_path)[0]
    code, out, err = batch(tmp_path, bridge, REQUESTS[:4])
    assert code == 0, out + err
    assert not (tmp_path / "bridge.log").exists(), "a bridge process was started"


def test_a_bridge_that_cannot_be_loaded_gives_the_same_answers_one_process_each(tmp_path, holder):
    loose = tmp_path / "loose" / "bridge.py"
    loose.parent.mkdir()
    loose.write_text(FAKE_BRIDGE + "\nLOOSE = len('runs at import')\n", encoding="utf-8")
    code, by_process, err = batch(tmp_path, loose, REQUESTS[:4])
    assert code == 0, by_process + err
    assert len((tmp_path / "bridge.log").read_text(encoding="utf-8").splitlines()) == 4
    code, in_process, err = batch(tmp_path, bridges(tmp_path)[0], REQUESTS[:4])
    assert code == 0, in_process + err
    assert by_process == in_process


def test_a_single_request_object_is_a_batch_of_one(tmp_path, holder):
    code, out, err = batch(tmp_path, bridges(tmp_path)[0], REQUESTS[0])
    assert code == 0, out + err
    assert len(sections(out)) == 1 and sections(out)[0].startswith("CONFIRMED")


def test_not_live_stops_with_exit_3(tmp_path):
    (tmp_path / "dead").mkdir()
    code, out, err = batch(tmp_path, bridges(tmp_path)[0], REQUESTS[:2], live=tmp_path / "dead")
    assert code == 3, out + err


def test_bad_json_is_exit_2(tmp_path, holder):
    code, out, err = batch(tmp_path, bridges(tmp_path)[0], "[not json")
    assert code == 2
    assert "JSON" in out + err


def test_status_refresh_and_stop_are_not_batched(tmp_path, holder):
    code, out, err = batch(tmp_path, bridges(tmp_path)[0], [{"do": "refresh"}, {"do": "stop"}, {"do": "status"}])
    assert code == 0, out + err
    assert all(s.startswith("REFUSED") for s in sections(out))
    assert holder.asked == []
