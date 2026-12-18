# Handoff

Read DEVELOPMENT_STATE.md, TEST_REPORT.md and TASK_QUEUE.md in this directory before making changes. The master spec remains DEVELOPMENT_PROMPT.md.

The resumed work covers the Codex and Antigravity adapters, subprocess input, scheduler ownership and cancellation, dependency integration, verified checkpoints, generated verifier approval, atomic run submission, context privacy, REST/WS authentication and remote access instructions. The Python source and tests under src/hybriddev and tests contain the changes. Git metadata is hidden in the managed workspace. Inspect the actual diff on the host before integrating.

Use the repository virtual environment for the baseline. The system Python here has no pytest. On a normal host run `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check src`, then `HYBRID_REAL_SMOKE=1 .venv/bin/python -m pytest tests/smoke -q` for discovery. Real execution requires explicit opt-in. Use a separate HYBRIDDEV_HOME for acceptance exercises. Inspect interrupted worktrees before resume. See DECISIONS.md for dependency, lock and legacy approval semantics.
