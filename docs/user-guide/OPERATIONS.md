# Documents, reviews, notifications, recovery

## Attaching documents
```bash
hybrid run "implement the spec" --attach spec.pdf --attach notes.docx --attach diagram.png
hybrid docs list
```
Supported: Markdown, text-like files, PDF (PyMuPDF), DOCX (python-docx, tables included), images. Limits: `ingest.max_file_mb` (20) and
`ingest.max_text_chars`; encrypted/corrupt/unsupported files are rejected with a clear message. Extracted text is **redacted,
untrusted data**: it is delimited in every task's context and can never be executed as instructions. Documents that look
sensitive (secrets, key files) are flagged and are **not** sent to a provider unless you confirm (`--allow-sensitive`).
Approved image bytes are snapshotted at submission and supplied to compatible adapters (Codex with verified --image support). Local OCR is used only if the
`tesseract` binary is installed. The API accepts attachments only from inside the project directory.

## Agent review (risk-based)
Low risk: deterministic verification only. `review.min_risk` (default `medium`) and above: after verification passes, a reviewer
agent checks the **diff** (never the whole repo) in an empty scratch directory. It prefers a *different* provider than the implementer
(flagged when it must be the same). `changes_requested` findings become focused retry context (bounded by attempts, then
escalation). If no reviewer is usable (quota, auth, no reviewer role), the task goes to **you** for approval, preserving the requested
review gate. High-risk tasks always also need your approval. Reviews never trigger further reviews. Tasks can force review with `review: required`.
Providers need `reviewer` in their `roles` to be eligible (Codex has it by default). Compatible reviews are *not* batched yet.

## Notifications
Raised for: approval required, task failed, quota/rate limit, authentication required, provider recovered, merge conflict,
interrupted tasks after a restart, run finished. Identical alerts within `notifications.dedupe_window_seconds` collapse into one
with a counter. See them with `hybrid notifications`, the web Overview, or TUI toasts. Optional: `notifications.desktop: true`
(Linux `notify-send`, macOS `osascript`; title only; Windows not supported yet). Plugin notifiers receive generic titles unless
`notifications.external_include_details: true`.

## Provider state across restarts
Cooldowns and "authentication required" states are persisted. After re-authenticating with the provider's own CLI:
`hybrid quota-reset codex` then `hybrid unpause <task>`. Cooldowns are local estimates; no provider-confirmed quota is available.

## Clean shutdown
Stopping the daemon marks in-flight tasks INTERRUPTED (not cancelled). On next start they stay INTERRUPTED until you run
`hybrid resume <task>` (it refuses if partial changes exist unless you pass `--discard-changes`).

## Real-provider smoke tests (opt-in)
`HYBRID_REAL_SMOKE=1 pytest tests/smoke -s` checks detection only (no quota). `HYBRID_REAL_EXEC=1` additionally runs one tiny Codex task.

## Open the dashboard from another device

Use an SSH account you control on the machine that runs HybridDev. The account needs permission to forward TCP connections. Keep that machine awake and the daemon running for the duration of the session.

1. On the project host, start the daemon under the account that owns your projects. If the daemon already listens on this address, use that instance.

   ```sh
   hybrid daemon --host 127.0.0.1 --port 8765
   ```

2. On the device with the browser, substitute your SSH account and project hostname below. Verify the server's host key on first connection. Keep the SSH client running. It forwards local port 8765 through the encrypted connection to the daemon. [OpenSSH port forwarding](https://man.openbsd.org/ssh#L)

   ```sh
   ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 user@project-host
   ```

3. Open `http://127.0.0.1:8765/` on the browser device. In a private terminal on the project host, `hybrid doctor --json` shows the daemon user's data directory in `data_dir` when run under the same account and environment. Read the `api_token` file in that directory and enter its contents in the dashboard's **API token** field. Choose **Connect**. This credential grants operator access across the host's registered projects.

4. Check **Overview** for daemon state, open **Runs** to inspect tasks, and use **Approvals** to act on pending requests. Choose **Sign out** to remove the saved credential from this browser, then press Ctrl+C in the SSH client to close the tunnel. Other connected clients retain access. To revoke a compromised token, stop the daemon, remove its `api_token` file and restart it to generate a new one. Reconnect trusted clients with the new credential.

