# Decisions

The architecture decisions that one revert cannot undo, and the significant ones that the team
chose to record. Each file is one decision. Nobody edits an accepted decision. A later decision
supersedes it.

| ADR | Decision | Status | Date |
|---|---|---|---|
| [0001](0001-runtime-component-packages.md) | The top-level packages follow the runtime components | Accepted | 2026-10-16 |
| [0002](0002-eval-and-gate-through-run-store.md) | Manual evaluation and the task gate submit jobs to the Run Store | Accepted | 2026-10-16 |
| [0003](0003-sprout-runs-harbor-verifier.md) | Sprout reads Harbor tasks and runs their verifier itself | Accepted | 2026-10-16 |
| [0004](0004-grade-in-kept-sandbox.md) | A verifier that shares the agent's environment grades in the kept sandbox | Accepted | 2026-10-16 |
| [0005](0005-eval-runs-as-the-image-user.md) | Manual evaluation runs as the image's user, and no run has a tool primer | Accepted | 2026-10-17 |
| [0006](0006-worker-heartbeat-and-rerun-from-scratch.md) | Workers report a heartbeat, and a lost attempt runs again from the start | Accepted | 2026-10-18 |
| [0007](0007-search-affinity-and-host-loss.md) | The jobs of one search run on one host, and a lost host runs the search again | Accepted | 2026-10-18 |
| [0009](0009-product-positioning.md) | SPROUT is a snapshot and resume platform for external agent harnesses | Superseded by 0012 | 2026-12-11 |
| [0010](0010-harbor-openhands-resume.md) | A rewritten Harbor adapter replaces the old one, with a snapshot and a resume for each OpenHands step | Accepted. Its code does not go to `main`. It is the start of the `refactor` branch of 0012 | 2026-12-12 |
| [0011](0011-key-redaction-and-snapshot-race.md) | The gateway hides the provider's key in relayed errors, and the pool searches the snapshot instead of the running rootfs | Accepted. Its work is on `refactor`, after step 2 of 0012, not on `main` | 2026-12-13 |
| [0012](0012-refactor-minimal-core.md) | Sprout becomes a minimal snapshot and resume core for Harbor, on a separate `refactor` branch that starts from the code of 0010 | Accepted | 2026-12-13 |
| [0013](0013-resume-inserts-assistant-message.md) | A resume can also insert one assistant message, and the agent runs its tool calls | Accepted | 2026-12-13 |
