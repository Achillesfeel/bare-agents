"""Run a chain of bare one-shot agents over a set of files, four tiers deep, with a script check between tiers.

  w1  readers (a cheap model): each reads one slice of files through one lens and hands back PICK lines.
      A script confirms every pick's words on its line, and throws the rest out.
  w2  writers: one for each slice. They judge the picks and write EDIT blocks. A script keeps an edit only
      when its `before` text is in the file exactly once.
  w3  reviewers: one for each lens and workflow. They accept, amend or reject every edit.
  w4  deciders: one for each workflow. They hand back the edits to make, checked the same way, and a report.
  apply  writes the deciders' edits into a target folder, and a report of what went in.

Every agent is started through run_oneshot.py in this folder: no tools, no skills, one packet in, one answer out.
Effort is low unless the config says otherwise.

Usage:
  python run_chain.py dry   CONFIG                  list the slices, the agents and the most it can cost; start nothing
  python run_chain.py run   CONFIG [w1|w2|w3|w4]    every stage from the one named on (default w1)
  python run_chain.py apply CONFIG --target FOLDER  put the deciders' edits into FOLDER

Examples:
  python run_chain.py run chain.json --cap-usd 6
  python run_chain.py run chain.json w3 --live-index .prefetch/live --bridge prefetch/skills/prefetch/scripts/bridge.py

The config is one JSON file. Paths in it are relative to the config file's folder.
  {"source_root": "plugins",
   "workflows": [{"name": "A", "files": ["a/SKILL.md", "a/references"]},
                 {"name": "B", "slices": [["b/SKILL.md"], ["b/references/*.md"]]}],
   "rules_file": "RULES.md",
   "tiers": {"readers":   {"model": "haiku",  "lenses": 2, "jobs": 6, "budget_usd": 0.25},
             "writers":   {"model": "sonnet", "jobs": 5, "budget_usd": 0.8},
             "reviewers": {"model": "opus",   "lenses": 2, "jobs": 3, "budget_usd": 2.5},
             "deciders":  {"model": "fable",  "jobs": 3, "budget_usd": 6, "effort": "medium"}},
   "output": "chain-out",
   "target": "worktree",
   "editable": [".md"]}
A workflow gives "files" (one slice) or "slices" (a list of lists); each entry is a file, a folder (every file
under it) or a glob. Lenses: 1 reads for the rules; 2 adds a reader (or reviewer) for a second lens. "effort"
may be set for the whole chain or for one tier. "target" and "editable" are optional; only files ending in an
"editable" suffix (default .md) are edited, and the rest are left to NOTE lines.

The cap: before anything starts, every tier's agents times its budget are added up. Over --cap-usd (default 5)
nothing starts, unless --over-cap-ok is given. Only the stages that will run are counted.

The pick check: by default the script looks for the pick's words on its line (or within three lines of it).
With --live-index and --bridge, each pick goes to `bridge.py INDEX confirm PATH LINE "words"` instead; the live
directory must hold the source root's files at the same relative paths. The bridge's `call` is imported once and
every pick asked in this process; a bridge that cannot be imported safely runs as one process a pick.

Exit codes: 0 done; 1 apply left one or more edits out; 2 bad usage or config; 3 over the cap, nothing started;
4 an agent stage failed (the launcher exited other than 0 or 10); 5 the live index is not live.
Results go in the output folder: w1..w4 (packets, answers, launch.log, picks.json, edits.json) and final/
(SUMMARY.md, <workflow>-edits.json, <workflow>-FINAL.md, APPLY.md).
"""
import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STAGES = ["w1", "w2", "w3", "w4"]
TIER_OF = {"w1": "readers", "w2": "writers", "w3": "reviewers", "w4": "deciders"}
OK_EXITS = (0, 10)          # run_oneshot.py: 0 all answered, 10 at least one agent failed (the chain goes on)

STEPS = ("The text after these steps is one packet. It holds a TASK, the RULES, and then FILES or EDITS.\n"
         "Do exactly what the TASK says. Hand back only what it asks for, in the format it gives.\n"
         "No preamble, no closing remarks, no questions: nobody can answer you.\n")
