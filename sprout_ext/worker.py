"""Local scripted root worker. Only trusted Run Store code handles database transactions."""

from __future__ import annotations

import errno
import hashlib
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from harbor.publisher.packager import Packager

from sprout_ext.inputs import Bundle, stage_task


class NotReady(Exception):
    """Preflight refused this root. No work may start."""


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _verify(root: Path, execution: dict[str, Any]) -> None:
    if root.is_symlink() or not root.is_dir():
        raise NotReady("unsafe execution path")
    entries = execution["entries"]
    seen = set()
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        expected = entries.get(name)
        info = path.lstat()
        if not expected or stat.S_IMODE(info.st_mode) != expected["mode"]:
            raise NotReady("execution tree mismatch")
        if "digest" in expected:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise NotReady("unsafe execution file")
            if _digest(path.read_bytes()) != expected["digest"]:
                raise NotReady("execution file digest mismatch")
        elif not stat.S_ISDIR(info.st_mode):
            raise NotReady("unsafe execution directory")
        seen.add(name)
    if seen != entries.keys():
        raise NotReady("execution layout mismatch")
    digest, _ = Packager.compute_content_hash(root)
    if "sha256:" + digest != execution["harbor_digest"]:
        raise NotReady("Harbor content hash mismatch")


def stage(directory: Path, bundle: Bundle, digest: str) -> Path:
    """Publish verified execution bytes by trusted digest under a private worker-owned directory."""
    if bundle.digest != digest:
        raise NotReady("transport digest mismatch")
    if directory.is_symlink():
        raise NotReady("unsafe staging directory")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / digest.removeprefix("sha256:")
    try:
        if not target.exists() and not target.is_symlink():
            with TemporaryDirectory(dir=directory) as tmp:
                candidate = Path(tmp) / "task"
                manifest = stage_task(bundle.payload, digest, candidate)
                _verify(candidate, manifest["execution"])
                try:
                    candidate.rename(target)
                except OSError as exc:
                    if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                        raise
        _verify(target, bundle.manifest["execution"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise NotReady("cannot verify staged task") from exc
    return target
