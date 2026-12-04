#!/usr/bin/env python3
"""Run one-shot agents: no tools, no skills, one prompt in, one plain-text answer out.

A one-shot agent gets your steps (--prompt-file) followed by one packet: a text file that already holds
everything it must read, because it can open nothing itself. It answers once, in whatever form the steps
ask for. Nothing constrains the answer: there is no JSON contract, unlike run_worker.py.

Every run names its model; with more than one packet it also names --jobs. The plan is printed first.

Load check: before any agent, one probe starts exactly as the real ones do, with no packet. If it loaded
more than --max-overhead-tokens (default 3,000), nothing starts (exit 12).

Usage:
  run_oneshot.py --prompt-file steps.md --packet packet.md --model fable --budget-usd 15
  run_oneshot.py --prompt-file steps.md --packets-dir packets/ --glob "*.md" --model haiku --jobs 6 \
      --budget-usd 0.5 --out-dir answers/

Each packet gives two files in --out-dir (default: an `answers` folder beside the packets):
  <packet name>.answer.md   the whole answer, joined from every piece the agent sent
  results.jsonl             one row per packet: tokens in and out, cost, seconds, stop reason, errors

The answer is joined from the stream, not taken from the final result field: an answer that runs past the
output limit is continued in a second piece, and the result field then holds only the last piece.

Exit codes: 0 every agent answered; 10 at least one did not; 11 stopped early (a usage limit), finished
answers kept; 12 the load check failed or could not run; 2 usage.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_worker as rw  # noqa: E402

DEFAULT_SYSTEM = "You are a careful senior engineer."
MAX_OVERHEAD = 3000
MAX_JOBS = 16
CONFIRM_ABOVE = 10
DEFAULT_MAX_OUTPUT = 32000
DEFAULT_TIMEOUT = 900            # was 1800: a hung agent held its slot for half an hour; no good recorded run needed more than 662 s
CANNOT_FIT_BYTES = 2_600_000     # 1,000,000 tokens at the loosest measured rate (2.45 bytes a token, numbered source code)
WARN_BYTES = 1_300_000           # dense text (notes, tables, logs) ran at 1.6 to 1.8 bytes a token: above this it may be refused


def oneshot_cmd(model: str, budget: float | None, effort: str | None, system: str) -> list[str]:
    """The reader's command line with its JSON-contract prompt swapped for one plain sentence, and the
    answer streamed so that every piece of it can be kept."""
    cmd = rw.worker_cmd(model, budget, effort)
    cmd[cmd.index("--system-prompt") + 1] = system
    cmd[cmd.index("--output-format") + 1] = "stream-json"
    cmd.append("--verbose")   # the CLI refuses stream-json in print mode without it
    return cmd


def read_stream(stdout: str) -> tuple[str, dict | None]:
    """(the whole answer, the final result event or None) from stream-json output. Lines that are not JSON
    are skipped; thinking and other non-text blocks are left out of the answer."""
    texts, result = [], None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant":
            content = (event.get("message") or {}).get("content")
            texts += [c.get("text") or "" for c in (content if isinstance(content, list) else [])
                      if isinstance(c, dict) and c.get("type") == "text"]
        elif event.get("type") == "result":
            result = event
    text = "".join(texts)
    if not text and result and isinstance(result.get("result"), str):
        text = result["result"]
    return text, result


def tokens_in(result: dict) -> int:
    usage = result.get("usage") or {}
    return sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def build_prompt(steps: str, packet: str) -> str:
    return steps.rstrip() + "\n\n" + packet


def packet_list(packet: list[str] | None, packets_dir: str | None, glob: str) -> list[Path]:
    if packet:
        return [Path(p) for p in packet]
    return sorted(p for p in Path(packets_dir).glob(glob) if p.is_file())


def answer_names(packets: list[Path]) -> dict[Path, str]:
    """One answer file name per packet. Two packets with the same file name in different folders would
    overwrite each other, so those get their folder's name in front."""
    stems = [p.stem for p in packets]
    return {p: (p.stem if stems.count(p.stem) == 1 else f"{p.parent.name}-{p.stem}") + ".answer.md" for p in packets}


