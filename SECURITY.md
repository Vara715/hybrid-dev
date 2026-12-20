# SECURITY

Report vulnerabilities privately to the maintainer. HybridDev never reads provider tokens; the API binds to `127.0.0.1` by default and requires a bearer token.

## External-action and authorization inventory (DEVELOPMENT_PROMPT.md §24)

| Action / Boundary | Enforcement status | Binding & audit |
| --- | --- | --- |
| Git merge into target branch | Enforced | `approvals` record binds `source_branch`, `target_branch`, and verified `checkpoint` commit; applied only after predecessor commits reach target; audited as `approval.approve`/`apply.merge`. |
| Model-generated / discovered verification argv | Enforced | CLI prompts interactively (non-TTY exits code 3 with JSON plan); REST returns HTTP 409 for review before submission; audited as `plan.verification.approved`. Remote API runs allow only argv registered in global `verification.profiles`. |
| Untrusted workflow verification commands | Enforced | `project`, `file`, and `unreviewed-user` workflows require explicit confirmation bound to `workflow_review_id` (SHA-256 of resolved project root, workflow name, and expanded plan); audited as `workflow.verification.approved`. |
| User workflow import | Enforced | Importing records source SHA-256 and `workflow.import` audit entry; runtime verifies exact source bytes match the approved digest. |
| Third-party executable plugins | Enforced (in-process trusted code) | Requires explicit `--yes` + SHA-256 stored atomically with `plugin.trust` audit in schema v10; loader executes only exact verified bytes. In-process plugins have operator privileges. |
| Sensitive attachments sent to providers | Enforced | Shared submission service requires SHA-256 digest approval before run submission or REST planning; audited as `document.sharing.approved`. Native image submission uses the snapshotted approved bytes. |
| Project metadata, workflow, manifest, and attachment reads | Enforced | Rejects path traversal and symlink components below project root; POSIX reads use `O_NOFOLLOW` + regular-file `fstat` verification (`security/policy.py`). |
| Workspace write scope & restricted paths | Enforced (post-hoc diff check) | Cumulative diff inspection rejects out-of-scope changes, sensitive filenames, `.hybriddev/`, symlinks, and detected secret patterns before checkpointing. |
| High-risk task acceptance & unavailable review | Enforced | Transitions to `WAITING_APPROVAL` with `review` approval; never auto-completes without human decision. |
| Verifier command OS containment | Experimental (`bubblewrap`) | Default `host` mode runs approved argv under the operator account. Required `bubblewrap` mode fails closed if `bwrap` or namespaces are unavailable. |
| Remote Git push / external deployment / system package install / production DB migrations | Unsupported (no executor implemented) | Policy defaults (`approve_remote_push`, `approve_system_install`, `approve_external_deployment`) remain `true`; unknown actions default to requiring approval in `Policy.requires_approval`. |
