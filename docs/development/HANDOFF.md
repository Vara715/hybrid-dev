# Handoff for December 20

Start with DEVELOPMENT_STATE.md and TASK_QUEUE.md, then run the baseline before editing. TEST_REPORT.md records the latest run of 172 passed and 5 skipped, focused regression commands and acceptance evidence. The master specification is DEVELOPMENT_PROMPT.md. Keep inference quota-free.

## Current implementation

Private Git integration lets dependent tasks verify before a target merge. Each merge approval binds a branch, target and verified commit. A child merge waits for its inherited commits to reach the target. The scheduler enforces saved run settings, shared capacity and local call budgets. A durable run pause prevents new assignments. Project priority and waiting credit determine dispatch among equally loaded projects.

Task checks inspect the workspace before and after running approved verifier commands. Required agent review falls back to a human decision if automated review is disabled. Manifest-based verification discovery and optional baseline comparison are implemented. Required Bubblewrap invocation is experimental. The host cannot complete its namespace setup. Verified Git checkpoints can be recovered to a separate worktree through CLI and REST.

Schema v9 adds cached Python declarations and local imports. Modified files and deletions invalidate their entries. Context packages deduplicate source content. Two connections racing on a migration now serialize the backup and upgrade. The SQLite migration tests passed in 15 consecutive runs. The operations guide documents a tested online backup and isolated restore.

## First open tasks

1. Verify workspace-scoped metadata and attachment reads, including symlinks, and inventory the remaining external-action paths against master section 24. Enforce approval, binding and audit at each supported executor boundary. Exercise rejection, repeated decisions and crash recovery.
2. On a registry-connected host run `cd frontend && npm ci && npm test && npm run build`. The shipped dashboard predates first-frame WebSocket authentication and workflow command confirmation. Test the rebuilt dashboard with Playwright and an SSH tunnel. Use a namespace-enabled Linux runner for the positive Bubblewrap case.
3. Continue the remaining daemon/client, memory UI, review batching, performance metrics and cross-platform work in TASK_QUEUE.md.

## Repository and verification environment

The initialized GitHub main branch is visible but its local Git metadata is read-only in the managed session. Development commits descend from its history using `GIT_DIR=.hybriddev/history.git GIT_WORK_TREE=.`. A verified bundle is available in .hybriddev/hybriddev-main.bundle. Push attempts to Vara715/hybrid-dev failed DNS resolution. From this project directory on the host, run `bash .hybriddev/reconcile-checkout.sh && git push origin main` to update the ordinary checkout and publish. A push from the side repository alone leaves the ordinary index at the original commit.

The system Python lacks the project dependencies. Use .venv/bin/python and .venv/bin/ruff. In this sandbox, asyncio socketpair writes are restricted. The temporary polling harness path is stored in /tmp/hd-dec18-testharness and can be added to PYTHONPATH for tests. Normal hosts do not need it.

Plugin trust now uses schema v10 and a single transaction for the approved path, digest and audit record. Legacy approvals import once. Loading uses the exact verified bytes. The plugin and migration suites passed 15 tests. The ordinary checkout still points at its original README commit. Its .git is read-only here. From the project directory on the host, run bash .hybriddev/reconcile-checkout.sh to fast-forward its branch and rebuild its index from the complete local history while preserving working files. The script stops if it finds staged work or divergent history.

User workflow imports now record the source digest and audit decision. Both CLI and REST check the bytes they parse before reusing import approval. A changed or legacy workflow with host commands requires renewed review. The workflow/planner and API/CLI modules passed 27 tests. The complete resume suite passed 161 tests with 5 skips.

Sensitive attachment consent is enforced by the shared submission service. CLI and REST audit the approved digests with each run. API clients may pin the reviewed hashes across a confirmation round-trip. OCR and native image submission use one byte snapshot. Focused ingestion and API authentication tests passed 16 checks. A quota-free CLI smoke run also verified the target file after an operator-approved Git merge.

Approval creation, notification and event publication now commit together. A decision records its status, actor, audit entry and replayable event in a single transaction. A repeated matching decision is idempotent. A conflicting decision is rejected. Concurrent confirmation and audit failure tests passed, and the complete December 20 resume suite passed 166 tests with 5 skips.

REST now plans nontrivial prompts with the lead adapter, uses per-project model and quota settings, and checks sensitive attachment consent before a planning call. Generated verification commands require a review round-trip. Each planner request has its own ID and bounded output. The REST-planning and planner/workflow suites passed 26 tests. Direct and explicit-plan requests preserve their quota-free planning path.

The scheduler completes runs, emits the completion event and records the notification in one SQLite write transaction. An independent client can extend the run before or after this transaction without leaving a ready task in a terminal run. Event failure rolls back completion. The completion, pause and notification suites passed 11 tests. The full suite passed 172 tests with 5 skips. Both installed-provider discovery tests passed separately with live execution disabled.

Project workflows with commands now require the review ID shown alongside their expanded argument arrays. The CLI and API reject a stale ID if the plan changes. CLI users repeat the previewed command with `--trust-commands --review-id ID`. REST clients resubmit the ID with `trust_commands=true`. The dashboard source lists project workflows and handles this review. The backend and CLI suites passed 28 tests. Frontend dependencies are deferred to a connected host. Keep the installed dashboard assets until a tested build replaces them.
