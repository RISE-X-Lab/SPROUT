"""A fake ``btrfs`` executable. It keeps each subvolume as a plain directory and records each call.

It answers the commands that ``sprout_sandbox.btrfs_store.BtrfsStore`` runs, with the output of
btrfs-progs 6.6: `subvolume create`, `subvolume snapshot [-r]`, `subvolume delete` and
`property set`. A snapshot copies its source while leaving each outermost nested subvolume as an
empty directory recorded in ``btrfs.omitted``. Nothing is read-only: `property set` changes nothing,
and a write into a read-only snapshot succeeds. Each subvolume made goes into ``btrfs.subvolumes`` in
the records directory ``$FAKE_TOOLS_DIR``, where the fake podman's `unshare find` checks both files.
``tests/support/test_fakes.py`` runs the same calls against the real btrfs.
``tests.support.tools.FakeBtrfs`` sets the knob:

    FAKE_BTRFS_FAIL   subcommands (create, snapshot, delete, set) that exit 1 with an error
"""

import json
import os
import shutil
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    records = Path(os.environ["FAKE_TOOLS_DIR"])
    _record(records, argv)
    subcommand = argv[1] if len(argv) > 1 else ""
    if subcommand in [item for item in os.environ.get("FAKE_BTRFS_FAIL", "").split(",") if item]:
        sys.stderr.write("ERROR: simulated %s failure\n" % subcommand)
        return 1
    if argv[:2] == ["subvolume", "create"]:
        os.mkdir(argv[2])
        _made(records, argv[2])
        print("Create subvolume '%s'" % argv[2])
    elif argv[:2] == ["subvolume", "snapshot"]:
        source, destination = [arg for arg in argv[2:] if arg != "-r"]
        _snapshot(records, Path(source), Path(destination))
        _made(records, destination)
        readonly = "readonly " if "-r" in argv else ""
        print("Create a %ssnapshot of '%s' in '%s'" % (readonly, source, destination))
    elif argv[:2] == ["subvolume", "delete"]:
        shutil.rmtree(argv[2])
        sys.stderr.write("WARNING: cannot read default subvolume id: Operation not permitted\n")
        print("Delete subvolume 999 (no-commit): '%s'" % argv[2])
    elif argv[:2] != ["property", "set"]:
        sys.stderr.write("fake btrfs: unknown command %r\n" % (argv,))
        return 2
    return 0


def _record(records: Path, argv: list[str]) -> None:
    for name, entry in (("btrfs.log", argv), ("tools.log", ["btrfs", *argv])):
        with open(records / name, "a") as log:
            log.write(json.dumps(entry) + "\n")


def _made(records: Path, subvolume: str) -> None:
    with open(records / "btrfs.subvolumes", "a") as made:
        made.write(subvolume + "\n")


def _snapshot(records: Path, source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination``, leaving each outermost nested subvolume empty and recorded."""
    nested = _nested_subvolumes(records, source)
    outermost = [sub for sub in nested if not any(other in sub.parents for other in nested)]
    omitted = set(outermost)

    def ignore(directory: str, names: list[str]) -> set[str]:
        return set(names) if Path(directory) in omitted else set()

    shutil.copytree(source, destination, symlinks=True, ignore=ignore)
    if outermost:
        with open(records / "btrfs.omitted", "a") as omitted_log:
            for sub in outermost:
                omitted_log.write(str(destination / sub.relative_to(source)) + "\n")


def _nested_subvolumes(records: Path, source: Path) -> list[Path]:
    path = records / "btrfs.subvolumes"
    if not path.exists():
        return []
    made = {Path(line) for line in path.read_text().splitlines() if line}
    return sorted(sub for sub in made if source in sub.parents and sub.is_dir())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
