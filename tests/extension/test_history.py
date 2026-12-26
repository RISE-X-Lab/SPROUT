"""UC-6 / C8 on an isolated PostgreSQL socket with scripted core journals."""

import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from decimal import Decimal

import pytest

from sprout._run.events import CHECKPOINT_CAPTURED, FORK_ORIGIN, GATEWAY_RAW, RUN_FINISHED
from sprout._run.export import EXPORT_KEYS, export_records
from sprout._run.journal import JournalWriter, encode_json
from sprout_ext.coord.service import Forbidden, Service
from sprout_ext.coord.store import Store
from sprout_ext.rl.history import (
    Chunk,
    Conflict,
    History,
    Manifest,
    Parent,
    Uploader,
    Withheld,
    initialize_history,
)
from tests.extension.test_claims import Study

VALUE = Decimal("0.12345678901234567890123456789")


class Lab:
    def __init__(self, store, root):
        self.store = store
        self.study = Study(store)
        initialize_history(store)
        self.api = History(self.study.service, "study")
        self.worker = self.study.tokens["A"]
        self.reader = self.study.tokens["reader"]
        self.root = root
        self.leases = {}

    def start(self, run):
        task = self.study.submit(run).task_id
        grant = self.study.leases.claim(self.worker, "study", task, run)
        self.leases[run] = grant.lease
        return self.api.register(self.study.leases, self.worker, grant.lease, run)

    def seal(self, stream):
        result = self.study.leases.finish(self.worker, self.leases[stream.run], "scripted-result")
        assert result == stream.attempt

    def trial(self, run):
        return self.root / "source" / run

    def path(self, run):
        return self.trial(run) / "agent" / "trajectory.jsonl"

    def sender(self, stream, parent=None):
        return Uploader(self.api, stream, self.path(stream.run), self.root / "pending", parent)

    def publish(self, run, steps, parent=None, *, seal=True):
        stream = self.start(run)
        with JournalWriter(self.path(run), run_id=run) as writer:
            if parent:
                writer.emit(
                    FORK_ORIGIN,
                    source_trial=str(parent.trial),
                    source_run_id=parent.result.run,
                    source_step=parent.step,
                    branch_step=parent.step,
                    snapshot_id=f"s{parent.step}",
                )
            for ordinal, step in enumerate(steps, 1):
                raw(writer, step, ordinal, retry=ordinal < len(steps) and steps[ordinal] == step)
            for step in sorted(set(steps)):
                writer.emit(CHECKPOINT_CAPTURED, step=step, captured=True, snapshot_id=f"s{step}")
            writer.emit(RUN_FINISHED, status="completed")
        self.sender(stream, parent).sync(self.worker, closed=True)
        if seal:
            self.seal(stream)
        return stream

    def view(self, stream):
        return self.api.read(self.reader, stream)

    def export(self, stream):
        return self.api.export(self.reader, stream)

    def delete(self, stream, seq):
        with self.store.transaction() as db:
            assert (
                db.execute(
                    "DELETE FROM history_chunks WHERE attempt=%s AND seq=%s", (stream.attempt, seq)
                ).rowcount
                == 1
            )


@pytest.fixture
def lab(store, tmp_path):
    return Lab(store, tmp_path)


