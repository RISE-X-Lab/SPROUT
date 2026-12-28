"""The run lifecycle: journal records, out-of-band stop, host doctor, and cleanup.

    events.py          the journal envelope, event types and ``Usage``
    journal.py         the append-only JSONL journal of a run and its readers
    control.py         the out-of-band stop of a run and cancellable HTTP POST
    snapshot_store.py  the offline snapshot store contract, registry, and Podman driver
    sweep.py           the deletion of the snapshots that a trial's journal names
    reap.py            the Podman client that lists and removes leftover sandboxes
    doctor.py          the host checks for Podman, the btrfs store and the keyring

Import each name from its module. The package root imports none of them.
"""
