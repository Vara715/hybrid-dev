# Handoff

Read DEVELOPMENT_STATE.md, TEST_REPORT.md and TASK_QUEUE.md in this directory before making changes. The master spec remains DEVELOPMENT_PROMPT.md.

The resumed work covers the Codex and Antigravity adapters, subprocess input, scheduler ownership and cancellation, dependency integration, verified checkpoints, generated verifier approval, atomic run submission, context privacy, REST/WS authentication and remote access instructions. The Python source and tests under src/hybriddev and tests contain the changes. Git metadata is hidden in the managed workspace. Inspect the actual diff on the host before integrating.

Use the repository virtual environment for the baseline. The system Python here has no pytest. On a normal host run `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check src`, then `HYBRID_REAL_SMOKE=1 .venv/bin/python -m pytest tests/smoke -q` for discovery. Real execution requires explicit opt-in. Use a separate HYBRIDDEV_HOME for acceptance exercises. Inspect interrupted worktrees before resume. See DECISIONS.md for dependency, lock and legacy approval semantics.

The GitHub repository is Vara715/hybrid-dev. The mounted Git index is read-only in this environment. Commits are based on its main branch using GIT_DIR=.hybriddev/history.git and GIT_WORK_TREE=. . GitHub DNS is unavailable here. The dashboard TypeScript hook now authenticates in the first WebSocket frame and waits for acknowledgement before accepting events. The Python API/auth integration modules passed 10 tests. Rebuild the frontend before using the bundled live view.

Schema v8 stores the source branch, target branch and verified SHA on each new merge approval. Applying or reconciling a decision reads that immutable binding. Legacy unbound decisions require manual inspection. Focused migration/merge/crash checks passed 11 tests, including simulated death immediately before and after the Git merge.

Project/file workflow execution now records the approved argv, digest and run ID in the same transaction that creates the DAG. The existing CLI trust gate and REST global verifier allowlist remain in force. The workflow/planner test module passed 21 tests.

The two-process ownership regression starts a separate Python scheduler, observes its durable RUNNING attempt, ticks a competing scheduler, kills the owner and observes one INTERRUPTED attempt without replay. The focused test passed. Remaining P0 work includes executing dependent work privately before target integration, and racing multiple parallel dependency merges. Current dependency tests cover waiting for operator-approved integration.

Private dependency integration is implemented. The orchestrator and planner/workflow modules passed 52 tests, followed by 2 additional multi-parent regressions. A child can verify before any target merge. Early child target approvals wait for the exact inherited commits. A conflicting private merge fails before a provider attempt. See OPERATIONS.md.

Manifest-based check discovery is available through hybrid checks and hybrid run --discover-checks. The discovery and planner/workflow test modules passed 23 tests. Use the configured verification profile for preauthorized routine checks. See the operations guide for discovery scope.

Checkpoint recovery now shares one implementation between CLI and authenticated REST. The focused restore integration test passed using real Git and verifies preservation of staged, unstaged and private worktree edits. A failed verifier result disqualifies restoration.

New runs persist execution settings atomically with submission. REST reads project settings against host configuration. Tests cover a restarted scheduler honoring the submitted zero-call budget, single-attempt policy, review and baseline settings, DAG extension and model/effort across implementation and review. Focused run-policy/review/core checks passed 23 tests. Run-policy and both stand-in adapter modules passed 19 tests after the model binding change.

Run-level pause and unpause now persist in SQLite and are available from CLI and REST. Assignment rechecks run and task state under the claim transaction. The focused integration test passed across pause, DAG extension, a fresh scheduler, another run and authenticated unpause.

Acceptance scenarios A and I now exercise the CLI end to end. Both passed in tests/integration/test_project_acceptance.py with the mock provider and real temporary Git repositories.

Experimental Linux verifier isolation is configurable. Required isolation fails closed for unsupported platforms, missing tools, denied namespace setup and in-process plugin verifiers. The verifier isolation test file passed 2 tests and skipped the real workspace-write probe after Bubblewrap reported a sandbox NETLINK_ROUTE denial. Run that test on a namespace-enabled Linux machine before claiming host isolation acceptance.

Schema v9 caches Python declarations and candidate local imports. Context retrieval resolves paths inside the same project, skips duplicate file contents, invalidates modified and removed entries, and preserves cached files if the Git inventory is truncated. Context, migration and memory tests passed 6 checks. The December 19 resume baseline passed 151 tests with 5 skips.

Competing SQLite connections previously raced while enabling WAL and could both replay the same migration. Migration now rechecks the actual schema under BEGIN IMMEDIATE, takes the pre-upgrade backup under that lock, and retries a busy WAL mode switch. All four migration tests passed in 15 consecutive repetitions with independent connections racing on the same legacy database.

Project priorities are editable through CLI and authenticated REST. The scheduler persists waiting credit with each successful assignment so a busy higher-priority project cannot indefinitely monopolize a single provider slot. The project-priority, multi-project and private fan-in selection passed 4 tests.

Verification now inspects workspace revision, scope and sensitive changes before launching task verifier commands, then inspects their resulting changes again. Explicitly required review falls back to an operator decision when automated review is disabled. The verification-gate and review modules passed 12 tests.
