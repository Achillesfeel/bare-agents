# Commands

## Cut slices

Graph slices with Trailmark (ask the user before `uv run` first downloads
trailmark 0.6.x):

```bash
uv run "${CLAUDE_SKILL_DIR}/scripts/build_slice_packet.py" --target-dir "{targetDir}" \
  --symbol 'exact-node-id' --mode neighborhood --depth 1 --budget-tokens 8192 --format json
```

| Question | Mode | Depth |
|---|---|---:|
| Review one unit with its immediate context | `neighborhood` | 1 |
| Who can reach this? | `upstream` | 2-4 |
| What can this trigger? | `downstream` | 2-4 |
| How does A reach B? | `path --peer <id>` | 10-20 |
| Which entrypoint reaches this? | `entrypoint` | 10-20 |

On an ambiguous name, use one of the exact node IDs it returns, never the first
match. Use `--line-range FILE:START-END` for part of a large unit.

Line-range slices, for any language, code paired with its tests, instruction
files, or a whole tree:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/chunk_packets.py" --root "{targetDir}" \
  --slice src/a.py:20-60 --context src/a.py:1-12 --out packets/a.json
python3 "${CLAUDE_SKILL_DIR}/scripts/chunk_packets.py" --root "{targetDir}" \
  --chunk-lines 200 --include '*.py' --out-dir packets/
```

A `name.task` file beside `name.json` adds that slice's brief. Packet and answer
formats: [slice-packet.md](slice-packet.md).

## Run

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/run_worker.py" --task "$(cat task.txt)" \
  --packets-dir packets/ --model sonnet --jobs 8 --effort medium --out results.jsonl
```

- `--model` (haiku, sonnet, opus, fable or a full claude-* ID) and, with
  `--packets-dir`, `--jobs` (1-16) are required; there are no defaults.
- Above 10 packets, `--confirm-count` must equal the packet count.
- `--packet one.json` runs a single packet.
- `--resume` with an existing `--out` skips packets that already have a result.

## Run doers (agents with tools and skills)

Make one throwaway folder per agent, as a git copy so its changes show as a diff.
For skills, put each skill the agent should be able to load in that folder's
`.claude/skills/<name>/`. Write the task as a template, where `{DIR}` is the
folder's path and `{NAME}` its name:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/run_tool_worker.py" --prompt-file task.md \
  --dirs work/*/ --model sonnet --effort medium \
  --tools Bash,Read,Write,Edit,Glob,Grep --skills on \
  --budget-usd 3 --jobs 6 --confirm-count 19 --out live.jsonl
```

- `--model`, `--tools`, `--budget-usd` (per agent) and `--jobs` (1-8) are required.
- Tools are granted by name, so permission checks stay on. A tool you do not name
  is not there.
- Each agent writes `result.json` (its final report is `.result`) and `stderr.txt`
  in its folder. `--out` gets one summary line per agent.
- Read every report, then check the claims yourself: `git -C <folder> diff`,
  re-run its cases, open its outputs. Merge only the fixes that hold.
- Exit codes are the same as for readers. For doers, 10 means at least one agent
  ended in an error. A doer run has no `--resume`: after exit 11, start again
  with only the unfinished folders.
- `--skill <folder>` (repeatable) copies one skill into every working folder and
  switches every other skill off at start-up, so the agent lists only what you
  gave it. `--only-skills a,b` does the same for skills already in the folders
  (with `--skills on`).
- The load limit is 12,000 tokens, or 15,000 with skills on.
  `--max-overhead-tokens` changes it for one run.
- The PreToolUse hooks in the user's `~/.claude/settings.json` are passed to
  every agent with `--settings`. The launcher prints how many it passed.
- Agents get a filtered environment. `--pass-env NAME` (repeatable) lets one
  more variable through.
- `--timeout` is seconds per agent (default 2700). Raise it for long test runs,
  and have the task update its report after every step.

## Exit codes and what to do

| Exit | Meaning | Do |
|---|---|---|
| 0 | Every answer is the contract JSON | Judge them |
| 10 | At least one reply was not the contract JSON | Do not use that one; rerun it or do the unit yourself |
| 11 | Stopped on a usage, rate or model limit ("You've hit your Fable limit"), by the probe or any worker; no new worker starts after it, finished results are kept | Switch model or wait, then `--resume` (doers: rerun only the unfinished folders) |
| 12 | The load check failed: a worker would load more than its limit before its slice or task (3,000 for readers, 12,000 for doers, 15,000 with skills on) | Find what reaches workers before running anything |
| 4 | Bad input: a packet that is not a slice packet, an empty `--packets-dir`, or a prompt file that cannot be read | Fix the input |
| 5 | A precondition failed: `claude` not on PATH, a reader `--out` exists without `--resume`, a doer folder missing, or the count not confirmed | Read the message, fix it, run again |

A citation outside the slice, or input over the packet's estimate, is a warning
on that answer, not a rejection: check it by hand. If a worker returns
`needs_context`, send one fresh worker a packet with only what it asked for; if
that still lacks context, do the unit yourself.

## Trailmark errors

- `symbol_not_found`, `ambiguous_symbol`: find or pick the exact node ID.
- `anchor_exceeds_budget`: use a `--line-range`.
- `path_not_found`: deepen only with a reason; otherwise report the gap.
- `no_source`, `stale_source`, `path_outside_root`: do not send that slice.
- `unsupported_trailmark`, `trailmark_analysis_failed`: ask before installing
  0.6.x; fix the parser error before sending.
