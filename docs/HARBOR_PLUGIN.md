# Harbor trials on a Sprout sandbox

`src/sprout/harbor/` runs the trials of Harbor 0.22.0 in Sprout's rootless podman sandbox. It
provides the environment and two checkpointed agents that a Harbor user names on Harbor's command line:

| Import path | What it is |
|---|---|
| `sprout.harbor:PodmanEnvironment` | Harbor's environment. Each trial runs in a podman container whose rootfs is a btrfs subvolume. |
| `sprout.harbor:SproutOpenHandsSDK` | Harbor's `openhands-sdk` agent, with a disk snapshot after each reply of the model. |
| `sprout.harbor:SproutMiniSweAgent` | Harbor's `mini-swe-agent` agent (pinned to `2.4.6` by default), with the same per-step snapshots, snapshot switch, resume, and message insertion. |

A new trial can start from any of these snapshots.
[ADR-0010](decisions/0010-harbor-openhands-resume.md) gives the reasons and the limits.

Read this document to run an OpenHands or mini-swe-agent trial with a snapshot for each step, to start
a trial from such a step, or if you change the podman sandbox or the Harbor pin.

## Run a trial

You need these things:

- Follow the [Quick Start](../README.md#1-install-sprout-and-set-up-the-host) for either
  an editable refactor checkout or a verified wheel in a separate environment. Without a
  trusted build record, build from the reviewed SHA. Verify the source, revision and SHA-256
  on receipt before installing with dependencies. Both paths provide Harbor 0.22.0 and
  the `sprout` command.
- Check rootless Podman and the btrfs mount separately on each path. Require
  `sprout doctor` to exit 0, check that Podman and the store report `ok`, and record
  any keyring warning.
- a Harbor task with a prebuilt `docker_image` and a network in its agent phase
- a model called through the OpenAI Chat Completions API (`/v1/chat/completions`), and a hosted
  endpoint serving that API

The gateway does not serve the Responses API (`/v1/responses`). Models or options that switch to
`/v1/responses` (such as OpenHands with some `openai/` models, or mini-swe-agent with
`reasoning_effort` on an `openai/` model) are not checked pre-start and fail on their first request
with HTTP 404 (`unknown path /v1/responses`).

### OpenHands (`SproutOpenHandsSDK`)

1. Set `LLM_BASE_URL` to the provider's OpenAI-compatible endpoint, such as
   `https://provider.example/v1`, and `LLM_API_KEY` to its key.
2. Run the trial. Put `openai/` before the model name so requests go to `LLM_BASE_URL` in the
   OpenAI Chat Completions format:

   ```bash
   harbor trial start --path <task directory> \
       --env sprout.harbor:PodmanEnvironment \
       --agent sprout.harbor:SproutOpenHandsSDK \
       --model openai/<model>
   ```

Harbor installs the latest `openhands-sdk` in the sandbox. Add `--agent-kwarg version=<release>`
to select a release.

### mini-swe-agent (`SproutMiniSweAgent`)

1. Set `OPENAI_BASE_URL` (or `OPENAI_API_BASE`) to the provider's OpenAI-compatible endpoint, such
   as `https://provider.example/v1`, and `OPENAI_API_KEY` (or `MSWEA_API_KEY`) to its key.
2. Run the trial (or pass `agent="mini-swe-agent"` to `sprout.run(...)`):

   ```bash
   harbor trial start --path <task directory> \
       --env sprout.harbor:PodmanEnvironment \
       --agent sprout.harbor:SproutMiniSweAgent \
       --model openai/<model>
   ```

`SproutMiniSweAgent` pins `mini-swe-agent==2.4.6` by default because its sandbox runner hooks
`DefaultAgent`'s loop to persist state per step and continue on resume. Add
`--agent-kwarg version=<release>` (for example `version=2.4.5`) to override the installed release.

### Inspect and clean up snapshots

1. List the captured SPROUT steps and their resumability:

   ```bash
   sprout snapshots <trial directory>
   ```

2. When you no longer need the snapshots, preview and delete them with `sprout sweep` (dry run by
   default; `--yes` deletes them). Sprout never deletes snapshots itself:

   ```bash
   sprout sweep <trial directory>
   sprout sweep <trial directory> --yes
   ```

### Turn snapshots off for a trial

By default, every model reply captures a read-only btrfs snapshot. To skip all per-step snapshots
on a baseline run or a resumed leaf branch that will not be forked again:

- In `harbor trial start`: add `--agent-kwarg snapshots=false`
- In `sprout resume`: add `--no-snapshots`
- In Python: pass `snapshots=False` to `sprout.run(...)` or `sprout.resume(...)`

With snapshots off, the trial finishes and Harbor writes `result.json` as usual, `<store>/snapshots/`
receives zero new entries, and `sprout snapshots <trial directory>` exits 0 reporting no resumable
snapshots. A resumed leaf keeps its source snapshot read-only and unchanged. A trial run with
snapshots off cannot be the source of a later `sprout resume`.

### A step is one reply of the model

Step 1 is the first reply of the model and everything that its tool calls did. A reply with
several tool calls is one step. The snapshot of a step holds the files of the sandbox and the
conversation of OpenHands at the end of that step. It holds no processes. The last snapshot
comes after the agent exits and before Harbor uploads the verifier's `/tests`.

**The step numbers of Sprout are not the `step_id` of Harbor.** Harbor's
`agent/trajectory.json` numbers system/user messages too (for both OpenHands and mini-swe-agent).
Use the `step` values reported by `sprout snapshots` or `agent/trajectory.jsonl`.

If a snapshot fails, the trial goes on. The journal then records the step with the reason
`failed`, without a snapshot id, and no run can start from it.

## Start a trial from a step

A resumed trial is a new Harbor trial. Its sandbox starts from the snapshot of step k, and
OpenHands continues the saved conversation with step k+1. It does not run the tool calls of
steps 1 to k again. Then Harbor runs the verifier.

Do these steps:

1. List the resumable SPROUT steps of the source trial:

   ```bash
   sprout snapshots <trial directory>
   ```

2. Resume from step `k` with `sprout resume` (no manual copying of `snapshot`, `source_run_id`, or
   `source_step` required):

   ```bash
   sprout resume <trial directory> --step <k>
   ```

   Pass `--no-snapshots` to skip snapshots on the resumed leaf, `--message-file <path>` to insert
   one `user` or `assistant` JSON message, or `--trial-name`, `--trials-dir`, `--store`, and
   `--model` to override defaults. `sprout resume` validates inputs and snapshot availability before
   starting a container (exiting 2 on invalid input) and never modifies any file of the source trial.

   If you invoke Harbor directly, pass the three environment kwargs manually instead:

   ```bash
   harbor trial start --path <task directory> \
       --env sprout.harbor:PodmanEnvironment \
       --environment-kwarg snapshot=<snapshot id> \
       --environment-kwarg source_run_id=<run id> \
       --environment-kwarg source_step=<step> \
       --agent sprout.harbor:SproutOpenHandsSDK \
       --model openai/<model>
   ```

3. Inspect the new trial's steps with `sprout snapshots <new trial directory>`. Its captured steps
   start at k+1.

The three options go together. Sprout raises `ValueError` if one is missing, and if the store
does not hold the snapshot. The snapshot stays read-only, so any number of trials can start
from it. A resume from the last step of a finished conversation asks the model nothing, unless
you add a message.

`sprout resume` and `sprout.resume` use the current on-disk task at the source trial's original
location, so edits to the task (including `tests/test.sh`) are used when scoring the resumed trial.
When the source trial recorded a relative task path with an absolute `trials_dir` so its launch
directory cannot be derived, Sprout matches candidates against the recorded task digest and rejects
a modified task (`InvalidResumeError` / exit 2); pass an absolute task path if you plan to edit the
task after the source run.

Harbor gives the options to a separate verifier too. The verifier ignores them and starts from
its own image. A shared verifier runs in the resumed sandbox.

### Add a message

To add one `user` message or insert one `assistant` reply on a resume, write one OpenAI Chat
Completions message JSON object to a UTF-8 file on this host and pass it through `--message-file`
(or `--agent-kwarg resume_message_file=<path>` when calling `harbor trial start` directly):

```bash
sprout resume <trial directory> --step <k> --message-file <path of the JSON file on this host>
```

`--message-file` is the sole message option, and `"role"` (`"user"` or `"assistant"`) selects the
insertion mode. `sprout.resume` and `sprout resume` validate the file on the host before starting
any container; direct `harbor trial start` validates it during agent setup, after the container
starts and before OpenHands is installed:

- **`"role": "user"`**: requires `"content"` to be a UTF-8 JSON string (no lone surrogates):

  ```json
  {
    "role": "user",
    "content": "Stop editing config; inspect the failing assertion and re-run pytest -q."
  }
  ```

  Sprout extracts `"content"` unchanged (no strip, no second JSON parse) and uploads only its
  UTF-8 bytes into the sandbox. The agent adds that turn once as one user message directly after
  the history of step k, and can wake a conversation that was finished at its final step (inherited
  `step_limit`/`cost_limit` still apply; for `SproutMiniSweAgent`, if `step_limit` is already
  exhausted when a resume starts, it is raised to `n_calls + 5` and recorded in
  `mini-swe-agent.trajectory.json`; if `cost_limit` is already exhausted so zero model requests are
  sent and the user message is not delivered, the trial fails with `ValueError` without running the
  verifier). When
  `"content"` contains any visible character, the entire text (including leading/trailing
  whitespace and `\r\n`) reaches the model unchanged; when `"content"` contains only whitespace,
  Sprout still uploads the original bytes and OpenHands saves them in the user event, but
  OpenHands SDK sends an empty string to the model. Extra keys besides `"role"` and `"content"`
  (such as `"name"`) are not refused; only `"content"` is delivered to the agent.

- **`"role": "assistant"`**: holds `"role": "assistant"`, `"content"`, and optional `"tool_calls"`.
  When `"tool_calls"` is present, it must be a list of objects, each with a non-empty `"id"`,
  `"type": "function"`, and `"function"` containing a non-empty `"name"` (plus `"arguments"` as a
  JSON string):

  ```json
  {
    "role": "assistant",
    "content": "Check the log first.",
    "tool_calls": [
      {
        "id": "call_inserted_1",
        "type": "function",
        "function": {
          "name": "terminal",
          "arguments": "{\"command\": \"echo inserted >> log.txt\"}"
        }
      }
    ]
  }
  ```

  The file stays on the host and is never copied into the sandbox. The gateway answers request k+1
  locally with `choices[0].message` equal to the file's JSON object unchanged (zero upstream calls,
  zero tokens, and one `gateway.request` record with `status: "inserted"`):

  - **Tool names follow each harness**: use `"terminal"` for `SproutOpenHandsSDK` and `"bash"`
    (with `{"command": "..."}`) for `SproutMiniSweAgent`. Sprout does not translate tool names
    across harnesses.
  - **With `tool_calls`**: the gateway returns `finish_reason: "tool_calls"`. The agent executes
    each tool call as step k+1, Sprout captures step k+1's snapshot when request k+2 arrives, and
    request k+2 goes to the model with step k's history, the inserted message, and its tool results.
  - **With non-blank text and no tool calls** (no `"tool_calls"` or `"tool_calls": []`): the
    gateway returns `finish_reason: "stop"` with zero upstream calls. OpenHands treats it as a
    normal final reply and ends the run at step k+1, capturing step k+1 as the final snapshot and
    running the verifier. mini-swe-agent follows its own `DefaultAgent` behavior: a reply without a
    `bash` tool call raises `FormatError`, appends a user retry prompt, captures step k+1, asks the
    model again, and stops after 3 consecutive format errors (`RepeatedFormatError`).
  - **From the final step of a finished conversation**: both OpenHands and mini-swe-agent exit
    without sending a model request, so the assistant message is never inserted. Sprout raises
    `ValueError` after the agent exits and the trial fails without running the verifier (use a
    `"role": "user"` message file to wake a finished conversation).

