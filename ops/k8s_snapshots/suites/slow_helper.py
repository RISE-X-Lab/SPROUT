"""A freeze helper that holds the freeze for the seconds in SLOW_CLONE before it clones."""

from __future__ import annotations

import os
import time

from ..blockdev import clone
from ..freezer import serve


def slow_clone(source_fd: int, target_fd: int) -> None:
    time.sleep(float(os.environ["SLOW_CLONE"]))
    clone(source_fd, target_fd)


if __name__ == "__main__":
    serve(slow_clone)