PICK_FORMAT = """For each, hand back one line, with ` @@ ` between the parts:
PICK @@ <file path as shown> @@ <line number> @@ <at least six words copied exactly from that line> @@ <the rule, like R2> @@ <what is wrong, one sentence>
A script checks the copied words against that line and throws the pick away if they are not there. Copy, do not retype from memory.
Only real faults. If you are unsure, leave it out.
Last line: DONE <number of picks>."""
T_READ = {
    1: "You are a reader of these files. Your lens: the RULES.\n"
       "Read every file under FILES. Find each line that breaks one of the RULES.\n" + PICK_FORMAT,
    2: "You are a reader of these files. Your lens: the files must agree.\n"
       "Read every file under FILES. Find each place where a file says something another file in this packet does not bear out:\n"
       "a flag, a default, an exit code, a file name, a path, a count, or a step that cannot work as written.\n"
       "Name the file and line it disagrees with in the last part. Count it as a fault only where the RULES allow.\n" + PICK_FORMAT,
}
T_WRITE = """You turn readers' picks into exact edits. PICKS lists lines readers flagged; a script has confirmed each quote is on that line. FILES holds the files in full, each line shown as `number| text`.
1. Judge each pick against the RULES. One line each: VERDICT @@ <pick id> @@ REAL or NOT @@ <why, one sentence>
2. Read the files yourself and catch faults against the RULES that the readers missed.
3. For each real fault in a file of a kind you may edit ({editable}), write one edit block, exactly like this:
=== EDIT
path: <file path as shown>
line: <first line number>
rule: <like R2>
why: <one sentence>
--- before
<one or more whole lines copied exactly from the file, without the `number| ` prefix>
--- after
<the replacement lines>
=== END
`before` must be found exactly once in that file: take in a neighbouring line if it is not. Two edits must not overlap.
4. For a fault an edit cannot fix (a file you may not edit, a file to rename, a choice the owner must make), one line: NOTE @@ <file path> @@ <line number> @@ <what and why>
Last line: DONE <number of edits> edits, <number of notes> notes."""
T_REVIEW1 = """You are a reviewer of proposed edits. Your lens: the RULES.
EDITS lists each edit with its id, the lines around it, and the reason given.
For each edit ask: does it do what a rule says, and only that?
REJECT when it removes a working step, shortens or restyles, adds a rule of its own, changes the meaning beyond the rule, or the fault is not real.
AMEND when the fault is real and the replacement should read differently.
One line for every edit: REVIEW @@ <edit id> @@ ACCEPT or AMEND or REJECT @@ <reason, one sentence>
For each AMEND also give the full replacement:
=== AMEND <edit id>
--- after
<the replacement lines>
=== END
Then, where they exist:
CONFLICT @@ <edit id> @@ <edit id> @@ <how the two contradict or overlap>
MISSED @@ <file path> @@ <line number> @@ <a fault against the RULES, visible in the lines shown, that no edit covers>   (eight at most)
Last line: DONE."""
T_REVIEW = {
    1: T_REVIEW1,
    2: T_REVIEW1.replace("Your lens: the RULES.", "Your lens: the next reader, who follows the edited file with nothing else to go on.").replace(
        "For each edit ask: does it do what a rule says, and only that?",
        "For each edit ask: after this change, can a reader still carry the step out, and does it agree with the lines around it?").replace(
        "REJECT when it removes a working step, shortens or restyles, adds a rule of its own, changes the meaning beyond the rule, or the fault is not real.",
        "REJECT when the edited step is unclear, cannot be carried out, points at something that does not exist, contradicts its neighbours, or loses a working step."),
}
T_DECIDE = """You are the top decider for one workflow. Below you are given the RULES, the EDITS (each with an id and the lines around it), the reviewers' verdicts on every edit (REVIEW 1: the rules lens; REVIEW 2, when there is one: the next-reader lens), and NOTES (faults no edit covers, and edits a script threw out, with the reason).
Decide every edit: keep it, change it, or drop it. Where a reviewer said AMEND or REJECT, or reviewers disagree, you decide. You may add an edit of your own for a fault in NOTES, in files of a kind you may edit ({editable}), when the lines you need are shown to you word for word.
Hand back two parts, in this order.

PART 1. Every edit to apply, each as a block:
=== EDIT
id: <the edit's id, or NEW-1, NEW-2 for your own>
path: <file path>
line: <first line number>
rule: <like R2>
why: <one sentence>
--- before
<whole lines copied exactly from the file as shown to you>
--- after
<the replacement lines>
=== END
`before` must be found exactly once in its file. Two edits must not overlap. Leave a dropped edit out.

PART 2. A line that says only `=== FINAL`, then a report of at most 70 lines in plain words:
- First line: the counts: kept, changed, dropped, added.
- Contested: each edit where you overruled a reviewer: the id, your call, one line of why.
- For the owner: anything an edit cannot do, and anything that needs the owner's yes.
- Beyond these edits: the three changes that would most improve these files, two lines each, from what you have read."""

