"""``sprout.run.doctor``: the checks of the host that runs Podman sandboxes.

The podman is a shell script in the test's ``bin`` directory, and the store is a directory that the
fake ``btrfs`` and ``findmnt`` of ``tests/support`` accept. Only the keyring check reads the host,
so the tests leave its status out of their exact comparisons.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sprout.run.doctor import Check, HostReport, host_report

PODMAN_VERSION = "#!/bin/sh\necho 'podman version 9.9.9'\n"


def podman_script(path: Path, body: str = PODMAN_VERSION) -> Path:
    """An executable at ``path`` that runs the shell ``body``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def test_the_report_dict_names_each_check_and_the_podman_and_store_that_it_checked(
    tmp_path, fake_btrfs_store, fake_runtime_bin
):
    podman = podman_script(tmp_path / "opt" / "podman")

    report = host_report(podman_bin=str(podman), store=str(fake_btrfs_store), runtime_bin=fake_runtime_bin)

    data = report.to_dict()
    keyring = data["checks"].pop("keyring")
    assert (report.ok, sorted(keyring)) == (True, ["detail", "status"])
    assert data == {
        "podman_bin": str(podman),
        "store": str(fake_btrfs_store),
        "checks": {
            "podman": {"status": "ok", "detail": "podman 9.9.9 (%s)" % podman},
            "store": {"status": "ok", "detail": "%s: btrfs, user_subvol_rm_allowed" % fake_btrfs_store},
            "runtime": {"status": "ok", "detail": str(fake_runtime_bin)},
        },
    }


def test_each_failed_check_reports_fail_and_fails_the_report(tmp_path, fake_btrfs_store, fake_findmnt):
    fake_findmnt.report(fstype="ext4", options="rw,relatime")
    absent = tmp_path / "absent"

    report = host_report(
        podman_bin=str(absent / "podman"),
        store=str(fake_btrfs_store),
        runtime_bin=absent / "sprout-runtime",
    )

    assert report.ok is False
    assert report.checks["podman"] == Check(
        "fail",
        "%s/podman is not an executable podman (ops/setup_podman.sh installs one under "
        "~/.local/opt/podman; $SPROUT_PODMAN_BIN names another)" % absent,
    )
    assert report.checks["store"] == Check(
        "fail",
        "store %s is on ext4 mounted with rw,relatime; the podman backend needs btrfs "
        "mounted with user_subvol_rm_allowed (sudo ops/btrfs_store.sh <mount point> <image file> <size>)"
        % fake_btrfs_store,
    )
    assert report.checks["runtime"] == Check(
        "fail",
        "%s/sprout-runtime is missing (cd runtime && go generate ./... && go build -o sprout-runtime .)"
        % absent,
    )
    assert report.checks["keyring"].status in ("ok", "warn")


def test_a_podman_whose_version_command_fails_fails_its_check_with_the_exit_code_and_the_error(
    tmp_path, fake_btrfs_store, fake_runtime_bin
):
    podman = podman_script(
        tmp_path / "opt" / "podman", "#!/bin/sh\necho 'cannot reach the user service' >&2\nexit 125\n"
    )

    report = host_report(podman_bin=str(podman), store=str(fake_btrfs_store), runtime_bin=fake_runtime_bin)

    assert (report.ok, report.checks["podman"]) == (
        False,
        Check("fail", "%s --version exited 125: cannot reach the user service" % podman),
    )


def test_a_podman_named_without_a_directory_is_looked_up_on_path(
    tmp_path, fake_btrfs_store, fake_runtime_bin, monkeypatch
):
    """The pool runs a bare name from PATH, so the doctor checks the podman that the pool would run."""
    podman = podman_script(tmp_path / "bin" / "podman")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    report = host_report(podman_bin="podman", store=str(fake_btrfs_store), runtime_bin=fake_runtime_bin)

    assert report.checks["podman"] == Check("ok", "podman 9.9.9 (%s)" % podman)


@pytest.mark.parametrize(
    "checks, ok",
    [
        ({"podman": Check("ok", "podman 9.9.9"), "keyring": Check("warn", "maxkeys=200")}, True),
        ({"podman": Check("ok", "podman 9.9.9"), "store": Check("fail", "not btrfs")}, False),
        ({"store": Check("fail", "not btrfs"), "keyring": Check("warn", "maxkeys=200")}, False),
    ],
    ids=["a warning", "a failure", "a warning and a failure"],
)
def test_a_warning_does_not_fail_the_report_and_a_failure_does(checks, ok):
    report = HostReport(podman_bin="podman", store="/path/to/store", checks=checks)

    assert report.ok is ok
