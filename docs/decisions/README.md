# Architecture Decisions

Active architecture decisions that define SPROUT's current boundaries and cannot be undone by a single revert. Superseded pre-refactor decisions live in git history.

| ADR | Decision | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-minimal-core-and-layering.md) | Minimal pure-Python Core (`sprout` + `sprout_sandbox`) with strict downward layering | Accepted | 2026-12-26 |
| [0002](0002-harbor-per-step-snapshot-and-resume.md) | Harbor per-step disk-only btrfs snapshots, message injection, and raw trajectory export | Accepted | 2026-12-26 |
| [0003](0003-multi-host-extension-and-postgresql-store.md) | Optional multi-host extension (`src/sprout_ext`) with PostgreSQL coordination and fenced leases | Accepted | 2026-12-26 |
| [0004](0004-async-rl-sampling-and-comparable-policy-steps.md) | Async RL trajectory sampling, immutable deliveries, and comparable policy steps | Accepted | 2026-12-26 |
| [0005](0005-k8s-xfs-chunked-snapshots.md) | Kubernetes per-step snapshots with XFS clones, chunked object storage, and on-demand mounts | Accepted for prototyping | 2026-12-27 |
