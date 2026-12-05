---
name: bare-agents
description: "Fire bare headless Claude agents, one or many at once, at a few hundred to a few thousand tokens each: one-shots with no tools (plain or checked-JSON answers), or doers with only the tools you name. Use for a fan-out over many files or folders. Starts itself up to 5 dollars a run; above that it needs your typed command."
---

# Bare Agents

## Before you start

This skill starts headless agents that spend the user's own plan usage, and a wave cannot be called back. It does not ask first. Add up the caps of every agent in the run:

- **5 dollars or less**: show the launch card (how many agents, which model, the cap) and start.
- **Above 5 dollars**: start only when the user typed the command for this run (`/bare-agents`).
- **Above 5 dollars, no typed command**: run the light version. Run one or two agents on a sample, then say what the full run would cost.

With nobody to ask (a headless run), go on only when your task names this skill.

## The idea

A bare agent starts with a one-line system prompt, no MCP servers, none of the user's settings except their guard hooks, and only the tools and skills you give it. A normal subagent carries about 43,000 tokens before it reads the task.

**Cost follows turns times context.** Every stop to run a tool reads the whole conversation again. So scripts fetch, cheap no-tools agents read, and a strong model is spent only where judgement is needed.

## The two kinds

| Kind | Launcher | Gets | Loads at start | Hands back |
|---|---|---|---|---|
| One-shot | `scripts/run_oneshot.py` | no tools; your steps and one packet | about 660 tokens | one answer; with `--contract`, one checked JSON object |
| Doer | `scripts/run_tool_worker.py` | named tools, optional skills, many turns, its own folder | 3,900 with three tools; 8,600 with one skill | changed files and a report |

- Everything it needs fits in the prompt: **one-shot**. Build the packet first with prefetch's `folder_packet.py` or `meaning_packet.py`, sized with `--max-bytes`.
- Many answers a script will sort: **one-shot with `--contract`** (status, answer, evidence, proposed edits).
- It must run things itself: **doer**, with the fewest tools that can do it.

## What it is for

| Use it for | Best value | Tell the user |
|---|---|---|
| Finding the code for a report that names no file | A doer with only the prefetch skill builds meaning packets, fires Haiku one-shots, and sends a wider packet to any that answer "not in packet" | Measured once: 11 of 12 placed, none wrong, five turns, about two minutes |
| Summarising or judging folders and documents | Haiku one-shots on folder packets | A summary is a lead, not proof |
| Writing tests or code from a pack of files | One strong one-shot, a script that runs its answer, a second pass with what the script found | The second pass catches the last faults |
| Hunting bugs across projects | Opus or Fable one-shots write a failing test per bug; a script runs them | Keep only what a script reproduced |
| Fixing known bugs at volume | Haiku doers with `Bash,Read,Write`, a code packet and a project copy each | A hidden test and the project's check judge each fix |
| Live-testing skills or "it works" claims | Sonnet doers with the skill under test | Doers run the thing; a read-only review does not |
| Sorting a huge pile of notes | Haiku one-shots read it in packs; a script confirms every pick; Sonnet judges the confirmed; Opus builds the script that acts | Measured once: 28 MB read for about 18 dollars, 57 picks confirmed in 0.6 s |
| A chain of one-shots across models | `scripts/run_chain.py`: cheap tiers first, a script check between tiers, a decider at the top ([references/chains.md](references/chains.md)) | Measured once: 54 agents in under 7 minutes for 4.92 dollars |

Effort: medium or high for judgement. For a Haiku one-shot that only extracts or lists, use low: 30% faster and 60% cheaper, with 97% of quotes on the named line against 98% at medium.

## How much one agent can read

Size a packet in tokens. Keep it under about 800,000.

- Numbered source code runs at about 2.4 bytes a token: 2.0 MB is safe.
- Notes, tables and logs run at about 1.7: 1.2 MB is safe.
- `run_oneshot.py` warns above 1.3 MB and refuses to send a packet above 2.4 MB.

An agent holding a big packet should answer in one turn with no tools: any tool call re-reads it all.

## Checking a finding

A summary is not evidence. With the prefetch holder live, a shell checks one finding in about a tenth of a second:

```bash
python3 "<prefetch skill>/scripts/bridge.py" "<index>" confirm "<path>" <line> "<quoted words>"
```

Have one-shots hand back `PICK | path | line | exact words | why`, and let a script confirm every pick before a dearer model sees it. Given a live index, `run_chain.py` confirms every pick this way.

