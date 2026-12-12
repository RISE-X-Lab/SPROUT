"""The OpenHands program in the sandbox: Harbor's runner, with a conversation that is saved to disk.

``SproutOpenHandsSDK.install`` copies this file to ``/installed-agent/run_agent.py``, and Harbor's
``openhands_sdk_runner.py`` beside it as ``harbor_runner``. Harbor's runner makes its ``Conversation``
without a persistence directory. This file gives it one, and leaves the rest to Harbor's runner.

It runs in the OpenHands venv of the sandbox, which has no ``sprout`` package.
"""

from __future__ import annotations

import functools
import os
import shutil
import uuid
from pathlib import Path

import harbor_runner  # type: ignore[import-not-found]

#: One sandbox holds one conversation, so its id is fixed. A later trial finds it by this id.
CONVERSATION_ID = uuid.UUID("5bd0c7e2-6f0b-4c2c-9d35-0a6f5f2b9e10")


def main() -> None:
    """Run Harbor's runner on a new conversation, saved in ``$SPROUT_PERSISTENCE_DIR``."""
    directory = Path(os.environ["SPROUT_PERSISTENCE_DIR"])
    # Each step of a multi-step task starts a new conversation, as with Harbor's own agent.
    shutil.rmtree(directory / CONVERSATION_ID.hex, ignore_errors=True)
    harbor_runner.Conversation = functools.partial(
        harbor_runner.Conversation,
        persistence_dir=str(directory),
        conversation_id=CONVERSATION_ID,
        delete_on_close=False,
    )
    harbor_runner.main()


if __name__ == "__main__":
    main()