def raw(writer, step, ordinal=1, *, retry=False):
    writer.emit(
        GATEWAY_RAW,
        step=step,
        status="upstream_503" if retry else "ok",
        http_status=503 if retry else 200,
        request={"model": "scripted", "messages": [{"content": "试验"}], "scale": VALUE},
        response={"error": "retry", "ordinal": ordinal}
        if retry
        else {"choices": [{"logprob": -VALUE, "id": 2**70}], "ordinal": ordinal},
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_offline(lab, socket_dir):
    parent = lab.publish("parent", [1, 2, 2, 3])
    child = lab.publish("child", [3, 3, 4], Parent(lab.trial("parent"), parent, 2))
    path = lab.path("child")
    saved = lab.root / "local.jsonl"
    local = export_records(path, output=saved)
    assert saved.read_text() == "".join(encode_json(row) + "\n" for row in local)
    labels = {str(lab.trial(s.run)): s.attempt for s in (parent, child)}
    for record in local:
        for key in ("trial", "parent"):
            if record[key]:
                record[key] = labels[record[key]]
    line = path.read_bytes().splitlines(keepends=True)[1]
    lab.api.put(lab.worker, child, Chunk(2, line, digest(line)))
    assert "source_trial" not in lab.view(child).events[0]
    for stream in (parent, child):
        view = lab.view(stream)
        assert view.ack == view.manifest.final and not view.issues
        print(stream.run, "final", view.ack, "raw", view.manifest.raw, "stream", view.manifest.digest[:12])
    dbkeys = lab.study.keys
    shutil.rmtree(lab.root / "source")
    lab.store.close()
    with closing(Store(socket_dir)) as reopened:
        sample = History(Service(reopened, dbkeys), "study").export(lab.reader, child)
    assert len(sample.records) == len(local) == 6
    assert all(tuple(row) == EXPORT_KEYS for row in sample.records)
    assert all(row["request"]["scale"] == VALUE for row in sample.records)
    assert str(lab.root) not in encode_json(sample.records)
    assert sample.lineage == (parent, child)
    assert [i.seq for i in sample.ids] == [1, 2, 3, 2, 3, 4]
    assert len(set(sample.ids)) == 6
    assert [r["http_status"] for r in sample.records] == [200, 503, 200, 503, 200, 200]
    occurrences = {}
    for actual, expected, key in zip(sample.records, local, sample.ids, strict=True):
        payload = encode_json(actual).encode()
        assert payload == encode_json(expected).encode()
        assert key.stream.run == actual["run_id"]
        step = actual["step"]
        occurrences[step] = occurrences.get(step, 0) + 1
        print(
            key.stream.run,
            "step",
            actual["step"],
            "seq",
            key.seq,
            "occurrence",
            occurrences[step],
            "http",
            actual["http_status"],
            "local=central",
            digest(encode_json([actual["request"], actual["response"]]).encode())[:12],
        )
    print("source=removed replay=identical records=6 fields=12 equal=true")


def test_incremental(lab, monkeypatch):
    stream = lab.start("tail")
    path = lab.path("tail")
    with JournalWriter(path, run_id="tail") as writer:
        raw(writer, 1)
        raw(writer, 2)
        writer.emit(RUN_FINISHED, status="completed")
    a, b, c = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(a + b[:-1])
    sender = lab.sender(stream)
    assert sender.sync(lab.worker) == 1
    assert sender.pin.samefile(path)
    assert lab.view(stream).issues and lab.view(stream).manifest is None
    with path.open("ab") as fh:
        fh.write(b"\n" + c)
    original = lab.api.put
    sent = []

    def lose(token, target, item):
        original(token, target, item)
        if isinstance(item, Chunk):
            sent.append(item.seq)
            if item.seq == 2:
                raise ConnectionError

    monkeypatch.setattr(lab.api, "put", lose)
    with pytest.raises(ConnectionError):
        sender.sync(lab.worker, closed=True)
    assert sender.pin.exists()
    path.unlink()
    assert lab.sender(stream).sync(lab.worker, closed=True) == 3
    assert sent == [2, 3] and not sender.pin.exists()
    view = lab.view(stream)
    assert view.ack == 3 and view.manifest == Manifest(3, 2, digest(a + b + c)) and not view.issues
    print("partial_ack=1 lost_reply=2 resumed=3 pin=released raw=2 final=3 sha256=verified")


@pytest.mark.parametrize("seq", [2, 5], ids=["middle", "tail"])
def test_gap(lab, seq):
    stream = lab.publish("gap", [1, 2])
    lab.delete(stream, seq)
    view = lab.view(stream)
    assert view.ack == seq - 1 and view.gaps == ((seq, seq),) and len(view.events) == 4
    with pytest.raises(Withheld, match="gap"):
        lab.export(stream)
    lab.sender(stream).sync(lab.worker, closed=True)
    assert len(lab.export(stream).records) == 2
    print("ack", view.ack, "missing", view.gaps, "readable=4 withheld=true repaired=2")


def test_replay(lab):
    stream = lab.publish("replay", [1])
    line = lab.path("replay").read_bytes().splitlines(keepends=True)[0]
    item = Chunk(1, line, digest(line))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: lab.api.put(lab.worker, stream, item), range(8)))
    assert len(lab.export(stream).records) == 1
    other = line.replace(b"scripted", b"modified")
    with pytest.raises(Conflict):
        lab.api.put(lab.worker, stream, Chunk(1, other, digest(other)))
    assert lab.view(stream).events[0]["request"]["model"] == "scripted"
    with pytest.raises(Withheld, match="conflict"):
        lab.export(stream)
    print("parallel_replays=8 original=kept conflict=flagged sample=withheld")


