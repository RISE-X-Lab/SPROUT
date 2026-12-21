# Regression evidence

## Local checks

Run from the repository root with [the isolated environment](verification.md#reproduce). Captured on 2026-12-21 at [cdc7b19](https://github.com/RISE-X-Lab/SPROUT/commit/cdc7b1988308041a45a48e8ffc27b0f199f29138). These commands overlap. All current checks passed with zero failures, errors and skips. Historical failing runs are labeled separately. The Extension listing retains individual results and omits captured stdout. The [scenario log](verification.md#shared-slots) retains the independent traces. The PR records the final repository run and CI against the published head.

## Capacity

```bash
python3 -m pytest -q -rs tests/extension/test_capacity.py
```
```text
..........................................                               [100%]
42 passed in 6.92s
exit=0
```

## Original capacity cases

```bash
python3 -m pytest -q -rs tests/extension/test_capacity.py -k 'not writable_failure'
```
```text
..................................                                       [100%]
34 passed, 8 deselected in 6.51s
exit=0
```

## Cache

```bash
python3 -m pytest -q -rs tests/extension/test_cache.py
```
```text
........................................                                 [100%]
40 passed in 17.08s
exit=0
```

## Pull lifetime

```bash
python3 -m pytest -qs tests/extension/test_cache.py -k pull_lifetime
```
```text
cancel exit=0 pulls=1 peak=1 held=True exports=['two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.control exit=0 pulls=1 peak=1 held=True exports=['store', 'two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.repeat exit=0 pulls=1 peak=1 held=True exports=['two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.cancel-denied exit=0 pulls=2 peak=1 held=True exports=['two']
waiter=absent live_at_release=[0, 0] slots=0 live=0
.
4 passed, 36 deselected in 2.13s
exit=0
```

The first exit in each case belongs to the waiter process. Check peak=1, held=True and zero surviving wrappers. The denied case retries only after the first wrapper exits.

## Database

```bash
python3 -m pytest -qs tests/extension/test_capacity.py tests/extension/test_cache.py -k postgres
```
```text
study/root a7c08c33 unknown queued leases=0 retry=leased generation=1 leases=1
.study/root 2e0d903c low queued leases=0 retry=leased generation=1 leases=1
.study/root 7b07bd0b monitor queued leases=0 retry=leased generation=1 leases=1
.study/root 028245bf guard queued leases=0 retry=leased generation=1 leases=1
.study/root 9a772ca3 sha256:1ddca9f9 A cold selected, evicted before claim, queued
retry ready, leased generation=1, replay=same, capacity lost, renewal refused
.study/root fefa29ab capacity leases=0
.study/root 7db53a98 budget leases=0
.study/root 1183c359 placement leases=0
.study/root 68485df8 cancelled leases=0
.study/root 3bd0c056 auth leases=0
.study/root c8648601 worker leases=0
.study/root 35d5896e epoch leases=0
.study/root 69181e63 digest leases=0
.study/root af696e29 task leases=0
.study/root 2c7d75c9 experiment leases=0
.study/root a02a7080 expired leases=0
.study/root 38153bc9 unpinned leases=0
.study/root 64207b37 changed leases=0
.
18 passed, 64 deselected in 16.52s
exit=0
```

Four capacity and fourteen cache cases use real private PostgreSQL clusters. IDs differ from the independent scenario runs. The denial cases inspect lease rows. No example session key is retained.

## Extension

```bash
python3 -m pytest -q -rA tests/extension
```
```text
PASSED tests/extension/test_cache.py::test_selected_bases_and_replay[declared]
PASSED tests/extension/test_cache.py::test_selected_bases_and_replay[matching]
PASSED tests/extension/test_cache.py::test_selected_bases_and_replay[different]
PASSED tests/extension/test_cache.py::test_selected_bases_and_replay[dockerfile]
PASSED tests/extension/test_cache.py::test_warm_then_oldest_and_lone_cold
PASSED tests/extension/test_cache.py::test_hard_constraints_and_stale_success
PASSED tests/extension/test_cache.py::test_reinspect_after_eviction
PASSED tests/extension/test_cache.py::test_untrusted_base[config]
PASSED tests/extension/test_cache.py::test_untrusted_base[digest]
PASSED tests/extension/test_cache.py::test_untrusted_base[extract]
PASSED tests/extension/test_cache.py::test_untrusted_base[repo_digests]
PASSED tests/extension/test_cache.py::test_untrusted_base[malformed]
PASSED tests/extension/test_cache.py::test_untrusted_base[ro]
PASSED tests/extension/test_cache.py::test_account_graph_and_inspect_failure
PASSED tests/extension/test_cache.py::test_denial_and_retry
PASSED tests/extension/test_cache.py::test_mirror[RepoDigests-value0-repository digest mismatch]
PASSED tests/extension/test_cache.py::test_mirror[Architecture-arm64-image platform mismatch]
PASSED tests/extension/test_cache.py::test_mirror[Variant-v8-image platform mismatch]
PASSED tests/extension/test_cache.py::test_mirror[Id-../bad-invalid image ID]
PASSED tests/extension/test_cache.py::test_prepare_race[False]
PASSED tests/extension/test_cache.py::test_prepare_race[True]
PASSED tests/extension/test_cache.py::test_reservation_required
PASSED tests/extension/test_cache.py::test_postgres_pickup
PASSED tests/extension/test_cache.py::test_postgres_refusal[capacity]
PASSED tests/extension/test_cache.py::test_postgres_refusal[budget]
PASSED tests/extension/test_cache.py::test_postgres_refusal[placement]
PASSED tests/extension/test_cache.py::test_postgres_refusal[cancelled]
PASSED tests/extension/test_cache.py::test_postgres_refusal[auth]
PASSED tests/extension/test_cache.py::test_postgres_refusal[worker]
PASSED tests/extension/test_cache.py::test_postgres_refusal[epoch]
PASSED tests/extension/test_cache.py::test_postgres_refusal[digest]
PASSED tests/extension/test_cache.py::test_postgres_refusal[task]
PASSED tests/extension/test_cache.py::test_postgres_refusal[experiment]
PASSED tests/extension/test_cache.py::test_postgres_refusal[expired]
PASSED tests/extension/test_cache.py::test_postgres_refusal[unpinned]
PASSED tests/extension/test_cache.py::test_postgres_refusal[changed]
PASSED tests/extension/test_cache.py::test_pull_lifetime[cancel]
PASSED tests/extension/test_cache.py::test_pull_lifetime[control]
PASSED tests/extension/test_cache.py::test_pull_lifetime[repeat]
PASSED tests/extension/test_cache.py::test_pull_lifetime[cancel-denied]
PASSED tests/extension/test_capacity.py::test_headroom[graph]
PASSED tests/extension/test_capacity.py::test_headroom[data]
PASSED tests/extension/test_capacity.py::test_headroom[metadata]
PASSED tests/extension/test_capacity.py::test_headroom[unknown]
PASSED tests/extension/test_capacity.py::test_headroom[shared]
PASSED tests/extension/test_capacity.py::test_headroom[moved]
PASSED tests/extension/test_capacity.py::test_process_reservations
PASSED tests/extension/test_capacity.py::test_periodic_recheck
PASSED tests/extension/test_capacity.py::test_before_extract
PASSED tests/extension/test_capacity.py::test_linux_probe
PASSED tests/extension/test_capacity.py::test_shared_slots
PASSED tests/extension/test_capacity.py::test_release[cancel]
PASSED tests/extension/test_capacity.py::test_release[deny]
PASSED tests/extension/test_capacity.py::test_postgres_capacity[unknown]
PASSED tests/extension/test_capacity.py::test_postgres_capacity[low]
PASSED tests/extension/test_capacity.py::test_postgres_capacity[monitor]
PASSED tests/extension/test_capacity.py::test_postgres_capacity[guard]
PASSED tests/extension/test_capacity.py::test_lru
PASSED tests/extension/test_capacity.py::test_no_reclaim[identity]
PASSED tests/extension/test_capacity.py::test_no_reclaim[alias]
PASSED tests/extension/test_capacity.py::test_no_reclaim[unverified]
PASSED tests/extension/test_capacity.py::test_no_reclaim[unknown]
PASSED tests/extension/test_capacity.py::test_no_reclaim[pinned]
PASSED tests/extension/test_capacity.py::test_cross_process_pin
PASSED tests/extension/test_capacity.py::test_extract_cancellation
PASSED tests/extension/test_capacity.py::test_two_volumes[both]
PASSED tests/extension/test_capacity.py::test_two_volumes[store]
PASSED tests/extension/test_capacity.py::test_two_volumes[graph]
PASSED tests/extension/test_capacity.py::test_two_volumes[failure]
PASSED tests/extension/test_capacity.py::test_two_volumes[partial]
PASSED tests/extension/test_capacity.py::test_two_volumes[identity]
PASSED tests/extension/test_capacity.py::test_two_volumes[owner]
PASSED tests/extension/test_capacity.py::test_two_volumes[reference]
PASSED tests/extension/test_capacity.py::test_two_volumes[pin]
PASSED tests/extension/test_capacity.py::test_writable_failure[delete]
PASSED tests/extension/test_capacity.py::test_writable_failure[before]
PASSED tests/extension/test_capacity.py::test_writable_failure[replace]
PASSED tests/extension/test_capacity.py::test_writable_failure[identity]
PASSED tests/extension/test_capacity.py::test_writable_failure[sidecar]
PASSED tests/extension/test_capacity.py::test_writable_failure[pin]
PASSED tests/extension/test_capacity.py::test_writable_failure[reference]
PASSED tests/extension/test_capacity.py::test_writable_failure[owner]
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
PASSED tests/extension/test_d7_consumer.py::test_crash[keep]
PASSED tests/extension/test_d7_consumer.py::test_crash[stale]
PASSED tests/extension/test_d7_consumer.py::test_crash[unknown]
PASSED tests/extension/test_d7_consumer.py::test_ack_loss[request]
PASSED tests/extension/test_d7_consumer.py::test_ack_loss[response]
PASSED tests/extension/test_d7_consumer.py::test_hold
PASSED tests/extension/test_d7_consumer.py::test_changed_replay[delivery]
PASSED tests/extension/test_d7_consumer.py::test_changed_replay[consumer]
PASSED tests/extension/test_d7_consumer.py::test_changed_replay[payload]
PASSED tests/extension/test_d7_consumer.py::test_wrong_receipt[consume]
PASSED tests/extension/test_d7_consumer.py::test_wrong_receipt[stale]
PASSED tests/extension/test_d7_consumer.py::test_wrong_receipt[reason]
PASSED tests/extension/test_d7_consumer.py::test_mask_replay[exact]
PASSED tests/extension/test_d7_consumer.py::test_mask_replay[zero]
PASSED tests/extension/test_d7_consumer.py::test_mask_replay[boolean]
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
PASSED tests/extension/test_policy_step_binding.py::test_retry
PASSED tests/extension/test_policy_step_binding.py::test_unbound[missing_load-missing_load]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[missing_manifest-missing_manifest]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[wrong_occurrence-attempt_mismatch]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[wrong_digest-digest_conflict]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[wrong_model-model_conflict]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[reused_digest-ambiguous_manifest]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[duplicate_load-ambiguous_load]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[missing_sequence-invalid_checkpoint]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[duplicate_call-duplicate_call]
PASSED tests/extension/test_policy_step_binding.py::test_unbound[duplicate_provider-duplicate_provider]
PASSED tests/extension/test_policy_step_binding.py::test_invalid_step[bool]
PASSED tests/extension/test_policy_step_binding.py::test_invalid_step[negative]
PASSED tests/extension/test_policy_step_binding.py::test_invalid_step[float]
PASSED tests/extension/test_policy_step_binding.py::test_invalid_step[text]
PASSED tests/extension/test_policy_step_binding.py::test_invalid_step[null]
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
PASSED tests/extension/test_submission.py::test_m1g_stage_and_recheck
PASSED tests/extension/test_submission.py::test_m1g_harbor_hash_before_publish
PASSED tests/extension/test_submission.py::test_m1g_preparation_denied
PASSED tests/extension/test_submission.py::test_m1g_scripted_root
PASSED tests/extension/test_submission.py::test_m1g_corrupt_transport
PASSED tests/extension/test_submission.py::test_m1g_no_grant
PASSED tests/extension/test_submission.py::test_m1g_revoked_before_start
PASSED tests/extension/test_submission.py::test_m1g_disabled_dispatch
PASSED tests/extension/test_submission.py::test_m1g_competition
PASSED tests/extension/test_submission.py::test_m1g_execution_failure
PASSED tests/extension/test_submission.py::test_m1g_unsealed_result
PASSED tests/extension/test_submission.py::test_m1g_lost_heartbeat
PASSED tests/extension/test_submission.py::test_m1g_trial_error_result
248 passed in 93.15s (0:01:33)
exit=0
```

## Source gates

```bash
./gate/run.sh
```
```text
gate: pass  gate/checks/comment_length.py
gate: pass  gate/checks/doc_length.py
gate: pass  gate/checks/docs_layout.py
gate: pass  gate/checks/lint.py
gate: pass  gate/checks/no_host_paths.py
gate: pass  gate/checks/src_layout.py
Success: no issues found in 54 source files
gate: pass  gate/checks/type_hints.py
exit=0
```

## Harbor

```bash
python3 ops/contracts/ci_check.py --slot harbor
```
```text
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

## Baseline

The [M1g merge](https://github.com/RISE-X-Lab/SPROUT/commit/53a5b2dcb1ba100df8767edbe9f71718a163e655) is the base of this repair. Its [CI](https://github.com/RISE-X-Lab/SPROUT/actions/runs/50891938229) passed before the M1f changes. [The first M1f repair](https://github.com/RISE-X-Lab/SPROUT/actions/runs/50890510982) ran against the earlier #26 base. Its 34 capacity tests covered the two-volume sequence but missed the writable interval.

## Writable delete regression

The [second review](https://github.com/RISE-X-Lab/SPROUT/pull/31#issuecomment-7925787223) found that a transient failure after the writable transition left the unchanged base ineligible. Both historical and current runs use private fixtures. For the red comparison, use the test-only revision in a disposable checkout with the same environment as Reproduce. For green use the fixed revision. The event output omits tracebacks. F and dots are pytest progress.

### Red

[Revision eabd478](https://github.com/RISE-X-Lab/SPROUT/commit/eabd478045ab6ab8c0d237697b8ba87e577fea33)

```bash
python3 -m pytest -qs --tb=short tests/extension/test_capacity.py -k writable_failure
```
```text
delete after error ro=false retry 0 marker True store data 59 < 60 protected=5
Fbefore after error ro=true retry 1 marker False admitted protected=5
.replace after error ro=false retry 0 marker True store data 59 < 60 protected=5
.identity after error ro=false retry 0 marker True store data 59 < 60 protected=5
.sidecar after error ro=false retry 0 marker True store data 59 < 60 protected=5
.pin after error ro=false retry 0 marker True store data 59 < 60 protected=5
Freference after error ro=false retry 0 marker True store data 59 < 60 protected=5
Fowner after error ro=false retry 0 marker True store data 59 < 60 protected=5
F
4 failed, 4 passed, 34 deselected in 0.92s
exit=1
```

### Green

[Revision cdc7b19](https://github.com/RISE-X-Lab/SPROUT/commit/cdc7b1988308041a45a48e8ffc27b0f199f29138)

```bash
python3 -m pytest -qs --tb=short tests/extension/test_capacity.py -k writable_failure
```
```text
delete after error ro=true retry 1 marker False admitted protected=5
.before after error ro=true retry 1 marker False admitted protected=5
.replace after error ro=false retry 0 marker True store data 59 < 60 protected=5
.identity after error ro=false retry 0 marker True store data 59 < 60 protected=5
.sidecar after error ro=false retry 0 marker True store data 59 < 60 protected=5
.pin after error ro=true retry 0 marker True store data 59 < 60 protected=5
.reference after error ro=true retry 0 marker True store data 59 < 60 protected=5
.owner after error ro=true retry 0 marker True store data 59 < 60 protected=5
.
8 passed, 34 deselected in 0.79s
exit=0
```

The delete case used to stay paused. The pin, reference and owner cases also failed the assertion that the unchanged pair should already be read-only before a veto. The other four cases passed on both revisions. A changed pair stays untouched and cannot be reclaimed.

### Review driver

The Python body of the review driver ran unchanged outside the source tree. Its temporary btrfs wrapper failed the subvolume delete command after the writable transition. The excerpts include the post-error property and both retries. The booleans after each removal list indicate whether the base, sidecar and marker exist.

```text
d6e2832 (merged baseline before repair)
after failure ro=false
retry 1 [] True True True
retry 2 [] True True True
E   sprout_ext.capacity._Shortage: store data 59 < 60
1 failed in 1.73s
exit=1
cdc7b19 (repair)
after failure ro=true
retry 1 ['base:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'] False False False
retry 2 [] False False False
admitted
1 passed in 0.30s
exit=0
```

## Two volume regression

Historical F1 comparison only. Both revisions below predate #32. The current 42-case run also exercises these nine tests.


The [first review](https://github.com/RISE-X-Lab/SPROUT/pull/31#issuecomment-7925133761) used ed9f1d9. The reproduction driver reports two pytest passes even when the second reservation fails. The regression asserts admission and the remaining files. The same nine test nodes run at both revisions. Use a separate disposable checkout at the indicated commit for each historical comparison, with the same setup as the manual.

### Before the fix

[Revision 14f74d8](https://github.com/RISE-X-Lab/SPROUT/commit/14f74d88479206593bc21c3560bcd359b74a8685) · Event output and pytest summary. Failure tracebacks omitted. F and dots are pytest progress.

```bash
python3 -m pytest -qs --tb=short tests/extension/test_capacity.py -k two_volumes
```
```text
both 1 ['image'] base True sidecar True marker False store data 59 < 60
both 2 [] base True sidecar True marker False store data 59 < 60
Fstore 1 ['base'] base False sidecar False marker True admitted
store 2 ['image'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.graph 1 ['image'] base True sidecar True marker False admitted
Ffailure 1 ['image'] base True sidecar True marker False admitted
Fpartial 1 ['image'] base True sidecar True marker False admitted
Fidentity 1 ['image'] base True sidecar True marker False admitted
Fowner 1 ['image'] base True sidecar True marker False admitted
Freference 1 ['image'] base True sidecar True marker False admitted
Fpin 1 ['image'] base True sidecar True marker False admitted
F
8 failed, 1 passed, 25 deselected in 0.91s
exit=1
```

### After the fix

[Revision 837158a](https://github.com/RISE-X-Lab/SPROUT/commit/837158a6d7bd82a342cb2e63a3767692a1e643cc) · Event output and pytest summary. Failure tracebacks omitted. F and dots are pytest progress.

```bash
python3 -m pytest -qs --tb=short tests/extension/test_capacity.py -k two_volumes
```
```text
both 1 ['image'] base True sidecar True marker True store data 59 < 60
both 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.store 1 ['base'] base False sidecar False marker True admitted
store 2 ['image'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.graph 1 ['image'] base True sidecar True marker True admitted
graph 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.failure 1 ['image'] base True sidecar True marker True admitted
delete failed, base True sidecar and marker retained
failure 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.partial 1 ['image'] base True sidecar True marker True admitted
delete failed, base False sidecar and marker retained
partial 2 ['base'] base False sidecar False marker False admitted
unchanged live retained input trial upload
.identity 1 ['image'] base True sidecar True marker True admitted
identity 2 [] base True sidecar True marker True store data 59 < 60
.owner 1 ['image'] base True sidecar True marker True admitted
owner 2 [] base True sidecar True marker True store data 59 < 60
.reference 1 ['image'] base True sidecar True marker True admitted
reference 2 [] base True sidecar True marker True store data 59 < 60
.pin 1 ['image'] base True sidecar True marker True admitted
pin 2 [] base True sidecar True marker True store data 59 < 60
.
9 passed, 25 deselected in 0.81s
exit=0
```

The store-first case passed at both commits. Seven graph-first cases used to fail at the missing marker before they could exercise their second step. The simultaneous case failed because admission was still paused. On the fixed revision all four safety refusals leave the entry tracked.

### Independent driver replay

The reviewer’s two-case driver ran unchanged in the private test environment with a local temporary script path. The first seven characters of each removal label appear below. The admission result distinguishes recovery from an empty second pass.

```text
both 1 ['image:a'] base True sidecar True marker True store data 59 < 60
both 2 ['base:aa'] base False sidecar False marker False admitted
.store-first 1 ['base:aa'] base False sidecar False marker True admitted
store-first 2 ['image:a'] base False sidecar False marker False admitted
.
2 passed in 0.39s
exit=0
```
