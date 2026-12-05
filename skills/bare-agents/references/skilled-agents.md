# Skilled agents: a bare doer with one or two skills

A doer can carry skills without carrying the whole skill list. `--skill <folder>` copies a skill
into every working folder and switches every other skill off at start-up, so the agent lists only
what you gave it (about 9,900 tokens at start with two skills and five tools, against 12,300 for
skills on with nothing trimmed). Give one **core** skill and start the prompt with its `/name`, which
loads it for certain, typed-only skills included. Add one or two **helpers** that start on their own
when the task reaches for them. Keep to three skills at most: every extra description is read on
every turn.

A skill given with `--skill` runs without its ask-first question, helpers included: the launcher
tells the agent that the task names it, because an agent has nobody to ask. The question is the
only thing it skips; every other approval in the skill still holds, so give an agent a skill that
pushes or posts only when the task says what it may do.

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/run_tool_worker.py" --prompt-file task.md --dirs work/*/ \
  --model sonnet --effort medium --tools Bash,Read,Edit,Glob,Grep \
  --skill "<skills>/debugging" --skill "<skills>/verification-before-completion" \
  --budget-usd 1 --jobs 6 --out run.jsonl
```

`task.md` starts with the core skill: `/debugging {NAME} fails its tests. Find the cause, fix it,
prove it.` `<skills>` is the folder that holds the skill folders (for the df set, `plugins/df/skills/`).

## Bare essentials: the tools each kind of agent needs

| Kind | Tools | Add when |
|---|---|---|
| Read-only doer | `Read,Glob,Grep` | never writes; reports in its final message |
| Reporter | `Read,Glob,Grep,Write` | must leave a file (a report, a plan, notes) |
| Fixer | `Bash,Read,Edit,Glob,Grep` | runs tests and changes existing files |
| Builder | `Bash,Read,Write,Edit,Glob,Grep` | also creates new files |

A tool you do not name is not there. Start from the smallest row that can do the job.

## Sixteen agents worth keeping

| Agent | Prompt starts with | Helpers (`--skill`) | Kind | Model | Use it for |
|---|---|---|---|---|---|
| Debugger | `/debugging` | verification-before-completion | Fixer | sonnet | a failing test, crash or wrong output: root cause, fix, proof |
| Bug prover | `/red-green-proof` | debugging | Builder | sonnet | a suspected bug: a test that fails before the fix and passes after |
| Reviewer | `/review-pr` | differential-review | `Bash,Read,Glob,Grep` | opus | a diff or branch: defects, risk, a merge verdict |
| Security auditor | `/security-audit` | differential-review | Read-only doer | opus | existing code: injection, auth, crypto, with confidence levels |
| Refactorer | `/refactor-ops` | verification-before-completion | Fixer | sonnet | extract, rename, move, split, guarded by the tests |
| Test doctor | `/test-engineering` | debugging | Fixer | sonnet | a slow, flaky or weak test suite |
| Test-first builder | `/test-driven-development` | verification-before-completion | Builder | sonnet | new behaviour, written test first |
| Shell fixer | `/bash-ops` | debugging | Fixer | sonnet | writing or repairing a shell script or CI step |
| Python setup | `/modern-python` | verification-before-completion | Builder | sonnet | a Python project's tooling: uv, ruff, ty |
| CI reader | `/gha-log-reader` | debugging | `Bash,Read,Glob,Grep` | sonnet | a failing GitHub Actions run: cause and fix |
| Deep reader | `/deepread` | writing-clearly-and-concisely | Reporter | sonnet | a long document: claims, evidence, a map |
| Source checker | `/source-audit` | none | Reporter (+ `WebFetch` to open links) | sonnet | a draft with citations: does each source say what is claimed |
| Editor | `/writing-clearly-and-concisely` | none | Reporter + `Edit` | haiku | tightening a README, report or message |
| Planner | `/writing-plans` | spec-driven-development | Reporter | opus | requirements into an ordered, sized task list |
| Skill tester | `/skill-creator` | debugging | Builder | sonnet | live-testing one skill: cases, runs, fixes |
| Grader | `/self-eval` | none | Read-only doer | opus | an honest score for finished work |

Confirmed live: Debugger (sonnet, medium, two skills, five tools: 9,886 tokens at start, 7 turns,
0.08 dollars; it loaded both skills and proved the fix by putting the bug back). The rest are starting
points: confirm each on a real job before relying on it.
