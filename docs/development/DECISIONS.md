# Implementation decisions

- Use OS file locking per local database for dispatch, recovery and approval application. Keep the file open while executors are active. A crashed process releases its OS lock. Mark abandoned work interrupted for operator reconciliation.
- A dependency becomes ready after its predecessors succeed. Integrate their verified revisions into the new private worktree and verify only the child diff against that integrated base. Queue a child merge decision until all inherited revisions are reachable on the recorded target.
- Merge the recorded checkpoint into the originally recorded target branch. Preserve dirty worktrees and refuse automatic integration of legacy checkpoints with an unknown target.
- Persist a provider allowlist and configured model with new task specs. Limit scheduling to compatible providers. Keep model preferences unset by default.
- Keep provider help discovery separate from subscription inference. Codex receives its prompt through stdin. Antigravity requests the native sandbox and disables credit overage for the session. Missing headless permission controls select manual handoff.
- Run trusted local verification commands only after authorization. Model-generated argv require explicit operator review. Authenticated operators and installed Python plugins remain trusted local principals.

SQLite remains the shared local store. Existing deployments use Python's sqlite3, WAL, explicit transactions and numbered forward migrations. Keeping that runner for schema v8 preserves the upgrade and online backup paths already covered by regression tests. Moving to SQLAlchemy and Alembic requires a tested upgrade from populated legacy databases and compatible locked dependencies. That migration is queued separately.

A merge decision captures the source branch, target branch and verified commit together. Crash recovery checks ancestry against the recorded target ref. Schema v8 leaves pre-upgrade approvals unbound because deriving their original intent from current task rows would be ambiguous.

- Add OpenCode as an opt-in experimental provider (disabled by default) using argv-only `opencode run --format json`. Parse help from stdout+stderr because this CLI writes help to stderr. Never pass `--auto`: read-only requests require the native `plan` primary agent and workspace-write requests use `build` or a configured available primary agent. Resolve model/agent by role (`lead`, `worker`, `reviewer`) with `preferred_model`/`agent` fallbacks.
- Store a provider session ID only after that provider reports a verified completed turn for the task, keyed by task/provider/workspace. Reuse it only on a same-provider retry; never auto-replay interrupted work. Codex and Antigravity still require verified session-ID output before their resume paths can be used.
- The local `OPENCODE_UPGRADE.md` extension expands this into a first-class model registry, qualification, zero-paid routing and tiered brain fallback. Its requirements are applied in subsequent commits; the adapter/session milestone above remains independently verified.
