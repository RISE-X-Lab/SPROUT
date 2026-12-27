"""The snapshot prototype keeps every restore exact, or fails with an error.

These tests need no root. The parts that mount, freeze or clone run in virtual machines
through ``ops/k8s_snapshots/vm/run.sh``.
"""

from __future__ import annotations

import errno
import random
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from ops.k8s_snapshots import freezer, guard
from ops.k8s_snapshots.blockdev import EXTENT_UNWRITTEN, Extent, changed_ranges
from ops.k8s_snapshots.format import CorruptObject, SnapshotError, root_key
from ops.k8s_snapshots.publisher import DiskTable, Publisher, load_root, load_table
from ops.k8s_snapshots.reader import ChunkReader, check_packs
from ops.k8s_snapshots.s3sim import SimulatedS3
from ops.k8s_snapshots.sandbox import SandboxDisk
from ops.k8s_snapshots.store import ObjectMissing, Store, StoreUnavailable

CHUNK = 4096
CHUNKS = 600


@pytest.fixture
def server(tmp_path: Path) -> Iterator[SimulatedS3]:
    directory = tmp_path / "store"
    directory.mkdir()
    server = SimulatedS3(("127.0.0.1", 0), directory)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


def client(server: SimulatedS3, retry_for: float = 5) -> Store:
    return Store("http://127.0.0.1:%d/bucket" % server.server_address[1], retry_for=retry_for)


def read_disk(store: Store, root: str, cache: Path) -> bytes:
    """Rebuild a disk from its root digest alone."""
    loaded = load_root(store, root)
    reader = ChunkReader(store, load_table(store, loaded), loaded.chunk_size, cache)
    return reader.read(0, loaded.disk_size)


def pack_paths(server: SimulatedS3) -> list[Path]:
    return sorted((server.directory / "bucket" / "packs").iterdir())


def publish_random(server: SimulatedS3, tmp_path: Path) -> tuple[Store, str]:
    disk = tmp_path / "disk"
    disk.write_bytes(random.Random(1).randbytes(CHUNK * CHUNKS))
    store = client(server)
    published, _ = Publisher(store, chunk_size=CHUNK).publish_image(disk)
    return store, published.root


def test_every_step_restores_exactly_after_random_changes(server: SimulatedS3, tmp_path: Path) -> None:
    choose = random.Random(7)
    content = bytearray(CHUNK * CHUNKS)
    disk, publisher, table = tmp_path / "disk", Publisher(client(server), chunk_size=CHUNK), DiskTable()
    steps: dict[str, bytes] = {}
    for _ in range(12):
        ranges = []
        for _ in range(choose.randrange(1, 6)):
            start = choose.randrange(0, len(content) - 1)
            end = min(len(content), start + choose.choice([10, CHUNK, CHUNK * 40]))
            # Zeros make holes, and a copied range makes duplicate chunks.
            source = choose.choice(
                [bytes(end - start), choose.randbytes(end - start), content[: end - start]]
            )
            content[start:end] = source
            ranges.append((start, end))
        disk.write_bytes(content)
        published, table = publisher.publish(disk, ranges, table)
        steps[published.root] = bytes(content)

    for i, (root, expected) in enumerate(steps.items()):
        assert read_disk(client(server), root, tmp_path / f"cache{i}") == expected


def test_an_unchanged_range_sends_only_a_root(server: SimulatedS3, tmp_path: Path) -> None:
    disk = tmp_path / "disk"
    disk.write_bytes(random.Random(2).randbytes(CHUNK * CHUNKS))
    publisher = Publisher(client(server), chunk_size=CHUNK)
    first, table = publisher.publish_image(disk)

    again, _ = publisher.publish(disk, [(0, CHUNK * 50)], table)

    assert (again.new_raw, again.packs, again.root) == (0, 0, first.root)


