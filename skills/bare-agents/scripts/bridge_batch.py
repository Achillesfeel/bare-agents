"""Ask prefetch's bridge many things in one run, so a doer spends one turn on them, not one turn a request.

A doer granted Write and Bash writes its questions into one JSON file, runs this once, and reads one answer.
Every request is one the bridge itself takes, and gets the answer `bridge.py` would print for it.

  python bridge_batch.py --bridge BRIDGE INDEX REQUESTS.json

Examples:
  python bridge_batch.py --bridge "<prefetch skill>/scripts/bridge.py" .prefetch/live asks.json
  python bridge_batch.py --bridge "<prefetch skill>/scripts/bridge.py" .prefetch/live asks.json > answers.md

REQUESTS.json is a list (or one object) of these:
  {"do": "confirm", "path": "src/a.py", "line": 12, "quote": "words copied from that line"}
  {"do": "lines",   "path": "src/a.py", "first": 1, "last": 40}
  {"do": "find",    "text": "exact text", "limit": 20}
  {"do": "ask",     "report": "plain words", "max_bytes": 24000}
  {"do": "copies",  "path": "src/a.py"}
Only these read-only requests are taken; status, refresh and stop are not.
The answer, on standard output, has one part for each request, in order: `## Request N: <do>`, then the answer.
A request that is malformed or that the holder refuses gets REFUSED in its part, and the rest go on.

The bridge's `call` is loaded once and every request asked in this process, the way run_chain.py confirms picks.
A bridge that cannot be loaded safely runs as one `bridge.py` process for each request; the answers are the same.
Exit codes: 0 every request has its part; 2 bad usage or a file that is not JSON; 3 the live index is not live.
"""
import argparse
import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_chain import load_bridge  # noqa: E402

NEEDS = {"confirm": ("path", "line", "quote"), "lines": ("path", "first", "last"), "find": ("text",),
         "ask": ("report",), "copies": ("path",)}


class NotLive(Exception):
    pass


class Refused(Exception):
    pass


def payload(req):
    do = req.get("do") if isinstance(req, dict) else None
    if do not in NEEDS:
        raise Refused(f"`{do}` is not a request this takes; it takes {', '.join(NEEDS)}")
    missing = [k for k in NEEDS[do] if k not in req]
    if missing:
        raise Refused(f"a {do} request needs {', '.join(NEEDS[do])}; it has no {', '.join(missing)}")
    if do == "confirm":
        return do, {"path": str(req["path"]), "line": int(req["line"]), "quote": str(req["quote"])}
    if do == "lines":
        return do, {"path": str(req["path"]), "first": int(req["first"]), "last": int(req["last"])}
    if do == "find":
        return do, {"text": str(req["text"]), "limit": int(req.get("limit", 20))}
    if do == "ask":
        return do, {"report": str(req["report"]), "max_bytes": int(req.get("max_bytes", 24000))}
    return do, {"path": str(req["path"])}


def shown(do, p, out):
    """What bridge.py prints for this request, line for line."""
    if do == "confirm":
        rows = [("CONFIRMED" if out.get("confirmed") else "NOT CONFIRMED")
                + (" on that exact line" if out.get("on_that_exact_line") else "") + f": {out.get('note', '')}"]
        return rows + [f"{n:5}  {s}" for n, s in out.get("lines", [])]
    if do == "lines":
        return [f"{p['path']}: {out.get('note', '')}"] + [f"{n:5}  {s}" for n, s in out.get("lines", [])]
    if do == "find":
        return [f"{out['places_in_all']} places in all; showing {len(out['shown'])} distinct"] + [
            f"{h['path']}:{h['line']}  {h['text']}"
            + (f"   ({h['identical_places']} identical places)" if h["identical_places"] > 1 else "")
            for h in out["shown"]]
    if do == "ask":
        return [out["packet"]]
    return [json.dumps(out, indent=1)]


def in_process(mod, index, do, p):
    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said):
            out = mod.call(index, "/" + do, p)
    except SystemExit as exc:
        if exc.code == 3:
            raise NotLive(said.getvalue().strip())
        raise Refused(f"the holder refused: {said.getvalue().strip()[:300]}")
    return "\n".join(shown(do, p, out)) + "\n"


def by_process(bridge, index, do, p):
    args = {"confirm": [p.get("path"), str(p.get("line")), p.get("quote")],
            "lines": [p.get("path"), str(p.get("first")), str(p.get("last"))],
            "find": [p.get("text"), "--limit", str(p.get("limit"))],
            "ask": [p.get("report"), "--max-bytes", str(p.get("max_bytes"))],
            "copies": [p.get("path")]}[do]
    r = subprocess.run([sys.executable, "-I", "-B", str(bridge), str(index), do, *args], capture_output=True,
                       timeout=600, stdin=subprocess.DEVNULL, check=False)
    text = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    if r.returncode == 3:
        raise NotLive(text.strip())
    if r.returncode != 0:
        raise Refused(f"the bridge exited {r.returncode}: {text.strip()[:300]}")
    return text


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="bridge_batch.py", description=__doc__.split("\nREQUESTS.json")[0],
                                 epilog="REQUESTS.json" + __doc__.split("\nREQUESTS.json")[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, usage=argparse.SUPPRESS)
    ap.add_argument("--bridge", required=True, help="the path to prefetch's bridge.py")
    ap.add_argument("index", help="the live index folder")
    ap.add_argument("requests", help="a JSON file: a list of requests, or one")
    a = ap.parse_args(argv)
    if not Path(a.bridge).is_file():
        ap.error(f"no bridge at {a.bridge}")
    try:
        reqs = json.loads(Path(a.requests).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"bridge_batch: {a.requests} is not a JSON file it can read: {exc}", file=sys.stderr)
        return 2
    if isinstance(reqs, dict):
        reqs = [reqs]
    if not isinstance(reqs, list):
        print("bridge_batch: the file must hold a list of requests, or one request", file=sys.stderr)
        return 2
    mod = load_bridge(a.bridge)
    parts = []
    for n, req in enumerate(reqs, 1):
        do = req.get("do") if isinstance(req, dict) else None
        try:
            verb, p = payload(req)
            text = in_process(mod, a.index, verb, p) if mod else by_process(a.bridge, a.index, verb, p)
        except NotLive as exc:
            print("\n".join(parts))
            print(f"bridge_batch: the live index {a.index} is not live, at request {n}: {str(exc)[:300]}",
                  file=sys.stderr)
            return 3
        except (Refused, ValueError, TypeError) as exc:
            text = f"REFUSED: {exc}\n"
        parts.append(f"## Request {n}: {do}\n{text}")
    print("\n".join(parts), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