def test_ancestor_limit(lab):
    a = lab.publish("first", [1, 2, 3])
    b = lab.publish("second", [4], Parent(lab.trial("first"), a, 3))
    c = lab.publish("third", [2, 3], Parent(lab.trial("second"), b, 1))
    expected = export_records(lab.path("third"))
    rows = lab.export(c).records
    order = [(r["run_id"], r["step"]) for r in rows]
    assert order == [(r["run_id"], r["step"]) for r in expected] == [("first", 1), ("third", 2), ("third", 3)]
    lab.delete(a, 2)
    with pytest.raises(Withheld, match="gap"):
        lab.export(c)
    print("limits=3,1 selected=first:1,third:2,third:3 ancestor_gap=withheld")


def test_usage(lab):
    stream = lab.publish("tokens", [1, 1])
    ids = lab.export(stream).ids
    receipts = {ids[0]: {"input": 0, "output": 5}}
    api = History(lab.study.service, "study", usage=lambda db, key: receipts.get(key))

    def sample():
        return api.export(lab.reader, stream, requested=("input", "output"))

    for receipt in (None, {"input": 4}, {"input": 4, "output": -1}):
        receipts[ids[1]] = receipt
        with pytest.raises(Withheld, match="usage"):
            sample()
    receipts[ids[1]] = {"input": 4, "output": 2}
    assert sample().usage == receipts
    print("missing=withheld partial=withheld invalid=withheld receipts=2 zero=preserved")


def test_audit(lab):
    stream = lab.publish("late", [1], seal=False)
    with lab.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (stream.attempt,))
    assert lab.view(stream).ack == 3
    with pytest.raises(Withheld, match="accepted"):
        lab.export(stream)
    with pytest.raises(Forbidden):
        lab.api.read(lab.worker, stream)
    with pytest.raises(Forbidden):
        lab.api.put(lab.study.tokens["B"], stream, lab.view(stream).manifest)
    with pytest.raises(Forbidden):
        lab.api.read(lab.reader, replace(stream, run="other"))
    print("unsealed=audit-only wrong_role=denied other_worker=denied wrong_run=denied")


def test_changed_prefix(lab):
    stream = lab.start("prefix")
    path = lab.path("prefix")
    with JournalWriter(path, run_id="prefix") as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED, status="completed")
    sender = lab.sender(stream)
    assert sender.sync(lab.worker) == 2
    lab.seal(stream)
    with pytest.raises(Withheld, match="open tail"):
        lab.export(stream)
    path.write_bytes(path.read_bytes().replace(b"scripted", b"modified"))
    with pytest.raises(Conflict):
        sender.sync(lab.worker, closed=True)
    assert sender.pin.exists() and "conflict" in lab.view(stream).issues
    print("open_tail=withheld changed_prefix=quarantined pin=retained")


def test_incremental_io(lab, monkeypatch):
    from sprout_ext.rl import history

    stream = lab.start("follow")
    sender = lab.sender(stream)
    visited = []
    decode = history._decode

    def observe(body, run, seq):
        visited.append(seq)
        return decode(body, run, seq)

    with JournalWriter(lab.path("follow"), run_id="follow") as writer:
        raw(writer, 1)
        assert sender.sync(lab.worker) == 1
        monkeypatch.setattr(history, "_decode", observe)
        raw(writer, 2)
        assert sender.sync(lab.worker) == 2
        assert 1 not in visited
        writer.emit(RUN_FINISHED, status="completed")
    assert sender.sync(lab.worker, closed=True) == 3
    print("ack=1 appended=2 prefix_decodes=0 verified_end=3")


