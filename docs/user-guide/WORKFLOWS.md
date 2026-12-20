# Workflows
A workflow is a YAML file describing stages (tasks), dependencies, provider preferences, verification, approval gates and
retry limits. It is **data, never code**: placeholders are plain `{{input}}` substitutions (no expressions), YAML is parsed with
`safe_load`, every field is schema-checked, paths are validated and the resulting task graph must be acyclic.

```yaml
version: 1
name: bugfix
mode: planned                # planned | project
inputs:
  issue:        {required: true, description: "Bug description"}
  test_command: {type: command}          # split into an argv array; never passed to a shell
stages:
  - id: reproduce
    title: Reproduce {{issue}}
    description: "Write a failing test for: {{issue}}"
    complexity: low
    write_scope: ["tests/**"]
  - id: fix
    title: Fix {{issue}}
    description: "Minimal production fix; do not weaken tests."
    depends_on: [reproduce]
    role: lead                 # lead | worker | reviewer
    preferred_provider: null
    approval_gate: true        # human approval before this task can succeed
    max_attempts: 2            # per-task retry policy
    verify: ["{{test_command}}"]    # or explicit argv arrays: [["pytest", "-q"]]
completion_criteria: ["no regressions"]    # appended as acceptance criteria to terminal stages
```

Built-in: new-project, existing-project-completion, bugfix, feature, repo-analysis, code-review, test-generation,
documentation, refactoring, deployment-prep, research.

```bash
hybrid workflow list | show NAME | validate FILE
hybrid run --workflow bugfix --input issue="crash on save" --input test_command="pytest -q"
hybrid workflow import FILE [--yes] | export NAME DEST
```
**Trust model.** Verification commands execute on your machine. Built-in and *imported* (user library) workflows are trusted;
importing lists the commands and needs `--yes`. A workflow file given by path, or found in a project's `.hybriddev/workflows/`
(repository content is untrusted), is refused if it contains commands until you review the expanded argument arrays. Repeat the command with `--trust-commands --review-id ID`, using the ID from the preview. The ID covers the project directory, workflow name and expanded plan. Changes require a fresh preview.

REST returns HTTP 409 with `detail.commands` and `detail.review_id`. To approve, repeat the request with `trust_commands` set to true and the displayed `review_id`. The dashboard source implements the same confirmation. Rebuild the bundled dashboard to use this control.

Import approval applies to the exact YAML bytes stored in the user workflow directory. HybridDev records the name and SHA-256 in its database. Editing an imported workflow, or using one imported before digest tracking, requires fresh approval before its commands can run. To approve the revision for future runs, review and import that file again.
