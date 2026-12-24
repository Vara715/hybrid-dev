# Task queue

| Priority | Task and completion evidence | Complexity / risk | Role |
| --- | --- | --- | --- |
| Deferred by operator | Exercise both installed CLIs with explicitly authorized real execution in a disposable Git project. Show verified checkpoint, named model or provider default, approval and merged result. Requires provider connectivity and writable provider runtime directories. | High / high | Astra-required |
| Deferred by operator | Run live qualification of real OpenCode free models (`hybrid models discover`, then `hybrid models qualify opencode <verified-free-id>`) and an authorized live smoke task. No model has been qualified against the real CLI yet; quota-free tests cover only the runner, gates and persistence. | High / medium | Astra-required |
| P0 | Validate Bubblewrap on a namespace-enabled Linux runner with representative project toolchains (nested sandbox returned `ENOSYS: Function not implemented`). Run Playwright browser E2E and SSH tunnel acceptance against the rebuilt `src/hybriddev/web/` dashboard. | High / high | Astra-required |
| P0 | Complete remaining external-action executor boundaries when/if remote push, system install, or deployment executors are added. Workspace symlink/O_NOFOLLOW hardening and the master §24 inventory in `SECURITY.md` are complete. | High / high | Astra-required |
| P1 | Extend durable provider session resumption to Codex/Antigravity by capturing verified emitted session IDs; OpenCode session storage/reuse, incremental replanning, instruction history, and automatic concurrent review batching (`run_review_batch()` wired into `Orchestrator`) are complete. | High / high | Astra-required |
| P1 | Adopt compatible SQLAlchemy/Alembic migrations, test WAL backup/restore, retention, legacy schema and concurrent startup. | High / high | Astra-required |
| P1 | Finish confirmed quota/usage mapping and local budgets. Model/category-level performance metrics, rate-limit cooldowns and learned reliability are implemented (`model_stats`, `observe`, `reset_model_state`); remaining work is provider-reported quota signals and project-level rollups. Test unavailable and unknown signals. | High / medium | Astra-required |
| P1 | Connect CLI and TUI control paths to daemon, implement web project management and settings, and test secure WS session handling. | High / high | Astra-required |
| P2 | Complete context inventory/import extraction, memory provenance and freshness, and native images. | Medium / medium | Hydrogen-suitable with review |
| P2 | Extend plugin examples, browser verifier, notification delivery, and workflow management UI. | Medium / medium | Hydrogen-suitable |
| P2 | Run frontend build/Vitest, Playwright, type checker, package installation and OS CI on supported hosts. Record actual results. | Medium / low | Hydrogen-suitable |
