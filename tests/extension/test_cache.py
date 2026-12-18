"""Local UC-2 fixtures. All images, worker ids and registry responses are synthetic."""

import asyncio
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from sprout.harbor.overlay import overlay_for
from sprout_ext.cache import Cache, CacheError, Image, Observation, Poll, choose_worker, required_images
from sprout_ext.inputs import pack_task, stage_task
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_pool import PodmanPool

PIN = "docker.io/library/python@sha256:" + "a" * 64
IMAGE = Image(PIN, "linux/amd64")
ID = "b" * 64


@pytest.mark.parametrize("kind", ["declared", "matching", "different", "dockerfile"])
def test_selected_bases_and_replay(tmp_path, kind):
    task = shutil.copytree(Path(__file__).parents[1] / "fixtures/harbor/shell-task", tmp_path / "source")
    config = task / "task.toml"
    dockerfile = task / "environment/Dockerfile"
    if kind == "declared":
        dockerfile.unlink()
    elif kind == "different":
        dockerfile.write_text("FROM builder\nWORKDIR /build\n")
    else:
        if kind == "dockerfile":
            config.write_text(config.read_text().replace('docker_image = "python:3.11-slim"', ""))
        (dockerfile.parent / "data").write_text("local")
        dockerfile.write_text("FROM python:3.11-slim\nCOPY data /data\nRUN cat /data\n")
    with config.open("a") as f:
        f.write('\n[verifier.environment]\ndocker_image = "python:3.11-slim"\n')
    bundle = pack_task(task, model="scripted", platform=IMAGE.platform, resolve=lambda *_: PIN)
    root = tmp_path / "execution"
    manifest = stage_task(bundle.payload, bundle.digest, root)
    assert len(manifest["bases"]) == 2
    assert required_images(manifest) == (IMAGE,)
    overlay = overlay_for(root / "environment", None if kind == "dockerfile" else PIN)
    if kind in {"matching", "dockerfile"}:
        assert overlay.base == PIN
        assert overlay.copies == ((root / "environment/data", "/data"),)
        assert overlay.runs == ("cat /data",)
    else:
        assert overlay is None
    print(kind, bundle.digest, "replay", bool(overlay))


def test_warm_then_oldest_and_lone_cold():
    cold = Poll("A", 11, True, True, None, (Observation(IMAGE, 11, "absent"),))
    warm = Poll("B", 12, True, True, None, (Observation(IMAGE, 11, "ready", ID),))
    polls = [cold, warm, replace(warm, worker="C", polled_at=13)]
    placement = choose_worker((IMAGE,), polls, now=14, ttl=5)
    assert placement.worker == "B"
    assert [c.coverage for c in placement.candidates] == [("absent",), ("ready",), ("ready",)]
    assert choose_worker((IMAGE,), [cold], now=14, ttl=5).worker == "A"
    second = Image(PIN.replace("python", "other"), IMAGE.platform)
    assert choose_worker((IMAGE, second), polls, now=14, ttl=5).worker == "A"
    print("UC2-poll", placement)


def test_hard_constraints_and_stale_success():
    ready = Observation(IMAGE, 11, "ready", ID)
    warm = Poll("B", 12, True, True, None, (ready,))
    polls = [
        replace(warm, connected=False),
        replace(warm, worker="C", idle=False),
        replace(warm, worker="D", polled_at=9),
        replace(warm, worker="E", exclusion="wrong platform"),
    ]
    result = choose_worker((IMAGE,), polls, now=14, ttl=5)
    assert result.worker is None
    assert [c.exclusion for c in result.candidates] == [
        "disconnected",
        "busy",
        "stale poll",
        "wrong platform",
    ]
    assert result.candidates[0].coverage == ("unknown",)
    cold = Poll("A", 10, True, True, None, ())
    for stale in (replace(ready, observed_at=9), replace(ready, image=Image(PIN, "linux/arm64"))):
        result = choose_worker((IMAGE,), [replace(warm, inventory=(stale,)), cold], now=14, ttl=5)
        assert result.worker == "A"
        assert result.candidates[0].coverage == ("unknown",)
    print("UC2-exclusions", [c.exclusion for c in choose_worker((IMAGE,), polls, now=14, ttl=5).candidates])


