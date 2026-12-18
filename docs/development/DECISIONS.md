# Implementation decisions

- Use OS file locking per local database for dispatch, recovery and approval application. Keep the file open while executors are active. A crashed process releases its OS lock. Mark abandoned work interrupted for operator reconciliation.
- A Git dependency is ready when its verified commit is reachable from the current project HEAD. A predecessor's worktree can contain code that is absent from a new worktree. Applying the predecessor's merge approval makes its changes available to dependents.
- Merge the recorded checkpoint into the originally recorded target branch. Preserve dirty worktrees and refuse automatic integration of legacy checkpoints with an unknown target.
- Persist a provider allowlist and configured model with new task specs. Limit scheduling to compatible providers. Keep model preferences unset by default.
- Keep provider help discovery separate from subscription inference. Codex receives its prompt through stdin. Antigravity requests the native sandbox and disables credit overage for the session. Missing headless permission controls select manual handoff.
- Run trusted local verification commands only after authorization. Model-generated argv require explicit operator review. Authenticated operators and installed Python plugins remain trusted local principals.
