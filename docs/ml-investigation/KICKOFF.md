# Kick-off prompt (paste into Claude Code on Andrew/Test)

Run the ML investigation in docs/ml-investigation/BRIEF.md to its exit criteria without stopping to ask me.
Real sample files are in data/real/{mixer,mesys,mpr,electrodes}/. Never run git push.

Stages (use subagents where marked):
0. Run `python3 -m scripts.mpr_inspect` on the file in data/real/mpr/ and fill in docs/data-formats/biologic.md.
1. Fan out (one subagent per source: mixer, mesys, biologic): synthetic generator, then parser, migration
   and tests. Each subagent is done only when its round-trip tests pass and the real sample file loads.
2. Verify (fresh subagent): full test suite and pre-commit, and check the three pieces fit together.
3. Integrate: `v_coating_features`. Load the synthetic world and the real samples into the dev database.
4. Fan out (one subagent per model: U1, U2, U3, M1 rerun, C1) using `/ml-experiment`.
5. Electrode sheet proposal (one subagent), following docs/data-formats/electrodes.md.
6. Review (fresh subagent that hasn't seen the work): diff, REPORT.md and PLANTED.md. Check for leakage,
   claims the numbers don't support, AGENTS.md breaches and real data in the repo. Fix or record.
7. Write the report Summary last.

After every stage, commit with a plain message (no attribution) and update docs/ml-investigation/PROGRESS.md:
stage done, what's next, any blockers. If you are restarted, read PROGRESS.md and carry on from there.