def test_terminal(lab):
    stream = lab.start("closed")
    path = lab.path("closed")
    with JournalWriter(path, run_id="closed") as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED, status="completed")
    original = path.read_bytes()
    path.write_bytes(original[:-1])
    sender = lab.sender(stream)
    with pytest.raises(ValueError, match="truncated"):
        sender.sync(lab.worker, closed=True)
    assert lab.view(stream).manifest is None and sender.pin.exists()
    path.write_bytes(original.splitlines(keepends=True)[0])
    sender.sync(lab.worker, closed=True)
    lab.seal(stream)
    assert sender.pin.exists()
    with pytest.raises(Withheld, match="terminal"):
        lab.export(stream)
    print("partial_close=rejected manifest_without_terminal=withheld pin=retained")


def test_manifest(lab):
    stream = lab.publish("end", [1])
    manifest = lab.view(stream).manifest
    lab.api.put(lab.worker, stream, manifest)
    assert len(lab.export(stream).records) == 1
    with lab.store.transaction() as db:
        db.execute("UPDATE history_streams SET raw_count=2 WHERE attempt=%s", (stream.attempt,))
    with pytest.raises(Withheld, match="manifest mismatch"):
        lab.export(stream)
    with lab.store.transaction() as db:
        db.execute(
            "UPDATE history_streams SET raw_count=1, stream_hash='bad' WHERE attempt=%s", (stream.attempt,)
        )
    with pytest.raises(Withheld, match="manifest mismatch"):
        lab.export(stream)
    with pytest.raises(Conflict):
        lab.api.put(lab.worker, stream, manifest)
    print("replay=unchanged count_mismatch=withheld hash_mismatch=withheld conflict=flagged")


def test_steps(lab):
    for run, steps in [("gapstep", [1, 3]), ("backward", [1, 2, 1]), ("empty", [])]:
        stream = lab.publish(run, steps)
        with pytest.raises(Withheld, match="step|no raw"):
            lab.export(stream)
    print("step_gap=withheld reversal=withheld empty=withheld")


def test_invalid_chunk(lab):
    stream = lab.start("raw")
    with JournalWriter(lab.path("raw"), run_id="raw") as writer:
        writer.emit(GATEWAY_RAW, step=1, request={}, status="ok", http_status=200)
        writer.emit(RUN_FINISHED, status="completed")
    line = lab.path("raw").read_bytes().splitlines(keepends=True)[0]
    for bad in (
        Chunk(1, line, "wrong"),
        Chunk(2, line, digest(line)),
        Chunk(1, line + line, digest(line + line)),
    ):
        with pytest.raises(ValueError):
            lab.api.put(lab.worker, stream, bad)
    assert lab.view(stream).ack == 0
    lab.sender(stream).sync(lab.worker, closed=True)
    lab.seal(stream)
    with pytest.raises(Withheld, match="raw"):
        lab.export(stream)
    with lab.store.transaction() as db:
        db.execute(
            "UPDATE history_chunks SET body=%s WHERE attempt=%s AND seq=1", (b"broken", stream.attempt)
        )
    assert lab.view(stream).gaps == ((1, 1),)
    with pytest.raises(Withheld, match="corrupt"):
        lab.export(stream)
    print("bad_hash=denied wrong_sequence=denied multiline=denied missing_response=withheld corrupt=withheld")


def test_edge(lab):
    a = lab.publish("origin", [1])
    binding = Parent(lab.trial("origin"), a, 1)
    b = lab.publish("branch", [2], binding)
    for wrong in [
        replace(binding, trial=lab.root / "other"),
        replace(binding, step=2),
        replace(binding, result=replace(a, run="wrong")),
    ]:
        with pytest.raises(Withheld, match="fork"):
            lab.sender(b, wrong).sync(lab.worker, closed=True)
    with lab.store.transaction() as db:
        db.execute("UPDATE submitted_tasks SET state='leased' WHERE task_id=%s", (lab.leases[a.run].task,))
    with pytest.raises(Withheld, match="edge"):
        lab.export(b)
    print("path=denied step=denied run=denied missing_accepted_parent=withheld")


