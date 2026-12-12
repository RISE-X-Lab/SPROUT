"""The OpenHands program in the sandbox: Harbor's runner, with a conversation that is saved to disk.

``SproutOpenHandsSDK.install`` copies this file to ``/installed-agent/run_agent.py``, and Harbor's
``openhands_sdk_runner.py`` beside it as ``harbor_runner``. Harbor's runner makes its ``Conversation``
without a persistence directory, and sends it the task's instruction. This file gives it the directory.
On a resume, it also replaces that instruction, because the saved conversation already has it.

It runs in the OpenHands venv of the sandbox, which has no ``sprout`` package.
"""

from __future__ import annotations

import functools
import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import harbor_runner  # type: ignore[import-not-found]

#: One sandbox holds one conversation, so its id is fixed. A later trial finds it by this id.
CONVERSATION_ID = uuid.UUID("5bd0c7e2-6f0b-4c2c-9d35-0a6f5f2b9e10")


def main() -> None:
    """Run Harbor's runner on the conversation in ``$SPROUT_PERSISTENCE_DIR``, a new one unless resumed."""
    directory = Path(os.environ["SPROUT_PERSISTENCE_DIR"])
    open_conversation = functools.partial(
        harbor_runner.Conversation,
        persistence_dir=str(directory),
        conversation_id=CONVERSATION_ID,
        delete_on_close=False,
    )
    if os.environ.get("SPROUT_RESUME_MODE") == "1":
        harbor_runner.Conversation = functools.partial(resumed, open_conversation)
    else:
        # Each step of a multi-step task starts a new conversation, as with Harbor's own agent.
        shutil.rmtree(directory / CONVERSATION_ID.hex, ignore_errors=True)
        harbor_runner.Conversation = open_conversation
    harbor_runner.main()


def resumed(open_conversation: Callable[..., Any], **options: Any) -> Any:
    """The saved conversation, to which Harbor's runner cannot send the instruction a second time.

    In the place of the instruction goes the exact text of ``$SPROUT_RESUME_MESSAGE_FILE``, or nothing."""
    conversation = open_conversation(**options)
    send = conversation.send_message

    def send_resume_message(instruction: str) -> None:
        if path := os.environ.get("SPROUT_RESUME_MESSAGE_FILE"):
            # Not read_text, which turns each "\r\n" into "\n".
            send(Path(path).read_bytes().decode())

    conversation.send_message = send_resume_message
    return conversation


if __name__ == "__main__":
    main()
