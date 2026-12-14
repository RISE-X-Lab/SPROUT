"""A fake ``podman`` executable. It records each call and answers the way podman 4.9 and 6.1 answer.

It runs no container and holds no image. It answers from argv, its state files in ``$FAKE_TOOLS_DIR``,
and the knobs set by ``tests.support.tools.FakePodman`` (checked against real podman in ``test_fakes.py``):

    FAKE_PODMAN_FAIL        commands that exit 125 with an error
    FAKE_PODMAN_HANG        commands that sleep 30 s before they answer
    FAKE_PODMAN_UNKNOWN     image references unknown to `image inspect` until `pull`
    FAKE_PODMAN_USER        the OCI User of every image (default: none, so root)
    FAKE_PODMAN_STATE       what `inspect --format` reports (default "running 0")
    FAKE_PODMAN_CONTAINERS  JSON list of {name, store, created, pid?, labels?}
    FAKE_PODMAN_NETWORKS    JSON list of {name, store, created, pid?}
    FAKE_PODMAN_NET_REFUSE  `network connect`/`disconnect` refuse as already settled
    FAKE_PODMAN_GONE        `rm` reports no such container
    FAKE_PODMAN_NESTED      relative paths reported by `unshare find`
    FAKE_PODMAN_EXEC_RESULT JSON {stdout, stderr, exit_code} for `exec --preserve-fds`
    FAKE_PODMAN_EXEC_SLEEP  seconds to sleep in `exec --preserve-fds`
    FAKE_PODMAN_EXEC_PGID   PGID written to FD 3 in `exec --preserve-fds` (default "42")
"""

import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

#: What `create` and `run` print for a sandbox container.
CONTAINER_ID = "a1" * 32
#: What `create --entrypoint /bin/true` prints: the container that an image is exported from.
EXTRACTION_CONTAINER_ID = "c3" * 32
#: The size of the archive that `export` writes. `unshare tar` writes it into ``etc/extracted``.
EXPORT_BYTES = 4096
#: The creation time of each network that `network create` makes, in podman's format.
NETWORK_CREATED = "2023-11-14T22:13:20.123456789Z"
#: The labels of a pool's sandbox containers and networks (sprout_sandbox.podman_containers).
MANAGED = "sprout.managed"
STORE = "sprout.store"
PID = "sprout.pid"


def main(argv: list[str]) -> int:
    records = Path(os.environ["FAKE_TOOLS_DIR"])
    _record(records, argv)
    command = argv[0] if argv else ""
    if command in _knob_list("FAKE_PODMAN_FAIL"):
        return _error("Error: simulated %s failure" % command, 125)
    if command in _knob_list("FAKE_PODMAN_HANG"):
        time.sleep(30)
    handler = _HANDLERS.get(command)
    if handler is None:
        return _unknown(argv)
    return handler(argv, records)


def _record(records: Path, argv: list[str]) -> None:
    for name, entry in (
        ("podman.log", argv),
        ("podman.cwd.log", [argv[0] if argv else "", os.getcwd()]),
        ("tools.log", ["podman", *argv]),
    ):
        with open(records / name, "a") as log:
            log.write(json.dumps(entry) + "\n")


def _knob_list(name: str) -> list[str]:
    return [item for item in os.environ.get(name, "").split(",") if item]


def _error(message: str, code: int) -> int:
    sys.stderr.write(message + "\n")
    return code


def _unknown(argv: list[str]) -> int:
    return _error("fake podman: unknown command %r" % (argv,), 2)


def _lines(path: Path) -> set[str]:
    return set(path.read_text().splitlines()) if path.exists() else set()


def _image(argv: list[str], records: Path) -> int:
    if argv[1:2] != ["inspect"]:
        return _unknown(argv)
    target = argv[-1]
    if target in _knob_list("FAKE_PODMAN_UNKNOWN") and target not in _lines(records / "podman.pulled"):
        return _error("Error: %s: image not known" % target, 125)
    digest = hashlib.sha256(target.encode()).hexdigest()
    repository = target.split("@", 1)[0]
    if ":" in repository.rsplit("/", 1)[-1]:
        repository = repository.rsplit(":", 1)[0]
    config = {
        "Env": ["PATH=/usr/local/bin:/usr/bin", "LANG=C.UTF-8", "FOO=a=b c"],
        "WorkingDir": "/testbed",
        "User": os.environ.get("FAKE_PODMAN_USER", ""),
        "Entrypoint": None,
        "Cmd": ["python3"],
    }
    print(
        json.dumps([{"Id": digest, "RepoDigests": ["%s@sha256:%s" % (repository, digest)], "Config": config}])
    )
    return 0


