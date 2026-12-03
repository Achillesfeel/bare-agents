<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/banner-light.svg">
  <img alt="bare-agents, a Claude Code plugin by Datasets Frontier" src=".github/assets/banner-light.png" width="100%">
</picture>

# bare-agents

Fire many bare headless Claude agents at once with `/bare-agents`.

A bare agent gets its own short system prompt instead of Claude Code's, no MCP servers, none of your settings, and only the tools and skills you give it. These are the start-up loads measured with Sonnet:

| Kind | Launcher | Gets | Loads at start |
|---|---|---|---|
| One-shot | `scripts/run_oneshot.py` | no tools, your steps and one packet; answers once in plain text | ~660 tokens |
| Reader | `scripts/run_worker.py` | no tools, one turn, a JSON answer checked against its slice | ~1,550 tokens |
| Doer | `scripts/run_tool_worker.py` | named tools, optional skills, many turns, its own folder | ~6,100 (six tools), ~9,400 with skills on |
| *(for comparison)* | Agent tool subagent | everything | ~43,000 |

Every launcher starts a probe agent first, and starts no agents if it loads too much. Tools are granted by name, so permission checks stay on. One-shots and doers need a spending cap per agent.

What an agent costs follows its turns times its context: each stop to run a tool reads the whole conversation again. So the skill has you pick the lightest kind that can do the job, and fetch what each agent needs before it starts.

```
/plugin marketplace add Achillesfeel/bare-agents
/plugin install bare-agents@bare-agents
```

A Claude Code plugin by [Datasets Frontier](https://www.datasetsfrontier.com).

This marketplace also lists [prefetch](https://github.com/Achillesfeel/prefetch), so the pair installs from one place: add `/plugin install prefetch@bare-agents`.

## What it is good for

- **A chain across models.** Haiku reads megabytes with no tools, a script confirms every pick against the real lines through the prefetch bridge, Sonnet judges only what was confirmed, and Opus builds the script that acts on the list. On one job Haiku read 28 MB for about $18 and the script confirmed 57 picks in 0.6 seconds.
- **A detached orchestrator.** One doer holding only the prefetch skill builds the packets, fires its own no-tools branches and sends a wider packet to any that come back empty. On one job it placed 11 of 12 bug reports with none wrong, in five turns and about two minutes.
- **Your machine sets the volume.** `scripts/calibrate.py` reads your processors, memory and power state, runs a six-second probe, and prints low, middle and upper settings for how many agents to run at once.
- **One-shot work with a script as the judge.** Hand an agent with no tools everything it needs, let a script run its answer, and send what the script found as a second prompt. On one job (tests scored by 71 planted faults, on Fable) that caught 71 of 71 for $6.32. The same job with tools and two skills caught 70 for $7.01.
- **Bug hunts.** Opus one-shots hunted across seven projects (84 suspected) and wrote a failing test for each (75 reproduced). Haiku doers then fixed 55 of them at volume: 53 passed a hidden test and the project's full check.
- **Reading folders.** Three Haiku one-shots summarised folders of 26,000 to 90,000 files from a fetched packet in under a minute each, for $0.43 in all.
- **Code slicing.** Cut a codebase into small units and give each to its own reader: "what is wrong in this function", "is this doc true to this code", "propose the smallest fix". Hundreds of reads cost cents.
- **Targeted actions.** One brief per unit, naming the exact issue, beats one big prompt. In one run, 30 agents each got a single known bug in a helper script. Haiku fixed all 15 for $0.06 and Sonnet for $0.72, and every fix passed a test written for its bug.
- **Live testing.** Doers with skills on can follow a whole skill, such as skill-creator's test loop, inside their own folder. They write cases, run them, check the real output and fix what breaks.
- **Cheap, scalable reads.** Bare readers work like calls in the API console: you choose the model, the prompt and the payload, with none of Claude Code's own context. You get them from inside Claude Code, run in parallel, with every answer checked against its slice.

## Still experimenting

- **Prompt templates** for each type of work: which brief shape gets the most out of Haiku, Sonnet or Opus.
- **Custom agents.** Whether a bare agent with its own system prompt, tools and skills can stand in for the custom agents you would build in the API console, run straight from Claude Code.

## Pair it with prefetch

[prefetch](https://github.com/Achillesfeel/prefetch) is the fetch half. The launching chat runs it; the agents need neither the skill nor a tool.

- **Packets.** `packet.py` gives a doer the code and tests its brief names. `folder_packet.py` gives a one-shot a whole folder: a tree and the start of its text files.
- **GitHub.** If a job starts with a huge pull or read from GitHub (many files, commits or API pages), fetch it first, then slice what comes back for the agents. prefetch runs up to 16 `gh api` GET requests in parallel, keeps input order, retries rate limits, pages through lists, caps response size and streams each row as it finishes (`--jsonl`). Its local-git recipe reads commit metadata without fetching. The agents then spend their tokens on the work, not on fetching.

```
/plugin marketplace add Achillesfeel/prefetch
/plugin install prefetch@prefetch
```

You need the `claude` CLI on PATH and Python 3.10+. Graph slices use Trailmark through `uv`, which asks before its first download. Claude can suggest the skill on its own, but it asks first, with the number of agents, the model and the spending cap, because a wave spends your usage. Type `/bare-agents` to skip that question. How to use it is in [skills/bare-agents/SKILL.md](skills/bare-agents/SKILL.md): what each kind of agent is for, the best-value setup for each job, and what to warn about.

## Tests

```
cd skills/bare-agents/scripts
uv run --no-project --with pytest python -m pytest -q
```

The tests start no agent.
