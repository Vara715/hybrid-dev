# Plugins (API v1)
Extension points: **providers** and **verification tools**. A plugin is one `.py` file:
```python
PLUGIN_NAME = "my-plugin"; PLUGIN_API = 1          # constants, read statically before anything runs
def register(api):
    api.register_provider("name", ProviderSubclass)   # then enable it under `providers:` in config
    api.register_verifier("name", fn)                 # fn(workspace: Path) -> (passed: bool, message: str); use as verify: [["plugin:name"]]
```
Samples: `examples/plugins/echo_provider.py`, `examples/plugins/no_todo_verifier.py`.

**Security.** Plugins run **in-process with your privileges** (not sandboxed). They are never loaded until you run
`hybrid plugin install FILE --yes` (which records the file path and SHA-256). If the file later changes it is refused until
re-trusted. Compatibility (API version, `register`) is checked with `ast` without executing the file. A crashing plugin is
logged and skipped. Third-party plugins should be reviewed like any dependency.