def _pull(argv: list[str], records: Path) -> int:
    with open(records / "podman.pulled", "a") as pulled:
        pulled.write(argv[-1] + "\n")
    print(argv[-1])
    return 0


def _create(argv: list[str], records: Path) -> int:
    extraction = "--entrypoint" in argv and argv[argv.index("--entrypoint") + 1] == "/bin/true"
    print(EXTRACTION_CONTAINER_ID if extraction else CONTAINER_ID)
    return 0


def _export(argv: list[str], records: Path) -> int:
    sys.stdout.buffer.write(b"\0" * EXPORT_BYTES)
    return 0


def _unshare(argv: list[str], records: Path) -> int:
    if argv[1:2] == ["tar"]:
        data = sys.stdin.buffer.read()
        etc = Path(argv[argv.index("-C") + 1]) / "etc"
        etc.mkdir(parents=True, exist_ok=True)
        (etc / "extracted").write_text(str(len(data)))
    elif argv[1:2] == ["find"]:
        inode = argv[argv.index("-inum") + 1] if "-inum" in argv else "256"
        for path in _nested_subvolumes(Path(argv[2]), records, inode):
            print(path)
    elif argv[1:3] == ["btrfs", "property"]:
        pass
    elif argv[1:4] == ["btrfs", "subvolume", "delete"]:
        shutil.rmtree(argv[4])
    else:
        return _unknown(argv)
    return 0


def _nested_subvolumes(root: Path, records: Path, inode: str) -> list[Path]:
    """The directories under ``root`` with ``inode``: subvolumes (256) or omitted ones (2)."""
    record_file = "btrfs.omitted" if inode == "2" else "btrfs.subvolumes"
    named = [root / relative for relative in _knob_list("FAKE_PODMAN_NESTED")]
    made = [Path(line) for line in sorted(_lines(records / record_file))]
    found = named + [path for path in made if root in path.parents and path not in named]
    return [path for path in found if path.is_dir()]


def _rm(argv: list[str], records: Path) -> int:
    if os.environ.get("FAKE_PODMAN_GONE"):
        return _error('Error: no container with ID or name "%s" found: no such container' % argv[-1], 1)
    with open(records / "podman.removed", "a") as removed:
        removed.write(argv[-1] + "\n")
    print(argv[-1])
    return 0


def _containers() -> list[dict]:
    return json.loads(os.environ.get("FAKE_PODMAN_CONTAINERS", "[]"))


def _container_labels(container: dict) -> dict[str, str]:
    if container.get("labels") is not None:
        return dict(container["labels"])
    labels = {MANAGED: "1", STORE: container["store"]}
    if container.get("pid") is not None:
        labels[PID] = str(container["pid"])
    return labels


def _container(argv: list[str], records: Path) -> int:
    if argv[1:2] != ["exists"]:
        return _unknown(argv)
    names = {container["name"] for container in _containers()}
    return 0 if argv[-1] in names - _lines(records / "podman.removed") else 1


def _run(argv: list[str], records: Path) -> int:
    print(CONTAINER_ID)
    return 0


def _start(argv: list[str], records: Path) -> int:
    print(argv[-1])
    return 0


def _label_filters(argv: list[str]) -> set[str]:
    """The ``key=value`` of each ``--filter label=key=value`` in ``argv``."""
    return {arg.split("=", 1)[1] for arg in argv[1:] if arg.startswith("label=")}


def _matches(labels: dict[str, str], wanted: set[str]) -> bool:
    return wanted <= {"%s=%s" % item for item in labels.items()}


def _ps(argv: list[str], records: Path) -> int:
    listed = [c for c in _containers() if _matches(_container_labels(c), _label_filters(argv))]
    ids = [hashlib.sha256(c["name"].encode()).hexdigest() for c in listed]
    if "-q" in argv:
        # Without --no-trunc, podman prints each id cut to 12 characters.
        if ids:
            print("\n".join(identifier[:12] for identifier in ids))
        return 0
    entries = [
        {
            "Id": identifier,
            "Names": [container["name"]],
            "Labels": _container_labels(container),
            "Mounts": [],
            "Created": container["created"],
            "State": "running",
        }
        for identifier, container in zip(ids, listed, strict=True)
    ]
    print(json.dumps(entries))
    return 0


