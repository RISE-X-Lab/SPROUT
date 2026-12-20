# UC-8 Engine Evidence (`P4`)

Visual overview and single-case verification logs live in **[`verification.md`](verification.md)**.

## Figures

- [`trajectory-context.svg`](trajectory-context.svg) — Rollout trajectory context (`run = demo`), PR #27 gate, RL consumer payload, and blocked faults.
- [`runstore-to-rl-pipeline.svg`](runstore-to-rl-pipeline.svg) — Vertical pipeline from PostgreSQL Run Store through the verify gate to the token-aligned RL consumer batch.
- [`input-data-layout.svg`](input-data-layout.svg) — Structure of `synthetic.json` + optional `synthetic-prefill.json` (`weights {}`, `events []`, `engine {}`).

## Fixtures & Raw Logs

- Inputs: [`synthetic.json`](synthetic.json) · [`synthetic-prefill.json`](synthetic-prefill.json)
- Archived outputs & gates: [`synthetic.out`](synthetic.out) · [`faults.out`](faults.out) · [`prefill.out`](prefill.out) · [`checks.txt`](checks.txt) · [`inventory.txt`](inventory.txt)