EDIT = re.compile(r"=== EDIT[^\n]*\n(.*?)\n--- before\n(.*?)\n--- after\n(.*?)\n?=== END", re.DOTALL)
PREFIX = re.compile(r"(?m)^\s*\d+\| ?")


class Stop(Exception):
    def __init__(self, code, why):
        super().__init__(why)
        self.code, self.why = code, why


def put(p, t):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(t, encoding="utf-8", newline="\n")


def dump(p, o):
    put(p, json.dumps(o, indent=1, ensure_ascii=False))


def norm(s):
    return re.sub(r"\s+", " ", s).strip().strip("`\"'").lower()


def fit(before, body):
    """The form of `before` that is in the file exactly once, and whether line prefixes had to come off."""
    nofence = "\n".join(l for l in before.split("\n") if not l.strip().startswith("```"))
    for cand, pre in ((before, 0), (before.strip("\n"), 0), (nofence, 0), (PREFIX.sub("", before), 1),
                      (PREFIX.sub("", before).strip("\n"), 1)):
        if cand.strip() and body.count(cand) == 1:
            return cand, pre
    return None, 0


def load_bridge(path):
    """prefetch's bridge.py as a module, so every pick is confirmed in this process; None when it cannot be.

    It is imported only when its top level holds nothing that runs at import: a docstring, imports, plain
    names, functions, classes and the `if __name__ == "__main__":` guard. It must define `call`.
    No .pyc is written beside it."""
    try:
        src = Path(path).read_text(encoding="utf-8")
        tree = ast.parse(src)
    except (OSError, ValueError, SyntaxError):
        return None
    guard = "__name__ == '__main__'"
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.If) and ast.unparse(node.test).replace('"', "'") == guard:
            continue
        return None
    if not any(isinstance(n, ast.FunctionDef) and n.name == "call" for n in tree.body):
        return None
    spec = importlib.util.spec_from_file_location("run_chain_bridge", path)
    mod = importlib.util.module_from_spec(spec)
    was = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    except Exception:  # noqa: BLE001  any failure to load means: use one process a pick, as before
        return None
    finally:
        sys.dont_write_bytecode = was
    return mod if callable(getattr(mod, "call", None)) else None


def resolve(path, pool):
    path = path.strip().strip("`").replace("\\", "/")
    hit = [f for f in pool if f == path or f.endswith("/" + path.lstrip("/"))]
    if len(hit) != 1:
        hit = [f for f in pool if f.split("/")[-1] == path.split("/")[-1]]
    return hit[0] if len(hit) == 1 else None


