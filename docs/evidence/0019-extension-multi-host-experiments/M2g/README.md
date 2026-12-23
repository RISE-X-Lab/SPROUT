# ADR-0019 M2g · Recovery with the default snapshot reader

## What Changed

A researcher's branch could stay queued after a worker returned with the right snapshot. The default reader called `btrfs subvolume show`, which failed during a filesystem tree search without elevated privileges. Our earlier live gate supplied its own reader and missed this failure.

On one machine, the unprivileged worker now opens the retained directory and reads its UUID and read-only flag together from the kernel. The [default Local reader](../../../../sprout_ext/parents.py) rejects ordinary directories, final symlinks and missing identities. The [live fixture](../../../../tests/extension/hosts.py) uses that default without an override or fallback. A valid proof releases the waiting branch once. A missing checkpoint requires a separate loss confirmation before a researcher can choose what to do.

[ADR-0019](https://github.com/RISE-X-Lab/SPROUT/blob/ce94923a13d2a3ab7b954e7ea94cbef83634ee90/docs/decisions/0019-extension-multi-host-experiments.md) defines C4–C8. [ADR-0023](https://github.com/RISE-X-Lab/SPROUT/blob/e9f3725277834cfe821daa281c03494eafd279c0/docs/decisions/0023-one-machine-validation.md) places this gate on one machine with one active worker. Run the opt-in tests in [recovery](../../../../tests/extension/test_recovery.py), [fencing](../../../../tests/extension/test_fencing.py) and [history](../../../../tests/extension/test_history.py).

![From a waiting branch to a verified checkpoint](context.svg)

## Invariants

1. A proof binds the current session to the retained store, task, directory, run, step and read-only snapshot. Silence cannot confirm loss.
2. Both the process group and the managed container must stop before the earliest possible expiry. Replacement must wait for the committed renewal to expire.
3. Each forward counts once. Unresolved charges retain their reservations. Attempts stop at three.
4. Late output stays in the original attempt. A missing history chunk blocks delivery.

![Measured isolation times and accepted history](flow.svg)

## Quick Demo

From the repository root, use Python 3.12 with the Harbor and development extras plus Extension requirements. Prepare a fresh private PostgreSQL 16 socket, one rootless Podman wrapper, an empty btrfs store and two Open Container Initiative image layouts. Set `PRIVATE` to the directory containing the approved disposable configuration for the `loss` case. The [setup instructions](verification.md#reproduce) list the inputs.

This command runs a scripted parent, checks its first retained snapshot and deletes only that disposable snapshot. It resolves three branches using cancel, a verified second step and a new root with a simulated budget of 1.00.

```bash
export SPROUT_M1H_CONFIG="$PRIVATE/live.json"
python3 -u -m pytest -q -s -rs --disable-warnings --tb=short tests/extension -k m2g_live_loss
```

Selected live output follows. The `<-- new:` notes are annotations. UUID means the snapshot's unique identifier. The two counts after `calls` show requests before and after each decision.

```text
C5 default Local uuid=matched readonly=true nested=refused  <-- new: default reader verified the root and rejected its child
other enrollment refused
C5 snapshot removed, permanent loss confirmed sprout-e9495
C5 30ca7777a093 cancel calls 3 3 budget None
C5 b3de8f9783a2 replace calls 3 3 budget None
C5 b5cf64ebfa5f root calls 3 3 budget 1.00  <-- new: authorization added no request
1 passed, 466 deselected, 1 warning in 51.14s
exit=0
```

![Parent prefix, child suffix and missing chunks](input.svg)

## Verification

- [Default snapshot reader](verification.md#default-snapshot-reader)
- [C4 Restore after disconnect](verification.md#c4-restore-after-disconnect)
- [C5 Choose after loss](verification.md#c5-choose-after-loss)
- [C6 Drop heartbeat replies](verification.md#c6-drop-heartbeat-replies)
- [C7 Account for retries](verification.md#c7-account-for-retries)
- [C8 Export without worker files](verification.md#c8-export-without-worker-files)
- [Checks and implementation revision](checks.md) · [Sanitized transcripts](transcripts.txt)

## Limits

The old default probe failed on this unprivileged worker. Its replacement reads a single subvolume through Linux `BTRFS_IOC_GET_SUBVOL_INFO`. It requires the tested Linux btrfs interface. A missing UUID, unreadable identity or ordinary directory cannot release work. The gate exercises both default filesystem probes. Unit tests separately supply kernel response bytes for invalid and writable cases.

The gate also uses these controlled inputs and adapters.

- **Worker orchestration.** The fixture calls the real recovery API, parent pin and trial API directly. It supplies a digest admission predicate, an in-memory mapping for the chosen parent, fixed call bounds and a test tariff. It creates the child inside the verified pin. This does not exercise production polling, capacity admission or automatic child scheduling.
- **Service and transport.** Fixture enrollments use real service sessions and a private PostgreSQL database. Closing the worker pool and unlinking its socket alias simulates a partition while the controller stays online. The metering route runs in process through a WSGI adapter. A local relay supplies the attempt credential and sets the output limit. HTTPX redirects the provider transport to scripted Chat Completions.
- **Images.** A local registry serves two pinned layouts. A wrapper restricts pulls to those references and observes operations on the real rootless Podman graph.
- **Faults.** C4 changes local proof inputs one at a time. C5 supplies a second enrollment and records choices without executing the new tasks. C6 discards actual renewal replies, runs a supervised sleeper and container, then submits a scripted late result after a real replacement trial. C7 injects failure classifications, an unsuccessful outcome and receipt events. C8 injects a 503 after a priced forward, hides trial paths and temporarily removes individual database chunks.

No real provider, paid execution, multi-worker failover, training or downstream sample consumption is covered.

## Progress

- [x] Reproduce the original failure and commit the regression tests first.
- [x] Use the same default snapshot reader in the worker and the gate.
- [x] Repeat all five cases twice without skips and check the local suites.
- [ ] Independent reproduction.
