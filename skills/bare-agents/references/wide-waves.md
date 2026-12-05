# Wide waves of slim agents

A run of 198 small doers on one laptop (3 Dec 2026) measured what a wide wave needs.
The numbers below are from that run, on that PC.

**Check the power mode before you measure anything.** That PC was in battery saver for the whole
run, found only afterwards: the CPU sat at 82% of its top frequency, and a fixed probe suite ran
about three times faster once it was switched off. So every time in seconds or minutes below is
slower than normal by an unknown factor. The comparisons were made side by side and still hold;
the absolute times and the best width do not carry over.

- **Only for slim agents.** A wide wave is for agents that start small (about 4,000 tokens; that
  run's were 3,900) and spend most of their time on local tools, not the model. There, model time
  was 7 to 12% of an agent's wall time at first, and 45% once the local costs were fixed.
  For everything else the rule in SKILL.md stands: take the width from `calibrate.py`.
- **One launch for the whole wave.** The load check runs once per launch. Launching one agent at a
  time ran it 198 times, a median of 36 seconds before each agent started work.
- **Run only the tests that cover the change.** Running the whole suite 3 to 4 times per agent took
  up to 66% of all agent time. Each agent runs only the test files that cover its change
  and hands back a patch. One merge script applies a batch of patches, runs the whole suite after
  each batch, and sets aside any patch that breaks it. Block time fell from 13-37 minutes to 3-5.
- **Leave derived lines to the merge.** Do not have many agents edit the same derived line, such as
  a README's test count: the patches then collide there. The merge step updates it once.
- **One key per project.** Two agents on one project fought over its shared temp files. Write the
  project name into a key file in each folder and pass `--key-file` with `--per-key` (the run
  capped each project at 4).
- **Normal priority on a CPU with fast and slow cores.** On the i7-13620H (6 fast cores, 4
  efficiency cores), Windows put below-normal processes on the slow cores: a guard hook took 0.6 to
  0.8 s at normal priority and 21 to 48 s at below-normal. Block time fell from 3-5 minutes to 1-2.5
  at normal priority. Start the launcher at normal priority.
- **Choose the width from completions a minute and a timed probe, not from CPU%.** CPU read 75%
  while a fixed probe suite ran 2 to 22 times slower. Time a fixed probe suite (that run did it
  every 2 minutes) and count completions a minute. Find the width for the machine in front of you:
  in that throttled run the output was flat between 14 and 18 agents and worse at 20, which is a
  shape to look for, not a number to copy. Widen or narrow with `--control` while the wave runs, so
  no restart is needed.
- **Fixes that touch the same file go in one after another.** Patches made side by side on the same
  tree collide when merged, and redoing them side by side collides again (5 of 9 in one project).
  Give the overlapping ones to a single agent to fold in serially, with the full check after each.
- **Apply patches file by file, and byte for byte.** A patch treated as all-or-nothing lost 18 of 36
  fixes to one README line. Git Bash's `patch` also refuses every hunk of a file with Windows line
  endings unless it is given `--binary`: that set aside five good fixes twice.
- **Hooks are paid on every tool call of every agent.** The PreToolUse guard hooks took 9 to 33% of
  agent time in that run, two PowerShell starts per call. Keep guard hooks fast.
- **Context packets suit the cheaper models.** A `PREFETCH.md` per agent (test commands, the code
  around the finding, the tests that use it) gave Sonnet about 20% less wall time and 26% less tool
  time, and Opus nothing (median 2.3 minutes without, 2.7 with). Haiku was not measured; it is worth offering the packets for the cheaper models (the prefetch experiment). Keep packets
  small: handing an agent a whole project as a pack cost 28 to 43% more and saved about 10% of the
  time, on Sonnet and on Fable .

The launcher stops a worker's whole process tree when its `--timeout` passes, when it ends, and when
the launcher is interrupted. In that run, a timed-out agent's leftover scripts held the CPU at 100%
for two hours and kept folders locked, so reruns failed. Flags and a 40-folder example:
[references/commands.md](commands.md#wide-waves).
