"""Portable Harbor inputs for Extension. Pin only bases selected by Sprout."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Never, cast

from harbor.environments.definition import COMPOSE_FILE_NAME
from harbor.models.task.config import TaskConfig
from harbor.models.task.task import Task
from harbor.models.task.verifier_mode import resolve_effective_verifier_env_config
from harbor.publisher.packager import Packager

from sprout.harbor.overlay import overlay_for

type Resolver = Callable[[str, str], str]

_PIN = re.compile(r"([a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)*)@sha256:[0-9a-f]{64}")
_TAG = re.compile(r"[a-z0-9][a-z0-9._-]*(?::[0-9]+)?(?:/[a-z0-9][a-z0-9._-]*)*(?::[\w.-]+)?", re.ASCII)
_FROM = re.compile(rb"^([ \t]*FROM[ \t]+)(\S+)", re.I | re.M)
_DECLARED = re.compile(r"""(?m)^([ \t]*docker_image[ \t]*=[ \t]*)(["'])([^"'\r\n]+)\2""")


@dataclass(frozen=True)
class Base:
    context: str
    image: str
    declared: bool
    replay: bool


def _bases(root: Path) -> list[Base]:
    config = TaskConfig.model_validate_toml((root / "task.toml").read_text())
    contexts = [(root / "environment", config.environment)]
    for step in config.steps or [None]:
        if step and (step.name in {"", ".", ".."} or Path(step.name).name != step.name):
            raise ValueError("unsafe step name")
        env = resolve_effective_verifier_env_config(config, step)
        if env is not None:
            local = root / "steps" / step.name / "tests" if step else None
            contexts.append((local if local and local.exists() else root / "tests", env))
    if not Task.is_valid_dir(root):
        raise ValueError("incomplete Harbor task")
    bases = []
    for context, env in contexts:
        if (context / COMPOSE_FILE_NAME).exists() or env.mcp_servers:
            raise ValueError("compose and MCP servers are unsupported")
        overlay = overlay_for(context, env.docker_image)
        if overlay:
            for source, _ in overlay.copies:
                if ".." in source.parts or not source.is_relative_to(context):
                    raise ValueError("COPY outside its context")
        image = overlay.base if overlay else env.docker_image
        if not image:
            raise ValueError("missing image or unsupported Dockerfile")
        bases.append(Base(context.relative_to(root).as_posix(), image, bool(env.docker_image), bool(overlay)))
    return bases


def _pin(image: str, platform: str, resolve: Resolver | None) -> str:
    if _PIN.fullmatch(image):
        return image
    if not _TAG.fullmatch(image) or resolve is None:
        raise ValueError("expected a pinned image or trusted registry resolver")
    pinned = resolve(image, platform)
    match = _PIN.fullmatch(pinned)
    repo = re.sub(r":[^/]+$", "", image)
    host, slash, _ = repo.partition("/")
    qualified = slash and ("." in host or ":" in host or host == "localhost")
    if not match or (match[1] != repo and (qualified or not match[1].endswith("/" + repo))):
        raise ValueError("invalid repository digest")
    return pinned


def _rewrite(path: Path, content: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    path.chmod(mode | stat.S_IWUSR)
    try:
        path.write_bytes(content)
    finally:
        path.chmod(mode)


def _pin_config(path: Path, pins: dict[str, str]) -> None:
    text = path.read_bytes().decode()
    expected = tomllib.loads(text)
    environments = [expected.get("environment", {})]
    for section in [expected, *expected.get("steps", [])]:
        environments.append(section.get("verifier", {}).get("environment", {}))
    for env in environments:
        if env.get("docker_image") in pins:
            env["docker_image"] = pins[env["docker_image"]]
    updated = _DECLARED.sub(lambda m: m[1] + m[2] + pins.get(m[3], m[3]) + m[2], text)
    if tomllib.loads(updated) != expected:
        raise ValueError("cannot safely rewrite image declaration")
    if updated != text:
        _rewrite(path, updated.encode())


def _pin_tree(root: Path, platform: str, resolve: Resolver | None) -> tuple[dict[str, str], list[Base]]:
    """Modify only a private execution copy, then re-run Harbor and core selection."""
    before = _bases(root)
    pins = {image: _pin(image, platform, resolve) for image in dict.fromkeys(b.image for b in before)}
    _pin_config(root / "task.toml", pins)
    for base in dict.fromkeys(before):
        if base.replay and base.image != pins[base.image]:
            path = root / base.context / "Dockerfile"
            data = path.read_bytes()
            match = _FROM.search(data)
            if not match or match[2] != base.image.encode():
                raise ValueError("cannot safely pin FROM")
            _rewrite(path, data[: match.start(2)] + pins[base.image].encode() + data[match.end(2) :])
    after = _bases(root)
    if after != [Base(b.context, pins[b.image], b.declared, b.replay) for b in before]:
        raise ValueError("pinning changed overlay selection")
    return pins, after


_PRIVATE = {
    ".git",
    ".ssh",
    ".aws",
    ".config",
    ".docker",
    ".kube",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".gnupg",
    ".git-credentials",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
    "auth.json",
    "secrets.json",
    ".env",
    ".venv",
    ".bash_history",
}
_SECRET = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:https?|ssh)://[^/\s]+:[^/\s]+@|"
    rb"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{16,}|github_pat_\w+|AKIA[A-Z0-9]{16})|"
    rb"\bbearer\s+[^\s'\x22]+|"
    rb"(?:api[_-]?key|password|passwd|secret|token|authorization|access_key_id)[\x22']?\s*[:=]\s*[\x22']?[^\s'\x22$]",
    re.I,
)
_ROOT_FILES = {"task.toml", "instruction.md", "trajectory.json", "README.md", ".gitignore"}
_ROOT_DIRS = {"environment", "tests", "steps", "solution"}


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _public(data: bytes) -> None:
    if _SECRET.search(data):
        raise ValueError("possible embedded credential")


def _relative(name: str) -> Path:
    path = Path(name)
    if (
        not path.parts
        or path.is_absolute()
        or path.as_posix() != name
        or ".." in path.parts
        or "\\" in name
        or not name.isprintable()
    ):
        raise ValueError("unsafe task path")
    _public(name.encode())
    for part in path.parts:
        lower = part.lower()
        if lower in _PRIVATE or lower.startswith(".env.") or lower.endswith((".key", ".pem", ".p12")):
            raise ValueError("private file in task")
    return path


def _options(value: object) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str) or re.search(
                r"(?:secret|password|api_?key|token|credential|authorization|(?:^|_)(file|path|dir|store|bin))$",
                key,
                re.I,
            ):
                raise ValueError("private or host-specific option")
            _options(child)
    elif isinstance(value, list):
        for item in value:
            _options(item)
    elif isinstance(value, str):
        if value.startswith(("/", "~", "file:", "../")) or "/../" in value:
            raise ValueError("host-specific option")
    elif value is not None and not isinstance(value, (int, float, bool)):
        raise ValueError("options must be portable JSON")