def test_cycle(lab):
    stream = lab.start("loop")
    lab.seal(stream)
    with JournalWriter(lab.path("loop"), run_id="loop") as writer:
        writer.emit(FORK_ORIGIN, source_result=stream.attempt, source_run_id="loop", source_step=1)
        raw(writer, 2)
        writer.emit(RUN_FINISHED, status="completed")
    data = lab.path("loop").read_bytes()
    for seq, line in enumerate(data.splitlines(keepends=True), 1):
        lab.api.put(lab.worker, stream, Chunk(seq, line, digest(line)))
    lab.api.put(lab.worker, stream, Manifest(3, 1, digest(data)))
    with pytest.raises(Withheld, match="cycle"):
        lab.export(stream)
    print("self_edge=detected cycle=withheld")


def test_late_upload(lab):
    stream = lab.start("archive")
    with JournalWriter(lab.path("archive"), run_id="archive") as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED, status="completed")
    with lab.store.transaction() as db:
        db.execute("UPDATE task_leases SET expires_at=0 WHERE attempt=%s", (stream.attempt,))
    assert lab.sender(stream).sync(lab.worker, closed=True) == 2
    assert len(lab.view(stream).events) == 2
    with pytest.raises(Withheld, match="accepted"):
        lab.export(stream)
    print("expired=archived events=2 winner=absent sample=withheld")


def test_unverified_end(lab):
    stream = lab.start("end")
    with JournalWriter(lab.path("end"), run_id="end") as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED)
    lab.sender(stream).sync(lab.worker, closed=True)
    lab.seal(stream)
    with pytest.raises(Withheld, match="terminal"):
        lab.export(stream)
    print("finished_without_status=withheld")


def test_out_of_order(lab):
    stream = lab.start("order")
    with JournalWriter(lab.path("order"), run_id="order") as writer:
        raw(writer, 1)
        raw(writer, 2)
        writer.emit(RUN_FINISHED, status="completed")
    body = lab.path("order").read_bytes()
    lines = body.splitlines(keepends=True)
    lab.api.put(lab.worker, stream, Manifest(3, 2, digest(body)))
    lab.seal(stream)
    for seq, ack, gaps in [(3, 0, ((1, 2),)), (1, 1, ((2, 2),)), (2, 3, ())]:
        line = lines[seq - 1]
        lab.api.put(lab.worker, stream, Chunk(seq, line, digest(line)))
        view = lab.view(stream)
        assert (view.ack, view.gaps) == (ack, gaps)
        if gaps:
            with pytest.raises(Withheld, match="gap"):
                lab.export(stream)
    assert len(lab.export(stream).records) == 2
    print("received=3,1,2 contiguous=0,1,3 gaps=1-2,2,none delivered_records=2")


def _damage(lab, stream, seq):
    with lab.store.transaction() as db:
        assert (
            db.execute(
                "UPDATE history_chunks SET body=set_byte(body,0,33) WHERE attempt=%s AND seq=%s",
                (stream.attempt, seq),
            ).rowcount
            == 1
        )


