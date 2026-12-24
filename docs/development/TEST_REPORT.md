# Verification

## December 23 model registry, qualification, model-aware routing, and model interfaces

Environment: Arch Linux x86_64, `.venv/bin/python` (Python 3.13), Node `v26.14.0`. No live provider inference or qualification was run; all model-registry tests use synthetic capabilities and deterministic mock/fake providers.

| Command | Result |
| --- | --- |
| `.venv/bin/ruff check src tests` | Passed |
| `.venv/bin/python -m pytest -q tests/integration/test_model_registry.py tests/integration/test_model_orchestration.py tests/integration/test_model_qualification.py tests/integration/test_model_interfaces.py -q` | 19 passed |
| `.venv/bin/python -m pytest -q -rs` | **231 passed, 5 skipped, 1 warning** in 43.54s |
| `npm --prefix frontend run build` | Passed (`tsc --noEmit && vite build`, output written to `src/hybriddev/web/`) |

New coverage: discovery merge and stale-note cleanup, zero-paid/unknown-pricing eligibility, qualification gates and persistence, capability/context/model exclusions, rate-limit cooldowns and model fallback, observed reliability and reset, structured handoff on retry, model assignment in tasks/attempts/routing, independent reviewer model selection, adaptive concurrency limits, active-brain fallback chain, API model catalogue/toggle/reset/qualification/brain endpoints, CLI `models` group and `qualify` alias, and the isolated qualification runner (pass, required-task failure, and manual-handoff honesty). Skips remain Playwright and the opt-in live-provider smoke tests.

## December 23 OpenCode integration, role-aware model/agent selection, and session reuse

Environment: Arch Linux x86_64, `.venv/bin/python` (Python 3.13), installed OpenCode CLI `1.19.6`. No live provider inference was run.

| Command | Result |
| --- | --- |
| `.venv/bin/ruff check src tests/integration/test_opencode_adapter.py` | Passed |
| `.venv/bin/python -m pytest -q tests/integration/test_opencode_adapter.py -q -rs` | 14 passed |
| `.venv/bin/python -m pytest -q -rs` | **211 passed, 5 skipped, 1 warning** in 35.91s |
| `HYBRID_REAL_SMOKE=1 .venv/bin/python -m pytest -q -rs tests/smoke/test_real_providers.py` | 3 passed, 1 skipped (read-only discovery only; `HYBRID_REAL_EXEC` unset) |

Skips: Playwright (`playwright` not installed in `.venv`) and opt-in live provider smoke tests. The real-provider smoke discovery confirmed Codex, Antigravity and OpenCode capability probes without sending a prompt.

## December 20 auto-batch review, safe preferences API, CLI polish, and dashboard rebuild

| Command | Result |
| --- | --- |
| `.venv/bin/ruff check src tests/integration/test_auto_batch_and_settings.py` | Passed |
| `npm --prefix frontend test` | Passed (3/3 Vitest tests) |
| `npm --prefix frontend run build` | Passed (`tsc --noEmit && vite build`, output written to `src/hybriddev/web/`) |
| `.venv/bin/python -m pytest -q -rs` | **185 passed, 4 skipped, 1 failed** in 42.36s (1 Starlette deprecation warning) |

Skips: Playwright (`playwright` not installed in `.venv`) and 3 opt-in smoke tests (`HYBRID_REAL_SMOKE=1` / `HYBRID_REAL_EXEC=1`).
Failure: `tests/integration/test_verifier_isolation.py::test_real_bubblewrap_verifier_when_namespaces_are_available` failed inside the nested sandbox with `bwrap: Creating new namespace failed: Function not implemented` (`ENOSYS`).

## December 20 replanning, retention, and batch review

| Command | Result |
| --- | --- |
| `.venv/bin/ruff check src tests/integration/test_replan_retention_batch_review.py` | Passed |
| `.venv/bin/python -m pytest -q -rs` | **183 passed, 4 skipped, 1 failed** in 41.60s (1 Starlette deprecation warning) |

