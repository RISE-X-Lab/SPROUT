"""Build cached k3s VM images and run a 2-node k3s cluster (node-a server + node-b agent) in KVM.

Runs inside an unprivileged rootless Podman container with ``--device /dev/kvm --network=host``.
Both VMs share an L2 QEMU socket link (10.200.0.1 <-> 10.200.0.2) and expose host-forwarded
ports for the k3s API (127.0.0.1:16443) and Node Snapshot Agent DaemonSet Pods (19101, 19102).
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

WORK = Path("/w")
K3S_CACHE = WORK / "k3s"
K3S_VERSION = "v1.31.4+k3s1"
K3S_URL_VERSION = K3S_VERSION.replace("+", "%2B")
CODE_DIR = Path("/code")


def run_cmd(*argv: str) -> None:
    """Run a shell/system command, streaming output directly."""
    subprocess.run(argv, check=True)


def ensure_k3s_artifacts() -> None:
    """Download k3s binary + airgap images and build Alpine k3s VM + sandbox base images once."""
    K3S_CACHE.mkdir(parents=True, exist_ok=True)
    k3s_bin = K3S_CACHE / "k3s"
    if not k3s_bin.is_file():
        print(f"[k3s-vm] downloading k3s {K3S_VERSION}...", flush=True)
        tmp = k3s_bin.with_suffix(".tmp")
        run_cmd(
            "wget",
            "-q",
            "-O",
            str(tmp),
            f"https://github.com/k3s-io/k3s/releases/download/{K3S_URL_VERSION}/k3s",
        )
        tmp.chmod(0o755)
        tmp.replace(k3s_bin)

    airgap = K3S_CACHE / "k3s-airgap-images-amd64.tar.gz"
    if not airgap.is_file():
        print(f"[k3s-vm] downloading k3s airgap images {K3S_VERSION}...", flush=True)
        tmp = airgap.with_suffix(".tmp")
        run_cmd(
            "wget",
            "-q",
            "-O",
            str(tmp),
            f"https://github.com/k3s-io/k3s/releases/download/{K3S_URL_VERSION}/k3s-airgap-images-amd64.tar.gz",
        )
        tmp.replace(airgap)

    node_img = K3S_CACHE / "k3s-node.img"
    sandbox_img = K3S_CACHE / "k3s-sandbox-base.img"
    kernel = K3S_CACHE / "kernel"
    initrd = K3S_CACHE / "initrd"
    if node_img.is_file() and sandbox_img.is_file() and kernel.is_file() and initrd.is_file():
        return

    print("[k3s-vm] building cached Alpine k3s VM image and base sandbox ext4 disk...", flush=True)
    build_script = f"""
set -eu
mkdir -p /w/apk
ln -sfn /w/apk /etc/apk/cache
apk add -q --no-progress e2fsprogs e2fsprogs-extra kmod cpio