def test_a_second_disk_with_the_same_content_sends_no_chunks(server: SimulatedS3, tmp_path: Path) -> None:
    publisher = Publisher(client(server), chunk_size=CHUNK)
    data = random.Random(3).randbytes(CHUNK * 20)
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(data)
    second.write_bytes(bytes(CHUNK) + data)
    publisher.publish_image(first)

    published, _ = publisher.publish_image(second)

    assert (published.new_raw, published.reused) == (0, len(data))
    assert read_disk(client(server), published.root, tmp_path / "cache") == second.read_bytes()


def test_a_cut_upload_is_retried_and_leaves_no_partial_object(server: SimulatedS3, tmp_path: Path) -> None:
    server.controls["cut_puts"] = 2
    store, root = publish_random(server, tmp_path)

    assert read_disk(store, root, tmp_path / "cache") == (tmp_path / "disk").read_bytes()
    assert not [path for path in server.directory.rglob(".*")]


def test_no_root_appears_while_the_store_rejects_packs(server: SimulatedS3, tmp_path: Path) -> None:
    disk = tmp_path / "disk"
    disk.write_bytes(random.Random(4).randbytes(CHUNK * 8))
    server.controls["down"] = 1

    with pytest.raises(StoreUnavailable):
        Publisher(client(server, retry_for=0.2), chunk_size=CHUNK).publish_image(disk)

    assert not list(server.directory.rglob("roots"))


def test_a_deleted_pack_is_found_before_the_mount(server: SimulatedS3, tmp_path: Path) -> None:
    store, root = publish_random(server, tmp_path)
    loaded = load_root(store, root)
    table = load_table(store, loaded)
    pack_paths(server)[0].unlink()

    with pytest.raises(ObjectMissing):
        check_packs(store, table)
    with pytest.raises(ObjectMissing):
        ChunkReader(store, table, CHUNK, tmp_path / "cache").read(0, CHUNK * CHUNKS)


def test_a_damaged_chunk_is_an_error_and_its_neighbours_still_read(
    server: SimulatedS3, tmp_path: Path
) -> None:
    store, root = publish_random(server, tmp_path)
    table = load_table(store, load_root(store, root))
    pack = pack_paths(server)[0]
    victim = table.get(5)
    assert victim is not None
    data = bytearray(pack.read_bytes())
    data[victim.offset + 9] ^= 1
    pack.write_bytes(data)
    reader = ChunkReader(store, table, CHUNK, tmp_path / "cache")

    with pytest.raises(CorruptObject):
        reader.read(CHUNK * 5, CHUNK)

    assert reader.read(CHUNK * 4, CHUNK) == (tmp_path / "disk").read_bytes()[CHUNK * 4 : CHUNK * 5]


def test_a_damaged_local_cache_is_fetched_again(server: SimulatedS3, tmp_path: Path) -> None:
    store, root = publish_random(server, tmp_path)
    expected = (tmp_path / "disk").read_bytes()
    cache = tmp_path / "cache"
    assert read_disk(store, root, cache) == expected
    for path in [path for path in cache.rglob("*") if path.is_file()][:50]:
        path.write_bytes(path.read_bytes()[:-1] + b"?")

    assert read_disk(store, root, cache) == expected


def test_a_damaged_root_or_segment_is_an_error(server: SimulatedS3, tmp_path: Path) -> None:
    store, root = publish_random(server, tmp_path)
    loaded = load_root(store, root)
    segment = loaded.segments[0]
    pack = server.directory / "bucket" / "packs" / segment.pack.hex()
    data = bytearray(pack.read_bytes())
    data[segment.offset + 3] ^= 1
    pack.write_bytes(data)
    with pytest.raises(CorruptObject):
        load_table(store, loaded)

    server.damage("bucket/" + root_key(root), "flip")
    with pytest.raises(CorruptObject):
        load_root(store, root)


