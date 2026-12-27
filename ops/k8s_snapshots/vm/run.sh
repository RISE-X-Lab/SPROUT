#!/usr/bin/env bash
# Run one suite in throwaway virtual machines, without root on this computer.
#
# Usage: ops/k8s_snapshots/vm/run.sh <suite> [name=value ...]
#   suite: e2e | overhead | pause | databases | faults
# SPROUT_VM_WORK is the work directory (default: ~/.cache/sprout-k8s-xfs/work). It needs 60 GB.
# The first run downloads Alpine packages and test sources. Results go to $SPROUT_VM_WORK/results.
set -euo pipefail
code=$(cd "$(dirname "$0")/../../.." && pwd)
work=${SPROUT_VM_WORK:-$HOME/.cache/sprout-k8s-xfs/work}
mkdir -p "$work"
exec podman --cgroup-manager=cgroupfs run --rm --init --name "sprout-snapshots-$$" --device /dev/kvm \
  --group-add keep-groups -v "$code/ops/k8s_snapshots:/code/ops/k8s_snapshots:ro" -v "$work:/w" \
  docker.io/library/alpine:3.22 sh /code/ops/k8s_snapshots/vm/build.sh "$@"
