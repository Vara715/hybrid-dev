# Implementation plan

The reference is DEVELOPMENT_PROMPT.md §§38–45. Work from the existing Python package and packaged React dashboard. Each milestone requires focused regression tests, integration tests against the shared store, and an updated test report.

| Phases | Current implementation | Acceptance work |
| --- | --- | --- |
| 0–2. Discovery, foundation and providers | Local discovery, SQLite WAL, event store, typed adapters, mocks and provider error handling | Confirm real account execution and model availability on an authorized host. Migrate existing databases compatibly to SQLAlchemy and Alembic. |
| 3–4. Scheduling, workspaces and verification | Dependency DAG, global scheduling, checkpoints, review and merge approvals | Validate optional Linux verifier containment and exercise approval boundaries for external actions. Multi-parent integration, checkpoint recovery and process-death tests are in the suite. |
| 5. Context and memory | FTS, Python declarations and import candidates, redaction, attachments, scoped memory | Test native image delivery, revision-aware memory and per-project context retrieval at scale. |
| 6. Interfaces | CLI, TUI and React consume shared state through local services, REST and WebSockets | Complete daemon client operations, replanning, session controls and editable web preferences. |
| 7. Advanced features | Workflows, plugin trust, notifications, routing statistics and SSH tunnel instructions | Browser verifier, expanded metrics, review batching, local budgets and authenticated remote session lifecycle. |
| 8. Release | Python packaging, bundled frontend, pinned dependencies and CI definitions | Exercise installation, live providers, browser E2E and cross-platform CI before release. |

The execution order and external dependencies are in TASK_QUEUE.md. Preserve legacy runs and worktrees through every migration.