Passing `resume_message_file` without a resume, or pointing `--message-file` / `resume_message_file`
to a missing, non-UTF-8, invalid JSON, non-object (such as an array, bare string, or plain text),
unsupported `role`, invalid `user` `content`, or invalid `assistant` `tool_calls` file is rejected
at two points:

- **`sprout.resume` / `sprout resume`**: before any container starts (`InvalidResumeError` from
  `sprout.resume`, exit 2 from `sprout resume`).
- **Direct `harbor trial start` (`SproutOpenHandsSDK` / `SproutMiniSweAgent`)**: during agent
  setup, after the container starts and before agent installation (`ValueError`).

## The `sprout` CLI and public `async` Python API

`sprout --help` exposes six subcommands:

| Command | What it does |
|---|---|
| `sprout snapshots <target> [--store <dir>] [--json]` | List SPROUT steps, snapshot IDs, resumability, and the Harbor step-numbering note. |
| `sprout resume <trial_dir> --step <k> [--message-file <json>] [--no-snapshots] [--trial-name <name>] [--trials-dir <dir>] [--store <dir>] [--model <model>]` | Resume from step `k` via Harbor's documented `TrialConfig`/`Trial` API without modifying the source trial. |
| `sprout sweep <target...> [--yes] [--store <dir>]` | Preview (default dry run) or delete (`--yes`) a trial's snapshots from its btrfs store. |
| `sprout doctor [--json] [--store <dir>] [--podman-bin <path>]` | Check Podman, btrfs store mount options, and keyring quota on this host (no Go or runtime binary required). |
| `sprout reap [--dry-run] [--older-than <duration>] [--store <dir>] [--podman-bin <path>]` | Reclaim managed Podman sandboxes whose owner process (`sprout.pid`) has exited; keeps live and unknown-owner sandboxes (unless `--older-than` is passed) and never deletes snapshots. |
| `sprout export <target> [-o <file>]` | Export raw model requests and responses from `gateway.raw` records as 12-key JSONL, always joining the parent chain. |

