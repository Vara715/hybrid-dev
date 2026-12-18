# AGENTS.md
Resume protocol: read docs/development/HANDOFF.md, then DEVELOPMENT_STATE.md; run `python -m pytest -q` before changing anything.
Rules: never invent provider CLI flags/model ids; subprocesses use argv arrays; never await while holding a Store.tx() write
transaction (it deadlocks the event loop); a task is only SUCCEEDED after verification; no auto-replay of interrupted tasks.