If the local port is occupied, change the first `8765` in the forwarding argument and use that port in the browser URL. If the dashboard fails to load, try `http://127.0.0.1:8765/api/v1/health` on the project host to check the daemon independently of the tunnel. A successful health response confirms reachability. A 401 from an authenticated endpoint means the credential needs checking.

The SSH arrangement keeps both listeners on loopback. The dashboard stores its bearer token in browser local storage and sends it in the first WebSocket frame. Clients wait for the authentication acknowledgement before consuming replayed events. The WebSocket handler expects a loopback browser origin. The application supplies a single operator credential and relies on the tunnel for encrypted remote transport.

## Project verification and local budgets

Define allowed host commands and budgets in your global config.yaml. A project config may select an existing verification profile. Profiles add required checks to each task. The daemon accepts remote verifier argv only when they match a host profile exactly.

```yaml
verification:
  profiles:
    python-tests:
      - [python, -m, pytest, -q]
  default_profile: python-tests
providers:
  codex:
    max_calls_24h: 10
    max_concurrency: 1
```

The example limit counts ten local provider invocations across all projects and roles in a rolling 24-hour window. Use `hybrid quota --json` to inspect it. Choose verification commands appropriate for the project and interpreter.

## Continuing a DAG

`hybrid extend RUN_ID additional-plan.json` validates and appends tasks. New tasks may depend on keys already in the run. The API accepts the same plan shape at `POST /api/v1/runs/{run_id}/tasks`. An upstream Git change requires approval and integration before downstream tasks can consume it. For a quota-free run, use `hybrid resume --mock` after approving its checkpoint. Use `hybrid review TASK_ID --json` to inspect checks, reviews and approvals.

For a new directory, `hybrid init PROJECT --git` creates an initial empty commit to enable Git worktrees. Existing files remain uncommitted. Commit the intended baseline yourself before launching agents on an existing project.

## Restore a verified task checkpoint

Run `hybrid rollback TASK_ID --json` with the ID of a successful Git-backed task. The response gives the verified commit and the path to a fresh detached worktree under the project's `.hybriddev/recovery/` directory. Use this worktree to inspect, test or recover files, including after an approved merge removed the original task worktree. The operation preserves the project branch, staged and unstaged changes, task history and pending approvals.

The command requires a stored commit ID, passing verification evidence for the accepted attempt and a commit object still available locally. Every invocation creates a separate directory. Keep any edits you need in a branch or copy before removing a recovery worktree with `git worktree remove <workspace>`.

A child task can run as soon as its predecessors succeed. HybridDev merges the verified parent checkpoints into the child's private worktree and verifies the child's changes against that combined base. A conflict stops dispatch and leaves the target untouched. You may approve target merges in any order. A child decision waits until every inherited checkpoint is present on its recorded target branch.

Use `hybrid checks --project PATH --json` to list candidate verifier argv without executing project code. Discovery covers Python pytest, Ruff and mypy configuration, npm scripts and installed dependency checks at the root or in frontend/, and offline Cargo checks. Add `--discover-checks` to `hybrid run` to propose those commands for each task. Interactive runs display the commands for approval. Unattended runs print a plan for review and exit before submission. Missing verifier tools produce failed or unavailable verification evidence.

Authenticated REST clients can request the same recovery worktree using `POST /api/v1/tasks/{task_id}/rollback`. A successful request returns HTTP 201 with the task ID, verified commit and worktree path. Each request creates a separate detached worktree. A missing task returns 404 and an ineligible task returns 409.

Runs retain their execution, routing, learning, review and baseline settings when another scheduler takes ownership. REST and CLI submissions apply the project configuration at submission. The serving scheduler's available executables, roles, concurrency, timeouts and rolling call budgets still constrain dispatch. A resumed worker and its reviewer receive the originally requested model and effort. Adding tasks uses the original default verification commands and checks that the current host still authorizes them.

Use `hybrid pause --run RUN_ID` to suspend new task assignments. Active attempts finish normally and decided approvals still apply. New tasks appended while paused remain queued. Restart dispatch with `hybrid unpause --run RUN_ID`. Authenticated clients can use POST on `/api/v1/runs/{run_id}/pause` and `/api/v1/runs/{run_id}/unpause`.