@pytest.mark.parametrize("total,broken", [(2, 1), (4, 2)], ids=["first", "middle"])
def test_repair_from_pin(lab, monkeypatch, total, broken):
    stream = lab.start("resume")
    path = lab.path(stream.run)
    with JournalWriter(path, run_id=stream.run) as writer:
        for step in range(1, total):
            raw(writer, step)
        writer.emit(RUN_FINISHED, status="completed")
    original = path.read_bytes()
    assert lab.sender(stream).sync(lab.worker) == total
    _damage(lab, stream, broken)
    path.unlink()
    lab.seal(stream)
    before = lab.view(stream)
    assert before.gaps == ((broken, broken),)
    with pytest.raises(Withheld, match="corrupt"):
        lab.export(stream)
    sent = []
    put = lab.api.put

    def observe(token, target, item):
        if isinstance(item, Chunk):
            sent.append(item.seq)
        put(token, target, item)

    monkeypatch.setattr(lab.api, "put", observe)
    confirmed = len(lab.api.confirmed(lab.worker, stream))
    fresh = lab.sender(stream)
    assert fresh.pin.read_bytes() == original
    ack = fresh.sync(lab.worker, closed=True)
    after = lab.view(stream)
    print(
        "reader_before",
        before.ack,
        "confirmed",
        confirmed,
        "sent",
        sent,
        "returned",
        ack,
        "reader_after",
        after.ack,
        "pinned",
        fresh.pin.exists(),
    )
    assert confirmed == before.ack == broken - 1
    assert sent == list(range(broken, total + 1))
    assert ack == after.ack == total and not after.issues and not fresh.pin.exists()
    assert after.manifest == Manifest(total, total - 1, digest(original))
    assert len(lab.export(stream).records) == total - 1
    with lab.store.transaction() as db:
        rows = db.execute(
            "SELECT body,digest FROM history_chunks WHERE attempt=%s ORDER BY seq", (stream.attempt,)
        ).fetchall()
    assert rows == [(line, digest(line)) for line in original.splitlines(keepends=True)]


@pytest.mark.parametrize("closed", [False, True], ids=["poll", "close"])
def test_damage_during_sync(lab, monkeypatch, closed):
    stream = lab.start("race")
    path = lab.path(stream.run)
    with JournalWriter(path, run_id=stream.run) as writer:
        raw(writer, 1)
        raw(writer, 2)
        writer.emit(RUN_FINISHED, status="completed")
    sender = lab.sender(stream)
    put = lab.api.put

    def damage_after_commit(token, target, item):
        put(token, target, item)
        if (closed and isinstance(item, Manifest)) or (
            not closed and isinstance(item, Chunk) and item.seq == 3
        ):
            _damage(lab, stream, 2)

    with monkeypatch.context() as m:
        m.setattr(lab.api, "put", damage_after_commit)
        ack = sender.sync(lab.worker, closed=closed)
    reader = lab.view(stream)
    print("closed", closed, "returned", ack, "reader", reader.ack, "pinned", sender.pin.exists())
    assert ack == reader.ack == 1 and sender.pin.exists()
    path.unlink()
    assert sender.sync(lab.worker) == lab.view(stream).ack == 3
    assert sender.pin.exists()
    assert sender.sync(lab.worker, closed=True) == 3 and not sender.pin.exists()
    print("live_retry=3 verified_close=3 pin=released")


def test_repair_conflict(lab):
    stream = lab.start("conflict")
    path = lab.path(stream.run)
    with JournalWriter(path, run_id=stream.run) as writer:
        raw(writer, 1)
        writer.emit(RUN_FINISHED, status="completed")
    sender = lab.sender(stream)
    assert sender.sync(lab.worker) == 2
    original = path.read_bytes().splitlines(keepends=True)[0]
    _damage(lab, stream, 1)
    path.unlink()
    damaged = b"!" + original[1:]
    with pytest.raises(Conflict):
        lab.api.put(lab.worker, stream, Chunk(1, damaged, digest(damaged)))
    view = lab.view(stream)
    assert "conflict" in view.issues and view.ack == 0 and sender.pin.exists()
    with lab.store.transaction() as db:
        assert db.execute(
            "SELECT body,digest FROM history_chunks WHERE attempt=%s AND seq=1", (stream.attempt,)
        ).fetchone() == (damaged, digest(original))
    print("stored_body_replayed=true original_digest=unchanged conflict=quarantined ack=0 pin=retained")


def test_m2g_live_offline():
    from tests.extension import hosts

    hosts.configuration()
    with hosts.recovery("offline") as gate:
        baseline = gate.baseline()
        branch = gate.queue()
        assert gate.proof(branch)
        child = gate.resume(branch, baseline)
        gate.replay(child)
        with gate.offline():
            gate.compare(baseline, child)
            for part in ("middle", "tail"):
                gate.withhold(child, part)