class Chain:
    def __init__(self, cfg_path, args):
        self.args = args
        try:
            cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Stop(2, f"cannot read the config {cfg_path}: {exc}")
        base = Path(cfg_path).resolve().parent
        try:
            self.src = (base / cfg["source_root"]).resolve()
            self.rules = (base / cfg["rules_file"]).read_text(encoding="utf-8")
            self.out = (base / cfg.get("output", "chain-out")).resolve()
            self.target = (base / cfg["target"]).resolve() if cfg.get("target") else None
            self.editable = tuple(cfg.get("editable", [".md"]))
            self.tiers = {}
            for name in TIER_OF.values():
                t = dict(cfg["tiers"][name])
                t.setdefault("effort", cfg.get("effort", "low"))
                t["lenses"] = int(t.get("lenses", 1)) if name in ("readers", "reviewers") else 1
                if t["lenses"] not in (1, 2):
                    raise Stop(2, f"tiers.{name}.lenses must be 1 or 2")
                if float(t["budget_usd"]) <= 0 or int(t["jobs"]) < 1 or not t.get("model"):
                    raise Stop(2, f"tiers.{name} needs a model, jobs of 1 or more and budget_usd above zero")
                self.tiers[name] = t
            self.wf = {}
            for w in cfg["workflows"]:
                name = str(w["name"])
                if not re.fullmatch(r"[A-Za-z0-9_]+", name) or name in self.wf:
                    raise Stop(2, f"workflow name {name!r}: letters, digits and _ only, and each name once")
                groups = w["slices"] if "slices" in w else [w["files"]]
                self.wf[name] = {f"{name}{i}": self.files_of(g) for i, g in enumerate(groups, 1)}
        except (KeyError, TypeError, ValueError) as exc:
            raise Stop(2, f"the config is missing or has a bad value: {exc}")
        except OSError as exc:
            raise Stop(2, f"cannot read the rules file: {exc}")
        if not self.wf:
            raise Stop(2, "the config names no workflows")
        self.slices = {s: f for w in self.wf.values() for s, f in w.items()}
        self.snap = self.out / "src"
        self.launcher = Path(args.launcher or os.environ.get("RUN_CHAIN_LAUNCHER") or HERE / "run_oneshot.py").resolve()
        self.stat = []

    def files_of(self, entries):
        out = []
        for g in entries:
            if "*" in g:
                hits = sorted(self.src.glob(g))
            elif (self.src / g).is_dir():
                hits = sorted(p for p in (self.src / g).rglob("*")
                              if p.is_file() and not any(x.startswith(".") or x == "__pycache__"
                                                         for x in p.relative_to(self.src).parts))
            else:
                hits = [self.src / g]
            if not hits:
                raise Stop(2, f"nothing matches {g} under the source root")
            for h in hits:
                if not h.is_file():
                    raise Stop(2, f"missing source file: {h}")
                rel = h.relative_to(self.src).as_posix()
                if rel not in out:
                    out.append(rel)
        return out

    # -- the plan and the cap
    def counts(self):
        n_slices, n_wf = len(self.slices), len(self.wf)
        return {"readers": self.tiers["readers"]["lenses"] * n_slices, "writers": n_slices,
                "reviewers": self.tiers["reviewers"]["lenses"] * n_wf, "deciders": n_wf}

    def ceiling(self, stages):
        c = self.counts()
        return sum(c[TIER_OF[s]] * float(self.tiers[TIER_OF[s]]["budget_usd"]) for s in stages), \
            sum(c[TIER_OF[s]] for s in stages)

    def plan_lines(self, stages):
        c = self.counts()
        rows = [f"launcher: {self.launcher}"]
        for s in stages:
            t = self.tiers[TIER_OF[s]]
            rows.append(f"{s} {TIER_OF[s]}: {t['model']} x{c[TIER_OF[s]]}, effort {t['effort']}, {t['jobs']} at once, "
                        f"up to {float(t['budget_usd']):g} dollars each")
        most, n = self.ceiling(stages)
        rows.append(f"{n} agents, at most {most:.2f} dollars in all; the cap is {self.args.cap_usd:g} dollars")
        return rows

    # -- files
    def text(self, rel):
        return (self.snap / rel).read_text(encoding="utf-8").replace("\r\n", "\n")

    def numbered(self, rel):
        return "\n".join(f"{i}| {l}" for i, l in enumerate(self.text(rel).split("\n"), 1))

    def files_block(self, s):
        return "\n\n".join(f"## FILE: {f}\n{self.numbered(f)}" for f in self.slices[s])

    def snapshot(self):
        for rel in {f for fs in self.slices.values() for f in fs}:
            if not (self.snap / rel).exists():
                (self.snap / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.src / rel, self.snap / rel)

    def load(self, rel):
        return json.loads((self.out / rel).read_text(encoding="utf-8"))

    # -- agents
    def oneshot(self, stage, n):
        t = self.tiers[TIER_OF[stage]]
        d = self.out / stage
        put(d / "steps.md", STEPS)
        start = time.time()
        cmd = [sys.executable, str(self.launcher), "--prompt-file", str(d / "steps.md"), "--packets-dir", str(d / "packets"),
               "--model", str(t["model"]), "--effort", str(t["effort"]), "--jobs", str(t["jobs"]),
               "--budget-usd", f"{float(t['budget_usd']):g}", "--out-dir", str(d / "answers")]
        if n > 10:
            cmd += ["--confirm-count", str(n)]
        with open(d / "launch.log", "w", encoding="utf-8") as f:
            rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"},
                                stdin=subprocess.DEVNULL, check=False).returncode
        res = d / "answers" / "results.jsonl"
        rows = [json.loads(l) for l in res.read_text(encoding="utf-8").splitlines() if l.strip()] if res.exists() else []
        ok, cost = sum(1 for r in rows if r.get("ok")), sum(r.get("cost_usd") or 0 for r in rows)
        line = f"{stage}: {t['model']} x{n}, exit {rc}, {ok}/{n} answered, {cost:.2f} dollars, {time.time() - start:.0f} s"
        print(line, flush=True)
        self.stat.append(line)
        if rc not in OK_EXITS:
            print((d / "launch.log").read_text(encoding="utf-8", errors="replace")[-1500:])
            raise Stop(4, f"stopped at {stage}: the launcher exited {rc}")

    def answer(self, stage, stem):
        p = self.out / stage / "answers" / f"{stem}.answer.md"
        return p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n") if p.exists() else ""

    # -- the pick check
    def locate(self, s, path, line, words):
        rel, w = resolve(path, self.slices[s]), norm(words)
        if not rel or len(w) < 12:
            return None
        try:
            n = int(re.sub(r"\D", "", line))
        except ValueError:
            n = 0
        if self.args.bridge:
            return (rel, n) if n >= 1 and self.bridge_confirms(rel, n, words.strip()) else None
        lines = self.text(rel).split("\n")
        for i in sorted(range(max(1, n - 3), min(len(lines), n + 3) + 1), key=lambda i: abs(i - n)):
            if w in norm(lines[i - 1]):
                return rel, i
        hits = [i for i, l in enumerate(lines, 1) if w in norm(l)]
        return (rel, hits[0]) if len(hits) == 1 else None

    def bridge_confirms(self, rel, n, words):
        """Confirm one pick: through the bridge's own `call`, imported once, or else one bridge process a pick."""
        if not hasattr(self, "_bridge"):
            self._bridge = load_bridge(self.args.bridge)
        if self._bridge is not None:
            return self.confirm_in_process(self._bridge, rel, n, words)
        return self.confirm_by_process(rel, n, words)

    def confirm_in_process(self, mod, rel, n, words):
        # The same request `bridge.py INDEX confirm PATH LINE "words"` sends, and the same verdict: CONFIRMED or not.
        # bridge.call prints and exits 3 when the index is not live, 4 when the holder refuses.
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                out = mod.call(str(self.args.live_index), "/confirm", {"path": rel, "line": int(n), "quote": words})
        except SystemExit as exc:
            if exc.code == 3:
                raise Stop(5, f"the live index {self.args.live_index} is not live: {said.getvalue().strip()[:300]}")
            return False
        return bool(isinstance(out, dict) and out.get("confirmed"))

    def confirm_by_process(self, rel, n, words):
        cmd = [sys.executable, "-I", "-B", str(self.args.bridge), str(self.args.live_index), "confirm", rel, str(n), words]
        r = subprocess.run(cmd, capture_output=True, timeout=120, stdin=subprocess.DEVNULL, check=False)
        out = r.stdout.decode("utf-8", "replace")
        if r.returncode == 3:
            raise Stop(5, f"the live index {self.args.live_index} is not live: {out.strip()[:300]}")
        return r.returncode == 0 and out.lstrip().startswith("CONFIRMED")

    # -- the edit check
    def parse_edits(self, a, pool, tag):
        good, dropped = [], []
        for head, before, after in EDIT.findall(a):
            h = dict(re.findall(r"(?m)^(id|path|line|rule|why)\s*:\s*(.*)$", head))
            e = {"id": h.get("id", "").strip() or f"{tag}-{len(good) + len(dropped) + 1:02d}", "path": h.get("path", ""),
                 "line": h.get("line", ""), "rule": h.get("rule", ""), "why": h.get("why", ""), "before": before, "after": after}
            rel = resolve(e["path"], pool)
            if not rel:
                dropped.append({**e, "dropped": "the path is not one of the files"})
                continue
            e["path"] = rel
            if not rel.endswith(self.editable):
                dropped.append({**e, "dropped": "a file of a kind not to be edited: a NOTE was wanted"})
                continue
            body = self.text(rel)
            cand, pre = fit(before, body)
            if cand is None:
                dropped.append({**e, "dropped": f"`before` is in the file {body.count(before.strip(chr(10)))} times, not once"})
                continue
            e["before"] = cand
            if pre:
                e["after"] = PREFIX.sub("", after)
            if e["before"] == e["after"]:
                dropped.append({**e, "dropped": "before and after are the same"})
                continue
            good.append(e)
        return good, dropped

    def shown(self, e, n=8):
        body = self.text(e["path"])
        i = body.index(e["before"])
        a = body[:i].count("\n")
        b = a + e["before"].count("\n")
        ls = body.split("\n")
        return (f"### {e['id']}   {e['path']}   line {a + 1}   {e['rule']}\nwhy: {e['why']}\n--- the {n} lines above\n"
                + "\n".join(ls[max(0, a - n):a]) + f"\n--- before\n{e['before']}\n--- after\n{e['after']}\n--- the {n} lines below\n"
                + "\n".join(ls[b + 1:b + 1 + n]) + "\n")

    # -- the stages
    def w1(self):
        lenses = range(1, self.tiers["readers"]["lenses"] + 1)
        for s in self.slices:
            for lens in lenses:
                put(self.out / "w1/packets" / f"{s}-{lens}.md",
                    f"# TASK\n{T_READ[lens]}\n\n# RULES\n{self.rules}\n\n# FILES\n{self.files_block(s)}\n")
        self.oneshot("w1", len(lenses) * len(self.slices))
        picks, raw, bad = {}, 0, 0
        for s in self.slices:
            picks[s] = []
            for lens in lenses:
                for line in self.answer("w1", f"{s}-{lens}").split("\n"):
                    if not line.strip().startswith("PICK"):
                        continue
                    raw += 1
                    p = [x.strip() for x in line.split("@@")]
                    hit = self.locate(s, p[1], p[2], p[3]) if len(p) >= 6 else None
                    if not hit:
                        bad += 1
                        continue
                    picks[s].append({"id": f"{s}-{lens}-{len(picks[s]) + 1}", "path": hit[0], "line": hit[1],
                                     "words": p[3], "rule": p[4], "why": p[5]})
        dump(self.out / "w1/picks.json", picks)
        how = "by the script"
        if self.args.bridge:
            how = "by bridge.py on the live index, " + (
                "in this process" if getattr(self, "_bridge", None) is not None else "one process a pick")
        self.stat.append(f"    picks: {raw} handed back, {raw - bad} confirmed on their line, {bad} thrown out ({how})")

    def w2(self):
        picks = self.load("w1/picks.json")
        task = T_WRITE.replace("{editable}", ", ".join(self.editable))
        for s in self.slices:
            pl = "\n".join(" @@ ".join(str(p[k]) for k in ("id", "path", "line", "words", "rule", "why"))
                           for p in picks.get(s, [])) or "(the readers flagged nothing here)"
            put(self.out / "w2/packets" / f"{s}.md",
                f"# TASK\n{task}\n\n# RULES\n{self.rules}\n\n# PICKS\n{pl}\n\n# FILES\n{self.files_block(s)}\n")
        self.oneshot("w2", len(self.slices))
        out = {}
        for s in self.slices:
            a = self.answer("w2", s)
            good, dropped = self.parse_edits(a, self.slices[s], f"E-{s}")
            for i, e in enumerate(good, 1):
                e["id"] = f"E-{s}-{i:02d}"
            lines = [l.strip() for l in a.split("\n")]
            out[s] = {"edits": good, "dropped": dropped, "notes": [l for l in lines if l.startswith("NOTE")],
                      "real": sum(1 for l in lines if l.startswith("VERDICT") and re.search(r"@@\s*REAL", l)),
                      "not": sum(1 for l in lines if l.startswith("VERDICT") and re.search(r"@@\s*NOT", l))}
        dump(self.out / "w2/edits.json", out)
        t = lambda k: sum(len(v[k]) if isinstance(v[k], list) else v[k] for v in out.values())
        self.stat.append(f"    picks judged real {t('real')}, not {t('not')}; edits that fit their file {t('edits')}, "
                         f"thrown out {t('dropped')}; notes {t('notes')}")

    def edit_blocks(self, ed, w):
        return "\n".join(self.shown(e) for s in self.wf[w] for e in ed[s]["edits"]) or "(no edits)"

    def w3(self):
        ed = self.load("w2/edits.json")
        lenses = range(1, self.tiers["reviewers"]["lenses"] + 1)
        for w in self.wf:
            for lens in lenses:
                put(self.out / "w3/packets" / f"{w}-{lens}.md",
                    f"# TASK\n{T_REVIEW[lens]}\n\n# RULES\n{self.rules}\n\n# EDITS\n{self.edit_blocks(ed, w)}\n")
        self.oneshot("w3", len(lenses) * len(self.wf))
        c = {"ACCEPT": 0, "AMEND": 0, "REJECT": 0}
        for w in self.wf:
            for lens in lenses:
                for m in re.findall(r"(?m)^REVIEW\s*@@[^@]*@@\s*(ACCEPT|AMEND|REJECT)", self.answer("w3", f"{w}-{lens}")):
                    c[m] += 1
        self.stat.append(f"    reviews: accept {c['ACCEPT']}, amend {c['AMEND']}, reject {c['REJECT']} "
                         f"({len(lenses)} reviewer(s) an edit)")

    def w4(self):
        ed = self.load("w2/edits.json")
        task = T_DECIDE.replace("{editable}", ", ".join(self.editable))
        lenses = range(1, self.tiers["reviewers"]["lenses"] + 1)
        for w in self.wf:
            notes = "\n".join(n for s in self.wf[w] for n in ed[s]["notes"]) or "(none)"
            thrown = "\n".join(f"{d['id']} ({d['path']}, line {d['line']}, {d['rule']}): {d['why']} -- thrown out: {d['dropped']}\n"
                               f"--- before\n{d['before']}\n--- after\n{d['after']}\n"
                               for s in self.wf[w] for d in ed[s]["dropped"]) or "(none)"
            reviews = "".join(f"# REVIEW {lens}\n{self.answer('w3', f'{w}-{lens}')}\n\n" for lens in lenses)
            put(self.out / "w4/packets" / f"{w}.md",
                f"# TASK\n{task}\n\n# RULES\n{self.rules}\n\n# EDITS\n{self.edit_blocks(ed, w)}\n\n{reviews}"
                f"# NOTES\n{notes}\n\n## Edits a script threw out\n{thrown}\n")
        self.oneshot("w4", len(self.wf))
        for w in self.wf:
            head, _, final = self.answer("w4", w).partition("=== FINAL")
            pool = sorted({f for s in self.wf[w] for f in self.slices[s]})
            good, dropped = self.parse_edits(head, pool, f"F-{w}")
            dump(self.out / "final" / f"{w}-edits.json", {"edits": good, "dropped": dropped})
            put(self.out / "final" / f"{w}-FINAL.md", final.strip() + "\n")
            self.stat.append(f"    workflow {w}: {len(good)} decided edits fit their file, {len(dropped)} do not; "
                             f"report {len(final.strip().splitlines())} lines")

    def summary(self, why):
        put(self.out / "final/SUMMARY.md", f"# The chain: {why}\n\n" + "\n".join(self.stat) + "\n")
        print(f"\n{why}\n" + "\n".join(self.stat))

    def run(self, start):
        stages = STAGES[STAGES.index(start):]
        most, n = self.ceiling(stages)
        if most > self.args.cap_usd + 1e-9 and not self.args.over_cap_ok:
            print("\n".join(self.plan_lines(stages)))
            raise Stop(3, f"over the cap: {n} agents could spend {most:.2f} dollars, over the cap of "
                          f"{self.args.cap_usd:g}. Nothing started. Raise --cap-usd or pass --over-cap-ok.")
        self.snapshot()
        try:
            for st in stages:
                shutil.rmtree(self.out / st, ignore_errors=True)
                getattr(self, st)()
        except Stop as stop:
            self.summary(stop.why)
            raise
        self.summary("the chain ran to its end")
        return 0

    def dry(self):
        self.snapshot()
        for w, sl in self.wf.items():
            for s, files in sl.items():
                print(s, w, len(files), "files", sum(len(self.numbered(f)) for f in files), "chars")
        print("\n".join(self.plan_lines(STAGES)))
        return 0

    def apply(self, target):
        rep = []
        for w in self.wf:
            p = self.out / "final" / f"{w}-edits.json"
            if not p.exists():
                raise Stop(2, f"no decided edits at {p}: run the chain to its end first")
            for e in json.loads(p.read_text(encoding="utf-8"))["edits"]:
                f = target / e["path"]
                if not f.is_file():
                    rep.append(f"NOT APPLIED  {e['id']}  {e['path']}: the file is not in the target")
                    continue
                raw = f.read_bytes()
                crlf = b"\r\n" in raw
                body = raw.decode("utf-8").replace("\r\n", "\n")
                cand, _ = fit(e["before"], body)
                if cand is None:
                    rep.append(f"NOT APPLIED  {e['id']}  {e['path']}: `before` is no longer in the file exactly once")
                    continue
                if e["after"] == "" and cand + "\n" in body:
                    body = body.replace(cand + "\n", "", 1)
                else:
                    body = body.replace(cand, e["after"], 1)
                f.write_bytes((body.replace("\n", "\r\n") if crlf else body).encode("utf-8"))
                rep.append(f"applied      {e['id']}  {e['path']}")
        put(self.out / "final/APPLY.md", f"# Applied to {target}\n\n" + "\n".join(rep) + "\n")
        n = sum(r.startswith("applied") for r in rep)
        print(f"{n} applied, {len(rep) - n} not")
        print("\n".join(r for r in rep if not r.startswith("applied")))
        print(f"report: {self.out / 'final/APPLY.md'}")
        return 0 if n == len(rep) else 1


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    doc = __doc__.split("\nThe config is")[0]
    ap = argparse.ArgumentParser(prog="run_chain.py", description=doc, epilog="\nThe config is" + __doc__.split("\nThe config is")[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, usage=argparse.SUPPRESS)
    ap.add_argument("command", choices=["dry", "run", "apply"])
    ap.add_argument("config", help="the chain's JSON config")
    ap.add_argument("stage", nargs="?", default="w1", choices=STAGES, help="with run: the stage to start from (default w1)")
    ap.add_argument("--cap-usd", type=float, default=5.0, help="the most the planned agents may cost, in dollars (default 5)")
    ap.add_argument("--over-cap-ok", action="store_true", help="start even when the plan is over the cap")
    ap.add_argument("--live-index", help="with --bridge: the live index folder that bridge.py confirms picks in")
    ap.add_argument("--bridge", help="with --live-index: the path to prefetch's bridge.py")
    ap.add_argument("--target", help="with apply: the folder to write the edits into (default: the config's target)")
    ap.add_argument("--launcher", help="the launcher to start agents with (default: run_oneshot.py beside this script; "
                                       "the RUN_CHAIN_LAUNCHER variable works too). For tests.")
    a = ap.parse_args(argv)
    if bool(a.live_index) != bool(a.bridge):
        ap.error("--live-index and --bridge go together")
    if a.bridge and not Path(a.bridge).is_file():
        ap.error(f"no bridge at {a.bridge}")
    if a.live_index and not Path(a.live_index).is_dir():
        ap.error(f"no live index folder at {a.live_index}")
    if a.cap_usd <= 0:
        ap.error("--cap-usd must be above zero")
    try:
        chain = Chain(a.config, a)
        if a.command == "dry":
            return chain.dry()
        if a.command == "run":
            if not chain.launcher.is_file():
                raise Stop(2, f"no launcher at {chain.launcher}")
            return chain.run(a.stage)
        target = Path(a.target).resolve() if a.target else chain.target
        if not target or not target.is_dir():
            raise Stop(2, "apply needs a target folder: --target FOLDER, or \"target\" in the config")
        return chain.apply(target)
    except Stop as stop:
        print(f"run_chain: {stop.why}", file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    sys.exit(main())