Skips: Playwright (`playwright` not installed in `.venv`) and 3 opt-in smoke tests (`HYBRID_REAL_SMOKE=1` / `HYBRID_REAL_EXEC=1`).
Failure: `tests/integration/test_verifier_isolation.py::test_real_bubblewrap_verifier_when_namespaces_are_available` failed inside the nested sandbox with `bwrap: Creating new namespace failed: Function not implemented` (`ENOSYS`).

## December 20 hardening, P1 API/CLI, and frontend rebuild

Environment: Arch Linux host, `.venv/bin/python` (Python 3.13), Node `v26.14.0`, npm `12.2.3`. No live provider inference was run.

| Command | Result |
| --- | --- |
| `.venv/bin/ruff check src tests/integration/test_analytics_api_memory.py tests/integration/test_symlink_policy.py` | Passed |
| `.venv/bin/python -m pytest -q tests/integration/test_symlink_policy.py tests/integration/test_ingest.py tests/integration/test_discovered_checks.py tests/integration/test_checkpoint_restore.py tests/integration/test_workflows_planner.py tests/integration/test_api_cli.py` | 46 passed |
| `.venv/bin/python -m pytest -q tests/integration/test_analytics_api_memory.py tests/integration/test_api_cli.py tests/integration/test_api_auth.py tests/integration/test_memory.py` | 15 passed (after updating `test_analytics_report_csv_and_cli` to use `open_store()`) |
| `npm --prefix frontend ci` | Passed (166 packages installed; npm reported 6 audit advisories and blocked `esbuild` postinstall script, build still succeeded) |
| `npm --prefix frontend test` | Passed (3/3 Vitest tests) |
| `npm --prefix frontend run build` | Passed (`tsc --noEmit && vite build`, output written to `src/hybriddev/web/`) |
| `.venv/bin/python -m pytest -q -rs` | **180 passed, 4 skipped, 1 failed** in 44.66s (1 Starlette deprecation warning) |

Skips: Playwright (`tests/e2e/test_dashboard.py`: `playwright` not installed in `.venv`) and 3 opt-in smoke tests (`HYBRID_REAL_SMOKE=1` / `HYBRID_REAL_EXEC=1`).
Failure: `tests/integration/test_verifier_isolation.py::test_real_bubblewrap_verifier_when_namespaces_are_available` failed inside the nested sandbox with `bwrap: Creating new namespace failed: Function not implemented` (`ENOSYS`). The test was intentionally left unmodified.

## December 20 workflow confirmation

With the same environment as below, `.venv/bin/python -m pytest -q tests/integration/test_api_cli.py tests/integration/test_workflows_planner.py` passed 28 tests. The CLI and REST regressions modify the project workflow between preview and confirmation, verify that zero runs were submitted, then check the successful approval audit. Dashboard source changes await the documented frontend build and browser test.

## December 20 integration milestone

Linux with Python 3.13 in the repository virtual environment. The following commands use the temporary polling harness described below and run from the repository root.

```sh
export PYTHONPATH="$(cat /tmp/hd-dec18-testharness)"
export HYBRID_REAL_EXEC=0 HYBRID_REAL_SMOKE=0
.venv/bin/python -m pytest -q tests/integration/test_api_planning.py tests/integration/test_workflows_planner.py
.venv/bin/python -m pytest -q tests/integration/test_run_completion.py tests/integration/test_run_pause.py tests/integration/test_notifications.py
.venv/bin/python -m pytest -q -rs
HYBRID_REAL_SMOKE=1 .venv/bin/python -m pytest -q -rs tests/smoke
.venv/bin/ruff check src
```

The planner and workflow suite passed 26 tests. The completion, pause and notification suite passed 11. The final full suite passed **172 tests with 5 skips** in 91.16 seconds, with one Starlette test-client deprecation warning. Playwright was unavailable and Bubblewrap namespace creation was denied. Three opt-in smoke cases were skipped. The separate discovery run passed both CLI probes and skipped live execution. Ruff passed.

## December 19 integration milestone

The complete suite passed **157 tests**, with **5 skipped** and one dependency deprecation warning in 87.05 seconds. Run with the repository virtual environment. This restricted host used the temporary selector polling workaround described below.

