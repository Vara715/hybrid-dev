# Handoff for December 23

Start with DEVELOPMENT_STATE.md and TASK_QUEUE.md, then run the baseline before editing. TEST_REPORT.md records the latest run of **211 passed, 5 skipped, 1 warning**, plus the read-only real-provider smoke discovery (3 passed, 1 opt-in execution skipped). The master specification is DEVELOPMENT_PROMPT.md. The local `OPENCODE_UPGRADE.md` extension (693 lines, ignored by the operator via `.gitignore`) was read in full after this milestone; its remaining requirements are the active next milestone. Keep inference quota-free unless the operator explicitly authorizes a live smoke run.

## Completed in this session

1. Added the opt-in OpenCode CLI adapter (`src/hybriddev/providers/opencode.py`, registered in `providers/registry.py`). Real read-only discovery on this host reports OpenCode `1.19.6`, installed, automated execution available via `run --format json --agent`, streaming/structured output/session/attachments support, primary agents `build` and `plan`, and zero stored credentials. Help is parsed from both stdout and stderr because this CLI writes help to stderr.
2. OpenCode execution never passes `--auto`. Read-only requests require native primary `plan`; workspace-write requests use `build` or a configured available primary agent. Explicit `--model`, `--variant` (from reasoning effort), `--session` and `--file` attachments are mapped to verified flags. Prompts go through stdin. Failure events classify authentication, quota and rate limits separately from general failures.
3. Extended provider configuration with `agent`, `role_agents` and `role_models` (`lead`/`worker`/`reviewer`), `ProviderCfg.model_for(role)`/`agent_for(role)`, capability `agents`, provider events carrying `session_id`, and `ExecutionRequest.role`. `run_policy.py` preserves role-specific submitted settings under host constraints. The default `opencode` provider is disabled so existing deployments do not select it unexpectedly.
4. Wired roles and model selection through routing, scheduling, planning and review: `Decision.role` follows the effective requested/pinned role; worker attempts use `model_for(role)`; the lead planner uses `model_for("lead")`; single and batched reviews use `model_for("reviewer")` with `role="reviewer"`.
5. Added safe same-provider session reuse: a provider's emitted session ID is stored only after a verified completed turn, keyed by task/provider/workspace. It is passed only on explicit retries of the same provider (never after interruption replay or escalation to another provider). OpenCode supports the full round-trip; Codex and Antigravity still lack verified emitted session IDs.
6. Added `tests/integration/test_opencode_adapter.py` (fake CLI and fake stream coverage of discovery, argv, agents, failure classification, completion evidence, malformed output, session retry and a full verified worktree run) and an opt-in OpenCode smoke discovery test.

## Previous session summary (December 20)

1. Reconciled the ordinary `.git` checkout (`main`) with all 24 commits from `.hybriddev/history.git` and committed the pending December 20 workflow confirmation milestone (`cd97bfc`).
2. Hardened workspace-scoped metadata and attachment reads (`347d74c`): added `ensure_no_symlink_inside` and POSIX `O_NOFOLLOW` regular-file `read_bytes_no_follow` in `src/hybriddev/security/policy.py` and applied them across `config/settings.py`, `workflows/engine.py`, `verification/discovery.py`, `ingest/documents.py`, and `recovery/checkpoint.py`. Documented the external-action inventory against master §24 in `SECURITY.md`.
3. Completed P1 backend/CLI/frontend features (`798efbc`):
   - Enriched `src/hybriddev/analytics/stats.py` with `report(store, project_id)` (per-project counts, retries, escalations, verification outcomes, local 24h calls, `confirmed_provider_credits: null`) and `to_csv(data)`. Added `--project` and `--format table|json|csv` to `hybrid analytics` and `?project_id=&format=json|csv` to `GET /api/v1/analytics`.
   - Added `POST /api/v1/projects`, `POST /api/v1/memory`, `PUT /api/v1/memory/{entry_id}`, and enriched `GET /api/v1/memory` with `include_in_context`/`revision`.
   - Updated `frontend/src/pages.tsx` and `frontend/src/App.tsx` with project registration/priority controls, memory creation with context opt-in, per-project analytics table, and authenticated JSON/CSV export.
   - Set `asyncio_default_fixture_loop_scope = "function"` in `pyproject.toml`.
4. Added retention pruning (`prune()` + `hybrid db prune --days N [--apply]`), incremental replanning (`plan_with_agent(..., existing_tasks=...)`, `POST /api/v1/runs/{run_id}/replan`, `hybrid replan`), `extra_deps` validation in `src/hybriddev/core/plan.py`, instruction history in `GET /api/v1/tasks/{task_id}`, and batch review (`run_review_batch()` + `review.batch_max_tasks`) (`1e7aa1f`).
5. Wired automatic review batching into `Orchestrator` (coalescing concurrent reviews in the same run into one `run_review_batch()` call with a 50 ms window only when a sibling is actively verifying), added allowlisted editable preferences (`save_safe_preferences()`, `PATCH /api/v1/settings`, Settings UI form), added `hybrid runs`, run `state` in `hybrid status`, and `hybrid config --validate/--path`, and rebuilt `src/hybriddev/web/`.
6. Rebuilt and reinstalled the global `hybrid` CLI (`uv tool install --force .`).

## Remaining external/deferred items

1. **Real-provider end-to-end execution (opt-in):** Run `hybrid run` (or `HYBRID_REAL_SMOKE=1` / `HYBRID_REAL_EXEC=1`) in a disposable Git repo with `codex`, `agy` and/or `opencode` available and authenticated. OpenCode read-only discovery is verified; no live inference has been run.
2. **Playwright browser E2E & SSH tunnel acceptance:** Install Playwright + Chromium and run `pytest tests/e2e -q` against `src/hybriddev/web/`.
3. **Bubblewrap verifier isolation:** Run `tests/integration/test_verifier_isolation.py` on a Linux host with user namespaces enabled (nested sandbox returned `ENOSYS: Function not implemented`).
4. **Deferred architectural migrations in TASK_QUEUE.md:** SQLAlchemy/Alembic migration, verified emitted session IDs for Codex/Antigravity reuse, full daemon-mediated CLI/TUI control paths, and Windows/macOS CI runs.

## Verification environment

- Use `.venv/bin/python` and `.venv/bin/ruff`. Node `v26.14.0` and npm `12.2.3` are installed.
- Work is on branch `feature/opencode-integration` based on `e631727`; changes are uncommitted pending operator review. No live provider inference was run.