def test_changed_ranges_match_a_block_by_block_comparison() -> None:
    choose = random.Random(11)

    def extents() -> list[Extent]:
        found: list[Extent] = []
        position = 0
        while position < 60:
            length = choose.randrange(1, 8)
            if choose.random() < 0.75:
                place = choose.choice([1000 + position, 2000 + position, None])
                found.append((position, position + length, place, choose.choice([0, 0, EXTENT_UNWRITTEN])))
            position += length
        return found

    def block(found: list[Extent], at: int) -> tuple[int, int] | str | None:
        for start, end, place, flags in found:
            if start <= at < end:
                return "unsettled" if place is None else (place + at - start, flags)
        return None

    for _ in range(300):
        old, new = extents(), extents()
        ranges = changed_ranges(old, new)
        changed = {at for start, end in ranges for at in range(start, end)}
        for at in range(70):
            before, after = block(old, at), block(new, at)
            assert (at in changed) == (before != after or "unsettled" in (before, after)), (old, new, at)


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the kernel calls of a snapshot. The list ends with "thaw" when all is well."""
    calls: list[str] = []
    monkeypatch.setattr(freezer, "syncfs", lambda fd: calls.append("sync"))
    monkeypatch.setattr(freezer, "freeze", lambda fd: calls.append("freeze"))
    monkeypatch.setattr(freezer, "thaw", lambda fd: not calls.append("thaw"))
    return calls


def test_a_clone_is_taken_between_freeze_and_thaw(frozen: list[str], tmp_path: Path) -> None:
    freezer.frozen_clone(0, 0, str(tmp_path / "clone"), lambda source, target: frozen.append("clone"))

    assert frozen == ["sync", "freeze", "clone", "thaw"]


def test_a_failed_clone_still_thaws(frozen: list[str], tmp_path: Path) -> None:
    def fail(source: int, target: int) -> None:
        raise OSError("no space")

    with pytest.raises(OSError, match="no space"):
        freezer.frozen_clone(0, 0, str(tmp_path / "clone"), fail)

    assert frozen == ["sync", "freeze", "thaw"]


def test_a_clone_is_rejected_when_something_else_thawed_first(
    frozen: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(freezer, "thaw", lambda fd: False)

    with pytest.raises(freezer.FreezeFailed):
        freezer.frozen_clone(0, 0, str(tmp_path / "clone"), lambda source, target: None)


FREEZE = "print('{}', flush=True)\n"


@pytest.mark.parametrize(
    "behaviour",
    ["import os; os._exit(1)", FREEZE + "import os; os._exit(1)", FREEZE + "import time; time.sleep(60)"],
)
def test_the_agent_thaws_when_its_helper_dies_or_hangs(
    behaviour: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    thaws: list[int] = []
    monkeypatch.setattr(freezer, "thaw", lambda fd: bool(thaws.append(fd)))
    script = tmp_path / "helper.py"
    script.write_text("import sys\nprint('{}', flush=True)\nsys.stdin.readline()\n" + behaviour)
    helper = (sys.executable, str(script))
    agent = freezer.Freezer(tmp_path, script, deadline=2, helper=helper, notes=tmp_path / "notes")

    with pytest.raises(freezer.FreezeFailed):
        agent.clone_to(tmp_path / "clone")

    assert thaws
    assert agent.helper_pid is None
    agent.close()


def test_a_long_write_out_does_not_use_up_the_freeze_deadline(tmp_path: Path) -> None:
    """Both lines arrive in one write, so the agent must not wait for a second one."""
    script = tmp_path / "helper.py"
    answer = '{"sync": 900, "frozen": 1, "clone": 1}'
    slow_sync = f"import time; time.sleep(0.9)\nprint('{{}}\\n{answer}', flush=True)"
    script.write_text("import sys\nprint('{}', flush=True)\nsys.stdin.readline()\n" + slow_sync)
    helper = (sys.executable, str(script))
    agent = freezer.Freezer(tmp_path, script, deadline=0.5, helper=helper, notes=tmp_path / "notes")

    assert agent.clone_to(tmp_path / "clone").sync == 900

    agent.close()


def test_a_failed_write_back_is_final(
    server: SimulatedS3, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The kernel reports it once, so a second attempt would accept a clone without the data."""
    stopped: list[int] = []
    monkeypatch.setattr(freezer, "NOTES", tmp_path / "notes")
    monkeypatch.setattr(freezer, "shut_down", stopped.append)
    script = tmp_path / "helper.py"
    lost, valid = '{"lost": "write-back failed"}', '{"sync": 1, "frozen": 1, "clone": 1}'
    answers = (
        f"for answer in ('{lost}', '{valid}'):\n    sys.stdin.readline()\n    print(answer, flush=True)\n"
    )
    script.write_text("import sys\nprint('{}', flush=True)\n" + answers)
    for name in ("mnt", "steps"):
        (tmp_path / name).mkdir()
    helper = (sys.executable, str(script))
    disk = SandboxDisk(tmp_path, Publisher(client(server)), helper=helper)

    for step in (1, 2):
        with pytest.raises(freezer.WriteLost):
            disk.snapshot(step)

    assert len(stopped) == 1
    assert disk.local_steps() == []
    disk.close(unmount_disk=False)


