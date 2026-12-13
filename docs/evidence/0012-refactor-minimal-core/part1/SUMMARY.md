# ADR-0012 Part 1 Evidence Summary: `podman exec` Prototype (D2)

- **Branch**: `proto/0012-podman-exec` (from `feat/0010-harbor-openhands-resume` at `199851e`)
- **Harness commit**: `7f066be` (`docs/evidence/0012-refactor-minimal-core/part1/prototype_podman_exec.py`)
- **Host environment**:
  - Primary Podman: `/home/mengyang/.local/opt/podman/bin/podman` (`podman version 6.1.3`, `runc`)
  - Cross-check Podman: `/usr/bin/podman` (`podman version 4.9.3`, `runc`)
  - `btrfs-progs v6.6.3`, shared store `~/sprout-btrfs`
- **Images tested**:
  - Debian (glibc): `docker.io/library/python:3.11-slim` (`/bin/bash`)
  - Alpine (musl): `docker.io/library/alpine:3.20` (`/bin/sh`)

## Verdict

**GO** — All 7 checks passed on both Debian (`python:3.11-slim`) and Alpine (`alpine:3.20`) with zero `sprout-runtime` binary, zero UDS bind mount, and zero resource leftovers. Step 3's effort estimate (**1–1.5 days**) does **not** need to change.

## 7 x 2 Check Matrix

| # | Check | Debian (`python:3.11-slim`) | Alpine (`alpine:3.20`) | Key measurements | Evidence |
| --- | --- | --- | --- | --- | --- |
| 1 | Keepalive without runtime & fast teardown (`< 2s`) | PASS | PASS | `mounts=[]`; `podman stop`: 0.264s / 0.283s (exit 0); `podman rm -f`: 0.282s / 0.286s | [check-01-keepalive.txt](check-01-keepalive.txt) |
| 2 | Non-root user, group, workdir, env & `HOME` | PASS | PASS | `root`, `nobody`, `appuser`, `1001`, `1001:1002` all match; explicit `HOME=/root` in image env is **not** overridden by `podman exec -u`, resolved cleanly by `getent passwd` export | [check-02-user-env-home.txt](check-02-user-env-home.txt) |
| 3 | Exit codes, signal exits, stdout/stderr separation & dead/OOM disambiguation | PASS | PASS | `0`, `7`, `137`, `143`, UTF-8 interleaved streams exact; running `exit 125`/`255` distinguished from dead container (`rc=255` + `exited 137`) | [check-03-exit-streams.txt](check-03-exit-streams.txt) |
| 4 | Timeout kills full process group (`<= 1s + 2s`) | PASS | PASS | `1.146–1.165s` wall time across background `sleep 300`, grandchild + `trap '' TERM`, `sleep 300 \| cat` pipeline, and non-root `-u nobody`; 0 orphaned processes; FD 3 closed in child | [check-04-timeout-pgid.txt](check-04-timeout-pgid.txt) |
| 5 | Dual-stream 40/60 bounded truncation (`> 64 MiB`) | PASS | PASS | 70 MiB stdout + 70 MiB stderr (140 MiB total) in 0.236s / 0.282s; exact 40/60 marker & sentinels; peak Python heap 6.16 / 6.21 MiB | [check-05-bounded-streams.txt](check-05-bounded-streams.txt) |
| 6 | Offline container creation & live network toggle | PASS | PASS | Initial offline `podman exec` ok & egress blocked; live connect/disconnect/connect toggles in 0.085–0.134s with `podman exec` uninterrupted | [check-06-offline-network.txt](check-06-offline-network.txt) |
| 7 | 20/20 concurrent btrfs snapshots during running `podman exec` | PASS | PASS | 20/20 read-only snapshots verified on both images; writer exited 0 (`finished`); median snapshot latency 47.2 ms (Debian) / 38.6 ms (Alpine) | [check-07-concurrent-snapshots.txt](check-07-concurrent-snapshots.txt) |

Cross-check on system Podman 4.9.3 (`/usr/bin/podman`) for Checks 3 & 4 also passed identically on both Debian and Alpine: [podman-4.9-crosscheck-03-04.txt](podman-4.9-crosscheck-03-04.txt).

## Key Implementation Notes for Step 3

1. **Drop `setsid` from the PGID wrapper (Check 4)**: `runc exec` already starts each `podman exec` process as its own session and process-group leader (`pid == pgrp == sid > 1`, verified on both Podman 6.1.3 and 4.9.3). Calling `setsid` without `-w` forks and detaches immediately with exit 0, and BusyBox `setsid` has no `-w`. Also, BusyBox `timeout -s KILL` leaked the background `sleep 300` (`ALIVE`), whereas native PGID over `--preserve-fds 1` (FD 3) with `printf "%s\n" "$$" >&3; exec 3>&-; exec <shell> -c <cmd>` kills the full process group uniformly on both Debian and Alpine.
2. **Signal via `/bin/sh -c "kill -KILL -<pgid>"`, not bare `kill` (Check 4)**: `python:3.11-slim` does not ship an external `/bin/kill` or `/usr/bin/kill` binary. Invoking `/bin/sh -c "kill -KILL -<pgid>"` uses the POSIX shell builtin `kill`, which works on both Debian (`dash`) and Alpine (`busybox ash`). Guard `pgid > 1` so PID 1 is never signaled.
3. **Check `exit_code in (125, 255)` for dead containers (Check 3)**: Both Podman 6.1.3 and 4.9.3 exit `255` (not `125`) when `podman exec` targets a non-running container. Inspect container state on `exit_code in (125, 255)` so in-container `exit 125`/`255` on a running container is returned normally while a stopped/dead container raises `PodmanError` with `diagnosis()`. Note that cgroup OOM of an exec'd process returns `137` while keepalive PID 1 stays `running` (conmon does not write an `oom` marker unless PID 1 dies).
4. **Keep `getent passwd` `HOME` export in `environment.py` (Check 2)**: When an image's `Env` explicitly contains `HOME=/root`, `podman exec -u <non-root>` preserves `HOME=/root` rather than substituting `/etc/passwd`. Keeping `export HOME="$(getent passwd "$(id -u)" | cut -d: -f6)"` (when non-root and caller does not set `HOME`) works on both Debian slim and Alpine 3.20 (`/usr/bin/getent` is present on both).
5. **Host FD-3 redirection & default shell (Checks 2 & 4)**: Host `/bin/sh` (`dash`) rejects redirections for FD numbers `>= 10`, so redirecting a pipe write FD onto FD 3 for `--preserve-fds 1` should use host `/bin/bash -c 'exec 3>&<w> <w>>&-; exec "$@"'` (pure `posix_spawn`, no `preexec_fn`). Keep `PodmanPool.exec` defaulting to `shell="/bin/sh"` (for Alpine/minimal images without `/bin/bash`) while `PodmanEnvironment.exec` passes `shell="/bin/bash"`.

## Step 3 Effort Estimate Impact

**No change (keep 1–1.5 days).** All 7 checks passed cleanly across both images and both Podman versions. The five notes above are small, well-scoped adjustments (1–5 lines each) and simplify Step 3 by removing the need for `setsid` or a GNU/BusyBox `timeout` fallback branch.