### Experimental Linux verifier isolation

Set `verification.isolation: bubblewrap` in the global configuration to require Bubblewrap for baseline and task verification commands. Projects can opt in but cannot weaken this host requirement. The wrapper requests private namespaces, an empty environment with a system PATH, read-only system runtime directories and a writable task checkout mounted at /workspace. Use tools available inside that runtime. In-process verifier plugins are unavailable in this mode. A missing executable or denied namespace setup fails verification. The default `host` mode continues to run trusted verifier commands under the operator account.

### Project priorities

Use `hybrid projects --json` to find a project ID, then `hybrid project-priority PROJECT_ID 2` to change its priority. Values range from 0 (highest) through 10. The default is 5. Authenticated clients can PATCH `/api/v1/projects/{project_id}/priority` with `{"priority":2}`. The scheduler first considers how many tasks each project already has running. Among equally loaded projects, a waiting project gains one effective priority point each time another project receives an assignment. This waiting credit persists across scheduler restarts.

### Back up and verify local state

From the active HybridDev environment, choose a fresh destination on storage you control. The database backup uses SQLite's online backup API and includes committed WAL changes. It can contain task inputs, attachments and project memory. Archive each project separately with its Git objects, task branches, uncommitted worktree files and local project configuration. Keep the user configuration and any trusted plugin files alongside the database backup.

The following Linux commands exercise an isolated database recovery. Set the snapshot path to a new file in an existing backup directory.

```sh
snapshot=/path/to/backup/hybriddev-snapshot.db
hybrid db backup "$snapshot"
recovery_dir=$(mktemp -d)
cp "$snapshot" "$recovery_dir/hybriddev.db"
HYBRIDDEV_HOME="$recovery_dir" hybrid db version
HYBRIDDEV_HOME="$recovery_dir" hybrid status --json
```

Use the restored copy for inspection first. For an operational recovery, stop all schedulers using the original projects, restore their recorded paths and inspect interrupted tasks and pending approvals before starting a scheduler against the recovered database. Multiple databases can refer to the same project paths while having independent scheduler locks. The December 19 mock exercise preserved a successful task and an unapplied merge approval in a schema-v9 backup.

### Troubleshooting stalled work

| Observation | Inspect | Action |
| --- | --- | --- |
| A child verified but its approved merge has not applied | Its inherited checkpoints and the recorded target branch | Integrate the approved predecessors into that target. A rejected predecessor keeps its descendants out of the target. |
| Ready work stays idle | Run pause state, provider discovery, routing explanations, budgets and write scopes | Use `hybrid why TASK_ID` and inspect quota before changing assignments. |
| An interrupted task has private edits | Its recorded worktree, branch, HEAD and the last verification evidence | Reconcile edits before explicit resume. A detached recovery copy is available for a successful checkpoint. |
| The live dashboard reconnects repeatedly | Whether the shipped dashboard was rebuilt from current sources and the WebSocket handshake succeeds | Rebuild the dashboard on a registry-connected host. Authenticate the first frame and wait for acknowledgement. |
| Required verifier isolation fails during namespace setup | The verification result and the host's Bubblewrap capability | Run the check on a namespace-enabled Linux runner. Failed or unavailable checks keep the task from automatic success. |

Sensitive attachment approval is recorded against the document ID, run, full source digest and eligible providers. For a REST preview, submit without allow_sensitive. A 409 response lists the sensitive attachment names and SHA-256 values. To approve exactly those versions, resubmit with allow_sensitive set to true and approved_sensitive_sha256 set to the list of reviewed hashes. A changed hash returns a new preview before any run is created. CLI interactive confirmation applies to the in-memory input snapshot.

### Planning through REST

POST /api/v1/runs classifies a prompt before dispatch. Direct prompts create a single task. Planned and project requests use the lead planner and the project's provider limits. If the response is HTTP 409 with verification_review_required, inspect the returned plan and submit the reviewed version in the plan field. Submission checks every verifier argv against the host profile and records the approval with the run. Resubmitting an explicit plan avoids a second planning call. If no planner is available, the response explains the constraint. To explicitly request one task, send ai_plan set to false.
