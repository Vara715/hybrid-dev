# Development state

The repository contains an installable local orchestrator and dashboards. This is a resumed Phase 2–8 integration and hardening pass on the 0.3.0 package. The release acceptance criteria are open. TEST_REPORT.md records the verification environment and its limitations.

## Implemented and exercised

| Area | Evidence and behavior |
| --- | --- |
| Discovery and adapters | Installed Codex and Antigravity help/version probes. Fixture-driven execution with sandbox settings, explicit model selection, normalized errors and deterministic task verification. Codex supports JSONL events and stdin prompts. Antigravity checks JSON terminal status, with a manual brief when required CLI controls are absent. |
| Planning and dispatch | Direct requests skip model planning and full indexing when no files are specified. Planned requests use schema/DAG validation, bounded repair and a timeout. Generated verification commands require operator review. Runs, tasks, input documents and submission audit become visible atomically. Existing DAGs accept validated additions through CLI and REST. |
| Scheduling and quota | Database-scoped scheduler ownership, provider slot locks, dependency integration checks, project fairness, maximum active projects, bounded retries, cross-client cancellation, global per-provider rolling call budgets and persistent local cooldowns. Planning, implementation and review share the budget. |
| Workspace and verification | Per-task Git worktrees, cumulative diff inspection after verification, scoped changes and sensitive-file checks, protected checkpoint merging, dependency integration, human acceptance when a no-op lacks evidence. Git merge approval identifies the target and verified revision. Dirty worktrees survive cleanup. |
| Inputs and state | SQLite WAL, FTS5, versioned schema through v10, online backup, redacted context, run-scoped inputs, native image byte snapshots for compatible adapters, scoped memory entries, event replay and persisted approvals. |
| Operator interfaces | CLI, Textual and bundled React dashboard share a database. REST and WebSocket endpoints require authentication. CLI includes model discovery reporting, project listing, task instructions, review inspection and plan extension. SSH tunnel instructions are in the operations guide. |
| Extensions | Eleven built-in workflows, command trust checks, hash-authorized plugins, local analytics, persistent notifications and optional desktop notification delivery. |

Complex API requests use the lead planner under the project budget. Clients review generated verification commands before submission. CLI and REST workflow confirmations bind the project root, workflow name and expanded plan, and the dashboard now serves the rebuilt assets (`src/hybriddev/web/`) including first-frame WebSocket authentication, workflow command review, safe editable runtime preferences (`PATCH /api/v1/settings`), project registration/priority controls, memory creation with context opt-in, and per-project analytics with JSON/CSV export. Incremental replanning (`hybrid replan`, `POST /api/v1/runs/{run_id}/replan`), instruction history in task details, retention pruning (`hybrid db prune`), `hybrid runs`, `hybrid config --validate/--path`, and automatic concurrent review batching (`run_review_batch()`) are implemented and tested. Project metadata, workflows, manifests, and attachments reject symlink escapes and use `O_NOFOLLOW` regular-file reads on POSIX; the external-action inventory against master §24 is in `SECURITY.md`. Approval decisions and run completion each commit their state and events atomically. The latest Linux verification passed **185 tests, 4 skipped, 1 sandbox-only Bubblewrap failure (`ENOSYS`)**, `ruff check src`, Vitest **3/3**, `tsc --noEmit`, and `vite build`.

## Defects addressed in this pass

The earlier handoff described Antigravity as manual-only, treated predecessor success as sufficient for dependent worktrees, and permitted one scheduler to interrupt another's live work. Codex execution omitted the requested model and workspace permission. A reviewed merge previously followed a mutable branch. Some no-op runs gained verified success without a check or human review. Host verifier commands proposed by a model could execute on schema validity alone. Regression coverage now exercises these cases or their corrected boundaries.

## Partial and outstanding

Completed milestones include private multi-parent Git integration, immutable merge decisions, run-level pause, per-run execution settings, project priority and waiting credit, manifest check discovery, optional baseline comparison and detached checkpoint recovery through CLI and REST. Python context uses cached declarations and local import candidates. Concurrent upgrades recheck the schema under the SQLite write lock. The current test report gives the environment and acceptance evidence.

Release work remains for complete daemon-mediated clients, Playwright browser E2E against the rebuilt dashboard, durable provider sessions, and SQLAlchemy/Alembic adoption. Bubblewrap verifier execution remains experimental until tested on a namespace-enabled host. Real provider account execution stays opt-in.

## Current environment

The ordinary `.git` checkout on `main` is reconciled with all prior development history and ready to push to `origin/main`. Git-backed tests create disposable real repositories. Node `v26.14.0` and npm `12.2.3` are available. The user requested quota-free verification; keep live inference disabled.
