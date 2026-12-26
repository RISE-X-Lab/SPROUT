"""Local M1b tests. No registry, model or worker required."""

import base64
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest
from harbor.publisher.packager import Packager

from sprout.harbor.overlay import overlay_for
from sprout_ext.host.inputs import Base, _pin_tree, pack_task, stage_task

IMAGE = "python:3.11-slim"
PIN = "docker.io/library/python@sha256:" + "a" * 64
PLATFORM = "linux/amd64"


@pytest.fixture
def task(tmp_path):
    fixture = Path(__file__).parents[1] / "fixtures/harbor/shell-task"
    return shutil.copytree(fixture, tmp_path / "source")


@pytest.mark.parametrize("kind", ["declared", "matching", "different", "dockerfile"])
def test_selection(task, kind):
    config = task / "task.toml"
    folder = task / "environment"
    dockerfile = folder / "Dockerfile"
    if kind == "declared":
        dockerfile.unlink()
    elif kind == "different":
        dockerfile.write_text("FROM builder\nWORKDIR /build\n")
    else:
        if kind == "dockerfile":
            config.write_text(config.read_text().replace(f'docker_image = "{IMAGE}"', ""))
        (folder / "data").write_bytes(b"\x00")
        dockerfile.write_text(f"# FROM unused\nFROM {IMAGE}\nCOPY data /data\nRUN cat /data\n")
    pins, bases = _pin_tree(task, PLATFORM, lambda image, platform: PIN)
    assert pins == {IMAGE: PIN}
    assert bases == [Base("environment", PIN, kind != "dockerfile", kind in ("matching", "dockerfile"))]
    if bases[0].replay:
        overlay = overlay_for(folder, PIN if bases[0].declared else None)
        assert overlay.base == PIN
        assert overlay.copies == ((folder / "data", "/data"),)
        assert overlay.runs == ("cat /data",)
    if kind == "different":
        assert dockerfile.read_text() == "FROM builder\nWORKDIR /build\n"


def test_verifier_reuses_resolution(task):
    with (task / "task.toml").open("a") as config:
        config.write(f'\n[verifier.environment]\ndocker_image = "{IMAGE}"\n')
    (task / "tests/Dockerfile").write_text(f"FROM {IMAGE}\nRUN true\n")
    calls = []

    def resolve(image, platform):
        calls.append((image, platform))
        return PIN

    _, bases = _pin_tree(task, PLATFORM, resolve)
    assert calls == [(IMAGE, PLATFORM)]
    assert bases == [Base("environment", PIN, True, True), Base("tests", PIN, True, True)]
    assert _pin_tree(task, PLATFORM, None)[1] == bases


@pytest.mark.parametrize("result", ["python:latest", PIN[:-1], PIN.replace("python", "other")])
def test_refuse_unpinned_or_wrong_repo(task, result):
    with pytest.raises(ValueError, match="digest"):
        _pin_tree(task, PLATFORM, lambda *_: result)


@pytest.mark.parametrize(
    "step", ["WORKDIR /app", "FROM another", "COPY missing /tmp", "COPY ../task.toml /x"]
)
def test_refuse_invalid_overlay(task, step):
    (task / "environment/Dockerfile").write_text(f"FROM {IMAGE}\n{step}\n")
    with pytest.raises(ValueError):
        _pin_tree(task, PLATFORM, lambda *_: PIN)


def test_detect_new_overlay_after_pin(task):
    (task / "environment/Dockerfile").write_text(f"FROM {PIN}\nRUN true\n")
    with pytest.raises(ValueError, match="overlay selection"):
        _pin_tree(task, PLATFORM, lambda *_: PIN)


def pack(task, **kwargs):
    return pack_task(task, model="scripted", platform=PLATFORM, resolve=lambda *_: PIN, **kwargs)


def test_portable_after_source_removal(task, tmp_path):
    script = task / "tests/test.sh"
    script.chmod(0o751)
    (task / "environment/empty").mkdir()
    raw = b"\x00\xff\r\n"
    (task / "environment/data").write_bytes(raw)
    (tmp_path / ".env").write_text("private-neighbor")
    before = {p.relative_to(task): p.read_bytes() for p in task.rglob("*") if p.is_file()}
    digest = Packager.compute_content_hash(task)[0]
    kwargs = dict(
        agent="mini-swe-agent", snapshots=False, message=b"\xff\x00", options={"timeout_multiplier": 2}
    )
    bundle = pack(task, **kwargs)
    assert pack(task, **kwargs) == bundle
    assert b"private-neighbor" not in bundle.payload and str(task).encode() not in bundle.payload
    assert before == {p.relative_to(task): p.read_bytes() for p in task.rglob("*") if p.is_file()}
    document = json.loads(bundle.payload)
    manifest = bundle.manifest
    assert manifest["source"]["harbor_digest"] == "sha256:" + digest
    for name, data in before.items():
        key = manifest["source"]["entries"][name.as_posix()]["digest"]
        assert base64.b64decode(document["blobs"][key]) == data
    shutil.rmtree(task)
    target = tmp_path / "worker"
    assert stage_task(bundle.payload, bundle.digest, target) == manifest
    assert manifest["source"]["tree_digest"] != manifest["execution"]["tree_digest"]
    assert manifest["execution"]["harbor_digest"] == "sha256:" + Packager.compute_content_hash(target)[0]
    assert manifest["run"] == dict(kwargs, model="scripted", platform=PLATFORM, message="/wA=")
    assert (target / "tests/test.sh").stat().st_mode & 0o777 == 0o751
    assert (target / "environment/empty").is_dir()
    assert (target / "environment/data").read_bytes() == raw
    assert PIN in (target / "task.toml").read_text()
    assert overlay_for(target / "environment", PIN).base == PIN
    with pytest.raises(FileExistsError):
        stage_task(bundle.payload, bundle.digest, target)