def _inspect(argv: list[str], records: Path) -> int:
    if "json" not in argv:
        print(os.environ.get("FAKE_PODMAN_STATE", "running 0"))
        return 0
    found = [container for container in _containers() if container["name"] == argv[-1]]
    if not found:
        return _error('Error: no such container "%s"' % argv[-1], 125)
    entry = {
        "Config": {"Labels": _container_labels(found[0])},
        "Mounts": [],
        "State": {"Status": "running"},
    }
    print(json.dumps([entry]))
    return 0


def _networks(records: Path) -> dict[str, dict]:
    state = records / "podman.networks.json"
    if state.exists():
        return json.loads(state.read_text())
    given = json.loads(os.environ.get("FAKE_PODMAN_NETWORKS", "[]"))
    result: dict[str, dict] = {}
    for net in given:
        labels = {MANAGED: "1", STORE: net["store"]}
        if net.get("pid") is not None:
            labels[PID] = str(net["pid"])
        result[net["name"]] = {"labels": labels, "created": net["created"]}
    return result


def _network(argv: list[str], records: Path) -> int:
    subcommand, name = (argv[1] if len(argv) > 1 else ""), argv[-1]
    if subcommand in ("connect", "disconnect"):
        return _network_change(subcommand, argv)
    if subcommand not in ("exists", "create", "rm", "ls"):
        return _unknown(argv)
    networks = _networks(records)
    if subcommand == "exists":
        return 0 if name in networks else 1
    if subcommand == "ls":
        wanted = _label_filters(argv)
        listed = [
            {"name": key, "driver": "bridge", "created": value["created"], "labels": value["labels"]}
            for key, value in networks.items()
            if _matches(value["labels"], wanted)
        ]
        print(json.dumps(listed))
        return 0
    if subcommand == "create":
        if name in networks:
            return _error("Error: network name %s already used: network already exists" % name, 125)
        labels = dict(argv[i + 1].split("=", 1) for i, arg in enumerate(argv) if arg == "--label")
        networks[name] = {"labels": labels, "created": NETWORK_CREATED, "options": argv[2:-1]}
    elif name not in networks:
        return _error("Error: unable to find network with name or ID %s: network not found" % name, 1)
    else:
        del networks[name]
    (records / "podman.networks.json").write_text(json.dumps(networks))
    print(name)
    return 0


def _network_change(subcommand: str, argv: list[str]) -> int:
    if not os.environ.get("FAKE_PODMAN_NET_REFUSE"):
        return 0
    if subcommand == "connect":
        message = "Error: container %s is already connected to network %s: network is already connected"
    else:
        message = "Error: container %s is not connected to network %s: network not found"
    return _error(message % (argv[-1], argv[-2]), 125)


def _logs(argv: list[str], records: Path) -> int:
    print("fake logs")
    return 0


def _cp(argv: list[str], records: Path) -> int:
    return 0


def _exec(argv: list[str], records: Path) -> int:
    if "--preserve-fds" not in argv:
        return 0
    pgid = os.environ.get("FAKE_PODMAN_EXEC_PGID", "42")
    try:
        if pgid:
            os.write(3, (pgid + "\n").encode("ascii"))
        os.close(3)
    except OSError:
        pass
    delay = os.environ.get("FAKE_PODMAN_EXEC_SLEEP")
    if delay:
        time.sleep(float(delay))
    raw = os.environ.get("FAKE_PODMAN_EXEC_RESULT")
    result = json.loads(raw) if raw else {"stdout": "ok", "stderr": "", "exit_code": 0}
    if result.get("stdout"):
        sys.stdout.write(result["stdout"])
    if result.get("stderr"):
        sys.stderr.write(result["stderr"])
    return int(result.get("exit_code", 0))


_HANDLERS = {
    "image": _image,
    "pull": _pull,
    "create": _create,
    "export": _export,
    "unshare": _unshare,
    "rm": _rm,
    "container": _container,
    "run": _run,
    "start": _start,
    "network": _network,
    "ps": _ps,
    "inspect": _inspect,
    "logs": _logs,
    "cp": _cp,
    "exec": _exec,
}

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
