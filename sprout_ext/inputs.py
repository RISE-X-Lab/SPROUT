"""Portable Harbor inputs for Extension. Pin only bases selected by Sprout."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harbor.environments.definition import COMPOSE_FILE_NAME
from harbor.models.task.config import TaskConfig
from harbor.models.task.task import Task
from harbor.models.task.verifier_mode import resolve_effective_verifier_env_config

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


def _pin_config(path: Path, pins: dict[str, str]) -> None:
    text = path.read_text()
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
        path.write_text(updated)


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
            path.write_bytes(data[: match.start(2)] + pins[base.image].encode() + data[match.end(2) :])
    after = _bases(root)
    if after != [Base(b.context, pins[b.image], b.declared, b.replay) for b in before]:
        raise ValueError("pinning changed overlay selection")
    return pins, after