`sprout snapshots`, `sprout resume`, `sprout sweep`, and `sprout export` are thin printers over
Sprout's public `async` Python API (`import sprout`):

- `await sprout.run(task, *, model, agent="openhands", snapshots=True, ...)` -> `TrialRun` (`agent` accepts `"openhands"`, `"mini-swe-agent"`, or a `module:Class` import path)
- `await sprout.list_snapshots(target, *, store=None)` -> `SnapshotList`
- `await sprout.resume(source_trial, *, step, message_file=None, snapshots=True, ...)` -> `TrialRun`
- `await sprout.export(target, *, output=None)` -> `list[dict[str, Any]]`
- `await sprout.sweep(target, *, store=None, dry_run=False)` -> `SweepResult`

Invalid inputs or missing trial/snapshot/export state raise `SproutError` (`InvalidResumeError`,
`SnapshotNotFoundError`, `TrialNotFoundError`, `ExportError`), which the CLI maps to exit code 2.
External Python packages can import only top-level `sprout` and await concurrent trials with
`asyncio.gather`.

### Export raw model records

Every model call through Sprout's gateway (forwarded reply, upstream error, locally inserted
assistant reply, or `snapshots=false` run) writes one `gateway.raw` event to `agent/trajectory.jsonl`
with its SPROUT step number and field-level unchanged `request` and `response` (extension fields such
as `logprobs` and `token_ids`, key order, exact JSON decimal numbers, and declared-charset non-JSON
text are preserved; route API keys and slot tokens are redacted in the journal).

