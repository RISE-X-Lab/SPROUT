"""Host-side 2-node k3s end-to-end verification driver.

Starts local SimulatedS3 and a deterministic OpenAI-compatible model endpoint (0 external/paid
calls), deploys the Node Snapshot Agent DaemonSet onto node-a and node-b, and verifies:
1. Real Harbor Trial on node-a with per-step XFS snapshots + flush_snapshots().
2. ``sprout snapshots`` reporting present s3:// snapshots.
3. ``sprout resume --step 2`` explicitly scheduled on node-b (cross-node FUSE lazy restore).
4. ``sprout export`` joining the full parent-child trajectory chain.
5. ``sprout sweep --yes`` unbinding snapshots and blocking subsequent resume.
6. Fault paths: unflushed ``uploading`` snapshot refusal + real kernel ``WriteLost`` ->
   ``SandboxLostError`` abort.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from harbor.models.trial.config import TrialConfig
from harbor.trial.trial import Trial

from ops.k8s_snapshots.s3sim import SimulatedS3
from sprout._run.journal import journal_events
from sprout.harbor.contracts import SandboxLostError
from sprout_ext.k8s.engine.format import SnapshotManifest, manifest_key
from sprout_ext.k8s.transport import K8sApiClient, NodeAgentClient, Store, load_k8s_config

STORE_URI = "s3://sprout-e2e/k8s"
AGENT_DAEMONSET_YAML = """
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: sprout-node-agent
  namespace: default
spec:
  selector:
    matchLabels:
      app: sprout-node-agent
  template:
    metadata:
      labels:
        app: sprout-node-agent
    spec:
      hostNetwork: true
      hostPID: true
      containers:
        - name: agent
          image: docker.io/library/sprout-node-agent:local
          imagePullPolicy: Never
          securityContext:
            privileged: true
          env:
            - name: PYTHONPATH
              value: /code/src
            - name: SPROUT_K8S_NODE_NAME
              valueFrom:
                fieldRef:
                  fieldPath: spec.nodeName
            - name: SPROUT_K8S_VOLUME
              value: /var/lib/sprout-k8s
            - name: SPROUT_K8S_AGENT_PORT
              value: "9100"
            - name: SPROUT_K8S_S3_ENDPOINT
              value: "http://10.0.2.2:{s3_port}"
            - name: SPROUT_K8S_DISK_SIZE_MB
              value: "512"
            - name: SPROUT_K8S_BASE_IMAGE_DISK
              value: /var/lib/sprout-k8s/base-sandbox.img
          command: ["python3", "-m", "sprout_ext.k8s.agent"]
          volumeMounts:
            - name: xfs-vol
              mountPath: /var/lib/sprout-k8s
              mountPropagation: Bidirectional
            - name: code
              mountPath: /code
              readOnly: true
            - name: dev
              mountPath: /dev
            - name: freeze-notes
              mountPath: /run/sprout-freeze
      volumes:
        - name: xfs-vol
          hostPath:
            path: /var/lib/sprout-k8s
            type: DirectoryOrCreate
        - name: code
          hostPath:
            path: /code
            type: Directory
        - name: dev
          hostPath:
            path: /dev
            type: Directory
        - name: freeze-notes
          emptyDir:
            medium: Memory
"""


class ScriptedLLMServer(ThreadingHTTPServer):
    """Deterministic OpenAI-compatible Chat Completions server for zero-cost E2E trials."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int]) -> None:
        super().__init__(address, _LLMHandler)
        self.calls = 0
        self.on_request: Any = None


