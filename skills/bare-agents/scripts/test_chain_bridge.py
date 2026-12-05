"""Offline tests for how run_chain.py confirms picks through prefetch's bridge.

A fake holder answers on 127.0.0.1 from a LIVE.json, the way prefetch's holder does. No model is called and
nothing is spent. The same picks go through the bridge both ways: in this process (the bridge's `call`
imported once) and one `python bridge.py` process for each pick (the way before 2.2.0). The answers must match.
Run with: python -m pytest -q test_chain_bridge.py
"""
import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import run_chain

HERE = Path(__file__).resolve().parent
CHAIN = HERE / "run_chain.py"
REAL_BRIDGE = HERE.parents[3] / "prefetch" / "skills" / "prefetch" / "scripts" / "bridge.py"

# A bridge with the same shape as prefetch's: `call` reads LIVE.json and asks the holder; exit 3 when it is not
# live, exit 4 when the holder refuses. Started as a process, it also logs its arguments, so a test can count them.
FAKE_BRIDGE = r'''"""A fake bridge, shaped like prefetch's bridge.py."""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def call(index, path, payload):
    note = Path(index) / "LIVE.json"
    if not note.is_file():
        print(json.dumps({"live": False, "note": "no LIVE.json"}))
        sys.exit(3)
    n = json.loads(note.read_text(encoding="utf-8"))
    req = urllib.request.Request(f"http://127.0.0.1:{n['port']}{path}", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "X-Token": n["token"]})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        print(exc.read().decode("utf-8", "replace"))
        sys.exit(4)


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    log = os.environ.get("STUB_BRIDGE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(argv) + "\n")
    index, verb, rest = argv[0], argv[1], argv[2:]
    if verb == "confirm":
        out = call(index, "/confirm", {"path": rest[0], "line": int(rest[1]), "quote": rest[2]})
        print(("CONFIRMED" if out.get("confirmed") else "NOT CONFIRMED") + (" on that exact line" if out.get("on_that_exact_line") else "")
              + f": {out.get('note', '')}")
        for n, s in out.get("lines", []):
            print(f"{n:5}  {s}")
    elif verb == "lines":
        out = call(index, "/lines", {"path": rest[0], "first": int(rest[1]), "last": int(rest[2])})
        print(f"{rest[0]}: {out.get('note', '')}")
        for n, s in out.get("lines", []):
            print(f"{n:5}  {s}")
    elif verb == "find":
        limit = int(rest[rest.index("--limit") + 1]) if "--limit" in rest else 20
        out = call(index, "/find", {"text": rest[0], "limit": limit})
        print(f"{out['places_in_all']} places in all; showing {len(out['shown'])} distinct")
        for h in out["shown"]:
            print(f"{h['path']}:{h['line']}  {h['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

FILES = {
    "pages/a.md": "# A page\nAsk the user before you start because tokens cost money.\nsame line\n",
    "pages/b.md": "Le café naïve → an arrow sits on this line too.\n",
}


def norm(s):
    return re.sub(r"\s+", " ", s).strip().lower()


class Holder:
    """A fake prefetch holder: answers /confirm from FILES; refuses any path under refused/."""

    def __init__(self, live):
        self.asked = []
        holder = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                holder.asked.append((self.path, body))
                if self.headers.get("X-Token") != "t0k" or body.get("path", "").startswith("refused/"):
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b'{"refused": true}')
                    return
                if self.path == "/find":
                    hits = [{"path": p, "line": i, "text": t, "identical_places": 1} for p, body_ in FILES.items()
                            for i, t in enumerate(body_.split("\n"), 1) if body["text"] in t]
                    out = {"places_in_all": len(hits), "shown": hits[:int(body.get("limit", 20))]}
                elif self.path == "/lines":
                    lines = FILES.get(body["path"], "").split("\n")
                    out = {"note": "held", "lines": [[i, lines[i - 1]] for i in range(int(body["first"]), int(body["last"]) + 1)
                                                     if 1 <= i <= len(lines)]}
                else:
                    lines = FILES.get(body["path"], "").split("\n")
                    n = int(body["line"])
                    held = lines[n - 1] if 1 <= n <= len(lines) else ""
                    ok = bool(held) and norm(body["quote"]) in norm(held)
                    out = {"confirmed": ok, "on_that_exact_line": ok, "note": "checked", "lines": [[n, held]]}
                data = json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        live.mkdir(parents=True, exist_ok=True)
        (live / "LIVE.json").write_text(json.dumps({"port": self.server.server_address[1], "token": "t0k"}),
                                        encoding="utf-8")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


BRIDGES = ["fake"] + (["prefetch"] if REAL_BRIDGE.is_file() else [])


@pytest.fixture(params=BRIDGES)
def bridge(request, tmp_path):
    if request.param == "prefetch":
        return REAL_BRIDGE
    p = tmp_path / "bridge.py"
    p.write_text(FAKE_BRIDGE, encoding="utf-8")
    return p


@pytest.fixture
def holder(tmp_path):
    h = Holder(tmp_path / "live")
    yield h
    h.close()


PICKS = [
    ("pages/a.md", 2, "Ask the user before you start because"),          # on its line
    ("pages/a.md", 3, "Ask the user before you start because"),          # on another line
    ("pages/a.md", 2, "these words are not on that line at all"),        # not in the file
    ("pages/b.md", 1, "café naïve → an arrow sits on this line"),         # not plain ASCII
    ("pages/c.md", 1, "a file the holder does not hold at all"),         # no such file
    ("refused/x.md", 1, "the holder refuses to answer for this path"),   # the holder says 403: exit 4
]


def chain_for(bridge, live):
    c = run_chain.Chain.__new__(run_chain.Chain)
    c.args = SimpleNamespace(bridge=str(bridge), live_index=str(live))
    return c


def test_both_ways_give_the_same_answers_on_the_same_picks(tmp_path, bridge, holder):
    c = chain_for(bridge, tmp_path / "live")
    mod = run_chain.load_bridge(bridge)
    assert mod is not None, "the bridge could not be loaded for in-process use"
    one_each = [c.confirm_by_process(*p) for p in PICKS]
    in_process = [c.confirm_in_process(mod, *p) for p in PICKS]
    assert one_each == in_process
    assert one_each == [True, False, False, True, False, False]
    # every pick reached the holder both ways
    assert len(holder.asked) == 2 * len(PICKS)


def test_bridge_confirms_uses_the_process_it_runs_in(tmp_path, bridge, holder, monkeypatch):
    c = chain_for(bridge, tmp_path / "live")
    monkeypatch.setattr(run_chain.subprocess, "run",
                        lambda *a, **k: pytest.fail("a process was started for a pick"))
    assert [c.bridge_confirms(*p) for p in PICKS] == [True, False, False, True, False, False]


def test_not_live_stops_with_exit_5_in_process(tmp_path, bridge):
    (tmp_path / "dead").mkdir()
    c = chain_for(bridge, tmp_path / "dead")
    with pytest.raises(run_chain.Stop) as info:
        c.bridge_confirms("pages/a.md", 2, "Ask the user before you start because")
    assert info.value.code == 5


def test_a_bridge_with_code_outside_its_functions_is_not_imported(tmp_path):
    p = tmp_path / "loose.py"
    p.write_text("def call(index, path, payload):\n    return {}\nprint('ran at import')\n", encoding="utf-8")
    assert run_chain.load_bridge(p) is None
    p.write_text("print('no call here')\n", encoding="utf-8")
    assert run_chain.load_bridge(p) is None
    p.write_text("def call(:\n", encoding="utf-8")
    assert run_chain.load_bridge(p) is None


def test_a_whole_chain_run_starts_no_bridge_process(tmp_path, holder):
    """End to end: w1 with a bridge that can be imported. The bridge logs only when started as a process."""
    from test_run_chain import ANSWERS, STUB, PAGE
    src = tmp_path / "source" / "pages"
    src.mkdir(parents=True)
    (src / "a.md").write_text(PAGE, encoding="utf-8", newline="\n")
    (tmp_path / "RULES.md").write_text("R1. A rule.\n", encoding="utf-8")
    (tmp_path / "stub_launcher.py").write_text(STUB, encoding="utf-8")
    (tmp_path / "bridge.py").write_text(FAKE_BRIDGE, encoding="utf-8")
    (tmp_path / "answers.json").write_text(json.dumps(ANSWERS), encoding="utf-8")
    tier = {"model": "haiku", "jobs": 1, "budget_usd": 0.1}
    cfg = {"source_root": "source", "workflows": [{"name": "A", "files": ["pages"]}], "rules_file": "RULES.md",
           "tiers": {k: dict(tier) for k in ("readers", "writers", "reviewers", "deciders")}, "output": "out"}
    (tmp_path / "chain.json").write_text(json.dumps(cfg), encoding="utf-8")
    env = {**os.environ, "PYTHONUTF8": "1", "STUB_LOG": str(tmp_path / "launch.log"),
           "STUB_ANSWERS": str(tmp_path / "answers.json"), "STUB_BRIDGE_LOG": str(tmp_path / "bridge.log")}
    r = subprocess.run([sys.executable, str(CHAIN), "run", str(tmp_path / "chain.json"), "w1",
                        "--live-index", str(tmp_path / "live"), "--bridge", str(tmp_path / "bridge.py"),
                        "--launcher", str(tmp_path / "stub_launcher.py")],
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
                       stdin=subprocess.DEVNULL, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "bridge.log").exists(), "a bridge process was started"
    assert len(holder.asked) == 2
    picks = json.loads((tmp_path / "out" / "w1" / "picks.json").read_text(encoding="utf-8"))
    assert [p["words"] for p in picks["A1"]] == ["Ask the user before you start because"]
    summary = (tmp_path / "out" / "final" / "SUMMARY.md").read_text(encoding="utf-8")
    assert "in this process" in summary