@pytest.mark.parametrize(
    "field", ["transport", "blob", "source", "execution", "pins", "bases", "path", "mode"]
)
def test_reject_tampering_before_publish(task, tmp_path, field):
    bundle = pack(task)
    doc = json.loads(bundle.payload)
    manifest = doc["manifest"]
    entries = manifest["source"]["entries"]
    if field == "blob":
        doc["blobs"][entries["instruction.md"]["digest"]] = "YQ=="
    elif field in ("source", "execution"):
        manifest[field]["harbor_digest"] = "sha256:" + "0" * 64
    elif field == "pins":
        manifest["pins"][IMAGE] = PIN.replace("a" * 64, "b" * 64)
    elif field == "bases":
        manifest["bases"][0]["replay"] = False
    elif field == "path":
        entries["../../escape"] = entries.pop("instruction.md")
    elif field == "mode":
        entries["tests/test.sh"]["mode"] = 0o4755
    payload = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    expected = "sha256:" + hashlib.sha256(payload).hexdigest()
    if field == "transport":
        payload += b" "
    target = tmp_path / "worker"
    with pytest.raises(ValueError):
        stage_task(payload, expected, target)
    assert not target.exists() and not (tmp_path / "escape").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory", "fifo", "ignored", "foreign"])
def test_host_files(task, tmp_path, kind):
    private = tmp_path / "other"
    private.write_bytes(b"outside")
    path = task / "environment/data"
    if kind == "symlink":
        path.symlink_to(private)
    elif kind == "hardlink":
        path.hardlink_to(private)
    elif kind == "directory":
        path.symlink_to(tmp_path)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "ignored":
        path.write_text("ignored private bytes")
        (task / ".gitignore").write_text("environment/data\n")
    else:
        (task / "personal").write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        pack(task)


@pytest.mark.parametrize("name", [".env", "tests/.env.local", "environment/.ssh", "environment/id_rsa"])
def test_private_names(task, name):
    (task / name).write_text("private")
    with pytest.raises(ValueError, match="private"):
        pack(task)


def test_credentials_and_external_options(task):
    with pytest.raises(ValueError):
        pack(task, message=b"Authorization: Bearer example")
    for options in (
        {"agent_env": {"API_KEY": "dummy"}},
        {"resume_message_file": "absent"},
        {"data": "/path/to/external"},
        {"config": ["../absent"]},
    ):
        with pytest.raises(ValueError):
            pack(task, options=options)
    (task / "environment/data").write_text('{"password": "example"}')
    with pytest.raises(ValueError, match="credential"):
        pack(task)


def test_rebuild_read_only_dockerfile_without_source_or_registry(task, tmp_path):
    config = task / "task.toml"
    config.write_text(config.read_text().replace(f'docker_image = "{IMAGE}"', ""))
    dockerfile = task / "environment/Dockerfile"
    dockerfile.write_bytes(f"FROM {IMAGE}\r\nCOPY data /in\r\nRUN cat /in\r\n".encode())
    (dockerfile.parent / "data").write_bytes(b"sample")
    dockerfile.chmod(0o444)
    bundle = pack(task)
    shutil.rmtree(task)
    path = tmp_path / "worker"
    manifest = stage_task(bundle.payload, bundle.digest, path)
    assert manifest["pins"] == {IMAGE: PIN}
    uploaded = path / "environment/Dockerfile"
    assert uploaded.stat().st_mode & 0o777 == 0o444
    assert uploaded.read_bytes() == f"FROM {PIN}\r\nCOPY data /in\r\nRUN cat /in\r\n".encode()
    overlay = overlay_for(uploaded.parent, None)
    assert overlay.copies[0][0].read_bytes() == b"sample"
    assert overlay.runs == ("cat /in",)


def test_separate_step_verifier(task, tmp_path):
    with (task / "task.toml").open("a") as config:
        config.write('\n[[steps]]\nname = "second"\n[steps.verifier.environment]\n')
    folder = task / "steps/second"
    (folder / "tests").mkdir(parents=True)
    (folder / "instruction.md").write_text("continue")
    (folder / "tests/Dockerfile").write_text("FROM alpine:3\nRUN true\n")
    other = "alpine@sha256:" + "b" * 64
    pins = {IMAGE: PIN, "alpine:3": other}
    bundle = pack_task(task, model="scripted", platform=PLATFORM, resolve=lambda image, _: pins[image])
    manifest = stage_task(bundle.payload, bundle.digest, tmp_path / "worker")
    assert manifest["pins"] == pins
    assert manifest["bases"][1] == dict(
        context="steps/second/tests", image=other, declared=False, replay=True
    )


def test_pre_pinned_task_needs_no_resolver(task):
    for path in [task / "task.toml", task / "environment/Dockerfile"]:
        path.write_text(path.read_text().replace(IMAGE, PIN))
    manifest = pack_task(task, model="scripted", platform=PLATFORM).manifest
    assert manifest["source"] == manifest["execution"]
    assert manifest["pins"] == {PIN: PIN}


@pytest.mark.parametrize("kind", ["unsupported", "missing", "absolute"])
def test_dockerfile_only_rejections(task, kind, tmp_path):
    config = task / "task.toml"
    config.write_text(config.read_text().replace(f'docker_image = "{IMAGE}"', ""))
    outside = tmp_path / "other"
    outside.write_text("other")
    step = {"unsupported": "USER app", "missing": "COPY absent /data", "absolute": f"COPY {outside} /data"}
    (task / "environment/Dockerfile").write_text(f"FROM {IMAGE}\n{step[kind]}\n")
    with pytest.raises(ValueError):
        pack(task)