class _LLMHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ScriptedLLMServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        messages = body.get("messages") or []
        self.server.calls += 1
        if self.server.on_request is not None:
            self.server.on_request(messages)

        user_texts = [str(m.get("content") or "") for m in messages if m.get("role") == "user"]
        assistant_count = sum(1 for m in messages if m.get("role") == "assistant")
        is_branch = any("Branch on node B" in text for text in user_texts)
        is_fault_trial = any("fault-write-lost" in text for text in user_texts)

        if is_fault_trial:
            if assistant_count == 0:
                reply_obj = {
                    "cmd": "printf 'before-loss\\n' > /work/loss.txt",
                    "done": False,
                }
            else:
                reply_obj = {"done": True, "skip_save": True}
        elif is_branch:
            if assistant_count == 2:
                # Verify step 1+2 exist, step 3 does NOT exist, and write branch step 3.
                cmd = (
                    "test \"$(cat /work/step1.txt)\" = 'alpha-step-1' && "
                    "test \"$(cat /work/step2.txt)\" = 'beta-step-2' && "
                    "test ! -e /work/step3.txt && "
                    "printf 'gamma-branch-node-b-step-3\\n' > /work/branch_step3.txt"
                )
                reply_obj = {"cmd": cmd, "done": False}
            else:
                cmd = (
                    "test \"$(cat /work/branch_step3.txt)\" = 'gamma-branch-node-b-step-3' && "
                    "printf 'delta-branch-node-b-step-4\\n' > /work/branch_step4.txt && "
                    "printf 'PASS_BRANCH\\n' > /work/final.txt"
                )
                reply_obj = {"cmd": cmd, "done": True}
        else:
            if assistant_count == 0:
                reply_obj = {"cmd": "printf 'alpha-step-1\\n' > /work/step1.txt", "done": False}
            elif assistant_count == 1:
                reply_obj = {"cmd": "printf 'beta-step-2\\n' > /work/step2.txt", "done": False}
            else:
                reply_obj = {
                    "cmd": (
                        "printf 'omega-step-3\\n' > /work/step3.txt && "
                        "printf 'PASS_MAIN\\n' > /work/final.txt"
                    ),
                    "done": True,
                }

        response = {
            "id": f"chatcmpl-k3s-{self.server.calls}",
            "object": "chat.completion",
            "model": body.get("model", "openai/scripted"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps(reply_obj)},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32},
        }
        raw = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _make_harbor_task(task_dir: Path, *, instruction: str) -> Path:
    (task_dir / "environment").mkdir(parents=True, exist_ok=True)
    (task_dir / "tests").mkdir(parents=True, exist_ok=True)
    (task_dir / "task.toml").write_text(
        '[metadata]\nauthor_name = "sprout"\ndifficulty = "easy"\n'
        "[verifier]\ntimeout_sec = 60.0\n"
        "[agent]\ntimeout_sec = 180.0\n"
        '[environment]\ndocker_image = "docker.io/library/alpine:3.22"\ncpus = 1\nmemory_mb = 512\n',
        encoding="utf-8",
    )
    (task_dir / "instruction.md").write_text(instruction + "\n", encoding="utf-8")
    test_sh = task_dir / "tests" / "test.sh"
    test_sh.write_text(
        "#!/bin/sh\nset -eu\nmkdir -p /logs/verifier\n"
        "if [ -f /work/final.txt ]; then echo 1 > /logs/verifier/reward.txt; "
        "else echo 0 > /logs/verifier/reward.txt; fi\n",
        encoding="utf-8",
    )
    test_sh.chmod(0o755)
    return task_dir


