"""Pressure relief for a cooperating private Extension store. Never discover deletion targets by size."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from sprout_ext.host.cache import Cache, CacheError, Image, Observation, _finish, _lock, _verify_image
from sprout_ext.host.capacity import (
    Capacity,
    Growth,
    _file_identity,
    _identity,
    _inventory,
    _Shortage,
    _try_lock,
)
from sprout_sandbox.btrfs_store import config_path
from sprout_sandbox.podman_cli import PodmanError
from sprout_sandbox.podman_images import read_config


def _unreferenced(cache: Cache, image_id: str) -> bool:
    store = cache.pool.store
    for directory in (store.sandboxes, store.snapshots):
        if directory.is_symlink():
            return False
        for path in directory.iterdir():
            if path.is_symlink():
                return False
            if path.is_file() and path.suffix == ".json":
                sidecar = path
            elif path.is_dir():
                sidecar = config_path(path)
            else:
                return False
            record = json.loads(sidecar.read_text())
            if not isinstance(record, dict) or not re.fullmatch("[a-f0-9]{64}", record.get("digest", "")):
                return False
            if record["digest"] == image_id:
                return False
    return True


async def _pressure(manager: Capacity, plan: Growth) -> set[Path]:
    async with _lock(manager.cache.locks, "admission"):
        try:
            await manager._check(plan)
        except _Shortage as shortage:
            return shortage.paths
        return set()


async def _idle(cache: Cache, image: Image, image_id: str) -> Observation | None:
    item = await cache.inspect(image)
    if (
        await cache._command("ps", "--all", "--format", "{{.ID}}", "--filter", f"ancestor=sha256:{image_id}")
    ).strip():
        return None
    if item.state == "absent":
        # Keep the pinned ID for the owner's reference check, without claiming the image exists.
        return replace(item, image_id=image_id)
    if item.image_id != image_id or (item.state != "ready" and item.reason != "missing base"):
        return None
    # Do not untag other names or remove a parent used by a stopped container.
    raw = await cache._command("image", "inspect", "--format", "json", image.reference)
    record = json.loads(raw)
    if isinstance(record, list) and len(record) == 1:
        record = record[0]
    if (
        not isinstance(record, dict)
        or _verify_image(image, record) != image_id
        or record.get("RepoTags") not in ([], None)
        or record.get("RepoDigests") != [image.reference]
    ):
        return None
    return item


async def _discard(cache: Cache, base: Path, image: Image, identity: list[list[int]]) -> None:
    """Restore the verified pair if discard failed after making the base writable."""
    store = cache.pool.store
    try:
        await store.discard(base)
    except (OSError, PodmanError) as error:
        if base.is_dir() and _identity(base) == identity:
            await store.set_read_only(base, True)
            saved = {"Config": read_config(base), "RepoDigests": [image.reference]}
            problem = await cache._base_problem(base.name, saved)
            if problem or _identity(base) != identity:
                raise PodmanError("cannot verify base after failed discard") from error
        raise


async def _drop_image(cache: Cache, image_id: str) -> None:
    await cache._command("image", "rm", "--no-prune", image_id)


async def reclaim(manager: Capacity, plan: Growth, *, unused: Callable[[Observation], bool]) -> list[str]:
    """Try one LRU pass. Always reserve again before starting.

    The owner must positively confirm no other references (resume inputs, trials, pending
    uploads, retained artifacts and other stores) under the same image and base locks.
    """
    cache = manager.cache
    store = cache.pool.store
    removed: list[str] = []
    async with _lock(cache.locks, "reclaim"):
        if not await _pressure(manager, plan):
            return removed
        directory = _inventory(cache)
        if not directory.is_dir() or directory.is_symlink() or store.bases.resolve() != store.bases:
            return removed
        candidates = sorted(
            (path.stat().st_mtime_ns, path)
            for path in directory.iterdir()
            if re.fullmatch("[0-9a-f]{64}", path.name) and not path.is_symlink()
        )
        for stamp, marker in candidates:
            image_id = marker.name
            try:
                entry = json.loads(marker.read_text())
                image = Image(**entry["image"])
            except (OSError, ValueError, TypeError, KeyError):
                continue
            async with cache.image_lock(image), cache.base_lock(image_id):
                with (cache.locks / f"{image_id}.pin").open("ab") as pin:
                    if not _try_lock(pin) or stamp != marker.stat().st_mtime_ns:
                        continue
                    base = store.bases / image_id
                    try:
                        current = await _idle(cache, image, image_id)
                        if current is None or not _unreferenced(cache, image_id):
                            continue
                        sidecar = config_path(base)
                        if base.is_symlink() or sidecar.is_symlink():
                            continue
                        has_image = current.state != "absent"
                        has_store = base.exists() or sidecar.exists()
                        if base.exists():
                            if entry.get("identity") != _identity(base):
                                continue
                            if not has_image:
                                # The verified pair is unchanged. Recheck digest, format and read-only state.
                                saved = {"Config": read_config(base), "RepoDigests": [image.reference]}
                                if await cache._base_problem(image_id, saved):
                                    continue
                        elif has_store:
                            # discard() can stop between subvolume deletion and sidecar unlink.
                            identity = entry.get("identity")
                            if (
                                not isinstance(identity, list)
                                or len(identity) != 2
                                or identity[1] != _file_identity(sidecar)
                            ):
                                continue
                    except (CacheError, PodmanError, OSError, ValueError, TypeError):
                        continue
                    pressure = await _pressure(manager, plan)
                    if not pressure:
                        break
                    if has_store and store.path in pressure and unused(current) is True:
                        await _finish(_discard(cache, base, image, entry["identity"]))
                        has_store = False
                        removed.append("base:" + image_id)
                        pressure = await _pressure(manager, plan)
                    if has_image and cache.graph_root in pressure and unused(current) is True:
                        await _finish(_drop_image(cache, image_id))
                        removed.append("image:" + image_id)
                        has_image = False
                        pressure = await _pressure(manager, plan)
                    if not has_image and not has_store:
                        marker.unlink()
                    if not pressure:
                        break
    return removed
