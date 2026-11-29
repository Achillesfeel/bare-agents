# Changelog

## 1.0.2 (29 November 2026)

- Doers carry your guards. The doer launcher reads the PreToolUse hooks in `~/.claude/settings.json` and passes them to every agent with `--settings`, so a bare agent is held to the same rules as the session that started it. It prints how many it passed.
- `--skill <folder>` gives a doer one or two named skills and switches every other skill off, so it lists only what you gave it. `--only-skills a,b` does the same for skills already in the folders.
- The load limit is 15,000 tokens for doers with skills on (12,000 without). `--max-overhead-tokens` changes it for one run.
- Agents get a filtered environment. `--pass-env NAME` lets one more variable through.
- Text encoding fixes in both launchers, so reports with non-ASCII characters no longer break a run on Windows.
- SKILL.md: a skilled-agents section (the tools each kind of agent needs, sixteen agent recipes), a note that guards go with every doer, and a note on pacing agents against your plan's usage limits.
- New tests: `test_guards.py` and `test_launcher_fixes.py`.

## 1.0.1 (28 November 2026)

- The skill's description no longer mentions its old name.
- Playbook: two more confirmed runs. 30 workers fixed prefetch's 22 known faults, and two opus doers fixed the script bugs that live testing found in ten design skills.
- This marketplace also lists prefetch, so the pair installs from one place.
- Author and copyright holder: Datasets Frontier.

## 1.0.0 (28 November 2026)

- First public release.
