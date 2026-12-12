"""Scripted replies of an OpenAI chat model that calls the ``terminal`` tool of the OpenHands SDK."""

from __future__ import annotations

from typing import Any

from tests.support.http import chat_completion

#: The release of the OpenHands SDK that the tests install. Harbor installs the latest one by default.
OPENHANDS_VERSION = "1.68.0"


def terminal_reply(*commands: str, content: str = "Working.") -> dict[str, Any]:
    """A reply with one ``terminal`` call for each of ``commands``."""
    reply = chat_completion(*commands, content=content)
    for call in reply["choices"][0]["message"]["tool_calls"]:
        call["function"]["name"] = "terminal"
    return reply


def last_reply(content: str = "Done.") -> dict[str, Any]:
    """A reply without a tool call, which ends the conversation of OpenHands."""
    reply = chat_completion(content=content)
    reply["choices"][0]["finish_reason"] = "stop"
    del reply["choices"][0]["message"]["tool_calls"]
    return reply
