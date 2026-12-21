# Local check receipts

On 2026-12-21 the [original head](https://github.com/RISE-X-Lab/SPROUT/tree/9c28f3952fcf0167c0c519346ea7121eb2e6f601) supplied the failing implementation. The [test commit](https://github.com/RISE-X-Lab/SPROUT/commit/4dc065aa731318b32b198d6ba398306a47b23029) only adds the regression. The [fix](https://github.com/RISE-X-Lab/SPROUT/commit/cea60ec934b5ce5816ded099bfa0f8f362ae14a3) changes only cache.py. The same tests ran on both. The [historical receipts](https://github.com/RISE-X-Lab/SPROUT/blob/9c28f3952fcf0167c0c519346ea7121eb2e6f601/docs/evidence/0019-extension-multi-host-experiments/M1e/checks.md) predate F1. The new counts below come from the [isolated setup](verification.md#reproduce).

## Cancellation regression

[Review F1](https://github.com/RISE-X-Lab/SPROUT/pull/26#issuecomment-7922693497) cancelled a warm-up after the pull started. We repeated the driver in a private temporary graph. We counted only PIDs recorded by our own wrapper instead of scanning other processes. The peak sample starts before cancellation. The uncancelled control starts the waiter during the pull. All four driver invocations exited 0. Compare the actual overlapping wrappers.

| Driver | Runs | Output per run |
| --- | ---: | --- |
| Before, cancel | 5 | `exit 0 pulls 2 peak 2 exports ['two'] live 0` |
| Before, control | 3 | `exit 0 pulls 1 peak 1 exports ['store', 'two'] live 0` |
| After, cancel | 5 | `exit 0 pulls 1 peak 1 exports ['two'] live 0` |
| After, control | 3 | `exit 0 pulls 1 peak 1 exports ['store', 'two'] live 0` |

The deterministic test blocks the wrapper until it observes lock contention or two live processes. Run this command in separate checkouts of the test and fix commits. Each [independent case](verification.md#cancelled-warmup) has its own command. The excerpts omit traceback paths. The leading dot and F characters are pytest progress markers.

```bash
python3 -m pytest -q -s tests/extension/test_cache.py::test_pull_lifetime
echo "exit=$?"
```

Before the fix at `4dc065a`

```text
cancel exit=0 pulls=2 peak=2 held=False exports=['two']
waiter=absent live_at_release=[1, 0] slots=0 live=0
Fcontrol exit=0 pulls=1 peak=1 held=True exports=['store', 'two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.repeat exit=0 pulls=2 peak=2 held=False exports=['two']
waiter=absent live_at_release=[1, 0] slots=0 live=0
Fcancel-denied exit=0 pulls=2 peak=2 held=False exports=['two']
waiter=absent live_at_release=[1, 0] slots=0 live=0
3 failed, 1 passed in 2.20s
exit=1
```

After the fix at `cea60ec`

```text
cancel exit=0 pulls=1 peak=1 held=True exports=['two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.control exit=0 pulls=1 peak=1 held=True exports=['store', 'two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.repeat exit=0 pulls=1 peak=1 held=True exports=['two']
waiter=present live_at_release=[0, 0] slots=0 live=0
.cancel-denied exit=0 pulls=2 peak=1 held=True exports=['two']
waiter=absent live_at_release=[0, 0] slots=0 live=0
4 passed in 2.14s
exit=0
```

A single or repeated cancellation now leaves one pull and one export. The denial path still needs a second attempt. The waiter observes the missing image after the first process exits. The two pulls never overlap. A missing slot or lock release fails the reacquisition check. These results cover coroutine cancellation during a pull on a running event loop. They do not cover host failure, a killed worker, network bytes, real pin management or cancellation of a database task.

## Original cases and database subset

```text
$ python3 -m pytest -q -s -rA tests/extension/test_cache.py -k 'not pull_lifetime'
36 passed, 4 deselected in 15.99s
exit=0
$ python3 -m pytest -q -s -rA tests/extension/test_cache.py -k postgres
14 passed, 26 deselected in 13.95s
exit=0
```

The 14 real PostgreSQL cases belong to the original 36. Both sets are included once in the 40 cache cases. The excerpts below retain case names, summaries and skip reasons.

## Repeated runs

With asyncio debug mode enabled, the four regression cases passed in five independent runs. Each run created its own graph. These repeats do not add to the number of distinct cases.

```bash
PYTHONASYNCIODEBUG=1 python3 -m pytest -q -s -W error::ResourceWarning tests/extension/test_cache.py::test_pull_lifetime
```

```text
4 passed in 2.25s
exit=0
4 passed in 2.21s
exit=0
4 passed in 2.22s
exit=0
4 passed in 2.21s
exit=0
4 passed in 2.16s
exit=0
```

## Cache tests

```bash
python3 -m pytest -q -s -rA tests/extension/test_cache.py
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
40 passed in 16.93s
exit=0
```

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
193 passed in 75.66s (0:01:15)
exit=0
```

## Gates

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
Success: no issues found in 51 source files
gate: pass  gate/checks/type_hints.py
exit=0
```

## Harbor contracts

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

## Repository suite

The isolated environment has no live Podman binary or store. Skipped cases provide no evidence for real worker mapping, registry access or two-host acceptance.

The 69 skips cover 3 API, 2 CLI, 17 Harbor live, 9 mini-swe-agent, 22 Podman live and 16 support cases. The 76 warnings concern Harbor Task.checksum deprecation.

```bash
python3 -m pytest -q -rap
```

```text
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
946 passed, 69 skipped, 76 warnings in 400.78s (0:06:40)
exit=0
```
