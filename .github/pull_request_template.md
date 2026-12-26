## What Changed

### Summary

<!-- One short paragraph: what was broken or missing before, and what users/callers can do now. -->

### Change Type

- [ ] `feat` New feature
- [ ] `fix` Bug fix
- [ ] `refactor` / `perf` Refactoring or performance
- [ ] `docs` / `test` / `chore` Documentation, tests, or maintenance

### Scope

- **Related ADR / Issue:** <!-- e.g., ADR-0021 / Fixes #123 -->
- **Included:** <!-- Concrete behaviors and files covered by this PR. -->
- **Explicitly excluded:** <!-- Related work intentionally left out so reviewers know the boundary. -->
- **User-visible changes:** <!-- New flags, APIs, outputs, or behavior changes; write "None" if internal. -->
- **Breaking change:** No <!-- Change to "Yes" and explain migration if applicable. -->

## Verification

### Automated

```text
# Exact commands run and pass/fail/skip counts
```

**Covered cases:** <!-- Plain-language summary of key happy paths, edge cases, and regression checks covered above. Include a brief 3-5 line output snippet or small behavior table when it makes the change immediately obvious. -->

### Live / Manual

<!-- Real-environment check (e.g., Podman + btrfs, PostgreSQL, live inference engine on GPU), or explicitly state "Not run in a live environment; verified with fixtures/mocks only." -->

### Not Run

<!-- Skipped tests (e.g., live Podman/GPU cases), unverified scenarios, and why the default path remains safe. -->

## Risk

### Risk Areas

- [ ] No known risk
- [ ] Core runtime (`src/sprout`, `src/sprout_sandbox`)
- [ ] PostgreSQL schema / transactions / leases
- [ ] Podman / btrfs / disk reclamation
- [ ] Gateway / auth / privacy / redaction
- [ ] Billing / budget / metering
- [ ] Live inference engine / RL policy alignment
- [ ] Other:

### Blast Radius & Rollback

- **Impact:** <!-- Which callers, paths, or stored state are affected. -->
- **Rollback / Fallback:** <!-- How to revert safely (e.g., revert this commit; backward compatibility notes). -->

### Pre-submit Checklist

- [ ] Reviewed the full diff
- [ ] No secrets, credentials, host IPs, or machine-specific identifiers committed
- [ ] Tests and affected docs updated (or confirmed not applicable)
- [ ] Local gates (`./gate/run.sh`, contracts) and CI results verified, with skipped tests listed separately
