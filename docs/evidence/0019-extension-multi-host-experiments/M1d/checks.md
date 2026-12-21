# Local check receipts

Run from the root with the [isolated environment](verification.md#reproduce). The tested implementation is [ac55b4d](https://github.com/RISE-X-Lab/SPROUT/tree/ac55b4d446aa05502dc2b8a9bd5eb57727501a69). The integration parent [fbdfd96](https://github.com/RISE-X-Lab/SPROUT/tree/fbdfd96c3cfac15ea4f14d8e061bb8df96b6d24f) supplies PG1 and M1c. The original SQLite head 4bf7289 is historical only. See the PR for the final push CI result.

## Lease tests

Each dot marks a passed case. The IDs are local to the individual test. The [standalone transcripts](verification.md#one-winning-claim) come from separate runs.

```text
$ python3 -m pytest -q -s tests/extension/test_claims.py
study/root task=1393e00b digest=sha256:0a17f7a7 connections=2
winner=A grants=1 generation=1 seconds=600 input=verified
reopen=queued,leased,finished receipts=1
.restart=postgres claim=same renewal_connections=2 sequence=1 retries=stable older=denied
.connections=2 accepted=left rejected=1 replay=same after_restart=finished
.wrong_owner,token,task,attempt,generation,role,epoch=denied renewals=0 winner=none
.expired=held generation=1 kept=1 late=rolled_back retries=0
.missing=denied budget=denied reused_key=conflict cancellation=blocks_queued_and_leased
.slow=locked fast_receipts=2 reopen=leased,finished,finished
.blocked_renewal=observed after_lock=expired renewal=denied
.ack_send=40 ack_received=47 dropped_sequence=2 stop=580 callbacks=1
.timer_start=failed stop=signalled running=false
.late_claim=denied explicit_loss=immediate autonomous_timer=stopped
.connection=lost uncommitted_rows=0 surviving_leases=1
.short_session=denied renewal=capped expired_session=denied
.connections=2 generation_0=rejected generation_1=valid
.
14 passed in 13.99s
exit=0
```

## Extension

Pass list and summary. Captured fixture payloads and connection diagnostics are omitted. The disconnect and restart tests deliberately interrupt private database connections.

```text
$ python3 -m pytest -q -rA tests/extension
PASSED tests/extension/test_claims.py::test_claim_race
PASSED tests/extension/test_claims.py::test_reply_recovery
PASSED tests/extension/test_claims.py::test_independent_finishes
PASSED tests/extension/test_claims.py::test_session_and_generation
PASSED tests/extension/test_claims.py::test_expiry
PASSED tests/extension/test_claims.py::test_admission_and_cancellation
PASSED tests/extension/test_claims.py::test_independent_roots
PASSED tests/extension/test_claims.py::test_waiting_writer
PASSED tests/extension/test_claims.py::test_watchdog
PASSED tests/extension/test_claims.py::test_watchdog_failure
PASSED tests/extension/test_claims.py::test_stop_signal
PASSED tests/extension/test_claims.py::test_disconnect
PASSED tests/extension/test_claims.py::test_session_deadline
PASSED tests/extension/test_claims.py::test_stale_finish
PASSED tests/extension/test_consumer_replay.py::test_recover_unacknowledged_and_unread[before-commit]
PASSED tests/extension/test_consumer_replay.py::test_recover_unacknowledged_and_unread[after-commit]
PASSED tests/extension/test_consumer_replay.py::test_lost_ack_preserves_verifier_outcome[nonzero]
PASSED tests/extension/test_consumer_replay.py::test_lost_ack_preserves_verifier_outcome[zero]
PASSED tests/extension/test_consumer_replay.py::test_lost_ack_preserves_verifier_outcome[absent]
PASSED tests/extension/test_consumer_replay.py::test_rescore_while_unacknowledged
PASSED tests/extension/test_consumer_replay.py::test_reject_changed_replays_without_ack
PASSED tests/extension/test_consumer_replay.py::test_distinct_requests_and_consumers_can_each_consume_the_same_result
PASSED tests/extension/test_continuous.py::test_concurrent_replay_after_database_crash
PASSED tests/extension/test_continuous.py::test_claim_and_renewal_race
PASSED tests/extension/test_engine_probe.py::test_switch_retry_and_local_insertion
PASSED tests/extension/test_engine_probe.py::test_no_version_inference[absent]
PASSED tests/extension/test_engine_probe.py::test_no_version_inference[conflict]
PASSED tests/extension/test_engine_probe.py::test_no_version_inference[unbound]
PASSED tests/extension/test_engine_probe.py::test_no_version_inference[wrong_attempt]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[absent-missing_vector]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[null-missing_vector]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[short-length]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[shift-logprob@0]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[id-id@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[bytes-bytes@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[output-bytes@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[offset-offset@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[nan-logprob@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[positive-logprob@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[missing-logprob@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[bool-id@1]
PASSED tests/extension/test_engine_probe.py::test_reject_only_corrupt_generation[tail-output_length]
PASSED tests/extension/test_engine_probe.py::test_ambiguous_or_incomplete_capture[lost_retry]
PASSED tests/extension/test_engine_probe.py::test_ambiguous_or_incomplete_capture[duplicate]
PASSED tests/extension/test_engine_probe.py::test_ambiguous_or_incomplete_capture[empty]
PASSED tests/extension/test_engine_probe.py::test_prefill_preserves_insertion
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[prefix]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[suffix]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[cross_start]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[cross_end]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[shift]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[version]
PASSED tests/extension/test_engine_probe.py::test_incomplete_prefill[template]
PASSED tests/extension/test_engine_probe.py::test_cli_rejects_short_scores_and_duplicate_keys
PASSED tests/extension/test_inputs.py::test_selection[declared]
PASSED tests/extension/test_inputs.py::test_selection[matching]
PASSED tests/extension/test_inputs.py::test_selection[different]
PASSED tests/extension/test_inputs.py::test_selection[dockerfile]
PASSED tests/extension/test_inputs.py::test_verifier_reuses_resolution
PASSED tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[python:latest]
PASSED tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[docker.io/library/python@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]
PASSED tests/extension/test_inputs.py::test_refuse_unpinned_or_wrong_repo[docker.io/library/other@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa]
PASSED tests/extension/test_inputs.py::test_refuse_invalid_overlay[WORKDIR /app]
PASSED tests/extension/test_inputs.py::test_refuse_invalid_overlay[FROM another]
PASSED tests/extension/test_inputs.py::test_refuse_invalid_overlay[COPY missing /tmp]
PASSED tests/extension/test_inputs.py::test_refuse_invalid_overlay[COPY ../task.toml /x]
PASSED tests/extension/test_inputs.py::test_detect_new_overlay_after_pin
PASSED tests/extension/test_inputs.py::test_portable_after_source_removal
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[transport]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[blob]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[source]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[execution]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[pins]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[bases]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[path]
PASSED tests/extension/test_inputs.py::test_reject_tampering_before_publish[mode]
PASSED tests/extension/test_inputs.py::test_host_files[symlink]
PASSED tests/extension/test_inputs.py::test_host_files[hardlink]
PASSED tests/extension/test_inputs.py::test_host_files[directory]
PASSED tests/extension/test_inputs.py::test_host_files[fifo]
PASSED tests/extension/test_inputs.py::test_host_files[ignored]
PASSED tests/extension/test_inputs.py::test_host_files[foreign]
PASSED tests/extension/test_inputs.py::test_private_names[.env]
PASSED tests/extension/test_inputs.py::test_private_names[tests/.env.local]
PASSED tests/extension/test_inputs.py::test_private_names[environment/.ssh]
PASSED tests/extension/test_inputs.py::test_private_names[environment/id_rsa]
PASSED tests/extension/test_inputs.py::test_credentials_and_external_options
PASSED tests/extension/test_inputs.py::test_rebuild_read_only_dockerfile_without_source_or_registry
PASSED tests/extension/test_inputs.py::test_separate_step_verifier
PASSED tests/extension/test_inputs.py::test_pre_pinned_task_needs_no_resolver
PASSED tests/extension/test_inputs.py::test_dockerfile_only_rejections[unsupported]
PASSED tests/extension/test_inputs.py::test_dockerfile_only_rejections[missing]
PASSED tests/extension/test_inputs.py::test_dockerfile_only_rejections[absolute]
PASSED tests/extension/test_pg1_migration.py::test_frozen_session_copy_and_prewrite_rollback
PASSED tests/extension/test_sessions.py::test_session_lifecycle
PASSED tests/extension/test_sessions.py::test_reject_bad_transport_and_bad_credentials
PASSED tests/extension/test_sessions.py::test_permissions_and_mutation_share_transaction
PASSED tests/extension/test_sessions.py::test_restart_and_enrollment_rotation
PASSED tests/extension/test_sessions.py::test_simultaneous_rotation_leaves_one_current_session
PASSED tests/extension/test_sessions.py::test_conflicting_enrollment_rejected
PASSED tests/extension/test_sessions.py::test_expiry_before_commit_rolls_back
PASSED tests/extension/test_sessions.py::test_unavailable_store_blocks_admission
PASSED tests/extension/test_sessions.py::test_pool_limit_rejects_extra_login
PASSED tests/extension/test_sessions.py::test_rotation_waits_for_authorized_work
PASSED tests/extension/test_store.py::test_independent_connections_and_disconnect
PASSED tests/extension/test_store.py::test_failed_commit_rolls_back
PASSED tests/extension/test_store.py::test_nested_scope_cannot_commit_outer_work
PASSED tests/extension/test_store.py::test_threaded_increments
PASSED tests/extension/test_store.py::test_reject_unrelated_database
PASSED tests/extension/test_store.py::test_reject_public_socket_directory
PASSED tests/extension/test_store.py::test_process_exit_preserves_only_committed_data
PASSED tests/extension/test_submission.py::test_concurrent_retries_commit_one_task
PASSED tests/extension/test_submission.py::test_complete_request_replay
PASSED tests/extension/test_submission.py::test_key_scope_and_input_binding
PASSED tests/extension/test_submission.py::test_rejected_requests_publish_nothing
PASSED tests/extension/test_submission.py::test_http_permissions_integrity_and_conflict
PASSED tests/extension/test_submission.py::test_size_limits_before_publication
PASSED tests/extension/test_submission.py::test_read_detects_storage_damage
PASSED tests/extension/test_submission.py::test_session_expires_before_commit
PASSED tests/extension/test_submission.py::test_precommit_disconnect_rolls_back_bundle
PASSED tests/extension/test_submission.py::test_lost_response_and_changed_file
PASSED tests/extension/test_submission.py::test_exit_retry_and_reopen_by_experiment
122 passed in 41.66s
exit=0
```

## Gate


```text
$ ./gate/run.sh
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 50 source files
gate: pass  gate/checks/type_hints.py
exit=0
```

## Harbor contracts


```text
$ python3 ops/contracts/ci_check.py --slot harbor
== harbor ==
  ok      harbor == 0.22.0
  ok      harbor.cli.utils exports parse_kwargs
  ok      harbor.trial.trial.Trial
  ok      harbor.trial.trial.Trial.create
  ok      harbor.trial.trial.Trial.run
  ok      harbor.environments.base.BaseEnvironment
  ok      harbor.environments.base.BaseEnvironment.start
  ok      harbor.environments.base.BaseEnvironment.stop
  ok      harbor.environments.base.BaseEnvironment.exec
  ok      harbor.environments.base.BaseEnvironment.upload_file
  ok      harbor.environments.base.BaseEnvironment.upload_dir
  ok      harbor.environments.base.BaseEnvironment.download_file
  ok      harbor.environments.base.BaseEnvironment.download_dir
  ok      harbor.environments.base.BaseEnvironment._apply_network_policy
  ok      harbor.environments.base.BaseEnvironment.type
  ok      harbor.environments.base.BaseEnvironment.capabilities
  ok      harbor.environments.base.BaseEnvironment.resource_capabilities
  ok      harbor.environments.base.BaseEnvironment.scoped_exec_env
  ok      harbor.environments.base.BaseEnvironment.with_default_user
  ok      harbor.environments.base.BaseEnvironment.download_dir_with_exclusions
  ok      harbor.environments.base.BaseEnvironment._merge_env
  ok      harbor.environments.base.BaseEnvironment._resolve_user
  ok      harbor.environments.base.BaseEnvironment._mount_targets
  ok      harbor.environments.base.BaseEnvironment._ensure_dirs_command
  ok      harbor.environments.base.BaseEnvironment._upload_environment_dir_after_start
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.name
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.setup
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.install
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.run
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.version
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.extra_env
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK._get_env
  ok      harbor.agents.installed.openhands_sdk.OpenHandsSDK.populate_context_post_run
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.name
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.setup
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.install
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.run
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.version
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.extra_env
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.model_connection
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.exec_as_agent
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent._get_env
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.populate_context_post_run
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.get_version_command
  ok      harbor.agents.installed.mini_swe_agent.MiniSweAgent.parse_version
  ok      harbor.agents.model_connection.ResolvedModelConnection
  ok      harbor.agents.model_connection.ResolvedModelConnection field provider
  ok      harbor.agents.model_connection.ResolvedModelConnection field api_key
  ok      harbor.agents.model_connection.ResolvedModelConnection field base_url
  ok      harbor.agents.model_connection.ResolvedModelConnection field configured_base_url
  ok      harbor.agents.model_connection.ResolvedModelConnection field env
  ok      harbor.models.trial.config.TrialConfig
  ok      harbor.models.trial.config.TrialConfig.model_validate
  ok      harbor.models.trial.config.TrialConfig field task
  ok      harbor.models.trial.config.TrialConfig field trial_name
  ok      harbor.models.trial.config.TrialConfig field trials_dir
  ok      harbor.models.trial.config.TrialConfig field timeout_multiplier
  ok      harbor.models.trial.config.TrialConfig field agent
  ok      harbor.models.trial.config.TrialConfig field environment
  ok      harbor.models.trial.config.TrialConfig field job_id
  ok      harbor.models.trial.config.TaskConfig
  ok      harbor.models.trial.config.TaskConfig field path
  ok      harbor.models.trial.config.AgentConfig
  ok      harbor.models.trial.config.AgentConfig field name
  ok      harbor.models.trial.config.AgentConfig field import_path
  ok      harbor.models.trial.config.AgentConfig field model_name
  ok      harbor.models.trial.config.AgentConfig field kwargs
  ok      harbor.models.trial.config.AgentConfig field env
  ok      harbor.models.trial.config.EnvironmentConfig
  ok      harbor.models.trial.config.EnvironmentConfig field type
  ok      harbor.models.trial.config.EnvironmentConfig field import_path
  ok      harbor.models.trial.config.EnvironmentConfig field delete
  ok      harbor.models.trial.config.EnvironmentConfig field kwargs
  ok      harbor.models.trial.result.TrialResult
  ok      harbor.models.trial.result.TrialResult field trial_name
  ok      harbor.models.trial.result.TrialResult field task_name
  ok      harbor.models.trial.result.TrialResult field verifier_result
  ok      harbor.models.trial.result.TrialResult field exception_info
  ok      harbor.models.trial.result.TrialResult field started_at
  ok      harbor.models.trial.result.TrialResult field finished_at
  ok      harbor.models.trial.result.ExceptionInfo
  ok      harbor.models.trial.result.ExceptionInfo field exception_type
  ok      harbor.models.trial.result.ExceptionInfo field exception_message
  ok      harbor.models.verifier.result.VerifierResult
  ok      harbor.models.verifier.result.VerifierResult field rewards
  ok      harbor.models.task.task.Task
  ok      harbor.models.task.paths.TaskPaths
  ok      harbor.models.task.paths.TaskPaths.has_configured_steps
  ok      harbor.environments.capabilities.EnvironmentCapabilities
  ok      harbor.environments.capabilities.EnvironmentCapabilities field disable_internet
  ok      harbor.environments.capabilities.EnvironmentCapabilities field dynamic_network_policy
  ok      harbor.environments.capabilities.EnvironmentResourceCapabilities
  ok      harbor.environments.capabilities.EnvironmentResourceCapabilities field cpu_limit
  ok      harbor.environments.capabilities.EnvironmentResourceCapabilities field memory_limit
  ok      harbor.models.task.config.VerifierConfig
  ok      harbor.models.task.config.VerifierConfig field environment_mode
  ok      harbor.models.task.config.VerifierConfig field environment
  ok      harbor.models.task.config.VerifierConfig field collect

100 checks, 0 failures, 0 skipped
exit=0
```

## Repository suite

The isolated environment deliberately points the Podman binary and store at absent paths. The warnings below come from Harbor. Machine paths are redacted.

```text
$ python3 -m pytest -q
sss..................................................................... [  7%]
.................ss..................................................... [ 15%]
........................................................................ [ 22%]
........................................................................ [ 30%]
........................................................................ [ 38%]
.................................................................sssssss [ 45%]
ssssssssss.............................................................s [ 53%]
ssssssss................................................................ [ 61%]
........................................................................ [ 68%]
........................................................................ [ 76%]
........................................................................ [ 83%]
...........................ssssssssssssssssssssss....................... [ 91%]
..................................s.s.s.s.s.s.s.s.s.s.s.s.s.s.s.s....... [ 99%]
........                                                                 [100%]
=============================== warnings summary ===============================
tests/api/test_resume_errors.py: 12 warnings
tests/harbor/test_mini_swe_agent.py: 33 warnings
tests/harbor/test_openhands.py: 31 warnings
  <work>/venv/lib/python3.12/site-packages/harbor/trial/trial.py:848: DeprecationWarning: Task.checksum will be deprecated soon. Use TrialLock.task.digest from the trial lock when you need the task content hash.
    task_checksum=self.task.checksum,

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
=========================== short test summary info ============================
SKIPPED [1] tests/api/test_api_live.py:95: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:173: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/api/test_api_live.py:244: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:787: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/cli/test_export.py:852: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:213: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:223: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:237: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:247: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:255: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:263: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [2] tests/harbor/test_live.py:271: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:283: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:302: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:313: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:322: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:336: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:377: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:393: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:442: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_live.py:480: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1389: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1441: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1493: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1544: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1631: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1693: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1743: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1786: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/harbor/test_mini_swe_agent.py:1821: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:200: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:210: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:218: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:230: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:241: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:267: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:281: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:291: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:308: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:323: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:342: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:350: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:368: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:381: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:391: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:401: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:418: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:430: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:447: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:462: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:481: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/sprout_sandbox/test_podman_live.py:492: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:130: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:134: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:147: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:158: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:170: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:190: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:201: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:210: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:222: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:234: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:243: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:253: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:267: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:275: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:284: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
SKIPPED [1] tests/support/test_fakes.py:293: needs podman on PATH or in $SPROUT_PODMAN_BIN (ops/setup_podman.sh installs podman 6)
875 passed, 69 skipped, 76 warnings in 384.15s (0:06:24)
exit=0
```

## Development findings

These earlier outcomes do not count toward PostgreSQL acceptance.

- The first claim test failed at schema startup because PostgreSQL rejected SQLite BLOB. The new schema uses BYTEA.
- The first lock observer timed out waiting for a session in pg_stat_activity. The revised probe checks pg_locks and pg_blocking_pids. It observes the blocked renewal before releasing the row.
- An injected timer start error originally escaped without signaling stop. The watchdog now closes admission and calls the stop hook.
- Ruff flagged line lengths, unused imports, a lambda assignment and formatting in the untracked SQLite draft. The Python issues were corrected. The draft was archived outside the checkout and replaced with this PostgreSQL evidence.
