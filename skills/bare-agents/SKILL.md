---
name: bare-agents
description: "Fires bare headless Claude agents on the user's own plan, one or many at once, each starting at a few hundred to a few thousand tokens instead of about 43,000. Three kinds: one-shot agents with no tools that answer from a packet in plain text, readers with no tools that return checked JSON about a slice of code, and doers with only the tools and skills you name that run tests and fix things in their own folders. Use when the user asks for many agents or workers at once, headless or bare Claude workers, an agent with no tools or only a prompt, a cheap model run over every file, function or folder, or a fan-out to scan or review a codebase, hunt and fix bugs, summarise folders, check docs against code or live-test skills. Not for one plan run task by task with in-session subagents (subagent-driven-development). Asks before it starts unless you named it."
---

# Bare Agents

## Before you start

If the user typed `/bare-agents` or asked for bare agents by name, go straight on.

If you chose this skill yourself, ask first with AskUserQuestion, because it starts headless agents that spend the user's own plan usage, and a wave cannot be called back once it starts. Put the numbers in the question:

- **Run it**: start N agents on MODEL, J at a time. Cap: up to $X each and $Y in all.
- **Run the light version**: one or two agents on a sample first, then ask again before the rest.
- **Not now**: carry on without it.

With nobody to ask (a headless run), go on only when the task you were given names this skill.

## The idea

A bare agent starts with a one-line system prompt, no MCP servers, none of the user's settings except their guard hooks, and only the tools and skills you give it. A normal subagent carries about 43,000 tokens before it reads a word of the task.

**What an agent costs follows its turns times its context.** Every stop to run a tool reads the whole conversation again. So hand an agent what it needs before it starts, and pick the lightest kind that can do the job.

## The three kinds

| Kind | Launcher | Gets | Loads at start | Hands back |
|---|---|---|---|---|
| One-shot | `scripts/run_oneshot.py` | no tools; your steps and one packet | about 660 | plain text, in the form your steps ask for |
| Reader | `scripts/run_worker.py` | no tools; a task and one slice of code | about 1,550 | one JSON object, citations checked against the slice |
| Doer | `scripts/run_tool_worker.py` | named tools, optional skills, many turns, its own folder | 3,900 with three tools; 6,100 with six; 8,600 with one skill | changed files and a report |

- Everything it needs fits in the prompt: **one-shot**. Build the packet with a script first (the prefetch plugin does this).
- Many small code slices, answers a script will sort: **reader**. It always answers as JSON, whatever the task says.
- It must explore, run and react itself: **doer**, with the fewest tools that can do it.

## What it is for

| Use it for | Best value | Warn the user |
|---|---|---|
| Summarising or judging folders and documents | Haiku one-shots on fetched packets: about $0.14 a folder, under a minute | A summary of a packet is not proof. Do not delete on it |
| Writing tests or code from a pack of files | One strong one-shot, a script to run its answer, then a second pass with what the script found: 71 of 71 planted faults for $6.32, against 70 for $7.01 with tools and skills | Without the script and the second pass it caught 63. Long answers need `--max-output-tokens` raised |
| Bug hunt over whole projects | Opus one-shots in three passes (hunt, prove with a failing test, fix as exact edits), a script judging each: 84 suspected, 75 proven, 65 fixes kept, $39 for seven projects | Run the project's check after every fix. Where it was run once at the end, a breaking fix had to be found by bisecting |
| One small fix each, at volume | Haiku doers with `Bash,Read,Write` and a small code packet, each in its own copy of the project. 55 real bugs, each planned, proven with a failing test, fixed and reported: 53 passed a hidden test and the project's full check, about 70 seconds each | Run only the tests that cover the change; a script runs the whole suite. Remove the launcher's `.claude` folder before a project's own check: it failed one project's file audit. The cost the launcher reports for Haiku looked too low; check it against the plan's usage |
| Live-testing skills or "it works" claims | Sonnet doers with the skill under test, one folder each: about $0.40 and 20 turns each | A read-only review judged 19 skills "works" and missed every fault the doers then found. Use doers when the claim is "it works" |
| One big job end to end | One Fable or Opus doer with a long brief, `--max-turns` and `--timeout` set to fit | The default 100 turns once stopped a job a third of the way through ($9.84). Have it write its report as it goes |
| Staged review across models | Haiku reads, Sonnet proposes edits, Opus accepts or rejects, each tier checked before the next: $4.46 for 19 skills | Haiku over-reports. Check a tier before feeding the next |

Effort: medium or high. The higher levels brought little that could be noticed.

## Rules for every wave

- **The load check.** Each launcher starts one probe agent as the real ones start, and starts nothing (exit 12) if it loads too much: 3,000 tokens for one-shots and readers, 12,000 for doers, 15,000 with skills. Do not work around it.
- **Never fan out with the Agent tool.** Each of its subagents carries the full context. If a bare launch is blocked, stop and ask; do not fall back to subagents.
- **Never pass `--dangerously-skip-permissions`.** Tools are granted by name, so permission checks stay on.
- **The user's guard hooks go with every doer.** The launcher prints how many it passed.
- **Agents spend the user's plan.** Say how many, which model and the cap before starting. Run three or four at a time unless the wave is slim ([references/wide-waves.md](references/wide-waves.md)). After a usage limit (exit 11), rerun only the unfinished ones.
- **Agents run on the command-line login**, the one `CLAUDE_CONFIG_DIR` names where you start the launcher. Quote that login's usage, not the desktop app's.

## Launch card

Fill in this line and show it with the plan, then wait for a yes:

`login · model · effort · kind and tools · own folder · writes only in · may start agents · stops when · cap`

Ask once for a field you cannot fill, naming the best choice.

## Run it

Commands and every flag: [references/commands.md](references/commands.md).

1. **Slice and fetch.** Cut the work into units that each make sense alone: a packet per one-shot, a slice per reader, a throwaway copy of the project per doer. Fetch what each needs before anything starts. When many agents need the same heavy lookup, compute it once by script and hand each the result.
2. **Write the prompt.** A bare agent cannot ask questions. Give it what the material is, the steps in order, what a change must keep, and exactly what to hand back.
3. **Fire** with the launcher for the kind, the model, `--jobs` and a budget per agent.
4. **Check every answer.** Where a script can judge, let it: apply the answer in a copy and run the test or the project's check. Re-read cited lines. Change code only if the user asked.

For doers, add these lines to the prompt where they apply:

- Write the report as you go, so a cut-off still leaves usable work.
- Give every long command a time limit, and never run one that waits for input.
- On Windows, write paths with forward slashes. The Bash tool there halves doubled backslashes, so text that needs them goes in a file.

## When an agent does not come back

- **A timed-out agent reports $0.** Its real cost is unknown, not zero.
- **Read its transcript before rerunning it**, under the login's `projects/` folder. The last tool call with no result is what it was waiting on. The same brief will usually stall the same way.
- **Look for what it left running.** The doer launcher stops an agent's whole process tree, but a launcher older than 1.2.0 does not. Match leftovers to the agent by parent process, and follow the whole chain: a child script can outlive the shells you found.
- **Several agents silent at once** with no command open points at a usage or rate limit, not the brief.

## References

- [references/commands.md](references/commands.md): every launcher's flags and examples.
- [references/skilled-agents.md](references/skilled-agents.md): giving a doer one or two skills, the tools each kind of doer needs, sixteen ready-made agents. Read it before giving a doer a skill.
- [references/wide-waves.md](references/wide-waves.md): fifteen or more slim doers at once, and merging what they hand back. Read it before running more than four at a time.
