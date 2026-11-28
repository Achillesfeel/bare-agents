---
name: bare-agents
description: "User-invoked only: run only when the user types /bare-agents or asks for bare agents by name; never start it on your own. Fires many bare headless Claude agents at once: read-only workers on small slices of code or documents (about 1,550 tokens plus the slice, no tools), or doing workers with chosen tools and skills (from about 6,000 tokens) that run tests, build and fix things in their own folders; in parallel or staged model to model, then checks what comes back. A fast, cheap way to run code analysis, debugging, speed reviews, stress tests, live skill testing or any job that splits into small independent units."
disable-model-invocation: true
---

# Bare Agents

**The idea.** A bare agent starts with almost nothing: its own short system
prompt instead of Claude Code's, no MCP servers, none of the user's settings, and
only the tools and skills you give it. That keeps it at a few thousand tokens
instead of the 43,000 a normal subagent carries, so many can run at once for
little. You do the thinking (what to cut, which model, what to ask); agents do
the work; you check what comes back.

**Two kinds of agent.** Pick the lightest that can do the job.

| Kind | Launcher | Gets | Loads at start (Sonnet) | For |
|---|---|---|---|---|
| Reader | `scripts/run_worker.py` | no tools, one turn, a JSON answer | ~1,550 | finding, judging, proposing edits |
| Doer | `scripts/run_tool_worker.py` | named tools (Bash, Read, Write...), optional skills, many turns, its own folder | ~6,100 with six tools; ~9,400 with skills on too | running tests, building, rendering, fixing and proving the fix |

Skills on (`--skills on`) loads the skills in each folder's `.claude/skills/`
through the Skill tool, so an agent can follow a full skill (for example
skill-creator's test loop) without it being pasted into the prompt. The skill
list adds about 3,700 tokens, because Claude Code's bundled skills are listed too.
A skill's body loads only when the agent calls it.

**The guard.** Both launchers start one probe agent exactly as the real ones
start, and refuse to start any (exit 12) if it loads too much: 3,000 tokens for
readers, 12,000 for doers. Do not work around it. Never fan out with the Agent
tool: each of its subagents carries the full context (about 43,000 tokens), and
19 of them at once cost a visible share of the user's usage limit in a few
minutes. Never pass `--dangerously-skip-permissions`: the doer launcher grants
tools by name (`--allowedTools`), so permission checks stay on, and the safety
check blocks the bypass anyway. If a bare launch is blocked, stop and ask the
user; do not fall back to subagents.

## Before you start

Read the Playbook below. From the chat, work out what the user is after and
offer a plan in a few lines: what to slice, which type of work, which model, how
many workers at once, and what each will be asked. Wait for a yes. The Playbook
is a starting guess, not a rule; choose what fits the job.

## How

1. **Slice** the work into small units that each make sense alone: a packet
   per reader, a throwaway folder (a git copy, so its changes show as a diff) per
   doer. Commands: [references/commands.md](references/commands.md).
2. **Prompt.** A worker cannot ask questions, so give it what it needs: what the
   code or document is and where it runs, what to look for, what a change must
   keep, and what to return (the lines, what is wrong, a fix, how to test it). Add
   a short brief per slice in a `.task` file beside its packet, naming where to
   look hardest. A vague prompt finds nothing.
3. **Fire** the agents with the launcher for their kind, the chosen model and
   `--jobs` (`--effort` if the user names one). Give doers a budget per agent
   (`--budget-usd`) and say the total to the user before starting. To stage a
   job across models, run one tier, check its answers, and build the next tier's
   input from them, so each model picks up where the last stopped.
4. **Check** every answer before using it: re-read the cited lines, and drop what
   does not hold. A finding you cannot reproduce on this machine (another OS or
   tool version) is unverified, not wrong. Then look for what no single slice
   could see, such as behaviour across units. Change code only if the user asked,
   and prove each change with a test.

## After

When the user confirms the output was useful, add one line to the Playbook under
its type of work, and adjust a model line if the run showed it was off. Tell the
user, edit this file in the skill's source repository, and replace a line rather
than add a near-duplicate. This update is required: it is how the Playbook grows.

## Playbook

### Types of work

**Code analysis.** One unit per slice; ask what is wrong in it and where.
Confirmed:
- (none yet)

**Debugging.** Workers find faults and propose the smallest fix; you apply each
one and prove it with a test that fails before and passes after. Re-check fixes
with a stronger model before accepting them. Confirmed:
- A 131-line Python CLI and its SKILL.md: haiku, one function per slice; real
  faults found, fixes applied and proven by tests.
- The prefetch helper's 22 known faults: 15 haiku and 15 sonnet workers at
  medium effort, one fault each ($0.06 and $0.72). All 30 proposals passed a
  targeted check; one per fault was merged by hand, mostly sonnet's.
- Script bugs in ten design-pack skills that live testing had left open: two
  opus doers, skill-creator on, six tools, medium effort, one folder each
  ($11.03, 84 and 105 turns). Both reproduced each bug first, proved each fix
  with a test that failed before, and found more of the same kind. Merge doers'
  changes file by file: copying whole folders let one agent's untouched copy
  overwrite the other's fixes.

**Speed.** One function per slice; ask for slow patterns (repeated work, needless
I/O, blocking waits) and a faster version. You benchmark before accepting any.
Confirmed:
- (none yet)

**Stress testing.** Workers propose hostile and edge-case inputs for their
slice; one session with tools runs them and reports. Workers cannot run code
themselves. Confirmed:
- (none yet)

**Staged review.** Readers in tiers, each fed the checked output of the last:
a cheap model reads and maps, a mid model proposes exact edits, a strong model
accepts, revises or rejects each and writes test prompts. Check every tier
before the next starts (apply the edits and rebuild before the last tier sees
them). Confirmed:
- 19 skills of three design packs: haiku read, sonnet fixed, opus reviewed, all
  medium effort; 55 edits shipped, $4.46. Haiku over-reported broken paths that
  the build rewrites, so the coordinator note before the next tier mattered.
  The prompts quoted the exact skill-creator sections each tier owned; the user
  later found that too narrow for live testing.

**Live testing.** Doers, one per unit, each in its own folder with the skill
under test and skill-creator in `.claude/skills/`, told to load skill-creator
and test for real: write cases, run them, check the outputs, fix and re-run.
Give the whole method by skill and only the target by prompt; do not pre-pick
what to look for. Confirmed:
- 19 design-pack skills: sonnet, medium effort, skill-creator on and six tools,
  one folder each, `--jobs 7`. All 19 finished cleanly, with 56 graded cases, $7.68 in all
  (about $0.40 and 20 turns each). Every skill got real text fixes, proven by
  re-runs. Several broke silently as written, such as blank sprite icons, a bundle that
  never built and a wrong CSS cube. The read-only staged review before it ($4.46)
  had judged all 19 "works" and missed every one of these, so run doers whenever
  the claim is "it works". Doers may edit only the text under test: script bugs
  they found came back as notes for a follow-up.

**Other.** Any job that splits into small independent units: docs against the
code they describe, test gaps, classifying, summarising. Confirmed:
- (none yet)

### Models (a starting guess; refine from confirmed runs)

- **haiku:** wide and cheap. First passes, faults inside one function, triage.
  Can over-report; check before trusting.
- **sonnet:** the all-rounder. Main hunts, fix proposals, docs against code. Needs
  a clear question.
- **opus:** judgment. Checking fixes, subtle or security logic, real-world facts,
  final passes, stress-test runners. Costly; run fewer at once.
- **fable:** untested.
- **effort:** medium was enough for every tier of the staged review.
