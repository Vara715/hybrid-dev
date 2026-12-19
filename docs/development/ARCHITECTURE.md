# HybridDev execution architecture

The CLI and REST submit plans through `core/service.py`. Submission validates the DAG and stores the run, task specifications, settings, attachments and audit entry in one transaction. Textual, CLI and the daemon share the local database. An OS lock associated with its path grants one scheduler ownership while executors are active. Provider slots and rolling call reservations also apply to planning and review.

## From ready task to merge

1. The scheduler checks dependency state, run pause state, overlapping writes, project priority and capacity. Routing chooses an eligible provider using the run settings, host limits and observed availability.
2. The scheduler records an assignment and lease. Git tasks execute in a private branch and worktree. Verified dependency commits are integrated there before dispatch. Their combined revision becomes the verification base.
3. The adapter receives a scoped request and emits normalized events. A provider completion starts verification. Local checks inspect the workspace before and after approved verifier commands. Optional baseline checks run against the recorded Git base.
4. Risk-based review sees the diff in a separate scratch directory. Missing required review and explicit acceptance gates wait for an operator decision. Task success and target-branch integration have separate records.
5. A merge approval binds source branch, target branch and verified SHA. The scheduler applies the decision when the inherited checkpoints reach the target. After a crash it checks ancestry to distinguish a completed merge from an ambiguous operation.

## State and recovery

SQLite WAL holds plans, tasks, transitions, attempts, verifier evidence, routing decisions, approvals, memory, indexes and events. Every schema upgrade rechecks the installed version under a write lock. Existing databases receive an online pre-upgrade backup. The Git repository holds object data, branch refs and worktrees. Recovery of a full installation therefore needs both the database and the project repositories.

An interrupted provider operation requires reconciliation before resume. The event sequence lets clients reconnect and request events after their last observed sequence. The operator guide covers checkpoint recovery, paused runs, quotas and restoring an isolated database copy. [Operations](../user-guide/OPERATIONS.md)
