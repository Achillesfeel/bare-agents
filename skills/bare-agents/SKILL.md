---
name: bare-agents
description: "Fire bare headless Claude agents, one or many at once, at a few hundred to a few thousand tokens each: one-shots with no tools, readers that return checked JSON, or doers with only the tools you name. Use for a fan-out over many files or folders. Asks first, with the cost, unless you named it."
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

**What an agent costs follows its turns times its context.** Every stop to run a tool reads the whole conversation again. So scripts do the fetching, cheap agents with no tools do the reading, and a strong model is spent only where judgement is needed.

## The three kinds

| Kind | Launcher | Gets | Loads at start | Hands back |
|---|---|---|---|---|
| One-shot | `scripts/run_oneshot.py` | no tools; your steps and one packet | about 660 | plain text, in the form your steps ask for |
| Reader | `scripts/run_worker.py` | no tools; a task and one slice of code | about 1,550 | one JSON object, citations checked against the slice |
| Doer | `scripts/run_tool_worker.py` | named tools, optional skills, many turns, its own folder | 3,900 with three tools; 8,600 with one skill | changed files and a report |

- Everything it needs fits in the prompt: **one-shot**. Build the packet with a script first (the prefetch plugin does this).
- Many small code slices, answers a script will sort: **reader**.
- It must run things itself: **doer**, with the fewest tools that can do it.

## What it is for

| Use it for | Best value | Tell the user |
|---|---|---|
| Finding the code for a report that names no file | An orchestrator with only the prefetch skill: it builds meaning packets, fires Haiku one-shots, and sends a wider packet to any that answer "not in packet" | Measured once: 11 of 12 placed, none wrong, five orchestrator turns, about two minutes |
| Summarising or judging folders and documents | Haiku one-shots on folder packets, one each | A summary of a packet is a lead, not proof |
| Writing tests or code from a pack of files | One strong one-shot, a script that runs its answer, a second pass with what the script found | The second pass is where the last faults are caught |
| Hunting bugs across whole projects | Opus or Fable one-shots hunt and write a failing test for each bug; a script runs the tests | The strong model is for the finding. Keep only what a script reproduced |
| Fixing known bugs at volume | Haiku doers with `Bash,Read,Write`, a code packet, and a copy of the project each | A script judges each fix with a test the agent never saw and the project's full check |
| Live-testing skills or "it works" claims | Sonnet doers with the skill under test, one folder each | Doers run the thing; a read-only review does not |
| One big job end to end | One Fable or Opus doer with a long brief, `--max-turns` and `--timeout` set to fit | Have it write its report as it goes |
| Sorting a huge pile of notes or output into what to keep | A chain: Haiku one-shots read it all in packs; a script confirms every pick against the real lines; Sonnet judges the confirmed picks; Opus builds the script that acts on the list; a last script checks the result | Measured once: 28 MB read by Haiku for about $18, 57 picks confirmed by script in 0.6 seconds, the Opus builder done in 7 turns for $0.18 |
| Staged review across models | Haiku reads, Sonnet proposes edits, Opus accepts or rejects | Check each tier before feeding the next |

Effort: medium or high for work that needs judgement. For a Haiku one-shot that only extracts or lists, use low: on the same eight packs it took 30% less time and cost 60% less, and 97% of its quotes were on the line it named, against 98% at medium.

Most of what a no-tools agent writes is thinking: 69% of a Haiku reader's output at medium effort, 48% of a Sonnet reader's. Time follows output, so effort is the dial for speed. Setting a thinking limit in the environment changed nothing.

## How much one agent can read

Size a pack in tokens, not megabytes. Every current model takes 1,000,000 tokens and can write 128,000, so keep a pack under about 800,000 tokens.

- Numbered source code runs at about 2.4 bytes a token: 2.0 MB is safe.
- Run notes, tables and logs run at about 1.7: 1.2 MB is safe. Packs of 2 MB of notes were refused as too long.
- Haiku found 99 of 100 planted markers across packs of 0.5 to 2.3 MB, at about a dollar a million tokens read.

An agent holding a big pack should answer in one turn with no tools: any tool call re-reads the whole pack.

## Checking a finding exactly

A summary is not evidence. When the prefetch plugin's holder is live on a directory, an agent with a shell can check one finding in one call:

```bash
python3 "<prefetch skill>/scripts/bridge.py" "<index>" confirm "<path>" <line> "<quoted words>"
```

It prints CONFIRMED or NOT CONFIRMED and the real lines, in about a tenth of a second.