| Command or exercise | Result |
| --- | --- |
| HYBRID_REAL_EXEC=0 HYBRID_REAL_SMOKE=0 python -m pytest -q -rs | 157 passed, 5 skipped |
| HYBRID_REAL_EXEC=0 HYBRID_REAL_SMOKE=1 python -m pytest -q -rs tests/smoke | 2 discovery tests passed, live inference skipped |
| python -m pytest -q tests/integration/test_python_context.py tests/unit/test_migrations.py tests/integration/test_memory.py | 6 passed before adding the migration race regression |
| python -m pytest -q tests/unit/test_migrations.py | 4 passed in each of 15 consecutive runs |
| python -m pytest -q tests/integration/test_project_priority.py tests/integration/test_orchestrator.py -k 'priority or multi_project or private_fan' | 4 passed, 30 deselected |
| python -m pytest -q tests/integration/test_verification_gates.py tests/integration/test_review.py | 12 passed |
| ruff check src | Passed |
| CLI mock run, db backup, isolated restore, db version, status and SQLite integrity check | Success and pending merge preserved |

Full-suite skips cover the Playwright browser module, real Bubblewrap workspace execution (namespace permission denied), two opt-in provider discovery tests and paid live execution. No subscription inference or package installation was used.

## December 18 baseline

The resumed workspace uses Linux, the repository virtual environment and Python 3.13. The first fail-fast run stopped at the legacy WebSocket token test after 11 passes and one skip. This sandbox blocks asyncio socket-pair wakeups. For in-process tests a temporary sitecustomize bounds selector waits to 20 ms. The application contains no test-environment polling changes.

| Command, using the repository virtual environment | Result |
| --- | --- |
| python -m pytest -q tests/integration/test_api_auth.py tests/integration/test_api_cli.py | 10 passed |
| python -m pytest -q tests/unit/test_migrations.py tests/integration/test_orchestrator.py -k 'migration or merge or crash' | 11 passed, 23 deselected |
| python -m pytest -q tests/integration/test_workflows_planner.py | 21 passed |
| python -m pytest -q tests/integration/test_process_ownership.py | 1 passed |
| HYBRID_REAL_SMOKE=1 HYBRID_REAL_EXEC=0 python -m pytest -q tests/smoke -rs | 2 discovery tests passed, live execution skipped |
| HYBRID_REAL_SMOKE=0 HYBRID_REAL_EXEC=0 python -m pytest -q -x -rs | 137 passed, 4 skipped in 65.27 s. Skips cover Playwright, two opt-in discovery tests and live execution. |
| ruff check src | Passed |

## Acceptance coverage

| Scenario | Evidence in the automated suite | Scope |
| --- | --- | --- |
| A. New project | test_new_project_from_master_prompt_through_approved_merge | Passed using an empty Git repository, mock planner and CLI merge approval. |
| B. Existing project | test_worktree_isolation_preserves_user_changes_and_merge_needs_approval | User change preservation covered. End-to-end context relevance open. |
| C. Hybrid execution | test_hybrid_run_routes_isolates_verifies_and_merges | Stand-in provider CLIs and real Git. |
| D. Quota exhaustion | test_quota_exhaustion_preserves_task_and_other_provider_continues | Synthetic quota signals. |
| E. Worker failure | test_escalation_to_other_provider | Bounded escalation with mock providers. |
| F. Process death | test_scheduler_death_releases_ownership_without_replay | Separate worker process killed during a recorded attempt. |
| G. Multiple projects | test_multi_project_global_concurrency_limit | Concurrency covered. Combined quota/context scenario open. |
| H. Remote dashboard | test_api_requires_auth_and_replays_events | ASGI transport covered. Cross-device browser acceptance open. |
| I. Simple request | test_simple_correction_uses_one_worker_without_index_or_agent_review | Passed with exactly one implementation call and an empty file index. |
| J. Provider extension | test_provider_plugin_works_without_touching_scheduler | Local trusted plugin. |
| K. Unsupported automation | test_antigravity_manual_handoff_flow | Manual handoff through verification. |

Browser execution, frontend rebuild, cross-device connectivity, Windows/macOS CI and live provider inference were outside this verification run. The shipped JavaScript predates the frontend authentication change. On a registry-connected host run `cd frontend && npm ci && npm test && npm run build`.
