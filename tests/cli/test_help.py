"""ADR-0012 C4, ADR-0015 C10 & ADR-0017 C4/C6: ``sprout --help`` subcommands and CLI options."""

from __future__ import annotations

import argparse
import subprocess
import sys

import pytest

from sprout.cli import build_parser, main

EXPECTED_COMMANDS = ("snapshots", "resume", "sweep", "doctor", "reap", "export")


def _subcommand_parsers() -> dict[str, argparse.ArgumentParser]:
    parser = build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    raise AssertionError("sprout parser has no subparsers")


def test_sprout_help_lists_exactly_the_six_commands(capsys):
    """ADR-0015 C10 (D8): ``sprout --help`` lists snapshots, resume, sweep, doctor, reap, and export."""
    choices = _subcommand_parsers()
    assert tuple(choices) == EXPECTED_COMMANDS

    with pytest.raises(SystemExit) as exited:
        main(["--help"])
    assert exited.value.code == 0

    output = capsys.readouterr().out
    assert "{snapshots,resume,sweep,doctor,reap,export}" in output
    for name in EXPECTED_COMMANDS:
        assert name in output


def test_python_m_sprout_help_exits_zero_and_lists_the_six_commands():
    completed = subprocess.run(
        [sys.executable, "-m", "sprout", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    assert "{snapshots,resume,sweep,doctor,reap,export}" in completed.stdout


@pytest.mark.parametrize("command", EXPECTED_COMMANDS)
def test_each_subcommand_help_exits_zero(command, capsys):
    with pytest.raises(SystemExit) as exited:
        main([command, "--help"])

    assert exited.value.code == 0
    assert f"usage: sprout {command}" in capsys.readouterr().out


def test_resume_exposes_only_message_file_as_its_message_option():
    """ADR-0017 C4/C6: ``sprout resume`` exposes ``--message-file`` and no second message option."""
    resume_parser = _subcommand_parsers()["resume"]
    message_options = [
        opt for action in resume_parser._actions for opt in action.option_strings if "message" in opt
    ]
    assert message_options == ["--message-file"]


def test_export_has_no_switch_to_disable_parent_joining():
    """ADR-0015 E20/E23: ``sprout export`` exposes only ``-o``/``--output`` and always joins parents."""
    export_parser = _subcommand_parsers()["export"]
    options = [
        opt
        for action in export_parser._actions
        for opt in action.option_strings
        if opt not in {"-h", "--help"}
    ]
    assert options == ["-o", "--output"]
