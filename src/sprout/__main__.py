"""Module entry point for ``python -m sprout``."""

from __future__ import annotations

import sys

from sprout.cli import main

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