def probe(cmd: list[str], env: dict, timeout: int) -> dict:
    pcmd = list(cmd)
    if "--max-budget-usd" in pcmd:
        pcmd[pcmd.index("--max-budget-usd") + 1] = "0.05"
    try:
        proc = subprocess.run(pcmd, input="Reply OK", capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        return {"error": f"probe agent failed: {exc}"}
    _, result = read_stream(proc.stdout or "")
    if result is None or result.get("is_error"):
        detail = (str((result or {}).get("result") or "") or proc.stderr.strip() or proc.stdout.strip())[:300]
        return {"error": f"probe agent failed (exit {proc.returncode}): {detail}",
                "limit_hit": bool(rw.LIMIT_PATTERN.search(detail))}
    return {"input_tokens": tokens_in(result)}


def run_one(cmd: list[str], env: dict, steps: str, packet: Path, out: Path, timeout: int) -> dict:
    row = {"packet": str(packet), "answer": str(out), "ok": False}
    try:
        prompt = build_prompt(steps, packet.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        return row | {"error": f"cannot read the packet: {exc}"}
    row["prompt_bytes"] = len(prompt.encode("utf-8"))
    if row["prompt_bytes"] > CANNOT_FIT_BYTES:
        return row | {"error": f"not sent: {row['prompt_bytes'] / 1e6:.1f} MB cannot fit in one agent (about {CANNOT_FIT_BYTES / 1e6:.1f} MB "
                               "is the most for source code, and about 1.3 MB for notes, tables or logs); split the packet"}
    start = time.time()
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, env=env, cwd=out.parent)
    except subprocess.TimeoutExpired:
        return row | {"error": f"timed out after {timeout}s", "seconds": round(time.time() - start, 1)}
    text, result = read_stream(proc.stdout or "")
    row["seconds"] = round(time.time() - start, 1)
    if result is None:
        detail = (proc.stderr.strip() or proc.stdout.strip())[-300:]
        return row | {"error": f"no result (exit {proc.returncode}): {detail}", "limit_hit": bool(rw.LIMIT_PATTERN.search(detail))}
    usage = result.get("usage") or {}
    row |= {"input_tokens": tokens_in(result), "output_tokens": int(usage.get("output_tokens") or 0),
            "cost_usd": result.get("total_cost_usd"), "turns": result.get("num_turns"),
            "stop": result.get("stop_reason") or result.get("subtype")}
    if text:
        out.write_text(text, encoding="utf-8", newline="\n")
        row["answer_bytes"] = len(text.encode("utf-8"))
    if result.get("is_error") or not text:
        detail = str(result.get("result") or result.get("subtype") or "empty answer")[:300]
        if "too long" in detail.lower():
            detail = (f"too long for one agent at {row['prompt_bytes'] / 1e6:.2f} MB: split this packet in two. Notes, tables and logs "
                      "hold more tokens in each byte than source code does. | " + detail)[:400]
        return row | {"error": detail, "limit_hit": bool(rw.LIMIT_PATTERN.search(detail))}
    row["ok"] = True
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prompt-file", required=True, help="Your steps: what to do with the packet and what to hand back")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--packet", action="append", help="One packet file; repeat for more")
    src.add_argument("--packets-dir", help="A folder of packet files (see --glob)")
    ap.add_argument("--glob", default="*.md", help="Which files in --packets-dir are packets (default *.md)")
    ap.add_argument("--model", required=True, help="haiku, sonnet, opus or fable, or a full claude-* ID")
    ap.add_argument("--effort", choices=rw.EFFORTS)
    ap.add_argument("--jobs", type=int, help=f"How many run at once (1-{MAX_JOBS}); required with more than one packet")
    ap.add_argument("--budget-usd", type=float, required=True, help="The most one agent may spend")
    ap.add_argument("--system", default=DEFAULT_SYSTEM, help="The agent's one-line system prompt")
    ap.add_argument("--max-output-tokens", type=int, default=DEFAULT_MAX_OUTPUT,
                    help=f"The longest answer, in tokens (default {DEFAULT_MAX_OUTPUT:,})")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                    help=f"Seconds before one agent is stopped (default {DEFAULT_TIMEOUT}). Of 2,400 recorded no-tools runs, 99 in 100 "
                         "ended inside 65 seconds and the slowest good one took 662; raise it for a strong model writing a long answer")
    ap.add_argument("--out-dir", help="Where answers and results.jsonl go (default: `answers` beside the first packet)")
    ap.add_argument("--max-overhead-tokens", type=int, default=MAX_OVERHEAD)
    ap.add_argument("--confirm-count", type=int, help=f"Needed above {CONFIRM_ABOVE} packets: the number of packets")
    ap.add_argument("--pass-env", action="append", default=[], metavar="NAME")
    a = ap.parse_args(argv)

    try:
        rw.check_model(a.model)
        steps = Path(a.prompt_file).read_text(encoding="utf-8")
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    packets = packet_list(a.packet, a.packets_dir, a.glob)
    if not packets:
        ap.error("no packets found")
    missing = [str(p) for p in packets if not p.is_file()]
    if missing:
        ap.error(f"no such packet: {', '.join(missing)}")
    if len(packets) > 1 and not a.jobs:
        ap.error("--jobs is required with more than one packet: choose how many run at once")
    jobs = a.jobs or 1
    if not 1 <= jobs <= MAX_JOBS:
        ap.error(f"--jobs takes 1 to {MAX_JOBS}")
    if a.budget_usd <= 0 or a.max_output_tokens <= 0 or a.timeout <= 0:
        ap.error("--budget-usd, --max-output-tokens and --timeout must be above zero")
    if len(packets) > CONFIRM_ABOVE and a.confirm_count != len(packets):
        ap.error(f"{len(packets)} packets: pass --confirm-count {len(packets)} to confirm a run this size")

    big = [p.name for p in packets if p.stat().st_size + len(steps) > WARN_BYTES]
    if big:
        print(f"run_oneshot: {len(big)} packet(s) are over {WARN_BYTES / 1e6:.1f} MB ({', '.join(big[:4])}{'...' if len(big) > 4 else ''}): "
              "source code this size fits, but notes, tables and logs may be refused as too long; halve those if they are", file=sys.stderr, flush=True)
    out_dir = Path(a.out_dir) if a.out_dir else packets[0].parent / "answers"
    out_dir.mkdir(parents=True, exist_ok=True)
    names = answer_names(packets)
    env = rw.worker_env(a.pass_env)
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(a.max_output_tokens)
    cmd = oneshot_cmd(a.model, a.budget_usd, a.effort, a.system)
    say = lambda text: print(f"run_oneshot: {text}", file=sys.stderr, flush=True)  # noqa: E731
    say(f"plan: {len(packets)} agent(s), model {a.model}, effort {a.effort or 'not set'}, no tools, {jobs} at a time, "
        f"up to ${a.budget_usd:g} each (${a.budget_usd * len(packets):g} in all), answers in {out_dir}")

    check = probe(cmd, env, min(a.timeout, 300))
    if "error" in check:
        say(check["error"])
        return 11 if check.get("limit_hit") else 12
    if check["input_tokens"] > a.max_overhead_tokens:
        say(f"load check failed: {check['input_tokens']} tokens before the task, over the {a.max_overhead_tokens} "
            "limit; something besides the stripped prompt is reaching the agent")
        return 12
    say(f"load check passed: {check['input_tokens']} tokens before the task (limit {a.max_overhead_tokens})")

    results, lock, stop = out_dir / "results.jsonl", threading.Lock(), threading.Event()
    rows: list[dict] = []

    def job(packet: Path) -> None:
        if stop.is_set():
            return
        row = run_one(cmd, env, steps, packet, out_dir / names[packet], a.timeout)
        if row.get("limit_hit"):
            stop.set()
        with lock:
            rows.append(row)
            with results.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        say(f"{packet.name}: " + (f"done in {row['seconds']:.0f}s, in {row['input_tokens']:,} tok, out "
                                  f"{row['output_tokens']:,} tok, ${row['cost_usd'] or 0:.3f}" if row["ok"]
                                  else f"ERROR {row.get('error')}"))

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(job, packets))
    good = sum(1 for r in rows if r["ok"])
    say(f"{good}/{len(packets)} answered; reported cost ${sum(r.get('cost_usd') or 0 for r in rows):.2f}")
    if stop.is_set():
        return 11
    return 0 if good == len(packets) else 10


if __name__ == "__main__":
    sys.exit(main())
