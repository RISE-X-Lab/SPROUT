"""Compatibility alias to ``sprout_ext.k8s.engine.lazy``."""

from __future__ import annotations

import importlib
import sys

if __name__ == "__main__":
    from sprout_ext.k8s.engine.lazy import main

    main()
else:
    sys.modules[__name__] = importlib.import_module("sprout_ext.k8s.engine.lazy")
