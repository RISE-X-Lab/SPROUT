"""Runs in a virtual machine: call the suite that the kernel command line names."""

from __future__ import annotations

import importlib
import sys


def main() -> None:
    settings = dict(word.split("=", 1) for word in sys.argv[1:])
    suite = importlib.import_module(f"ops.k8s_snapshots.suites.{settings.pop('suite')}")
    suite.main(settings)


if __name__ == "__main__":
    main()
