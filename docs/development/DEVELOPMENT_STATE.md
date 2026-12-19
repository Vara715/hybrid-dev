# Development state

The repository contains an installable local orchestrator and dashboards. This is a resumed Phase 2–8 integration and hardening pass on the 0.3.0 package. The release acceptance criteria are open. TEST_REPORT.md records the verification environment and its limitations.

## Implemented and exercised

| Area | Evidence and behavior |
| --- | --- |
| Discovery and adapters | Installed Codex and Antigravity help/version probes. Fixture-driven execution with sandbox settings, explicit model selection, normalized errors and deterministic task verification. Codex supports JSONL events and stdin prompts. Antigravity checks JSON terminal status, with a manual brief when required CLI controls are absent. |
| Planning and dispatch | Direct requests skip model planning and full indexing when no files are specified. Planned requests use schema/DAG validation, bounded repair and a timeout. Generated verification commands require operator review. Runs, tasks, input documents and submission audit become visible atomically. Existing DAGs accept validated additions through CLI and REST. |
| Scheduling and quota | Database-scoped scheduler ownership, provider slot locks, dependency integration checks, project fairness, maximum active projects, bounded retries, cross-client cancellation, global per-provider rolling call budgets and persistent local cooldowns. Planning, implementation and review share the budget. |
| Workspace and verification | Per-task Git worktrees, cumulative diff inspection after verification, scoped changes and sensitive-file checks, protected checkpoint merging, dependency integration, human acceptance when a no-op lacks evidence. Git merge approval identifies the target and verified revision. Dirty worktrees survive cleanup. |
| Inputs and state | SQLite WAL, FTS5, versioned schema through v9, online backup, redacted context, run-scoped inputs, native image byte snapshots for compatible adapters, scoped memory entries, event replay and persisted approvals. |
| Operator interfaces | CLI, Textual and bundled React dashboard share a database. REST and WebSocket endpoints require authentication. CLI includes model discovery reporting, project listing, task instructions, review inspection and plan extension. SSH tunnel instructions are in the operations guide. |
| Extensions | Eleven built-in workflows, command trust checks, hash-authorized plugins, local analytics, persistent notifications and optional desktop notification delivery. |

## Defects addressed in this pass

The earlier handoff described Antigravity as manual-only, treated predecessor success as sufficient for dependent worktrees, and permitted one scheduler to interrupt another's live work. Codex execution omitted the requested model and workspace permission. A reviewed merge previously followed a mutable branch. Some no-op runs gained verified success without a check or human review. Host verifier commands proposed by a model could execute on schema validity alone. Regression coverage now exercises these cases or their corrected boundaries.

## Partial and outstanding

See TASK_QUEUE.md for work order and KNOWN_ISSUES.md for concrete risks. Major gaps include complete per-run policy enforcement, automatic technology-specific verification with baseline comparison, general rollback, fully daemon-mediated clients, full project/global memory use, richer metrics, editable dashboard settings, browser-verifier tooling, review batching and SQLAlchemy/Alembic adoption. Provider account execution and cross-platform browser acceptance remain unverified.

## Current environment

An initialized main branch is now visible. Its index is read-only in the managed session. Local development commits use .hybriddev/history.git. Git-backed tests create disposable real repositories. Outbound package registry access and listening sockets are restricted. A local test-only selector polling workaround permits in-process ASGI, async worker and TUI tests here. The user requested quota-free verification. Keep live inference disabled.
