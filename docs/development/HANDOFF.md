# Handoff for December 23 (model registry milestone)

Start with DEVELOPMENT_STATE.md and TASK_QUEUE.md, then run the baseline before editing. TEST_REPORT.md records the latest run of **231 passed, 5 skipped, 1 warning** plus the earlier read-only real-provider smoke discovery (3 passed, 1 opt-in execution skipped). The master specification is DEVELOPMENT_PROMPT.md; the operator-provided local `OPENCODE_UPGRADE.md` extension is ignored via `.gitignore` and must stay uncommitted. Keep inference quota-free unless the operator explicitly authorizes a live smoke run or live model qualification.

## Completed in this session (resumed after interruption)

1. **Model registry** (`src/hybriddev/model_registry/catalog.py`, migration 11): persistent `model_registry`, `model_qualifications` and `model_stats` tables. `sync_discovery()` merges `opencode models --verbose` metadata (pricing status, free flag, tool/reasoning/input/context) without losing operator `enabled`/`qualified` state; removes the stale "pricing unverified" note once pricing is verified. `select_model()` enforces zero-paid policy (verified free only unless `budget.additional_paid_usage`), qualification/experimental gates, enable/disable, capability and context requirements, rate-limit cooldowns, and explicit-model rate-limit fallback to the remaining pool. `observe()` records reliability/task performance/latency; `reset_model_state()` clears cooldown and optionally learned stats.
2. **Qualification runner** (`src/hybriddev/model_registry/qualification.py`): four isolated synthetic-repo scenarios (feature_multifile, bugfix, test_generation, instruction_following) with deterministic acceptance checks, configurable `qualification.min_pass_rate`/`required_tasks`, zero-paid safety, and persisted evidence via `record_qualification()`. Qualification is explicit-only (CLI `hybrid models qualify` / `POST /api/v1/models/qualify`); never auto-invoked by routing.
3. **Routing** (`src/hybriddev/orchestration/router.py`): model-aware scoring with category preference chain — testing prefers `opencode`, falls back through `preferred_senior` (antigravity), and waits on that tier's capacity/quota instead of spilling onto the brain; free-tier high-risk/complex blocks preserved; `active_brain()` reports lead → senior → qualified-free fallback with reasons. Independent review excludes the implementation provider first, then the implementation model, and explains the exclusion.
4. **Orchestrator** (`src/hybriddev/orchestration/orchestrator.py`): model assignment persisted on tasks/attempts/routing decisions; rate-limit responses cool the specific model (`mark_rate_limited`) while provider backoff continues; structured handoff JSON (goal/failure/recent attempts) is stored and injected on retries; model outcomes feed `observe()`; `_parallel_limit()` adapts to memory/load (capped at 6).
5. **Interfaces**: API `GET /api/v1/models` (rich provider/model catalogue with filters), `POST /models/discover`, `PATCH /models/{provider}`, `POST /models/reset`, `POST /models/qualify` (+ `GET /models/qualifications`), `GET /brain`; `/overview` includes `active_brain`; task list/detail/routing include `assigned_model`. CLI `hybrid models` group (list/discover/enable/disable/reset/qualify + root `qualify` alias) with active/preferred brain output; TUI Models tab; frontend Models page with catalogue controls and active-brain cards (rebuilt `src/hybriddev/web/`).
6. **Tests** (new): `tests/integration/test_model_registry.py`, `test_model_orchestration.py`, `test_model_qualification.py`, `test_model_interfaces.py`. Restored the original category-routing assertions (testing aliases route to antigravity; busy antigravity waits instead of spilling to codex) alongside the new free-model behavior. Existing tests were not weakened; OpenCode is explicitly disabled in test configs so no real provider can spawn.

## Important decisions

- Zero-paid policy is a hard gate: unknown or paid pricing never reaches automatic routing under default config, even for `preferred_models`; paid usage requires `budget.additional_paid_usage` **and** qualification.
- Unqualified models stay `experimental` and are excluded from automatic routing unless the provider sets `allow_experimental` (mock/plugins) or an operator qualifies the model.
- Category providers are score preferences with a deterministic fallback chain, not hard pins — but a temporarily capacity/quota-blocked category tier waits rather than escalating to a more expensive provider.
- `opencode` is enabled by default as a first-class provider (tier `free`, `requires_free_model`); safety comes from the qualification + pricing gates, not from being disabled.

## Verification (this milestone)

- `.venv/bin/ruff check src tests` — passed.
- `.venv/bin/python -m pytest -q` — **231 passed, 5 skipped, 1 warning** (Playwright and opt-in live smoke tests skipped; no live inference).
- `npm --prefix frontend run build` — passed (TypeScript + Vite, assets written to `src/hybriddev/web/`).

## Remaining / deferred

1. **Live qualification and real OpenCode execution (operator-authorized only):** no model has been qualified against the real CLI; run `hybrid models discover` then `hybrid models qualify opencode <verified-free-id>` only with explicit approval.
2. Playwright browser E2E and SSH tunnel acceptance; Bubblewrap verifier isolation on a namespace-enabled host.
3. Confirmed provider quota/usage mapping, daemon-mediated CLI/TUI control paths, SQLAlchemy/Alembic adoption, Codex/Antigravity emitted session IDs, Windows/macOS CI (see TASK_QUEUE.md).

## Resume commands

```sh
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q          # quota-free; OpenCode disabled in test configs
npm --prefix frontend run build        # only if frontend/src changed
```

Work is on `feature/opencode-integration` (last commit `7eff838` plus this uncommitted milestone). Do not merge into `main`; do not push without authorization; do not commit `OPENCODE_UPGRADE.md`, `routine.txt`, or the local `.gitignore` edit.
