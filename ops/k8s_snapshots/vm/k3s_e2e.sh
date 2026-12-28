#!/usr/bin/env bash
# Run the full 2-node k3s KVM end-to-end verification without root or cloud spend.
#
# Usage: ops/k8s_snapshots/vm/k3s_e2e.sh
# Env:
#   SPROUT_VM_WORK   Cache/work directory (default: ~/.cache/sprout-k8s-xfs/work)
#   SPROUT_PYTHON    Host Python interpreter with harbor + sprout installed (default: .venv/bin/python3)
set -euo pipefail

code=$(cd "$(dirname "$0")/../../.." && pwd)
work=${SPROUT_VM_WORK:-$HOME/.cache/sprout-k8s-xfs/work}
py=${SPROUT_PYTHON:-$code/.venv/bin/python3}
if [ ! -x "$py" ]; then
  py=$(command -v python3)
fi

k3s_cache="$work/k3s"
run_dir="$work/k3s-runs/e2e-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$k3s_cache" "$run_dir"

# Ensure alpine:3.22 and sprout-node-agent:local tarballs are cached for airgap k3s nodes.
if [ ! -f "$k3s_cache/alpine-3.22.tar" ]; then
  podman pull -q docker.io/library/alpine:3.22 >/dev/null
  podman save -o "$k3s_cache/alpine-3.22.tar.tmp" docker.io/library/alpine:3.22
  mv "$k3s_cache/alpine-3.22.tar.tmp" "$k3s_cache/alpine-3.22.tar"
fi

if [ ! -f "$k3s_cache/sprout-node-agent.tar" ]; then
  ctx=$(mktemp -d)
  cat >"$ctx/Dockerfile" <<'DOCKEREOF'
FROM docker.io/library/alpine:3.22
RUN apk add --no-cache bash coreutils util-linux util-linux-misc xfsprogs e2fsprogs fuse3 \
    python3 py3-pyfuse3 py3-trio py3-httpx py3-yaml
DOCKEREOF
  podman --cgroup-manager=cgroupfs build --network=host -q -t docker.io/library/sprout-node-agent:local "$ctx" >/dev/null
  podman --cgroup-manager=cgroupfs save -o "$k3s_cache/sprout-node-agent.tar.tmp" docker.io/library/sprout-node-agent:local
  mv "$k3s_cache/sprout-node-agent.tar.tmp" "$k3s_cache/sprout-node-agent.tar"
  rm -rf "$ctx"
fi

container_name="sprout-k3s-e2e-$$"
cleanup() {
  podman --cgroup-manager=cgroupfs rm -f "$container_name" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

# Start the 2-node k3s KVM cluster inside a rootless Podman container sharing host networking.
podman --cgroup-manager=cgroupfs run -d --rm --init --name "$container_name" \
  --network=host --device /dev/kvm --group-add keep-groups \
  -e "SPROUT_K3S_RUN_DIR=/w/k3s-runs/$(basename "$run_dir")" \
  -e "SPROUT_K3S_S3_PORT=19000" \
  -e "SPROUT_K3S_API_PORT=16443" \
  -e "SPROUT_K3S_AGENT_A_PORT=19101" \
  -e "SPROUT_K3S_AGENT_B_PORT=19102" \
  -e "SPROUT_K3S_L2_PORT=19200" \
  -v "$code:/code:ro" -v "$work:/w" \
  docker.io/library/alpine:3.22 \
  sh -c 'mkdir -p /w/apk && ln -sfn /w/apk /etc/apk/cache && apk add -q --no-progress qemu-system-x86_64 python3 e2fsprogs e2fsprogs-extra kmod cpio && cd /code && exec python3 -m ops.k8s_snapshots.vm.k3s_cluster' \
  >/dev/null

# Wait until cached k3s binary exists (first run downloads it inside the container).
deadline=$(($(date +%s) + 300))
while [ ! -x "$k3s_cache/k3s" ]; do
  if ! podman --cgroup-manager=cgroupfs container exists "$container_name"; then
    echo "k3s VM container exited before k3s binary became available" >&2
    exit 1
  fi
  if [ "$(date +%s)" -gt "$deadline" ]; then
    echo "timed out waiting for k3s binary" >&2
    exit 1
  fi
  sleep 1
done

SPROUT_K3S_RUN_DIR="$run_dir" \
SPROUT_K3S_BIN="$k3s_cache/k3s" \
SPROUT_K3S_S3_PORT=19000 \
SPROUT_K3S_API_PORT=16443 \
SPROUT_K3S_AGENT_A_PORT=19101 \
SPROUT_K3S_AGENT_B_PORT=19102 \
PYTHONPATH="$code/src:$code" \
"$py" -m ops.k8s_snapshots.vm.k3s_e2e