# Exercise real command dispatch, core publication and sidecars against a private fake graph.
_WRAPPER = r"""#!/bin/sh
set -eu
g=$(dirname "$0")
echo "$*" >> "$g/commands"
case "$1" in
    info) echo "true $g" ;;
    image)
        if test -e "$g/broken"; then echo 'storage error' >&2; exit 125; fi
        if ! test -e "$g/local"; then echo 'image not known' >&2; exit 125; fi
        cat "$g/local" ;;
    pull)
        if test -e "$g/deny"; then echo 'denied: private-test-detail' >&2; exit 125; fi
        sleep 0.05
        cp "$g/registry" "$g/local" ;;
    create) echo container ;;
    export) sleep 0.05; echo rootfs ;;
    unshare) cat >/dev/null ;;
    rm) ;;
    *) exit 2 ;;
esac
"""

_BTRFS = r"""#!/bin/sh
set -eu
case "$1 $2" in
    "subvolume create") mkdir "$3" ;;
    "property set") echo "ro=$5" > "$3/property" ;;
    "property get") test "$3" = -ts; test "$5" = ro; cat "$4/property" ;;
    *) exit 2 ;;
esac
"""


def _cache(root, store):
    path = root / store
    path.mkdir(exist_ok=True)
    pool = PodmanPool(path, podman_bin=str(root / "mirror-wrapper"))
    return Cache(pool, os.geteuid(), root, root / "locks")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    for name, script in (("mirror-wrapper", _WRAPPER), ("btrfs", _BTRFS)):
        command = tmp_path / name
        command.write_text(script)
        command.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr("sprout_sandbox.btrfs_store.store_problem", lambda _: None)
    record = {"Id": ID, "Os": "linux", "Architecture": "amd64", "RepoDigests": [PIN], "Config": {}}
    (tmp_path / "registry").write_text(json.dumps([record]))
    return _cache(tmp_path, "store")


def test_reinspect_after_eviction(cache, tmp_path):
    def inspect():
        return asyncio.run(cache.inspect(IMAGE))

    observations = [inspect()]
    local = tmp_path / "local"
    shutil.copyfile(tmp_path / "registry", local)
    observations.append(inspect())
    base = asyncio.run(cache.pool.prepare(PIN))
    observations.append(inspect())
    shutil.rmtree(base)
    observations.append(inspect())
    local.unlink()
    observations.append(inspect())
    assert [o.state for o in observations] == ["absent", "image-only", "ready", "image-only", "absent"]
    assert observations[2].image_id == ID
    assert observations[0].observed_at <= observations[-1].observed_at
    assert "pull" not in (tmp_path / "commands").read_text()
    print("UC2-evict mirror-wrapper", [(o.state, o.image_id) for o in observations])


@pytest.mark.parametrize("change", ["config", "digest", "extract", "repo_digests", "malformed", "ro"])
def test_untrusted_base(cache, tmp_path, change):
    shutil.copyfile(tmp_path / "registry", tmp_path / "local")
    base = asyncio.run(cache.pool.prepare(PIN))
    sidecar = config_path(base)
    if change == "ro":
        (base / "property").write_text("ro=false")
    elif change == "malformed":
        sidecar.write_text("!")
    else:
        data = json.loads(sidecar.read_text())
        data[change] = None
        sidecar.write_text(json.dumps(data))
    item = asyncio.run(cache.inspect(IMAGE))
    assert item.state == "image-only" and item.reason


def test_account_graph_and_inspect_failure(cache, tmp_path):
    for wrong in [replace(cache, uid=cache.uid + 1), replace(cache, graph_root=tmp_path / "wrong")]:
        with pytest.raises(CacheError, match="worker account or graph root"):
            asyncio.run(wrong.inspect(IMAGE))
    (tmp_path / "broken").touch()
    with pytest.raises(CacheError, match="cannot verify"):
        asyncio.run(cache.inspect(IMAGE))
    assert "pull" not in (tmp_path / "commands").read_text()
