"""Kubernetes sandbox and XFS chunked-snapshot backend for SPROUT.

Completely independent of ``psycopg`` and PostgreSQL coordination modules under
``src/sprout_ext/{core,coord,host,rl}/``. Exports are resolved lazily so lightweight
DaemonSet worker nodes running ``python3 -m sprout_ext.k8s.agent`` do not need ``harbor``.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sprout_ext.k8s.agent import NodeSnapshotAgent, NodeSnapshotServer
    from sprout_ext.k8s.environment import KubernetesEnvironment
    from sprout_ext.k8s.store import K8sSnapshotStore, open_k8s_snapshot_store

_EXPORTS: dict[str, tuple[str, str]] = {
    "K8sSnapshotStore": ("sprout_ext.k8s.store", "K8sSnapshotStore"),
    "KubernetesEnvironment": ("sprout_ext.k8s.environment", "KubernetesEnvironment"),
    "NodeSnapshotAgent": ("sprout_ext.k8s.agent", "NodeSnapshotAgent"),
    "NodeSnapshotServer": ("sprout_ext.k8s.agent", "NodeSnapshotServer"),
    "open_k8s_snapshot_store": ("sprout_ext.k8s.store", "open_k8s_snapshot_store"),
}

__all__ = (
    "K8sSnapshotStore",
    "KubernetesEnvironment",
    "NodeSnapshotAgent",
    "NodeSnapshotServer",
    "open_k8s_snapshot_store",
)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name), attr_name)
    globals()[name] = value
    return value
