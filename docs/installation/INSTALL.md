# Installation (Linux, Windows, macOS)
HybridDev requires Python 3.12 or later and Git. The Python package includes the built dashboard.

**Tested by the author:** Linux (Ubuntu 24.04 container), Python 3.12.3. **Provided but NOT yet tested by the author:** every command for
system package installation on Arch, Windows and macOS below; the CI workflow runs the suite on ubuntu/macos/windows, check its results before relying on them.

## Any OS (recommended)
```bash
uv tool install .          # installs `hybrid` globally, no manual venv activation needed
hybrid doctor
```
Without uv: `pipx install .`  or  `pip install .` inside a virtual environment.

## Per-OS prerequisites
- Arch Linux: `sudo pacman -S python uv git`
- Ubuntu/Debian: `sudo apt install python3 python3-venv git` and `curl -LsSf https://astral.sh/uv/install.sh | sh`
- macOS: `brew install python@3.12 git uv`
- Windows (PowerShell): `winget install Python.Python.3.12 Git.Git astral-sh.uv`

## Dashboards
```bash
hybrid dashboard --with-scheduler   # Textual TUI (works in Windows Terminal, iTerm2, any modern Linux terminal)
hybrid web                          # starts the daemon, opens the web dashboard (token passed in the URL fragment)
```
Run `hybrid daemon` (or `hybrid web`) once so queued runs are processed; the TUI/CLI/web all read the same database.

## Deferred dependencies

### Frontend development and Vitest

Install Node.js and npm on the development machine when editing, testing or rebuilding the dashboard. CI uses Node.js 22. From the repository root, use the checked-in lockfile to install the pinned packages, including Vitest.

```bash
cd frontend
npm ci
npm test
npm run build
```

`npm test` runs Vitest. The build type-checks TypeScript and writes the dashboard into `src/hybriddev/web`. The source includes workflow confirmation and first-frame WebSocket authentication that require this build before browser acceptance. For interactive development, run `npm run dev` from `frontend` with the daemon listening on port 8765. Vite serves the development dashboard on port 5173.

### Browser end-to-end tests

The browser tests start a daemon on a local TCP port and run the bundled dashboard in headless Chromium with the mock provider. They require the Python development dependencies, the Python Playwright package, its matching Chromium build, and permission to listen on loopback. From the repository root on Ubuntu, install the browser used in CI and run the suite. The `--with-deps` step can require administrator privileges to install browser system libraries.

```sh
uv sync --extra dev
uv pip install playwright
uv run --no-sync playwright install --with-deps chromium
uv run --no-sync pytest tests/e2e -q
```

### Local OCR for image attachments

For image-to-text extraction, install the Tesseract command-line program with its English language data on the daemon host. Make `tesseract` available on the daemon user's `PATH`. Check availability with `tesseract --version` and check for `eng` with `tesseract --list-langs`. If OCR is unavailable, HybridDev retains the image with an empty OCR text field. Providers with native image support can still receive the attachment.

### Planned storage migration

The current release uses Python's `sqlite3`, SQLite WAL, and HybridDev's versioned migration runner. The planned storage migration will introduce SQLAlchemy and Alembic. Defer installation until a release introduces compatible migrations and declares its package requirements. Check the [development task queue](../development/TASK_QUEUE.md) for status.

## Remote access
Keep the daemon on 127.0.0.1 and tunnel: `ssh -L 8765:127.0.0.1:8765 user@host`, then open `http://127.0.0.1:8765/`.
The API requires a bearer token (file `api_token` in the data directory). Do not expose the port publicly without TLS.


## Arch installation check on 2026-12-12

Verified the package build, tool installation and installed entry point with Python 3.13.15, Git 2.56.1 and a populated uv cache. These commands use isolated installation directories and leave the user-wide CLI untouched.

```sh
install_root=$(mktemp -d)
UV_TOOL_DIR="$install_root/tools" UV_TOOL_BIN_DIR="$install_root/bin" uv tool install --offline .
HYBRIDDEV_HOME="$install_root/data" "$install_root/bin/hybrid" doctor --json
```

The managed test environment used a writable copy of the package cache and periodic asyncio selector polling. System package installation and live provider execution were outside this check.

### Optional Linux verifier isolation

The experimental `verification.isolation: bubblewrap` setting requires a system-provided bwrap and a kernel/runtime permitting its namespace setup. The managed development host already has Bubblewrap 0.13.1 but denies its loopback setup. Installing another package would not fix that permission error. The default verifier does not require Bubblewrap.
