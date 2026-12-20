# Handoff for December 20 (final)

Start with DEVELOPMENT_STATE.md and TASK_QUEUE.md, then run the baseline before editing. TEST_REPORT.md records the latest run of **185 passed, 4 skipped, 1 sandbox-only Bubblewrap failure**, frontend Vitest **3/3 passed**, TypeScript check and Vite production build. The master specification is DEVELOPMENT_PROMPT.md. Keep inference quota-free.

## Completed in this session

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

1. **Real-provider end-to-end verification (opt-in):** Run `hybrid run` (or `HYBRID_REAL_SMOKE=1` / `HYBRID_REAL_EXEC=1`) in a disposable Git repo with both `codex` and `agy` on `PATH` and subscription logins active.
2. **Playwright browser E2E & SSH tunnel acceptance:** Install Playwright + Chromium and run `pytest tests/e2e -q` against `src/hybriddev/web/`.
3. **Bubblewrap verifier isolation:** Run `tests/integration/test_verifier_isolation.py` on a Linux host with user namespaces enabled (nested sandbox returned `ENOSYS: Function not implemented`).
4. **Deferred architectural migrations in TASK_QUEUE.md:** SQLAlchemy/Alembic migration, durable provider sessions, full daemon-mediated CLI/TUI control paths, and Windows/macOS CI runs.

## Verification environment

- Use `.venv/bin/python` and `.venv/bin/ruff`. Node `v26.14.0` and npm `12.2.3` are installed.
- `main` in the ordinary `.git` checkout is the authoritative history and pushed to `origin/main`.