if [ ! -f {node_img} ] || [ ! -f {kernel} ] || [ ! -f {initrd} ]; then
  root=/tmp/k3s-root
  rm -rf "$root"
  apk add -q --no-progress --root "$root" --initdb --keys-dir /etc/apk/keys \
    --repositories-file /etc/apk/repositories \
    alpine-base bash coreutils util-linux util-linux-misc findutils grep sed diffutils kmod \
    linux-virt busybox-static xfsprogs e2fsprogs fuse3 iptables ip6tables nftables cni-plugins \
    iproute2 procps curl ca-certificates tar gzip git \
    python3 py3-pyfuse3 py3-trio py3-httpx py3-yaml || [ -x "$root/usr/bin/python3" ]
  install -m 0755 {k3s_bin} "$root/usr/local/bin/k3s"
  cp /code/ops/k8s_snapshots/vm/k3s-guest-init "$root/sbin/k3s-guest-init"
  chmod +x "$root/sbin/k3s-guest-init"

  kver=$(basename "$root"/lib/modules/*)
  cp "$root/boot/vmlinuz-virt" {kernel}.tmp
  mv {kernel}.tmp {kernel}

  ird=/tmp/k3s-initrd
  rm -rf "$ird"
  mkdir -p "$ird/bin" "$ird/modules" "$ird/dev" "$ird/proc" "$ird/ro" "$ird/rw" "$ird/new"
  cp "$root/bin/busybox.static" "$ird/bin/busybox"
  depmod -b "$root" "$kver"
  for module in virtio_pci virtio_blk ext4 overlay; do
    modprobe -d "$root" -S "$kver" --show-depends "$module" | while read -r verb path _; do
      name=$(basename "$path" .gz)
      if [ "$verb" = insmod ] && ! grep -qxs "$name" "$ird/modules/order"; then
        gunzip -c "$path" >"$ird/modules/$name"
        echo "$name" >>"$ird/modules/order"
      fi
    done
  done
  cat >"$ird/init" <<'INITEOF'
#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t devtmpfs dev /dev
for name in $(cat /modules/order); do insmod "/modules/$name"; done
sleep 0.3
mount -t ext4 -o ro,noatime /dev/vdb /ro
mount -t tmpfs -o size=2G rw /rw
mkdir -p /rw/upper /rw/work
mount -t overlay -o lowerdir=/ro,upperdir=/rw/upper,workdir=/rw/work overlay /new
mkdir -p /new/code
tar -xf /dev/vdc -C /new/code
mount --move /dev /new/dev
exec switch_root /new /bin/sh /code/ops/k8s_snapshots/vm/k3s-guest-init
INITEOF
  chmod +x "$ird/init"
  (cd "$ird" && find . | cpio -o -H newc 2>/dev/null | gzip -1) >{initrd}.tmp
  mv {initrd}.tmp {initrd}

  mkdir -p "$root/code" "$root/var/lib/sprout-k8s" "$root/var/lib/rancher/k3s/agent/images"
  mke2fs -q -F -t ext4 -b 4096 -O ^has_journal -m 0 -d "$root" {node_img}.tmp 2G
  mv {node_img}.tmp {node_img}
  rm -rf "$root" "$ird"
fi

if [ ! -f {sandbox_img} ]; then
  sbx=/tmp/sbx-root
  rm -rf "$sbx"
  apk add -q --no-progress --root "$sbx" --initdb --keys-dir /etc/apk/keys \
    --repositories-file /etc/apk/repositories \
    alpine-base bash coreutils util-linux findutils grep sed tar gzip git python3 \
    || [ -x "$sbx/usr/bin/python3" ]
  mkdir -p "$sbx/work" "$sbx/tmp" "$sbx/proc" "$sbx/dev" "$sbx/sys" "$sbx/etc" \
    "$sbx/logs" "$sbx/installed-agent"
  chmod 1777 "$sbx/tmp"
  touch "$sbx/etc/resolv.conf"
  mke2fs -q -F -t ext4 -b 4096 -O ^has_journal -m 0 -d "$sbx" {sandbox_img}.tmp 1G
  mv {sandbox_img}.tmp {sandbox_img}
  rm -rf "$sbx"
fi
"""
    run_cmd("sh", "-c", build_script)


def _without_caches(item: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if "__pycache__" in item.name or item.name.endswith(".pyc"):
        return None
    return item


def build_code_disk(run_dir: Path) -> Path:
    """Pack ``src/`` plus cached airgap container tarballs into one read-only tar drive."""
    archive_path = run_dir / "code.tar"
    with tarfile.open(archive_path, "w") as tar:
        tar.add(CODE_DIR / "src", "src", filter=_without_caches)
        tar.add(CODE_DIR / "ops", "ops", filter=_without_caches)
        for name in (
            "k3s-airgap-images-amd64.tar.gz",
            "alpine-3.22.tar",
            "sprout-node-agent.tar",
        ):
            src = K3S_CACHE / name
            if src.is_file():
                tar.add(src, f"airgap/{name}")
    return archive_path


def _stream_output(name: str, proc: subprocess.Popen[str], log_path: Path) -> None:
    assert proc.stdout is not None
    with log_path.open("w", encoding="utf-8") as log_file:
        for line in proc.stdout:
            log_file.write(line)
            log_file.flush()
            if any(marker in line for marker in ("K3S-", "ERROR", "starting k3s", "exited with")):
                print(f"[{name}] {line.rstrip()}", flush=True)


def main() -> int:
    """Prepare cached artifacts and run node-a (k3s server) + node-b (k3s agent) until signalled."""
    run_dir = Path(os.environ.get("SPROUT_K3S_RUN_DIR", str(WORK / "k3s-run")))
    run_dir.mkdir(parents=True, exist_ok=True)
    s3_port = int(os.environ.get("SPROUT_K3S_S3_PORT", "19000"))
    api_port = int(os.environ.get("SPROUT_K3S_API_PORT", "16443"))
    agent_a_port = int(os.environ.get("SPROUT_K3S_AGENT_A_PORT", "19101"))
    agent_b_port = int(os.environ.get("SPROUT_K3S_AGENT_B_PORT", "19102"))
    l2_port = int(os.environ.get("SPROUT_K3S_L2_PORT", "19200"))

    ensure_k3s_artifacts()
    code_tar = build_code_disk(run_dir)

    disk_a = run_dir / "xfs-node-a.raw"
    disk_b = run_dir / "xfs-node-b.raw"
    for disk in (disk_a, disk_b):
        with disk.open("wb") as handle:
            handle.truncate(16 * 2**30)

    def qemu_cmd(
        *,
        node: str,
        role: str,
        node_ip: str,
        xfs_disk: Path,
        hostfwds: list[str],
        l2_arg: str,
        mac_last: str,
        include_base_disk: bool,
    ) -> list[str]:
        cmdline = " ".join(
            [
                "console=ttyS0 quiet panic=1",
                f"sprout.node={node}",
                f"sprout.role={role}",
                f"sprout.node_ip={node_ip}",
                "sprout.server_ip=10.200.0.1",
                f"sprout.s3_port={s3_port}",
            ]
        )
        argv = [
            "qemu-system-x86_64",
            "-enable-kvm",
            "-cpu",
            "host",
            "-smp",
            "4",
            "-m",
            "3G",
            "-nographic",
            "-no-reboot",
            "-kernel",
            str(K3S_CACHE / "kernel"),
            "-initrd",
            str(K3S_CACHE / "initrd"),
            "-append",
            cmdline,
        ]
        drives: list[tuple[Path, str, str]] = [
            (xfs_disk, "off", "none"),
            (K3S_CACHE / "k3s-node.img", "on", "writeback"),
            (code_tar, "on", "writeback"),
        ]
        if include_base_disk:
            drives.append((K3S_CACHE / "k3s-sandbox-base.img", "on", "writeback"))
        for path, ro, cache in drives:
            argv += [
                "-drive",
                f"file={path},format=raw,if=virtio,readonly={ro},cache={cache},discard=unmap",
            ]
        user_net = "user,id=wan" + "".join(f",hostfwd={fwd}" for fwd in hostfwds)
        argv += ["-netdev", user_net, "-device", f"virtio-net-pci,netdev=wan,mac=52:54:00:12:34:{mac_last}"]
        argv += [
            "-netdev",
            f"socket,id=lan,{l2_arg}",
            "-device",
            f"virtio-net-pci,netdev=lan,mac=52:54:00:56:78:{mac_last}",
        ]
        return argv

    cmd_a = qemu_cmd(
        node="node-a",
        role="server",
        node_ip="10.200.0.1",
        xfs_disk=disk_a,
        hostfwds=[f"tcp:127.0.0.1:{api_port}-:6443", f"tcp:127.0.0.1:{agent_a_port}-:9100"],
        l2_arg=f"listen=127.0.0.1:{l2_port}",
        mac_last="01",
        include_base_disk=True,
    )
    cmd_b = qemu_cmd(
        node="node-b",
        role="agent",
        node_ip="10.200.0.2",
        xfs_disk=disk_b,
        hostfwds=[f"tcp:127.0.0.1:{agent_b_port}-:9100"],
        l2_arg=f"connect=127.0.0.1:{l2_port}",
        mac_last="02",
        include_base_disk=False,
    )

    procs: list[subprocess.Popen[str]] = []
    stop_event = threading.Event()

    def _stop(*_args: object) -> None:
        stop_event.set()
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    print("[k3s-vm] booting node-a (k3s server)...", flush=True)
    proc_a = subprocess.Popen(
        cmd_a, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, errors="replace"
    )
    procs.append(proc_a)
    thr_a = threading.Thread(
        target=_stream_output, args=("node-a", proc_a, run_dir / "console-a.log"), daemon=True
    )
    thr_a.start()

    # Wait briefly so node-a's L2 socket listener is bound before node-b connects.
    time.sleep(2.0)
    print("[k3s-vm] booting node-b (k3s agent)...", flush=True)
    proc_b = subprocess.Popen(
        cmd_b, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, errors="replace"
    )
    procs.append(proc_b)
    thr_b = threading.Thread(
        target=_stream_output, args=("node-b", proc_b, run_dir / "console-b.log"), daemon=True
    )
    thr_b.start()

    try:
        while not stop_event.is_set():
            if proc_a.poll() is not None or proc_b.poll() is not None:
                break
            time.sleep(0.5)
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for disk in (disk_a, disk_b, code_tar):
            disk.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
