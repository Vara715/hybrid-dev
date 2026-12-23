# HybridDev

Quota-aware, provider-independent orchestrator for AI coding agents (OpenAI Codex CLI, Google Antigravity, OpenCode,
and anything you plug in). Deterministic scheduling/routing, isolated git worktrees, verification before success, approval gates,
crash-safe state in one SQLite database shared by the CLI and the daemon/API.

> **Status: ongoing implementation, package version 0.3.0.** See [docs/development/DEVELOPMENT_STATE.md](docs/development/DEVELOPMENT_STATE.md)
> for exactly what is implemented, experimental, and still planned. Nothing is claimed beyond what the tests verify.

## Install (development)
```bash
uv sync --extra dev        # or: pip install -e ".[dev]"
uv run pytest -q           # deterministic tests, live inference disabled
uv tool install .          # provides the `hybrid` command
hybrid doctor              # shows what is *actually* detected on your machine
```
Per-OS install steps (Linux, Windows, macOS) and what is tested vs not: [docs/installation/INSTALL.md](docs/installation/INSTALL.md).

## Try it without spending any quota
```bash
hybrid init .
hybrid run "[mock:write:note.txt=hello]" --mock          # direct mode: 1 task, no planning call
hybrid run --plan-file examples/plan.json --mock  # strictly validated DAG
hybrid run --workflow bugfix --input issue="crash on save" --mock   # reusable workflows (docs/user-guide/WORKFLOWS.md)
hybrid run "implement the spec" --attach spec.pdf --mock   # documents, reviews, notifications: docs/user-guide/OPERATIONS.md
hybrid plugin list                              # plugins are trusted in-process code (docs/development/PLUGINS.md)
hybrid status; hybrid tasks; hybrid why <task-id>
hybrid approvals; hybrid approve <approval-id>; hybrid resume   # merges need your approval
hybrid dashboard --with-scheduler               # Textual terminal dashboard
hybrid web                                      # daemon + React dashboard (opens your browser)
hybrid daemon                                   # authenticated API on 127.0.0.1:8765 (token in the data dir)
```

## Provider reality check
| Provider | State |
|---|---|
| mock | implemented, tested |
| Codex CLI | Experimental. Installed discovery, explicit sandbox, model and reasoning requests, stdin and JSONL execution protocol. |
| Antigravity | Experimental. Sandboxed headless JSON execution on compatible installations. Manual handoff when the requisite controls are unavailable. |
| OpenCode CLI | Experimental, disabled by default. JSONL execution, read-only `plan` and workspace-write `build`/configured primary agents, never `--auto`. |

"Astra"/"Hydrogen" are not hard-coded; set `providers.<name>.preferred_model` only after verifying identifiers with the provider's own CLI.

See [provider discovery](docs/development/PROVIDER_CAPABILITIES.md), [test results](docs/development/TEST_REPORT.md) and the [implementation queue](docs/development/TASK_QUEUE.md) for the current release evidence.

For the execution path from plan submission to an approved Git merge, see the [architecture guide](docs/development/ARCHITECTURE.md). For database backup, checkpoint recovery and stalled runs, see the [operations guide](docs/user-guide/OPERATIONS.md).
