<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/banner-light.svg">
  <img alt="bare-agents, a Claude Code plugin by Datasets Frontier" src=".github/assets/banner-light.png" width="100%">
</picture>

# bare-agents

Fire many bare headless Claude agents at once, from Claude Code.

```
/plugin marketplace add Achillesfeel/bare-agents
/plugin install bare-agents@bare-agents
```

A Claude Code plugin by [Datasets Frontier](https://www.datasetsfrontier.com).

A bare agent gets its own short system prompt instead of Claude Code's, no MCP servers, none of your settings, and only the tools and skills you give it. These are the start-up loads measured with Sonnet:

| Kind | Launcher | Gets | Loads at start |
|---|---|---|---|
| Reader | `scripts/run_worker.py` | no tools, one turn, a JSON answer checked against its slice | ~1,550 tokens |
| Doer | `scripts/run_tool_worker.py` | named tools, optional skills, many turns, its own folder | ~6,100 (six tools), ~9,400 with skills on |
| *(for comparison)* | Agent tool subagent | everything | ~43,000 |

Both launchers start a probe agent first, and start no agents if it loads too much. Tools are granted by name, so permission checks stay on. Doers need a spending cap per agent.

This marketplace also lists [prefetch](https://github.com/Achillesfeel/prefetch), so the pair installs from one place: add `/plugin install prefetch@bare-agents`. Each [release](https://github.com/Achillesfeel/bare-agents/releases) also has a source zip.

## What it is good for

- **Code slicing.** Cut a codebase into small units and give each to its own reader: "what is wrong in this function", "is this doc true to this code", "propose the smallest fix". Hundreds of reads cost cents.
- **Targeted actions.** One brief per unit, naming the exact issue, beats one big prompt. In one run, 30 agents each got a single known bug in a helper script. Haiku fixed all 15 for $0.06 and Sonnet for $0.72, and every fix passed a test written for its bug.
- **Live testing.** Doers with skills on can follow a whole skill, such as skill-creator's test loop, inside their own folder. They write cases, run them, check the real output and fix what breaks.
- **Cheap, scalable reads.** Bare readers work like calls in the API console: you choose the model, the prompt and the payload, with none of Claude Code's own context. You get them from inside Claude Code, run in parallel, with every answer checked against its slice.

## It gets better the more you use it

The skill keeps a **Playbook**. After each run you confirm was useful, Claude adds one line under that type of work: what was sliced, which model, what the prompt did, and what it cost or missed. It also corrects the model guidance when a run shows it was wrong. The next run starts from those lines instead of from scratch, so your own setups and costs end up written down.

## Still experimenting

- **Prompt templates** for each type of work: which brief shape gets the most out of Haiku, Sonnet or Opus.
- **Custom agents.** Whether a bare agent with its own system prompt, tools and skills can stand in for the custom agents you would build in the API console, run straight from Claude Code.

## Pair it with prefetch for big GitHub pulls

If a job starts with a huge pull or read from GitHub (many files, commits or API pages), fetch it first with [prefetch](https://github.com/Achillesfeel/prefetch). Then slice what comes back for the agents. prefetch runs up to 16 `gh api` GET requests in parallel, keeps input order, retries rate limits, pages through lists, caps response size and streams each row as it finishes (`--jsonl`). Its local-git recipe reads commit metadata without fetching. The agents then spend their tokens on the work, not on fetching.

```
/plugin install prefetch@bare-agents
```

prefetch also has its own repository and marketplace if you want it on its own.

You need the `claude` CLI on PATH and Python 3.10+. Graph slices use Trailmark through `uv`, which asks before its first download. Claude can pick the skill on its own when a job fits, but it asks first, with the number of agents, the model and the spending cap, because a wave spends your usage. Type `/bare-agents` to skip that question. Either way it shows you the plan and waits for a yes before any agent starts. How to use it, and a Playbook of confirmed runs, are in [skills/bare-agents/SKILL.md](skills/bare-agents/SKILL.md).

## Licence

MIT, copyright 2026 Datasets Frontier. See [LICENSE](LICENSE). Changes are listed in [CHANGELOG.md](CHANGELOG.md).
