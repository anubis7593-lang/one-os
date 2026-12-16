#!/usr/bin/env bash
# Verified subset only. Use Python with pytest installed; never run against production.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PY="$(command -v "${PYTHON_BIN:-python3}")"
NODE="$(command -v node)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/oneos-offline.XXXXXX")"
trap 'rm -rf -- "$TMP"' EXIT
mkdir -p "$TMP/home" "$TMP/data" "$TMP/deploys" "$TMP/tmp"
cd "$ROOT"
# Fresh environment: no API keys, HOME credentials, live DB, n8n or model settings.
# Whitelist controlled tests only; these use fake network/deployment/model boundaries.
env -i PATH="$PATH" HOME="$TMP/home" LC_ALL=C.UTF-8 TMPDIR="$TMP/tmp" \
  PYTHONPATH="$ROOT${ONE_TEST_DEPENDENCIES:+:$ONE_TEST_DEPENDENCIES}" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  ONE_OS_ROOT="$ROOT" ONE_DB="$TMP/data/one.db" ONE_DATA_DIR="$TMP/data" \
  ONE_FUSED_DIR="$ROOT/fused" ONE_DEPLOY_ROOT="$TMP/deploys" ONE_DEPLOY_RUNNER=subprocess \
  ONE_ENABLE_AI=no ONE_AUTONOMY=0 ONE_AUTO_RELEASE=0 \
  ONE_N8N_ENV_FILE="$TMP/home/n8n.env" ONE_CODEX_CONFIG="$TMP/home/codex.json" \
  ONE_RELAY_ENV_FILE="$TMP/home/relay.env" ONE_CODEX_ENV_FILE="$TMP/home/codex.env" ONE_CALLS_FILE="$TMP/data/calls.jsonl" \
  "$PY" -B -m pytest -q --capture=sys -p no:cacheprovider \
    src/tests/test_dispatch_deploy_gate.py src/tests/test_chat_router_query_version_fix.py \
    src/tests/test_baseline_cancellation.py src/tests/test_dispatch_asgi_chain.py src/tests/test_revision_dispatch_stop.py src/tests/test_shared_rounds.py src/tests/test_scene_cleanup.py src/tests/test_scene_auto.py \
    src/tests/test_ultra_staging_integration.py src/tests/test_ultra_e02_contract.py \
    src/tests/test_product_images.py src/tests/test_product_color.py src/tests/test_product_image_api.py src/tests/test_mocked_integrations.py src/tests/test_n8n_atomic_trigger.py \
    src/tests/test_startup_offline.py src/tests/test_e02_sync.py src/tests/test_e02_sync_api.py \
    src/tests/test_autonomy.py::test_interrupted_engine_run_is_resumed \
    src/tests/test_autonomy.py::test_auto_resume_gives_up_after_limit \
    src/tests/test_autonomy.py::test_same_bug_not_repaired_twice_and_hard_tasks_never \
    src/tests/test_autonomy.py::test_failed_repair_can_be_retried_after_cooloff_but_not_forever \
    src/tests/test_autonomy.py::test_exception_escaping_the_wrapper_fails_the_run_instead_of_leaving_it_running \
    src/tests/test_lessons.py::test_advice_block_from_history \
    src/tests/test_engine.py::test_follow_up_still_sees_an_older_live_site_after_other_tasks \
    src/tests/test_engine.py::test_unparseable_plan_fails_cleanly \
    src/tests/test_emergency_stop_settings.py src/tests/test_chat_status.py src/tests/test_intent.py \
    'src/tests/test_deploy_service_names.py::test_boot_restores_displaced_site_and_preserves_working_legacy_site[systemd]' \
    'src/tests/test_deploy_service_names.py::test_same_slug_deployments_serve_both_environments[systemd]' \
    src/tests/test_deploy_service_names.py::test_reaper_preserves_production_registry_without_active_runs \
    src/tests/test_deploy_service_names.py::test_systemd_name_cannot_collide_with_a_legacy_slug \
    src/tests/test_lessons.py::test_signature_program_and_review \
    src/tests/test_dispatch_resume_frontend.py \
    src/tests/test_frontend_api_paths.py src/tests/test_verify_read_only_staging.py \
    src/tests/test_dashboard_refresh.py src/tests/test_cockpit_binding.py \
    src/tests/test_evolution_archive.py src/tests/test_evolution_evidence.py src/tests/test_release.py \
    src/tests/test_recruit_scope.py src/tests/test_social_drafts.py \
    src/tests/test_engine.py::test_deployable_static_workspace_uses_path_is_file \
    src/tests/test_engine.py::test_deployable_workspace_without_entry_point_returns_reason \
    src/tests/test_engine.py::test_extract_json_variants \
    src/tests/test_engine.py::test_prompts_keep_deploy_outcomes_out_of_acceptance_and_review \
    src/tests/test_engine.py::test_new_site_is_deployed_and_url_returned \
    src/tests/test_engine.py::test_chat_revises_the_previous_site_at_its_original_url \
    src/tests/test_engine.py::test_chat_without_finished_tasks_keeps_original_plan_and_empty_workspace \
    src/tests/test_engine.py::test_chat_planning_limits_history_and_keeps_unrelated_workspaces_empty \
    src/tests/test_engine.py::test_unchecked_new_site_waits_before_worker_and_reuses_hold \
    src/tests/test_engine.py::test_test_project_delivers_site_as_file_without_deploy_target \
    src/tests/test_engine.py::test_new_project_without_entry_is_delivered_as_files
env -i PATH="$PATH" HOME="$TMP/home" "$NODE" --test src/tests/test_chat_attachment_ui.cjs src/tests/test_product_clip.cjs src/tests/test_social_drafts_ui.cjs src/tests/test_product_mask_ui.cjs src/tests/test_product_mask_editor.cjs src/tests/test_startup_ui.cjs src/tests/test_n8n_template_ui.cjs