def test_a_write_back_error_is_told_apart_from_a_busy_freeze() -> None:
    def fail(code: int) -> Callable[[int], None]:
        def call(fd: int) -> None:
            raise OSError(code, "failed")

        return call

    with pytest.raises(freezer.WriteLost):
        freezer.write_out(fail(errno.EIO), 0)
    with pytest.raises(OSError, match="failed"):
        freezer.write_out(fail(errno.EBUSY), 0)


def test_waits_end_when_the_disk_closes(
    server: SimulatedS3, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(freezer, "NOTES", tmp_path / "notes")
    for name in ("mnt", "steps"):
        (tmp_path / name).mkdir()
    disk = SandboxDisk(tmp_path, Publisher(client(server)))
    threading.Timer(0.2, disk.close, kwargs={"unmount_disk": False}).start()

    with pytest.raises(SnapshotError, match="closed"):
        disk.wait_durable(1, 30)


def test_a_full_cache_volume_does_not_stop_reads(
    server: SimulatedS3, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store, root = publish_random(server, tmp_path)

    def full(path: Path, data: bytes) -> int:
        raise OSError(errno.ENOSPC, "no space")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", full)
        found = read_disk(store, root, tmp_path / "cache")

    assert found == (tmp_path / "disk").read_bytes()


def test_the_guard_thaws_only_past_the_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    thaws: list[Path] = []
    monkeypatch.setattr(guard.Freezer, "recover", lambda mount: not thaws.append(mount))
    guard.write_note(tmp_path / "late.json", "/late", -1)
    guard.write_note(tmp_path / "running.json", "/running", 60)

    assert guard.sweep(tmp_path) == ["/late"]

    assert thaws == [Path("/late")]
    assert [note.name for note in tmp_path.iterdir()] == ["running.json"]


def test_the_guard_survives_a_broken_disk_and_keeps_the_note_of_a_slow_freeze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def recover(mount: Path) -> bool:
        if mount == Path("/broken"):
            raise OSError(errno.EIO, "broken")
        return False

    monkeypatch.setattr(guard.Freezer, "recover", recover)
    for name in ("broken", "slow"):
        guard.write_note(tmp_path / f"{name}.json", f"/{name}", -1)

    assert guard.sweep(tmp_path) == []

    assert len(list(tmp_path.iterdir())) == 2


def test_a_short_range_answer_is_an_error(server: SimulatedS3) -> None:
    store = client(server)
    store.put("short", b"abc")

    with pytest.raises(SnapshotError, match="3 of 10 bytes"):
        store.get("short", 0, 10)