A doer with many things to check, granted `Write,Bash`, writes them into one JSON list and asks them all in one run:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/bridge_batch.py" --bridge "<prefetch skill>/scripts/bridge.py" "<index>" asks.json
```

That is one turn, not one a check. Measured once, in a chain of doers: batching cut a judge's turns from 97 to 33 and the whole run from 502 s to 281 s, though that judge cost more (0.61 dollars against 0.47). The request forms are in its `--help`.

## How many at once

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/calibrate.py"                 # the reading and three settings, as JSON
python3 "${CLAUDE_SKILL_DIR}/scripts/calibrate.py" --volume middle # one number for --jobs (--kind no-tools for one-shots)
```

It gives three settings: **low**, **middle** and **upper**. Start a new plan at low: the script cannot see the plan's usage limit. Otherwise take the setting from `calibrate.py`. Tell the user your pick and carry on. One launch runs at most 16 at once (`--jobs` 1-16), and `--volume` never prints more. On a laptop with 16 logical processors: doers 5, 10 and 16; one-shots 6, 16 and 20 (20 split over two launches). Widen or narrow a running doer wave with `--control`.

## Rules for every wave

- **The load check.** Each launcher first starts one probe agent as the real ones start, and starts nothing (exit 12) if it loads more than 3,000 tokens (one-shots), 12,000 (doers) or 15,000 (doers with skills).
- **Fan out with these launchers, not the Agent tool**, whose subagents carry the full context. If a bare launch is blocked, stop and ask.
- **Tools are granted by name**, so permission checks stay on. Never pass `--dangerously-skip-permissions`.
- **The user's guard hooks go with every doer.** The launcher prints how many.
- **Agents spend the user's plan**, on the login `CLAUDE_CONFIG_DIR` names. Say how many, which model and the cap before starting. After a usage limit (exit 11), rerun only the unfinished ones.
- **A lane for a large run.** The chat that conducts it may open a lane first with prefetch's `lane.py`, and close it after the second run has confirmed. The agents inside do not use it.

Fill in this launch card and show it with the plan:

`login · model · effort · kind and tools · own folder · writes only in · may start agents · stops when · cap`

## Run it

Every flag, output and exit code: [references/commands.md](references/commands.md).

1. **Pack.** Run the prefetch skill first, always: count the folder with `count.py`, then build each agent's packet with the packet script that fits. Cut the work into units that make sense alone: a packet per one-shot, a throwaway project copy per doer. Compute any lookup many agents need once, by script.
2. **Write the prompt.** A bare agent cannot ask. Say what the material is, the steps, what a change must keep, and exactly what to hand back.
   For a doer, also name the files it must not touch, and when it must stop and report `BLOCKED` instead of guessing: a file it needs is missing, the task clashes with what it must not touch, or it cannot check success. Ask for the report in this shape: status (done, partial or `BLOCKED`), files changed, each check it ran with its last line of output, each decision it took and why, and what is left. Then you check its claims instead of trusting them.
3. **Fire** with the launcher for the kind, the model, `--jobs` from calibration and a budget per agent.
4. **Check every answer by script** where one can judge: apply it in a copy and run the test. Take a doer's `.claude` folder out of its copy before the project's own check.

For doers, add where they apply: write the report as you go; give every long command a time limit; on Windows use forward slashes; run only the tests that cover your change.

A detached orchestrator is one doer with `--tools Bash,Read,Write --skill <prefetch skill folder>`: it builds packets, fires `run_oneshot.py` branches, sends a wider packet to any that answer "not in packet", and hands back a table. Name in its brief the one launcher it may call.

## When an agent does not come back

- A timed-out agent reports 0 dollars. Its real cost is unknown, not zero.
- Read its transcript under the login's `projects/` folder before rerunning: the last tool call with no result is what it waited on.
- Several agents silent at once with no command open points at a usage or rate limit.

## References

- [references/commands.md](references/commands.md): every flag, output and exit code, with examples.
- [references/skilled-agents.md](references/skilled-agents.md): giving a doer skills, the tools each doer needs, sixteen ready-made agents.
- [references/wide-waves.md](references/wide-waves.md): running the upper setting, and merging what many doers hand back.
- [references/chains.md](references/chains.md): `run_chain.py`, a chain of one-shots across models with a script check between tiers and a decider at the top.
