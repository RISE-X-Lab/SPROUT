"""Shell wrapping for running a command in a sandbox with a working directory, environment and user."""

from __future__ import annotations

import shlex


def shell_command(command: str, cwd: str, env: dict[str, str], user: str | int | None) -> str:
    """One shell line that runs ``command`` with bash in ``cwd``, with ``env``, and as ``user`` if given.

    The line quotes every argument, so an environment value cannot become a command. ``user`` is a
    name or a uid, with an optional ``:group``. ``None``, ``""``, ``root`` and ``0`` run as the shell's
    own user."""
    inner = f"cd {shlex.quote(cwd)} && exec /bin/bash -c {shlex.quote(command)}"
    invocation = ["env", *[f"{key}={value}" for key, value in env.items()], "/bin/bash", "-c", inner]
    wrapped = shlex.join(invocation)
    if user not in (None, "", "root", "0", 0):
        account, separator, group = str(user).partition(":")
        # runuser looks a user up by name only, so getent turns a uid (and a gid below) into its name.
        username = f'"$(getent passwd {shlex.quote(account)} | cut -d: -f1)"'
        prefix = f"runuser -u {username}"
        if separator:
            prefix += f' -g "$(getent group {shlex.quote(group)} | cut -d: -f1)"'
        wrapped = prefix + " -- " + wrapped
    return wrapped
