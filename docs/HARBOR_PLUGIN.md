# Harbor trials on a Sprout sandbox

`src/sprout/harbor/` runs the trials of Harbor 0.22.0 in Sprout's rootless podman sandbox. It
has two parts that a Harbor user names on Harbor's command line:

| Import path | What it is |
|---|---|
| `sprout.harbor:PodmanEnvironment` | Harbor's environment. Each trial runs in a podman container whose rootfs is a btrfs subvolume. |
| `sprout.harbor:SproutOpenHandsSDK` | Harbor's `openhands-sdk` agent, with a disk snapshot after each reply of the model |

A new trial can start from any of these snapshots.
[ADR-0010](decisions/0010-harbor-openhands-resume.md) gives the reasons and the limits.

The same environment gives the reference rewards that the worker's `harbor` grade must equal.
Evaluations and the task gate do not use it. They submit Run Store jobs
([evaluation](EVALUATION.md)), and the worker runs each task's verifier itself.

Read this document to run an OpenHands trial with a snapshot for each step, to start a trial
from such a step, or if you change the worker's `harbor` grade, the podman sandbox or the Harbor pin.

## Run an OpenHands trial

You need these things:

- Sprout with the `harbor` extra: `pip install -e '.[harbor]'`
- podman, a btrfs store and `runtime/sprout-runtime` ([set up the host](../README.md#1-set-up-the-host))
- a Harbor task with a prebuilt `docker_image` and a network in its agent phase
- a model that OpenHands calls through the OpenAI Chat Completions API
  (`/v1/chat/completions`), and a provider with that endpoint

The gateway does not serve the Responses API (`/v1/responses`). OpenHands uses that API for some
model names, such as `openai/gpt-5.1`, so these models do not work. Their trial fails with
`unknown path /v1/responses`.

Do these steps:

1. Set `LLM_BASE_URL` to the provider's endpoint, such as `https://provider.example/v1`, and
   `LLM_API_KEY` to its key.
2. Run the trial. Put `openai/` before the provider's model name, so that OpenHands sends
   its requests to `LLM_BASE_URL` in the OpenAI format:

   ```bash
   harbor trial start --path <task directory> \
       --env sprout.harbor:PodmanEnvironment \
       --agent sprout.harbor:SproutOpenHandsSDK \
       --model openai/<model>
   ```

3. List the steps of the trial:

   ```bash
   python -m ops.report snapshots <trial directory>
   ```

4. When you no longer need the snapshots, delete them. Sprout never deletes them itself:

   ```bash
   python -m sprout.worker sweep <trial directory>/agent/trajectory.jsonl --yes
   ```

Harbor installs the latest `openhands-sdk` in the sandbox. Add `--agent-kwarg version=<release>`
to select a release.

### A step is one reply of the model

Step 1 is the first reply of the model and everything that its tool calls did. A reply with
several tool calls is one step. The snapshot of a step holds the files of the sandbox and the
conversation of OpenHands at the end of that step. It holds no processes. The last snapshot
comes after the agent exits and before Harbor uploads the verifier's `/tests`.

**The step numbers of Sprout are not the `step_id` of Harbor.** Harbor's
`agent/trajectory.json` numbers the user's message too. Use the numbers that `ops.report`
prints.

If a snapshot fails, the trial goes on. The report then shows the step with the reason
`failed`, without a snapshot id, and no run can start from it.

## Start a trial from a step

A resumed trial is a new Harbor trial. Its sandbox starts from the snapshot of step k, and
OpenHands continues the saved conversation with step k+1. It does not run the tool calls of
steps 1 to k again. Then Harbor runs the verifier.

Do these steps:

1. List the steps of the source trial with `python -m ops.report snapshots <trial directory>`.
   Select a step whose `branch-point` is `yes`. Note its snapshot id, its step number, and the
   run id, which is the first word after `==`.
2. Run the same task with the three options of a resume. The store must be the one that holds
   the snapshot:

   ```bash
   harbor trial start --path <task directory> \
       --env sprout.harbor:PodmanEnvironment \
       --environment-kwarg snapshot=<snapshot id> \
       --environment-kwarg source_run_id=<run id> \
       --environment-kwarg source_step=<step> \
       --agent sprout.harbor:SproutOpenHandsSDK \
       --model openai/<model>
   ```

3. List the steps of the new trial in the same way. They start at k+1.

The three options go together. Sprout raises `ValueError` if one is missing, and if the store
does not hold the snapshot. The snapshot stays read-only, so any number of trials can start
from it. A resume from the last step of a finished conversation asks the model nothing, unless
you add a message.

Harbor gives the options to a separate verifier too. The verifier ignores them and starts from
its own image. A shared verifier runs in the resumed sandbox.

### Add a message

To add one user message before step k+1, write it to a UTF-8 file and add this option to the
command of step 2:

```bash
--agent-kwarg resume_message_file=<path of the file on this host>
```

OpenHands gets the exact text of the file one time, directly after the history of step k.
Sprout does not strip, parse, write or select the text. The message comes from a file because
Harbor strips the value of an option and parses it as JSON. A message also continues a
conversation that was finished. Without a resume, the option raises `ValueError`.

### What a resume does not restore

- **Processes.** A snapshot holds files and the conversation. It holds no background process and
  no state of the agent's terminal: its current directory, its shell variables and an active
  venv. OpenHands gets no notice of this. A task that needs a service from an earlier step can
  score 0.
- **A step whose snapshot failed.** No trial can start from it. Select another step.
- **Separate costs.** The `agent/trajectory.json`, the token counts and the cost of the new
  trial include steps 1 to k.

## The provider's key stays outside the sandbox

The agent's model requests go to a gateway in Harbor's process, and the gateway sends them to
the provider. The sandbox gets the address of the gateway and a token that only this gateway
accepts. Sprout does not put the provider's key or URL into the sandbox.

There is one exception. The gateway sends the body of a provider's error to the agent unchanged.
If the provider repeats the key in an error message, the key enters the sandbox and the files of
the trial, such as `result.json` and `agent/openhands_sdk.txt`. Before you share a trial that has
a provider error, search its files and its snapshots for the key.

The gateway also sees when the agent asks for its next reply. At that moment the tool calls
of the last step are done, so the gateway takes the snapshot and then forwards the request.

## What a trial writes

Harbor's own outputs are unchanged. Sprout adds these files to the trial directory:

| File | What it holds |
|---|---|
| `agent/trajectory.jsonl` | the journal: the sandbox, each model request and one `checkpoint.captured` record for each step. The journal of a resumed trial starts with `fork.origin`, which has `snapshot_id`, `source_run_id` and `source_step`. |
| `<session id>.podman.json` | the receipt: `backend`, `sandbox_id`, `store`, `image`, `overlay` (the base and the `RUN` steps, or null), `snapshot`, `source_run_id`, `source_step`, `is_separate_verifier` and `ignored_snapshot`. In a resumed sandbox, `image` is the snapshot id. `ignored_snapshot` is the snapshot that a separate verifier did not use. |

## Harbor's trials are the reference for the harbor grade

The worker's `harbor` grade is correct when it gives the reward that Harbor's own trial gives
for the same agent on the same task. Both sides start their sandboxes through the same podman
pool. So the test compares two ways to run an agent and a verifier on one sandbox stack. The
figure shows the two paths and the comparison.

<p align="center">
  <img src="figures/harbor-plugin-reference.svg" width="900" alt="On the left, a Harbor 0.22.0 Trial runs Harbor's oracle or nop agent and Harbor's verifier. It calls PodmanEnvironment, from sprout.harbor, to start, run commands in and stop the sandbox. PodmanEnvironment calls a podman pool of its own. On the right, the Sprout worker runs a rollout job of the same agent, then a grade job with the benchmark harbor, from the rollout's snapshot or in the sandbox that the rollout kept. Each job of the worker reaches a podman pool through a SandboxSession of its own. Both sides use the same pool class, PodmanPool from sprout_sandbox. It starts a podman sandbox: a container whose rootfs is a btrfs subvolume, with sprout-runtime inside. The reward of the Harbor trial and the reward of the worker's grade go to the test test_harbor_grade_live.py, which requires them to be equal."/>
</p>
<p align="center"><sub>Harbor's trial and the worker's grade run on the same podman pool, and a test requires their rewards to be equal.</sub></p>

`tests/sprout_sandbox/test_harbor_grade_live.py` does these steps on the fixture task
`tests/fixtures/harbor/shell-task`:

1. Harbor runs the trials of its `oracle` and `nop` agents on `PodmanEnvironment`. The
   helper `harbor_trial` in `tests/sprout_sandbox/harbor_trials.py` makes each trial.
2. The worker runs the same two agents as rollouts, through its attempt entry point.
3. The worker grades each rollout with the `harbor` grade, from the rollout's final snapshot.
4. The worker runs the two agents again, keeps each sandbox, and grades each rollout in the
   sandbox that it kept.
5. The test requires each grade's reward to equal Harbor's reward: 1 for `oracle` and 0 for
   `nop`.

## Options of the environment

Give each option as `--environment-kwarg <name>=<value>`, or in the `kwargs` of a
`TrialConfig`:

| Keyword | Default | What it gives |
|---|---|---|
| `store` | `$SPROUT_PODMAN_STORE`, else `~/sprout-btrfs` | the btrfs directory that `ops/btrfs_store.sh` made |
| `runtime_bin` | `runtime/sprout-runtime` of the checkout | the runtime binary. Each container gets it at `/usr/local/bin/sprout-runtime`. |
| `snapshot`, `source_run_id`, `source_step` | none | the step to start from ([a resume](#start-a-trial-from-a-step)) |
| `podman_bin` | the first of these: `$SPROUT_PODMAN_BIN`, the podman that `ops/setup_podman.sh` installed, `podman` on `PATH` | the podman binary |

## What the environment does

When Harbor starts the environment, the environment does these steps:

1. It starts a container from the task's `docker_image`, or from the `FROM` image of the
   overlay. It pulls an image that is not local. The container gets the task's CPUs and memory
   as limits, and the baseline network policy.
2. It writes the receipt.
3. As root, it makes the log directories of Harbor and the directory of the OpenHands
   conversation, with mode 777.
4. It puts the task's files into the sandbox, as the table below says.

In a resume, step 1 uses the snapshot in the place of an image, and the environment does not do
step 4. The snapshot has the task's files already, with the agent's changes.

| Condition | What the environment does |
|---|---|
| The `Dockerfile` is `FROM` the task's own image, or the task has no `docker_image`. This is an **overlay**, such as the `tests/Dockerfile` of a separate verifier. | It uploads the `COPY` sources and then runs the `RUN` steps as root, in the image's `WorkingDir`, each within the task's `build_timeout_sec`. |
| The `Dockerfile` is `FROM` another image. | Nothing. That `Dockerfile` is the recipe of the prebuilt image. |
| There is no `Dockerfile`, and the directory holds files. | It uploads the directory, as Harbor's base class does. |

After the start, the environment answers Harbor's calls as follows:

| Harbor's call | What the environment does |
|---|---|
| `exec` | It runs the command with bash, in Harbor's `cwd`, else the task's `workdir`, else the image's `WorkingDir`. It runs as the user that Harbor names, else as the image's `User`, with that user's `HOME`. |
| `exec`, the result | It returns the exit code and both streams, each at most 16 MiB. A timeout raises `TimeoutError`. A command without an exit code raises `RuntimeError`. |
| `upload_file`, `upload_dir`, `download_file`, `download_dir` | It copies the files. An uploaded directory belongs to root. |
| a phase network policy | It connects the running container to its network, or disconnects it. |
| `stop` | With `delete`, it destroys the container. Without `delete`, it leaves the container running. `python -m sprout.worker reap` or a person removes it later. |

## Each sandbox has its own network

Each podman sandbox has a bridge network of its own, because a shared bridge lost traffic
whenever a container joined or left it. The figure shows two sandboxes, their networks and
the route that does not exist between them.

<p align="center">
  <img src="figures/harbor-plugin-networks.svg" width="900" alt="Two sandboxes on one host. The container of sandbox A connects to the network named after sandbox A, and the container of sandbox B connects to the network named after sandbox B. Each network is a bridge that podman creates with --disable-dns and isolate=true. A container is connected to its network only while its sandbox is online: podman network connect and podman network disconnect switch it. Each network carries its container's traffic, DNS included, to the host, whose upstream resolvers the container's resolv.conf names. No aardvark-dns runs. The two networks have no route to each other, because of isolate=true."/>
</p>
<p align="center"><sub>Each container has a bridge network of its own, with no DNS server of podman's and no route to the network of another sandbox.</sub></p>

A Linux bridge whose address nobody set takes the lowest MAC among its ports. On one bridge
for every sandbox, a container that joined or left changed the lowest MAC when its own MAC
was the lowest. Then the gateway's MAC moved under all the other containers. Their packets
went nowhere until their neighbour entries refreshed.

On netavark 1.4, the version in Ubuntu 24.04, we measured 47 MAC changes in 20 s of churn.
Every resolver timed out while it lasted. 42 of 176 TerminalBench gate trials at 32 workers
logged failed lookups.

The sandbox networks also run without aardvark-dns (`--disable-dns`). aardvark-dns is one
process for every network, and it reloads on each change of membership. Without it,
`resolv.conf` names the host's upstream resolvers. With `isolate=true`, no sandbox reaches
the network of another.

The pool names each network after its sandbox. Each network and each container carries the
labels `sprout.managed=1` and `sprout.store=<store>`. The pool creates an offline sandbox,
disconnects it and only then starts it, so that its first command already runs offline.

## Admission limits

The environment refuses a task when Harbor constructs it, before a container exists. It never
falls back to Docker. Each of these raises `ValueError`:

- a compose file in the environment directory
- task-side MCP servers
- a host mount other than `/logs/agent`, `/logs/user-agent`, `/logs/verifier` and
  `/logs/artifacts`
- a task without a `docker_image` whose `Dockerfile` a sandbox cannot replay, or that has no
  `Dockerfile`
- a `Dockerfile` `FROM` the task's own image that a sandbox cannot replay

`--force-build` raises `ValueError` at the start, because Sprout never builds an image. Harbor's
base class refuses what the environment does not offer: GPUs and TPUs, resource requests,
network allowlists and Windows tasks.

A sandbox can replay a `Dockerfile` that has only these instructions:

- one `FROM`
- `COPY <src> <dst>`, without options, from a source that exists
- `RUN`

Each other instruction, such as `ENV`, `WORKDIR` or `USER`, and a second `FROM`, makes the
`Dockerfile` one that a sandbox cannot replay.

`SproutOpenHandsSDK` raises `ValueError` in each of these cases:

- another environment than `PodmanEnvironment`, such as Harbor's default `--env docker`
- a task with `[[steps]]`, in a new trial and in a resume
- an agent phase without a network
- a `resume_message_file` without a resume
- no `LLM_BASE_URL`

Harbor gives the agent its environment only after the start. So these errors come after the
sandbox starts. Each one except the last comes before the installation of OpenHands. The limit on
`[[steps]]` is only for this agent. Other agents can run such a task in `PodmanEnvironment`.

## Validate

Do these steps:

1. Run the tests that need no podman:

   ```bash
   python3 -m pytest tests/harbor tests/contract/test_harbor_task.py -q -m "not slow"
   ```

2. Check the pinned API surface of Harbor:

   ```bash
   python ops/contracts/ci_check.py --slot harbor
   ```

   The command prints `0 failures` when Harbor still has each pinned class, method and
   field.
3. Run each large test file alone, while no experiment uses the store:

   ```bash
   python3 -m pytest tests/harbor/test_live.py -m slow
   python3 -m pytest tests/harbor/test_openhands.py -m slow
   python3 -m pytest tests/sprout_sandbox/test_harbor_grade_live.py -m slow
   ```

4. Run the dataset test:

   ```bash
   python3 -m pytest tests/contract/test_harbor_task_datasets.py -m slow
   ```

The large tests of step 3 are marked `slow`. They need these things:

- Harbor, from the `harbor` extra
- podman
- `btrfs-progs`
- the runtime binary `runtime/sprout-runtime`
- a btrfs store at `SPROUT_PODMAN_STORE` (default `~/sprout-btrfs`)
- access to PyPI, because Harbor installs `openhands-sdk` in the sandbox

`tests/harbor/test_openhands.py` needs only Harbor and PyPI. Each of the others skips with a
reason when one of the first five is missing. They also skip when
the store is in use: when it has a live sandbox, or when a container with the label
`sprout.managed=1` exists. A large test removes each container, network and subvolume that
appears while it runs.

The tests check these behaviors:

- `tests/harbor/test_live.py` runs an OpenHands trial through Harbor's command line, with a
  scripted model in the place of a provider. It checks each step, its snapshot and the report.
  Then it starts two trials from step 2, one with a shared and one with a separate verifier.
  The file also runs Harbor's `oracle` and `nop` trials, which must score 1 and 0 and leave
  nothing behind. It checks an image whose `USER` is not root and the phase network policy too.
- `tests/harbor/test_openhands.py` runs the OpenHands runner of the sandbox on the host, with the
  real SDK. It checks the first model request after a resume, and each byte of an added message.
- `tests/sprout_sandbox/test_harbor_grade_live.py` grades the worker's own `oracle` and
  `nop` rollouts of the same task with the `harbor` grade. It grades from the snapshot and
  in the kept sandbox, and compares the rewards with Harbor's.
- `tests/contract/test_harbor_task_datasets.py` checks that
  `sprout.contract.harbor_task.load_task` reads every task of the three datasets as Harbor's
  own task model reads it. It needs `harbor==0.22.0` and the datasets under
  `$SPROUT_HARBOR_DATASETS` (default `~/ash-data/datasets`), and it starts no sandbox.
