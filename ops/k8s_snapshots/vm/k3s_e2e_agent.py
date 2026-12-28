"""Harbor agent running a real in-Pod multi-step loop through Core ``run_with_gateway``.

Runs inside a Kubernetes Pod via ``KubernetesEnvironment``, calls the Sprout gateway over HTTP
from inside the Pod, executes model-requested shell commands inside the Pod's XFS/overlayfs
rootfs, persists conversation state under ``/var/lib/sprout-k8s-agent/state.json``, and resumes
from any step snapshot across nodes with optional message injection.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from sprout.harbor.agent import SproutOptions, check_environment, run_with_gateway

PERSISTENCE_DIR = "/var/lib/sprout-k8s-agent"
_RUNNER_PATH = "/installed-agent/k3s_e2e_runner.py"

_IN_POD_RUNNER = '''"""In-Pod multi-step agent runner talking to Sprout GatewayServer over stdlib urllib."""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

persistence = Path(os.environ["SPROUT_PERSISTENCE_DIR"])
persistence.mkdir(parents=True, exist_ok=True)
state_file = persistence / "state.json"
resume_mode = os.environ.get("SPROUT_RESUME_MODE") == "1"
msg_file = os.environ.get("SPROUT_RESUME_MESSAGE_FILE")
base_url = os.environ["OPENAI_BASE_URL"].rstrip("/")
api_key = os.environ["OPENAI_API_KEY"]
model = os.environ["SPROUT_MODEL"]
instruction = sys.argv[1]

if resume_mode and state_file.is_file():
    state = json.loads(state_file.read_text(encoding="utf-8"))
    messages = list(state["messages"])
    if msg_file and Path(msg_file).is_file():
        messages.append({"role": "user", "content": Path(msg_file).read_bytes().decode("utf-8")})
else:
    messages = [{"role": "user", "content": instruction}]

def save_state() -> None:
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"messages": messages}, indent=2) + "\\n", encoding="utf-8")
    os.replace(tmp, state_file)

for _ in range(12):
    payload = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        reply = json.loads(resp.read().decode("utf-8"))
    msg = reply["choices"][0]["message"]
    content = msg.get("content") or ""
    messages.append({"role": "assistant", "content": content})
    parsed = json.loads(content)
    cmd = parsed.get("cmd")
    if cmd:
        proc = subprocess.run(["/bin/bash", "-ec", cmd], cwd="/work", capture_output=True, text=True)
        obs = f"exit={proc.returncode}\\nstdout={proc.stdout.strip()}\\nstderr={proc.stderr.strip()}"
        if proc.returncode != 0:
            save_state()
            raise SystemExit(f"command failed: {cmd}: {obs}")
        messages.append({"role": "user", "content": obs})
    if not parsed.get("skip_save"):
        save_state()
    if parsed.get("done"):
        break
'''


class K3sScriptedAgent(BaseAgent):  # type: ignore[misc]
    """Harbor ``BaseAgent`` exercising Core ``run_with_gateway`` inside a K8s sandbox Pod."""

    def __init__(
        self,
        *args: Any,
        resume_message_file: str | Path | None = None,
        snapshots: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._sprout = SproutOptions(snapshots=snapshots, resume_message_file=resume_message_file)

    @staticmethod
    def name() -> str:
        return "k3s-scripted-agent"

    def version(self) -> str:
        return "1.0.0"

    async def setup(self, environment: BaseEnvironment) -> None:
        check_environment(
            environment,
            agent_name="K3sScriptedAgent",
            agent_label="k3s-scripted-agent",
            options=self._sprout,
        )
        await environment.exec(f"mkdir -p {PERSISTENCE_DIR} /installed-agent /work", user="root")
        with tempfile.TemporaryDirectory() as staging:
            runner = Path(staging) / "k3s_e2e_runner.py"
            runner.write_text(_IN_POD_RUNNER, encoding="utf-8")
            await environment.upload_file(runner, _RUNNER_PATH)
        await environment.exec(f"chmod a+r {_RUNNER_PATH}", user="root")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        check_environment(
            environment,
            agent_name="K3sScriptedAgent",
            agent_label="k3s-scripted-agent",
            options=self._sprout,
        )
        base_url = self._get_env("OPENAI_BASE_URL")
        if not base_url:
            raise ValueError("K3sScriptedAgent requires OPENAI_BASE_URL in agent env")
        api_key = self._get_env("OPENAI_API_KEY") or "local-test-key"

        async def invoke(_token: str, _gateway_url: str) -> None:
            import shlex

            result = await environment.exec(
                f"python3 {_RUNNER_PATH} {shlex.quote(instruction)}",
                cwd="/work",
                env={"SPROUT_MODEL": self.model_name or "openai/scripted"},
                timeout_sec=180,
            )
            if result.return_code != 0:
                raise RuntimeError(
                    f"in-pod agent failed (exit {result.return_code}): {result.stderr or result.stdout}"
                )

        await run_with_gateway(
            sandbox=environment,
            logs_dir=self.logs_dir,
            slot=self.name(),
            slot_version=self.version(),
            model_name=self.model_name,
            instruction=instruction,
            persistence_dir=PERSISTENCE_DIR,
            base_url=base_url,
            api_key=api_key,
            options=self._sprout,
            gateway_env=lambda token, url: {"OPENAI_API_KEY": token, "OPENAI_BASE_URL": url},
            invoke=invoke,
            require_user_request=True,
        )