Run `sprout export <trial directory> [-o <out.jsonl>]` (or `await sprout.export(target, output=...)`)
to write one JSON object per raw call with exactly 12 keys: `step`, `trial`, `run_id`, `parent`,
`parent_run_id`, `source_step`, `from_parent`, `snapshot_id`, `status`, `http_status`, `request`,
and `response` (no `reward` or RL-computed fields). Export always joins the parent chain recursively
through `fork.origin.source_trial` (there is no option to turn parent joining off), preserves retries
of the same step in execution order, sets `snapshot_id` to `null` when snapshots were off or failed,
and requires no Podman or btrfs access. If any journal in the chain is missing, lacks `gateway.raw`
records, omits `source_trial`, has a `run_id` mismatch or cycle, or has a gap in steps `1..N`,
`sprout export` exits 2 with the reason on stderr without creating the output file.

### Verify a resumed export

For a clean-start check, run the [Quick Start trial](../README.md#2-run-inspect-resume-and-clean-up-trials)
once per installation in separate workspaces. Record the task source and revision, prebuilt image
identity, SDK version and model. Keep snapshots enabled. Stop and retain the failure if a prerequisite,
command, trial, capture or comparison fails.

1. In `sprout snapshots "$P" --json`, find a non-final step k with both `captured` and
   `resumable` true. Save the listing and snapshot ID. An empty list can still exit 0.
   Resume from k and take the new child directory C from the successful command's `trial_dir`.
2. Export C while both journals are in place. In the child's `agent/trajectory.jsonl`, check
   `fork.origin` against the parent P. Match `source_trial`, `source_run_id`, `source_step`
   and `snapshot_id` to P's resolved path, run ID, k and chosen snapshot. Cross-check the
   agent's Podman receipt when available.
3. Compare every 12-field export row locally against the two journals. Expect all parent
   `gateway.raw` calls through k in order, then the child's calls starting at k+1. Preserve
   retries within a step. Require all steps 1 through k, no later parent rows and at least
   one new child call. Match each resolved trial path, run ID, step, status, HTTP status,
   request and response. Match each snapshot ID to that trial's checkpoint for the step.
4. Parent rows have `from_parent=true` and the chosen snapshot at k. Child rows have
   `from_parent=false`, the child run ID, `parent` pointing to P, its run ID in
   `parent_run_id` and `source_step=k`.

Keep raw payloads private. For each run, link the redacted command transcript and exit codes to
the listing, journal excerpts, fork metadata and row comparison. Include counts, ordered steps,
IDs and payload equality results. Use consistent aliases and omit secrets and sensitive URLs.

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

The gateway also sees when the agent asks for its next reply. At that moment the tool calls
of the last step are done, so the gateway takes the snapshot and then forwards the request.

## What a trial writes

Harbor's own outputs are unchanged. Sprout adds these files to the trial directory:

| File | What it holds |
|---|---|
| `agent/trajectory.jsonl` | the journal: the sandbox, each model request (`gateway.raw` and `gateway.request`), and one `checkpoint.captured` record for each step (when snapshots are on). The journal of a resumed trial starts with `fork.origin`, which has `snapshot_id`, `source_run_id`, `source_step`, and `source_trial`. |
| `<session id>.podman.json` | the receipt: `backend`, `sandbox_id`, `store`, `image`, `overlay` (the base and the `RUN` steps, or null), `snapshot`, `source_run_id`, `source_step`, `source_trial`, `is_separate_verifier` and `ignored_snapshot`. In a resumed sandbox, `image` is the snapshot id. `ignored_snapshot` is the snapshot that a separate verifier did not use. |

## Options of the environment

Give each option as `--environment-kwarg <name>=<value>`, or in the `kwargs` of a
`TrialConfig`:

| Keyword | Default | What it gives |
|---|---|---|
| `store` | `$SPROUT_PODMAN_STORE`, else `~/sprout-btrfs` | the btrfs directory that `ops/btrfs_store.sh` made |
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
| `exec`, the result | It returns the exit code and both streams, each at most 16 MiB. A timeout raises `TimeoutError`. A dead container raises `PodmanError`. |
| `upload_file`, `upload_dir`, `download_file`, `download_dir` | It copies the files. An uploaded directory belongs to root. |
| a phase network policy | It connects the running container to its network, or disconnects it. |
| `stop` | With `delete`, it destroys the container. Without `delete`, it leaves the container running. `sprout reap` or a person removes it later. |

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
labels `sprout.managed=1`, `sprout.store=<store>` and `sprout.pid=<pid>`. The pool creates an offline sandbox,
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

`SproutOpenHandsSDK` and `SproutMiniSweAgent` raise `ValueError` in each of these cases:

- another environment than `PodmanEnvironment`, such as Harbor's default `--env docker`
- a task with `[[steps]]`, in a new trial and in a resume
- an agent phase without a network
- a `resume_message_file` without a resume, or a file that is missing, unreadable, invalid UTF-8,
  invalid JSON (including `NaN`/`Infinity`), not one JSON object (such as an array, bare string, or
  plain text), missing or unsupported `role` (must be `"user"` or `"assistant"`), a `"user"`
  message with missing, non-string, or lone-surrogate `content`, or an `"assistant"` message with a
  malformed `tool_calls` list or entry (missing `id`, `type: "function"`, or `function.name`)
- a `resume_message_file` with `"role": "assistant"` when resuming from the final step of a
  finished conversation (the agent sends zero model requests, so the message is never inserted and
  the trial fails without running the verifier)
- no `LLM_BASE_URL` (for `SproutOpenHandsSDK`) or no `OPENAI_BASE_URL`/`OPENAI_API_BASE` (for
  `SproutMiniSweAgent`)

Harbor gives the agent its environment only after the start. So these errors come after the
sandbox starts. Each one except the missing base URL and the final-step assistant-message check
comes before agent installation. The limit on `[[steps]]` is only for Sprout's checkpointed agents.
Other agents can run such a task in `PodmanEnvironment`.

## Validate

Do these steps:

1. Run the tests that need no podman:

   ```bash
   python3 -m pytest tests/api tests/cli tests/harbor tests/packaging/test_wheel.py -q -m "not slow"
   ```

2. Check the pinned API surface of Harbor:

   ```bash
   python3 ops/contracts/ci_check.py --slot harbor
   ```

   The command prints `0 failures` when Harbor still has each pinned class, method and
   field.
3. Run each large test file alone, while no experiment uses the store:

   ```bash
   python3 -m pytest tests/api/test_api_live.py -m slow
   python3 -m pytest tests/cli/test_export.py -m slow
   python3 -m pytest tests/harbor/test_live.py -m slow
   python3 -m pytest tests/harbor/test_mini_swe_agent.py -m slow
   python3 -m pytest tests/harbor/test_openhands.py -m slow
   python3 -m pytest tests/packaging/test_wheel.py -m slow
   ```

The large tests of step 3 are marked `slow`. They need these things:

- Harbor, from the `harbor` extra
- podman
- `btrfs-progs`
- a btrfs store at `SPROUT_PODMAN_STORE` (default `~/sprout-btrfs`)
- access to PyPI, because Harbor installs `openhands-sdk` in the sandbox

`tests/harbor/test_openhands.py` needs only Harbor and PyPI. `tests/harbor/test_live.py` skips with
a reason when one of the first four is missing. It also skips when the store is in use: when it
has a live sandbox, or when a container with the label `sprout.managed=1` exists. A large test
removes each container, network and subvolume that appears while it runs.

The tests check these behaviors:

- `tests/harbor/test_live.py` runs an OpenHands trial through Harbor's command line, with a
  scripted model in the place of a provider. It checks each step and its snapshot. Then it starts
  two trials from step 2, one with a shared and one with a separate verifier. The file also runs
  Harbor's `oracle` and `nop` trials, which must score 1 and 0 and leave nothing behind. It checks
  an image whose `USER` is not root and the phase network policy too.
- `tests/harbor/test_mini_swe_agent.py` checks `SproutMiniSweAgent` pre-install validation, version
  pinning (`2.4.6` default / `version` override), runner state persistence, and `slow` live Podman
  + btrfs trials covering per-step snapshots, `snapshots=false` / `--no-snapshots`, direct resume
  request parity, UTF-8 user message delivery and final-step wake, and inserted `bash` / text-only /
  final-step assistant messages.
- `tests/harbor/test_openhands.py` runs the OpenHands runner of the sandbox on the host, with the
  real SDK. It checks the first model request after a resume, each byte of an added user message,
  and locally inserted assistant messages (with tool calls, text-only, and at the final step).
