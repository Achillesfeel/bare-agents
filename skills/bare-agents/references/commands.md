# Commands

## Build packets

Packets come from the prefetch plugin, sized in bytes (an agent with no tools
reads about 1.7 bytes a token of notes and 2.4 of code):

```bash
# one packet per folder: a file list and the start of each file
python3 "<prefetch>/scripts/folder_packet.py" src/ tests/ --out-dir packets/ --max-bytes 300000
# one packet per plain-language report: the code each report is about
python3 "<prefetch>/scripts/meaning_packet.py" --root "{targetDir}" --reports-dir reports/ \
  --out-dir packets/ --max-bytes 24000
```

## How many at once

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/calibrate.py"                  # the reading and three settings, as JSON
python3 "${CLAUDE_SKILL_DIR}/scripts/calibrate.py" --volume middle  # just the number, for --jobs
```

- It reads the logical processors, free memory and power state, and times a six-second probe: one busy core, then
  every core at once.
- It prints `agents_at_once` with `low`, `middle` and `upper`, and `notes` saying why any were lowered: battery
  saver halves them, a processor that loses most of its speed with every core busy lowers them by 40%, and free
  memory caps them at about 300 MB an agent.
- One launch runs at most 16 at once, so `--volume` never prints more than 16. Where the full reading's upper
  setting is above that, split the folders over two launches.
- The plan's usage limit is not measured: start at low on a new plan, and widen a doer wave with `--control` while it runs (one-shots have no `--control`).
- `--no-probe` skips the timing.
- `--kind no-tools` with `--volume` prints the setting for one-shots, which can run wider than doers.

### Time limits

Set `--timeout` from how long good runs of that kind really take. From 8,960 recorded runs, in seconds:

| Kind and model | Half finish within | 95 in 100 within | 99 in 100 within | A sensible limit |
|---|---|---|---|---|
| One-shot, any model | 4 to 20 | 18 to 45 | 46 to 65 | 900 (the default) |
| Haiku doer | 69 | 182 | 1,061 | 1,200 |
| Sonnet doer, medium | 222 | 1,650 | 2,229 | 2,700 (the default) |
| Sonnet doer, high | 104 | 684 | 4,253 | 4,500 |
| Opus doer, high | 234 | 2,099 | 3,274 | 3,600 |
| Opus doer, extra high | 1,211 | 3,464 | 5,799 | 6,000 |

A limit far above these only lengthens the wait when an agent hangs: 42 recorded runs sat until a limit of 1,200 to 2,400 seconds ended them.

## Run an orchestrator

One doer with only the prefetch skill, told which launcher it may call:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/run_tool_worker.py" --prompt-file orchestrator.md --dirs job/ \
  --model sonnet --effort medium --tools Bash,Read,Write --skill "<prefetch skill folder>" \
  --budget-usd 3 --max-turns 40 --timeout 1800 --jobs 1 --out orchestrator.jsonl
```

`orchestrator.md` starts with `/prefetch` and gives the steps: build the packets with one prefetch script, fire one
no-tools branch per packet with `run_oneshot.py` (give it the full command and a time limit), send a wider packet to
each branch that answered "not in packet", and write the results as a table. Tell it to do each step with one
script, and that it starts nothing but that launcher.

## Run one-shot agents (no tools, one answer back)

Write the steps in one file and build one packet per agent: a text file that already
holds everything the agent must read. The prefetch plugin's `folder_packet.py` and
`packet.py` build packets; any script that writes a text file will do.

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/run_oneshot.py" --prompt-file steps.md \
  --packets-dir packets/ --glob "*.md" --model haiku --effort medium --jobs 3 --budget-usd 0.5
python3 "${CLAUDE_SKILL_DIR}/scripts/run_oneshot.py" --prompt-file steps.md \
  --packet pack.md --model fable --effort high --budget-usd 15 --max-output-tokens 64000
