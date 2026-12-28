"""Compatibility alias to ``sprout_ext.k8s.engine.publisher``."""

from __future__ import annotations

import importlib
import sys

sys.modules[__name__] = importlib.import_module("sprout_ext.k8s.engine.publisher")
