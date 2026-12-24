# Installed provider capabilities

These observations come from read-only discovery on Arch Linux x86_64 on 2026-12-12. They describe the executables on this host. Use `hybrid providers` for the adapter capabilities advertised by the installed HybridDev build. This discovery session made zero inference requests.

| Capability | OpenAI Codex CLI 0.174.0 | Google Antigravity CLI 1.5.25 | OpenCode CLI 1.19.6 |
| --- | --- | --- | --- |
| Executable and execution | `codex exec` accepts a prompt or reads stdin using `-` | `agy --print` runs one prompt non-interactively | `opencode run` accepts a prompt or reads non-TTY stdin. Automated on this host |
| Structured output | `exec --json` emits JSONL events. `--output-schema` constrains the final response | `--output-format` supports text, JSON or stream-json. `--json-schema` constrains the result | `--format json` emits step/text/tool/finish JSONL events |
| Authentication | `codex login status` exited 0 and reported ChatGPT login | Unknown. Discovery could not obtain account data | `auth list` exited 0 and reported `0 credentials`; free models may still be usable |
| Models and reasoning | `--model` and the `model_reasoning_effort` configuration override appear in exec help. Account model list unknown | `--model` selects a model. `--effort` sets its reasoning level. `agy models` failed on a read-only filesystem | `models` listed `opencode/*` identifiers. `--model` selects one and `--variant` requests provider-specific reasoning effort |
| Quota | No quota-reporting command identified in top-level help. Balance and resets unknown | `agy help usage` confirms JSON reporting. `agy usage --json` failed on a read-only filesystem. Balance and resets unknown | No quota-reporting command identified. Local call budgets and cooldowns apply |
| Permission controls | `exec --sandbox` offers read-only and workspace-write policies | `--sandbox` requests terminal restrictions. The CLI can deny operations requiring approval in print mode | `--agent` selects native primary agents: `plan` for read-only, `build` or a configured primary for workspace-write. The adapter never passes `--auto` |
| Sessions and attachments | `exec resume` is listed. `--image` attaches images | `--conversation` takes a session ID. Native image attachment in print mode unverified | `--session` resumes a session ID; `--file` attaches files. Session reuse is stored only after a completed provider turn and reused on same-provider task retries |

Keep preferred model IDs unset until the particular account and CLI confirm them. Neither Astra nor Hydrogen was verified as an available model identifier. Login status alone supplies no evidence of remaining capacity, model access or successful task execution.

## Reproduce discovery

Run these in the environment used by the daemon. The status and usage commands use the provider's own supported authentication mechanism.

```sh
codex --version
codex --help
codex exec --help
codex login --help
codex login status
agy --version
agy --help
agy help models
agy models
agy help usage
agy usage --json
opencode --version
opencode --help
opencode run --help
opencode models
opencode agent list
opencode auth list
```

Codex documents non-interactive execution, streaming events and resuming by session ID. [OpenAI non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

Google documents headless execution and terminal result statuses. Check the final status before treating a turn as complete. [Google headless mode](https://antigravity.google/docs/cli/headless/)

The Antigravity terminal sandbox depends on OS support. On an unsupported host the flag can have no effect. Quota reports depend on authentication mode and service availability. [Google terminal sandbox](https://antigravity.google/docs/sandbox/) · [Google quota reporting](https://antigravity.google/docs/cli/commands/usage/)

### Local discovery on December 18

`codex --version` printed `codex-cli 0.174.0`. Its exec help lists `-s, --sandbox <SANDBOX_MODE>`, `-m, --model <MODEL>` and `--json`. `agy --version` printed `1.5.32`. Its help describes `--sandbox` as “Run in a sandbox with terminal restrictions enabled” and `--print` as “Run a single prompt non-interactively and print the response”. These are capability probes. No account execution or model availability was tested.


### Local discovery on December 23

`opencode --version` printed `1.19.6`. Help output is written to stderr; parsing stdout alone misreports the CLI. `opencode run --help` lists `--format json`, `--model`, `--agent`, `--session`, `--file`, `--variant` and `--auto`; this adapter never uses `--auto`. `opencode agent list` reported `build` and `plan` as primary agents plus subagents. `opencode models` listed free `opencode/*` identifiers; `opencode models --verbose` additionally emits per-model JSON metadata (pricing, cost, context limits, capabilities, status, release date) that the model registry merges into `model_registry` without inferring anything from model names. `opencode auth list` reported zero stored credentials. HybridDev's OpenCode provider now defaults to `enabled: true` as a first-class `free`-tier provider (`requires_free_model`, `max_concurrency=2`); safety comes from the zero-paid pricing gate and the explicit qualification suite — unqualified models stay experimental and are excluded from automatic routing until `hybrid models qualify` records a pass. No inference request was made; live OpenCode execution and live qualification remain unverified and operator-authorized only.