- Have readers hand back `PICK | path | line | exact words | why`, and let a script run `confirm` on every pick before a dearer model sees any of them.
- Give the agent that must check things a shell. Agents limited to reading and writing files had to ask through request files, which cost two tool calls a question: one judge made 192 tool calls that way, while a builder with a shell needed 12.

## How many at once

That depends on the user's machine and plan, so measure it:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/calibrate.py"
```

It reads the processors, free memory and power state, runs a six-second probe, and prints three settings for `--jobs`: **low**, **middle** and **upper**. Offer the user the three and use what they pick. `calibrate.py --volume middle` prints just the number.

- Start a new plan at low: the script cannot see the plan's usage limit.
- Widen or narrow a running wave with `--control` instead of restarting it.
- It gives two sets, because doers compete for the processor and no-tools agents only wait on the model. `--kind no-tools` picks the second.
- As one example, on a laptop with 16 logical processors: doers 5, 10 and 16; one-shots and readers 6, 16 and 20.
- Do not go above 20 side by side. In 8,960 recorded runs, one start in forty got no answer above 20, and none did at 20 or fewer. A doer's shell call took 10 seconds with one or two running, 22 with eleven to twenty, and 48 above twenty.

## A detached orchestrator

One doer that holds only the prefetch skill can run a whole fan-out on its own. It does not read the project. It runs one script per step and manages the branches.

1. **Fetch.** It builds one packet per unit of work with a prefetch script.
2. **Fire.** It starts one no-tools branch per packet with `run_oneshot.py`.
3. **Second pass.** For each branch that says the answer is not in its packet, it sends a wider packet.
4. **Hand back** a table of results and a note of what each step took.

Launch it with `--tools Bash,Read,Write --skill <prefetch skill folder>`, and say in its brief which launcher it may call and that it starts nothing else. Ask its branches to end with one exact answer line, or the words "not in packet": that line is what lets a script, not a model, sort the answers.

## Rules for every wave

- **The load check.** Each launcher starts one probe agent as the real ones start, and starts nothing (exit 12) if it loads too much: 3,000 tokens for one-shots and readers, 12,000 for doers, 15,000 with skills.
- **Fan out with these launchers, not the Agent tool**, whose subagents each carry the full context. If a bare launch is blocked, stop and ask.
- **Tools are granted by name**, so permission checks stay on. Do not pass `--dangerously-skip-permissions`.
- **The user's guard hooks go with every doer.** The launcher prints how many it passed.
- **Agents spend the user's plan.** Say how many, which model and the cap before starting. After a usage limit (exit 11), rerun only the unfinished ones.
- **Agents run on the command-line login**, the one `CLAUDE_CONFIG_DIR` names where you start the launcher. Quote that login's usage.

## Launch card

Fill in this line and show it with the plan. Wait for a yes only if you chose this skill yourself; if the user named it, go on:

`login · model · effort · kind and tools · own folder · writes only in · may start agents · stops when · cap`

Ask once for a field you cannot fill, naming the best choice.

## Run it

Commands and every flag: [references/commands.md](references/commands.md).

1. **Slice and fetch.** Cut the work into units that each make sense alone: a packet per one-shot, a slice per reader, a throwaway copy of the project per doer. Fetch what each needs before anything starts. A lookup many agents need is computed once by script and handed to each.
2. **Write the prompt.** A bare agent cannot ask questions. Give it what the material is, the steps in order, what a change must keep, and exactly what to hand back.
3. **Fire** with the launcher for the kind, the model, `--jobs` from the calibration and a budget per agent.
4. **Check every answer with a script where one can judge:** apply it in a copy and run the test or the project's check. Take a doer's `.claude` folder out of its copy before running the project's own check.

For doers, add these lines to the prompt where they apply:

- Write the report as you go, so a cut-off still leaves usable work.
- Give every long command a time limit, and never run one that waits for input.
- On Windows, write paths with forward slashes, and put text that needs backslashes in a file.
- Run only the tests that cover your change.

## When an agent does not come back

- A timed-out agent reports $0. Its real cost is unknown, not zero.
- Read its transcript before rerunning it, under the login's `projects/` folder. The last tool call with no result is what it was waiting on.
- Look for what it left running, and match leftovers to the agent by following the whole chain of parent processes.
- Several agents silent at once with no command open points at a usage or rate limit.

## References

- [references/commands.md](references/commands.md): every launcher's flags and examples.
- [references/skilled-agents.md](references/skilled-agents.md): giving a doer one or two skills, the tools each kind of doer needs, sixteen ready-made agents.
- [references/wide-waves.md](references/wide-waves.md): running the upper setting, and merging what many doers hand back.