def _capture(root: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Read only regular files under Harbor's task paths. Never dereference links."""
    entries: dict[str, Any] = {}
    blobs: dict[str, str] = {}
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected a task directory")

    def fail(error: OSError) -> Never:
        raise error

    for parent, dirs, files, fd in os.fwalk(root, onerror=fail):
        for part in dirs + files:
            name = (Path(parent) / part).relative_to(root).as_posix()
            _relative(name)
            info = os.stat(part, dir_fd=fd, follow_symlinks=False)
            directory = stat.S_ISDIR(info.st_mode)
            if Path(parent) == root and part not in (_ROOT_DIRS if directory else _ROOT_FILES):
                raise ValueError("unexpected file outside Harbor task layout")
            if info.st_mode & 0o7000:
                raise ValueError("special mode in task")
            entry: dict[str, Any] = {"mode": stat.S_IMODE(info.st_mode)}
            entries[name] = entry
            if directory:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe link or special file")
            with os.fdopen(os.open(part, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
                current = os.fstat(f.fileno())
                if not os.path.samestat(info, current) or current.st_nlink != 1:
                    raise ValueError("task changed during capture")
                data = f.read()
            _public(data)
            entry["digest"] = key = _digest(data)
            blobs[key] = base64.b64encode(data).decode()
    return entries, blobs


def _restore(root: Path, entries: dict[str, Any], blobs: dict[str, str]) -> None:
    root.mkdir()
    for name, entry in sorted(entries.items()):
        path = root / _relative(name)
        mode = entry["mode"]
        if type(mode) is not int or not 0 <= mode <= 0o777:
            raise ValueError("invalid file mode")
        if "digest" not in entry:
            path.mkdir()
        else:
            data = base64.b64decode(blobs[entry["digest"]], validate=True)
            if _digest(data) != entry["digest"]:
                raise ValueError("file digest mismatch")
            with path.open("xb") as f:
                f.write(data)
    for name in sorted(entries, reverse=True):
        (root / name).chmod(entries[name]["mode"])


def _describe(root: Path, entries: dict[str, Any]) -> dict[str, Any]:
    digest, files = Packager.compute_content_hash(root)
    included = {f.relative_to(root).as_posix() for f in files}
    if any(
        "digest" in entry and name != ".gitignore" and name not in included for name, entry in entries.items()
    ):
        raise ValueError("ignored file in task")
    return {"harbor_digest": "sha256:" + digest, "tree_digest": _digest(_json(entries)), "entries": entries}


@dataclass(frozen=True)
class Bundle:
    payload: bytes

    @property
    def digest(self) -> str:
        return _digest(self.payload)

    @property
    def manifest(self) -> dict[str, Any]:
        return cast(dict[str, Any], json.loads(self.payload)["manifest"])


def _build(root: Path, run: dict[str, Any], resolve: Resolver | None) -> Bundle:
    if set(run) != {"agent", "model", "platform", "snapshots", "options", "message"}:
        raise ValueError("unexpected run fields")
    if not re.fullmatch(r"linux/[a-z0-9_]+(?:/[a-z0-9]+)?", run["platform"]):
        raise ValueError("expected a Linux platform")
    if any(not isinstance(run[k], str) or not run[k].strip() for k in ("agent", "model")):
        raise ValueError("missing model or agent")
    if type(run["snapshots"]) is not bool or not isinstance(run["options"], dict):
        raise ValueError("invalid run options")
    _options(run["options"])
    _options([run["model"], run["agent"]])
    _public(_json(run))
    if run["message"] is not None:
        _public(base64.b64decode(run["message"], validate=True))
    entries, blobs = _capture(root)
    original = _describe(root, entries)
    pins, bases = _pin_tree(root, run["platform"], resolve)
    execution = _describe(root, _capture(root)[0])
    manifest = {
        "version": 1,
        "run": run,
        "source": original,
        "execution": execution,
        "pins": pins,
        "bases": [asdict(b) for b in bases],
    }
    return Bundle(_json({"manifest": manifest, "blobs": blobs}))


def pack_task(
    task: Path,
    *,
    model: str,
    platform: str,
    agent: str = "openhands",
    snapshots: bool = True,
    options: dict[str, Any] | None = None,
    message: bytes | None = None,
    resolve: Resolver | None = None,
) -> Bundle:
    """Freeze a dedicated Harbor directory. A trusted resolver returns repo@sha256:… per tag and platform."""
    run = {
        "model": model,
        "platform": platform,
        "agent": agent,
        "snapshots": snapshots,
        "options": {} if options is None else options,
        "message": None if message is None else base64.b64encode(message).decode(),
    }
    with TemporaryDirectory() as tmp:
        root = Path(tmp) / "task"
        _restore(root, *_capture(task))
        return _build(root, run, resolve)


def stage_task(payload: bytes, expected_digest: str, destination: Path) -> dict[str, Any]:
    """Verify against the store's trusted digest and publish into a new path in a private worker directory."""
    if _digest(payload) != expected_digest:
        raise ValueError("bundle digest mismatch")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        root = Path(tmp) / "task"
        try:
            document = json.loads(payload)
            manifest = document["manifest"]
            _restore(root, manifest["source"]["entries"], document["blobs"])
            verified = _build(root, manifest["run"], lambda image, _: manifest["pins"][image])
            if verified.payload != payload:
                raise ValueError("task manifest mismatch")
        except (KeyError, TypeError, AttributeError, IndexError, OSError) as exc:
            raise ValueError("invalid task bundle") from exc
        root.rename(destination)
    return verified.manifest