```

- `--prompt-file`, `--model` and `--budget-usd` (per agent) are required. With more than
  one packet, so is `--jobs` (1-16). Above 10 packets, `--confirm-count` must equal the
  packet count.
- Each agent gets the steps, a blank line, then its packet, and answers once.
- Each packet gives `<packet name>.answer.md` in `--out-dir` (default: an `answers` folder
  beside the packets), and one row in `results.jsonl` there: tokens in and out, cost,
  seconds, stop reason and any error.
- The answer file holds the whole answer. An answer that runs past the output limit is
  continued in a second piece, and the launcher joins the pieces.
- `--max-output-tokens` (default 32,000) is the longest answer. Raise it for a long file.
- `--contract`: the agent must answer with one JSON object holding `status`
  (`complete`, `needs_context` or `cannot_answer`), `answer`, `evidence`,
  `proposed_edits`, `missing_context` and `uncertainties`. The shape is added to the
  prompt and checked; an answer that is not that object fails (its row gets
  `"contract": {"ok", "errors", "warnings"}`). A cited file the packet does not
  name is only a warning. On `needs_context`, send one fresh agent a packet with only
  what it asked for.
- The load limit is 3,000 tokens before the packet.
- `--timeout` is seconds per agent (default 900). A one-shot starts no other process, so
  a timeout leaves nothing running.
- To judge the answers, run your own script over the answer files, then build the second
  pass's packets from what it found and run the launcher again.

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

- `--model`, `--tools`, `--budget-usd` (per agent) and `--jobs` (1-16) are required. Above three
  or four, only for a wide wave of slim agents (see [Wide waves](#wide-waves)).
- Tools are granted by name, so permission checks stay on. A tool you do not name
  is not there.
- Each agent writes `result.json` (its final report is `.result`) and `stderr.txt`
  in its folder. `--out` gets one summary line per agent.
- Read every report, then check the claims yourself: `git -C <folder> diff`,
  re-run its cases, open its outputs. Merge only the fixes that hold.
- After exit 11, start again with only the unfinished folders: there is no `--resume`.
- `--skill <folder>` (repeatable) copies one skill into every working folder and
  switches every other skill off at start-up, so the agent lists only what you
  gave it. The agent is told that the task names those skills, so they run
  without their ask-first question.
- `--pulse-seconds` (default 120, at most 3600, 0 for off): how often the launcher prints which
  agents are running and for how long, how many finished and the cost so far.
- The load limit is 12,000 tokens, or 15,000 with skills on.
- The PreToolUse hooks in the user's `~/.claude/settings.json` are passed to
  every agent with `--settings`. The launcher prints how many it passed.
- Agents get a filtered environment. `--pass-env NAME` (repeatable) lets one
  more variable through. The session's own variables (its ID, messaging token
  and socket, process ID) never go through. Windows' machine variables
  (`SystemDrive`, `ProgramData`, `ProgramFiles`, `windir` and the like; no
  secrets) do, so a tool that expands them writes to the real folder.
- `--max-turns` is turns per agent (default 100) and `--timeout` seconds per agent
  (default 2700). Raise both for a long task, and have the task update its report
  after every step.
- When `--timeout` passes, the agent's whole process tree is stopped, not only the
  agent: the scripts and shells it started too. The same happens to every running
  agent when the launcher is interrupted or exits, and to anything an agent leaves
  running when it ends. On Windows each agent is in its own job object, so this holds
  even if the launcher is killed hard.

## Wide waves

One launch can run a whole wave of slim agents (see [wide-waves.md](wide-waves.md)
for when). The load check then runs once for the wave.

- `--key-file NAME`: a folder's key is the first line of `<folder>/NAME`, for example
  the project the agent works on. A folder without that file is its own key. Each
  `--out` row gets `"key"`.
- `--per-key N` (needs `--key-file`; without it, exit 4): at most N agents of one key
  at once. When a slot frees, the first waiting folder whose key is under its cap
  starts; otherwise folder order is kept.
- `--control FILE`: a JSON file the launcher reads about once a second while the
  wave runs. Keys, all optional: `jobs` (1-16), `per_key` (1 or more; needs
  `--key-file`), `stagger` (seconds between two starts, 0 to 3600), `pause` (`true`: start no new agent, running
  ones finish; `false`: carry on). A change applies to the next start and never
  stops a running agent. A missing file, bad JSON or a bad value changes nothing and
  is warned about once; the last good values stay. Each change prints one line:
  `run_tool_worker: control: jobs 8 -> 12`. `--out` keeps one line per agent.

**Example: 40 folders over 6 projects.** Each folder holds `PROJECT.txt`, whose first
line is its project's name, and one block of work. Sonnet, `Bash,Read,Write`, up to
0.60 dollars each (24 dollars in all), 8 at a time to start, at most 3 per project, 2 seconds
between starts (set in `wave.json`):

```bash
echo '{"jobs": 8, "stagger": 2}' > wave.json
python3 "${CLAUDE_SKILL_DIR}/scripts/run_tool_worker.py" --prompt-file block.md \
  --dirs blocks/*/ --model sonnet --effort medium --tools Bash,Read,Write \
  --budget-usd 0.6 --max-turns 60 --timeout 1200 --jobs 8 \
  --key-file PROJECT.txt --per-key 3 --control wave.json \
  --confirm-count 40 --pulse-seconds 60 --out wave.jsonl
```

While it runs, edit `wave.json` and save it; the launcher picks it up within a second
or so:

- `{"jobs": 12}` widens the wave (`control: jobs 8 -> 12`). Judge the width by
  completions a minute (count the lines in `wave.jsonl`) and a timed probe, not by CPU%.
- `{"jobs": 12, "per_key": 2}` eases one crowded project's temp files.
- `{"jobs": 12, "pause": true}` starts no one new, for example while you check the
  first patches; `"pause": false` carries on.

Each line in `wave.jsonl` is one agent, with its `"key"`. Rerun only the folders whose
row is not `"ok": true`.

## Exit codes and what to do

| Exit | Meaning | Do |
|---|---|---|
| 0 | Every agent finished (one-shots: answered; with `--contract`, in the shape) | Judge the answers |
| 10 | At least one agent failed: an error, a timeout, no answer, or a `--contract` answer not in the shape | Rerun that one or do the unit yourself |
| 11 | Stopped on a usage, rate or model limit ("You've hit your Fable limit"), by the probe or any agent; no new agent starts after it, finished results are kept | Switch model or wait, then rerun only the unfinished ones |
| 12 | The load check failed: an agent would load more than its limit before its task (3,000 for one-shots, 12,000 for doers, 15,000 with skills on), or the probe failed for another reason, such as an expired login | Read the probe's error. A login: stop and ask the user. A load: find what reaches agents before running anything |
| 4 | Doers: a prompt file that cannot be read, or `--per-key` without `--key-file` | Fix the input |
| 5 | `claude` not on PATH (one-shots and doers). Doers also: a folder missing, the count not confirmed, or, with `--skill`, a skill list that cannot be read or lacks a named skill | Read the message, fix it, run again |
| 2 | A usage error: a missing or bad option, a missing packet, or (one-shots) an unconfirmed count or a prompt file that cannot be read | Read the message |
| 143 or 129 | Doers on Linux or macOS: the launcher got a `kill` or a hang-up, and stopped every worker | Rerun only the unfinished folders |

`run_chain.py` has its own codes: see [chains.md](chains.md). `calibrate.py` exits 0, or 2 for a bad option.
`bridge_batch.py` exits 0 when every request has its answer, 2 for bad usage or a file that is not JSON,
and 3 when the live index is not live.
