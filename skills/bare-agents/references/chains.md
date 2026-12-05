# Chains: four tiers of bare agents, checked by script

A chain is a review run in four tiers of one-shot agents.
Cheap readers find faults; stronger writers turn them into exact edits;
reviewers judge the edits; one decider for each workflow settles them.
Between tiers, a script checks the work, so no tier trusts the last one's word.
The script is `scripts/run_chain.py`. Every agent goes through `scripts/run_oneshot.py`:
no tools, no skills, one packet in, one answer out.

## When to use a chain

- Many files to check against a written set of rules, where each fault needs an exact edit.
- The work splits into a few workflows, each a set of files that belong together.
- You want the edits in a folder you choose, with a report, not made while agents run.

Not for: work that needs tools, tests run, or a search beyond the files given.
Use a doer for that (SKILL.md). Not for one or two files: one agent is enough.

## The tiers

| Stage | Tier | How many | What it hands back | The script's check |
|---|---|---|---|---|
| w1 | readers | lenses x slices | PICK lines: path, line, words copied from it, rule, why | the words must be on that line (see the pick checks) |
| w2 | writers | one for each slice | VERDICT lines, EDIT blocks, NOTE lines | an edit's `before` must be in its file exactly once |
| w3 | reviewers | lenses x workflows | REVIEW lines: accept, amend or reject | counted only |
| w4 | deciders | one for each workflow | EDIT blocks, then a report after `=== FINAL` | the same check as w2 |

A reader's first lens is the rules; the second is "the files must agree".
A reviewer's first lens is the rules; the second is the next reader of the edited file.
Edits go only into files with an `editable` suffix (`.md` unless the config says otherwise).
Anything else comes back as a NOTE for the owner.

## The config

One JSON file. Paths in it are relative to the config file's folder.

```json
{"source_root": "plugins",
 "workflows": [{"name": "A", "files": ["a/SKILL.md", "a/references"]},
               {"name": "B", "slices": [["b/SKILL.md"], ["b/references/*.md"]]}],
 "rules_file": "RULES.md",
 "tiers": {"readers":   {"model": "haiku",  "lenses": 2, "jobs": 6, "budget_usd": 0.25},
           "writers":   {"model": "sonnet", "jobs": 5, "budget_usd": 0.8},
           "reviewers": {"model": "opus",   "lenses": 2, "jobs": 3, "budget_usd": 2.5},
           "deciders":  {"model": "fable",  "jobs": 3, "budget_usd": 6}},
 "output": "chain-out",
 "target": "worktree"}
```

- `workflows`: each has a `name` (letters, digits, `_`) and either `files` (one slice)
  or `slices` (a list of file lists, one reader packet for each).
  An entry is a file, a folder (every file under it) or a glob.
- `tiers`: for each, the model, `jobs` (how many at once) and `budget_usd` (the most one agent may spend).
  Readers and reviewers also take `lenses`, 1 or 2.
- `effort`: `low` unless set, for the whole chain or for one tier.
- `output`: where packets, answers and results go. The source files are copied to `output/src` first,
  so every tier reads the same text.
- `target` (optional): the folder `apply` writes into. `--target` overrides it.
- `editable` (optional): the file endings that may be edited. Default `[".md"]`.

The rules file is put in every packet whole. Write it as numbered rules with the fixes allowed.

## The commands

```
python run_chain.py dry   chain.json                  the slices, the agents, the most it can cost; starts nothing
python run_chain.py run   chain.json                  every stage, w1 to w4
python run_chain.py run   chain.json w3               from w3 on, reusing w1 and w2's results
python run_chain.py apply chain.json --target FOLDER  write the deciders' edits, and final/APPLY.md
```

Results, under the output folder:
`w1/picks.json`, `w2/edits.json` (kept, thrown out with the reason, notes),
`final/SUMMARY.md` (one line a stage: agents, answered, cost, seconds),
`final/<workflow>-edits.json`, `final/<workflow>-FINAL.md` (the decider's report), `final/APPLY.md`.
Each stage also keeps its packets, answers and `launch.log`.

Exit codes: 0 done; 1 `apply` left one or more edits out; 2 bad usage or config;
3 over the cap, nothing started; 4 a stage's launcher failed; 5 the live index is not live.

## The cap

Before anything starts, the script adds up every tier's agents times its budget.
Over `--cap-usd` (default 5 dollars) it starts nothing and exits 3.
Raise `--cap-usd`, or pass `--over-cap-ok`, to go on.
Only the stages that will run are counted: `run chain.json w3` counts w3 and w4.

The cap counts budgets, not spend. Agents mostly spend far less than their budget.
In the run below the budgets came to 52.50 dollars and the spend to 4.92 dollars.
Set each budget as the most you would accept one agent spending, then set the cap to match.

## The two pick checks

A reader hands back a line number and at least six words copied from that line.
A pick is kept only when those words are found there. Picks that are not are thrown out and counted.

- **The script's own check** (the default): the words, with spaces and case ignored,
  must be on that line or within three lines of it, or in exactly one place in the file.
  It reads the copy in `output/src`.
- **The bridge check**: with `--live-index FOLDER --bridge PATH`, each pick goes to prefetch's
  `bridge.py FOLDER confirm PATH LINE "words"`, which answers from the live directory.
  The script loads the bridge once and asks for every pick from its own process.
  A bridge it cannot load safely runs as one process a pick, as before; the answers are the same.
  Measured once, on a test holder: 60 picks in 0.26 s, against 7.5 s with one process a pick.
  The live directory must hold the source root's files at the same relative paths.
  If the live index is not live, the chain stops with exit 5.
  Use it when prefetch already holds the folder open: the same check every other agent uses.

## A worked example

On 5 December 2026 a chain reviewed skill pages in three workflows, five slices each, against nine rules.

| Tier | Agents | Cost | Time |
|---|---|---|---|
| Haiku readers | 30 | 0.19 dollars | 129 s |
| Sonnet writers | 15 | 1.57 dollars | 80 s |
| Opus reviewers | 6 | 1.21 dollars | 76 s |
| Fable deciders | 3 | 1.95 dollars | 90 s |
| In all | 54 | 4.92 dollars | about 6 minutes |

- 78 picks came back, and all 78 were confirmed on their line.
- The deciders kept 60 edits, each found exactly once in its file.
- When they were applied, 52 fitted the files; for 8, the `before` text was no longer there exactly once.
  This was measured once.
- Every one of the 54 agents answered.

What it shows: the cheap tier is where the breadth goes, and it costs least.
The script checks between tiers are what make a cheap reader safe to use.