def _run_sprout_cli(
    args: list[str], *, env: dict[str, str], check: bool = True
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "sprout", *args]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
    if check and res.returncode != 0:
        raise RuntimeError(f"command {' '.join(cmd)} failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    return res


def _wait_cluster_and_agents(
    *,
    store_dir: Path,
    kubeconfig_out: Path,
    k3s_bin: Path,
    api_port: int,
    s3_port: int,
    agent_a_url: str,
    agent_b_url: str,
) -> None:
    bootstrap_kc = store_dir / "bootstrap" / "kubeconfig.yaml"
    deadline = time.monotonic() + 360.0
    print("[e2e] waiting for k3s server kubeconfig from node-a...", flush=True)
    while not bootstrap_kc.is_file():
        if time.monotonic() > deadline:
            raise TimeoutError("timed out waiting for node-a kubeconfig.yaml")
        time.sleep(1.0)
    raw_kc = bootstrap_kc.read_text(encoding="utf-8")
    rewritten = raw_kc.replace("https://127.0.0.1:6443", f"https://127.0.0.1:{api_port}").replace(
        "https://10.200.0.1:6443", f"https://127.0.0.1:{api_port}"
    )
    kubeconfig_out.write_text(rewritten, encoding="utf-8")
    kubeconfig_out.chmod(0o600)

    k8s = K8sApiClient(load_k8s_config(kubeconfig=kubeconfig_out))
    try:
        print("[e2e] waiting for node-a and node-b to be Ready...", flush=True)
        while True:
            try:
                nodes = k8s.list_nodes()
                ready = {
                    str(n["metadata"]["name"])
                    for n in nodes
                    if any(
                        c.get("type") == "Ready" and c.get("status") == "True"
                        for c in (n.get("status") or {}).get("conditions") or []
                    )
                }
            except Exception as err:
                print(f"[e2e] waiting for nodes ({type(err).__name__}: {err})", flush=True)
                ready = set()
            if {"node-a", "node-b"} <= ready:
                print(f"[e2e] both k3s nodes Ready: {sorted(ready)}", flush=True)
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"timed out waiting for node-a and node-b Ready (saw {sorted(ready)})")
            time.sleep(1.5)
    finally:
        k8s.close()

    # Deploy Node Snapshot Agent DaemonSet onto both nodes.
    ds_path = kubeconfig_out.parent / "daemonset.yaml"
    ds_path.write_text(AGENT_DAEMONSET_YAML.format(s3_port=s3_port), encoding="utf-8")
    subprocess.run(
        [str(k3s_bin), "kubectl", "--kubeconfig", str(kubeconfig_out), "apply", "-f", str(ds_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    print("[e2e] waiting for Node Snapshot Agent DaemonSet Pods on node-a and node-b...", flush=True)
    client_a = NodeAgentClient(agent_a_url)
    client_b = NodeAgentClient(agent_b_url)
    while True:
        try:
            ha = client_a.health(timeout=3.0)
            hb = client_b.health(timeout=3.0)
            if ha.get("node") == "node-a" and hb.get("node") == "node-b":
                print(f"[e2e] DaemonSet healthy: node-a={ha}, node-b={hb}", flush=True)
                return
        except Exception:
            pass
        if time.monotonic() > deadline:
            diag = subprocess.run(
                [
                    str(k3s_bin),
                    "kubectl",
                    "--kubeconfig",
                    str(kubeconfig_out),
                    "get",
                    "pods",
                    "-A",
                    "-o",
                    "wide",
                ],
                capture_output=True,
                text=True,
            )
            raise TimeoutError(f"DaemonSet agents did not become healthy:\n{diag.stdout}\n{diag.stderr}")
        time.sleep(1.5)


async def run_e2e() -> dict[str, Any]:
    """Execute the full 2-node k3s end-to-end verification and return structured metrics."""
    run_dir = Path(os.environ["SPROUT_K3S_RUN_DIR"]).resolve()
    k3s_bin = Path(os.environ["SPROUT_K3S_BIN"]).resolve()
    s3_port = int(os.environ.get("SPROUT_K3S_S3_PORT", "19000"))
    api_port = int(os.environ.get("SPROUT_K3S_API_PORT", "16443"))
    agent_a_port = int(os.environ.get("SPROUT_K3S_AGENT_A_PORT", "19101"))
    agent_b_port = int(os.environ.get("SPROUT_K3S_AGENT_B_PORT", "19102"))

    store_dir = run_dir / "store"
    store_dir.mkdir(parents=True, exist_ok=True)
    s3_server = SimulatedS3(("0.0.0.0", s3_port), store_dir)
    s3_thread = threading.Thread(target=s3_server.serve_forever, daemon=True)
    s3_thread.start()

    llm_server = ScriptedLLMServer(("0.0.0.0", 0))
    llm_port = llm_server.server_address[1]
    llm_thread = threading.Thread(target=llm_server.serve_forever, daemon=True)
    llm_thread.start()

    s3_endpoint = f"http://127.0.0.1:{s3_port}"
    agent_a_url = f"http://127.0.0.1:{agent_a_port}"
    agent_b_url = f"http://127.0.0.1:{agent_b_port}"
    kubeconfig = run_dir / "kubeconfig.yaml"
    kubectl_cmd = f"{k3s_bin} kubectl"
    endpoints_map = {"node-a": agent_a_url, "node-b": agent_b_url}

    os.environ["SPROUT_K8S_S3_ENDPOINT"] = s3_endpoint
    os.environ["SPROUT_K8S_AGENT_ENDPOINTS"] = json.dumps(endpoints_map)
    os.environ["SPROUT_K8S_KUBECTL"] = kubectl_cmd
    os.environ["SPROUT_K8S_GATEWAY_HOST"] = "10.0.2.2"
    os.environ["SPROUT_K8S_GATEWAY_BIND"] = "0.0.0.0"

    try:
        _wait_cluster_and_agents(
            store_dir=store_dir,
            kubeconfig_out=kubeconfig,
            k3s_bin=k3s_bin,
            api_port=api_port,
            s3_port=s3_port,
            agent_a_url=agent_a_url,
            agent_b_url=agent_b_url,
        )

        trials_dir = run_dir / "trials"
        trials_dir.mkdir(parents=True, exist_ok=True)
        task_dir = _make_harbor_task(run_dir / "task", instruction="Run 3 steps on node-a")

        # 1. Real Harbor Trial on Node A.
        print("[e2e] 1/6 running Harbor Trial on node-a...", flush=True)
        t_a_start = time.monotonic()
        cfg_a = TrialConfig.model_validate(
            {
                "task": {"path": str(task_dir)},
                "trial_name": "trial-node-a",
                "trials_dir": str(trials_dir),
                "agent": {
                    "import_path": "ops.k8s_snapshots.vm.k3s_e2e_agent:K3sScriptedAgent",
                    "model_name": "openai/scripted",
                    "env": {
                        "OPENAI_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
                        "OPENAI_API_KEY": "local-test-key",
                    },
                },
                "environment": {
                    "import_path": "sprout_ext.k8s:KubernetesEnvironment",
                    "delete": True,
                    "kwargs": {
                        "store": STORE_URI,
                        "kubeconfig": str(kubeconfig),
                        "node_name": "node-a",
                        "node_agent_endpoints": endpoints_map,
                        "runner_image": "docker.io/library/alpine:3.22",
                        "image_pull_policy": "Never",
                        "gateway_host": "10.0.2.2",
                        "gateway_bind_address": "0.0.0.0",
                        "kubectl_bin": kubectl_cmd,
                        "s3_endpoint": s3_endpoint,
                    },
                },
            }
        )
        trial_a = await Trial.create(cfg_a)
        res_a = await trial_a.run()
        trial_a_s = round(time.monotonic() - t_a_start, 2)
        assert res_a.exception_info is None, f"trial A failed: {res_a.exception_info}"
        assert res_a.verifier_result is not None and res_a.verifier_result.rewards == {"reward": 1.0}
        trial_a_dir = trials_dir / "trial-node-a"
        receipt_a = json.loads(next(trial_a_dir.glob("*.k8s.json")).read_text(encoding="utf-8"))
        assert receipt_a["node_name"] == "node-a"

        cli_env = {**os.environ, "SPROUT_K8S_S3_ENDPOINT": s3_endpoint}

        # 2. Verify `sprout snapshots` shows all 3 steps present on s3://...
        print("[e2e] 2/6 running `sprout snapshots` on trial-node-a...", flush=True)
        snaps_proc = _run_sprout_cli(["snapshots", str(trial_a_dir), "--json"], env=cli_env)
        snaps_a = json.loads(snaps_proc.stdout)
        assert snaps_a["store"] == STORE_URI
        assert len(snaps_a["snapshots"]) == 3
        assert all(s["store_status"] == "present" and s["resumable"] for s in snaps_a["snapshots"])
        step2_snap_id = snaps_a["snapshots"][1]["snapshot_id"]
        print(f"[e2e] trial-node-a snapshots verified (3/3 present, step2={step2_snap_id})", flush=True)

        # 3. `sprout resume --step 2` scheduled onto Node B (cross-node FUSE restore).
        print(
            "[e2e] 3/6 running `sprout resume --step 2` scheduled on node-b (cross-node FUSE)...", flush=True
        )
        msg_file = run_dir / "resume_msg.json"
        msg_file.write_text(json.dumps({"role": "user", "content": "Branch on node B"}), encoding="utf-8")
        resume_env = {**cli_env, "SPROUT_K8S_FORCE_NODE_NAME": "node-b"}
        t_b_start = time.monotonic()
        _run_sprout_cli(
            [
                "resume",
                str(trial_a_dir),
                "--step",
                "2",
                "--message-file",
                str(msg_file),
                "--trial-name",
                "trial-node-b-branch",
                "--trials-dir",
                str(trials_dir),
            ],
            env=resume_env,
        )
        trial_b_s = round(time.monotonic() - t_b_start, 2)
        trial_b_dir = trials_dir / "trial-node-b-branch"
        receipt_b = json.loads(next(trial_b_dir.glob("*.k8s.json")).read_text(encoding="utf-8"))
        assert receipt_b["node_name"] == "node-b", f"expected node-b, got {receipt_b}"
        assert receipt_b["snapshot"] == step2_snap_id
        assert receipt_b["restored_root"] and len(receipt_b["restored_root"]) == 64

        snaps_b = json.loads(_run_sprout_cli(["snapshots", str(trial_b_dir), "--json"], env=cli_env).stdout)
        assert snaps_b["store"] == STORE_URI
        assert [s["step"] for s in snaps_b["snapshots"]] == [3, 4]
        assert all(s["store_status"] == "present" and s["resumable"] for s in snaps_b["snapshots"])
        print(f"[e2e] node-b cross-node FUSE branch passed in {trial_b_s}s (steps 3,4 present)", flush=True)

        # 4. `sprout export` concatenates parent (steps 1..2) + child (steps 3..4).
        print("[e2e] 4/6 running `sprout export` on trial-node-b-branch...", flush=True)
        export_path = run_dir / "exported-chain.jsonl"
        _run_sprout_cli(["export", str(trial_b_dir), "-o", str(export_path)], env=cli_env)
        exported_lines = [
            json.loads(line) for line in export_path.read_text(encoding="utf-8").splitlines() if line
        ]
        assert len(exported_lines) == 4, (
            f"expected 4 joined model calls (2 parent + 2 child), got {len(exported_lines)}"
        )
        print(
            f"[e2e] sprout export joined {len(exported_lines)} records across parent+child chain", flush=True
        )

        # 5. `sprout sweep --yes` unbinds trial-node-a snapshots and blocks subsequent resume.
        print("[e2e] 5/6 running `sprout sweep --yes` on trial-node-a...", flush=True)
        _run_sprout_cli(["sweep", "--yes", str(trial_a_dir)], env=cli_env)
        snaps_after = json.loads(
            _run_sprout_cli(["snapshots", str(trial_a_dir), "--json"], env=cli_env).stdout
        )
        assert snaps_after["swept"] is True
        assert all(not s["resumable"] and s["store_status"] == "swept" for s in snaps_after["snapshots"])

        refused = _run_sprout_cli(
            ["resume", str(trial_a_dir), "--step", "2", "--trial-name", "trial-should-fail"],
            env=resume_env,
            check=False,
        )
        assert refused.returncode != 0, "swept snapshot must not be resumable"
        # Also verify Node B agent rejects the deleted snapshot directly with 404.
        agent_b_client = NodeAgentClient(agent_b_url)
        try:
            agent_b_client.prepare(
                sandbox_id="sbx-deleted-check",
                image="docker.io/library/alpine:3.22",
                store=STORE_URI,
                snapshot_id=step2_snap_id,
            )
            raise AssertionError("Node B agent accepted a swept snapshot")
        except Exception as err:
            assert "not found" in str(err).lower()
        print("[e2e] sprout sweep verified: snapshots swept & resume/restore blocked", flush=True)

        # 6a. Fault 1: uploading (unflushed) snapshot cannot be resumed or restored on Node B.
        print("[e2e] 6/6 testing fault paths (uploading refusal + real WriteLost abort)...", flush=True)
        raw_store = Store(STORE_URI, endpoint_url=s3_endpoint)
        up_sid = "k8s-fault-uploading-s1"
        raw_store.put(
            manifest_key(up_sid),
            SnapshotManifest(snapshot_id=up_sid, status="uploading", sandbox_id="fault", step=1).encode(),
        )
        raw_store.close()
        try:
            agent_b_client.prepare(
                sandbox_id="sbx-uploading-check",
                image="docker.io/library/alpine:3.22",
                store=STORE_URI,
                snapshot_id=up_sid,
            )
            raise AssertionError("Node B agent accepted an uploading snapshot")
        except Exception as err:
            assert "not durable" in str(err).lower()

        # Also check CLI `sprout snapshots` + `sprout resume` reject an uploading journal entry.
        fault_up_dir = trials_dir / "trial-uploading-fault"
        fault_up_dir.mkdir(parents=True, exist_ok=True)
        (fault_up_dir / "config.json").write_text(
            (trial_a_dir / "config.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        (fault_up_dir / "agent").mkdir(exist_ok=True)
        (fault_up_dir / "agent" / "trajectory.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "v": 2,
                            "seq": 1,
                            "run_id": "r-up",
                            "type": "sandbox.created",
                            "backend": "k8s",
                            "store": STORE_URI,
                            "sandbox_id": "sbx-u",
                            "image": "docker.io/library/alpine:3.22",
                        }
                    ),
                    json.dumps(
                        {
                            "v": 2,
                            "seq": 2,
                            "run_id": "r-up",
                            "type": "checkpoint.captured",
                            "step": 1,
                            "snapshot_id": up_sid,
                            "captured": True,
                            "reason": "captured",
                            "disk_only": True,
                            "final": True,
                            "session_ckpt": "/var/lib/sprout-k8s-agent",
                            "source": "gateway",
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        up_list = json.loads(_run_sprout_cli(["snapshots", str(fault_up_dir), "--json"], env=cli_env).stdout)
        assert up_list["snapshots"][0]["store_status"] == "uploading"
        assert up_list["snapshots"][0]["resumable"] is False
        up_resume = _run_sprout_cli(
            ["resume", str(fault_up_dir), "--step", "1", "--trial-name", "trial-up-fail"],
            env=resume_env,
            check=False,
        )
        assert up_resume.returncode != 0 and "still uploading" in up_resume.stderr

        # 6b. Fault 2: real kernel EXT4_IOC_SHUTDOWN on Node A disk triggers WriteLost -> SandboxLostError.
        fault_task = _make_harbor_task(run_dir / "task-fault", instruction="fault-write-lost")
        shutdown_triggered = False

        def inject_ext4_shutdown(messages: list[dict[str, Any]]) -> None:
            nonlocal shutdown_triggered
            if shutdown_triggered:
                return
            if any("fault-write-lost" in str(m.get("content") or "") for m in messages) and any(
                m.get("role") == "assistant" for m in messages
            ):
                shutdown_triggered = True
                # Find the Node A DaemonSet Pod and invoke EXT4_IOC_SHUTDOWN on the active sandbox ext4 mount.
                pods_out = subprocess.run(
                    [
                        str(k3s_bin),
                        "kubectl",
                        "--kubeconfig",
                        str(kubeconfig),
                        "get",
                        "pods",
                        "-l",
                        "app=sprout-node-agent",
                        "--field-selector",
                        "spec.nodeName=node-a",
                        "-o",
                        "jsonpath={.items[0].metadata.name}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()
                py_shutdown = (
                    "import glob, os, fcntl, struct; "
                    "mnts = glob.glob('/var/lib/sprout-k8s/sandboxes/*/disk/mnt'); "
                    "assert mnts; "
                    "fd = os.open(mnts[-1], os.O_RDONLY); "
                    "fcntl.ioctl(fd, 0x8004587D, struct.pack('=I', 2)); "
                    "os.close(fd)"
                )
                subprocess.run(
                    [
                        str(k3s_bin),
                        "kubectl",
                        "--kubeconfig",
                        str(kubeconfig),
                        "exec",
                        pods_out,
                        "--",
                        "python3",
                        "-c",
                        py_shutdown,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )

        llm_server.on_request = inject_ext4_shutdown
        cfg_fault = TrialConfig.model_validate(
            {
                "task": {"path": str(fault_task)},
                "trial_name": "trial-write-lost",
                "trials_dir": str(trials_dir),
                "agent": {
                    "import_path": "ops.k8s_snapshots.vm.k3s_e2e_agent:K3sScriptedAgent",
                    "model_name": "openai/scripted",
                    "env": {
                        "OPENAI_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
                        "OPENAI_API_KEY": "local-test-key",
                    },
                },
                "environment": {
                    "import_path": "sprout_ext.k8s:KubernetesEnvironment",
                    "delete": True,
                    "kwargs": {
                        "store": STORE_URI,
                        "kubeconfig": str(kubeconfig),
                        "node_name": "node-a",
                        "node_agent_endpoints": endpoints_map,
                        "runner_image": "docker.io/library/alpine:3.22",
                        "image_pull_policy": "Never",
                        "gateway_host": "10.0.2.2",
                        "gateway_bind_address": "0.0.0.0",
                        "kubectl_bin": kubectl_cmd,
                        "s3_endpoint": s3_endpoint,
                    },
                },
            }
        )
        trial_fault = await Trial.create(cfg_fault)
        res_fault = await trial_fault.run()
        assert shutdown_triggered, "EXT4_IOC_SHUTDOWN fault was never injected"
        assert res_fault.exception_info is not None
        assert res_fault.exception_info.exception_type == SandboxLostError.__name__, (
            f"expected SandboxLostError, got {res_fault.exception_info}"
        )
        fault_events = journal_events(trials_dir / "trial-write-lost" / "agent" / "trajectory.jsonl")
        assert any(
            e.get("type") == "checkpoint.captured" and e.get("reason") == "sandbox_lost" for e in fault_events
        )
        assert any(e.get("type") == "run.finished" and e.get("status") == "failed" for e in fault_events)
        print("[e2e] WriteLost -> SandboxLostError trial abort verified!", flush=True)

        summary = {
            "passed": True,
            "node_a_trial_s": trial_a_s,
            "node_a_steps": len(snaps_a["snapshots"]),
            "node_b_branch_s": trial_b_s,
            "node_b_steps": len(snaps_b["snapshots"]),
            "exported_chain_records": len(exported_lines),
            "s3_stats": dict(s3_server.stats),
            "llm_calls": llm_server.calls,
            "fault_uploading_refused": True,
            "fault_write_lost_aborted": True,
        }
        (run_dir / "e2e-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print("[e2e] ALL CHECKS PASSED:", json.dumps(summary, indent=2), flush=True)
        return summary
    finally:
        s3_server.shutdown()
        s3_thread.join(timeout=5)
        s3_server.server_close()
        llm_server.shutdown()
        llm_thread.join(timeout=5)
        llm_server.server_close()


def main() -> int:
    asyncio.run(run_e2e())
    return 0


if __name__ == "__main__":
    sys.exit(main())
