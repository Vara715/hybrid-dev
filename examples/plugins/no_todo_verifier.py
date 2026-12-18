"""Sample VERIFICATION plugin. Use in a task as  verify: [["plugin:no-todo"]]  - fails if any file contains TODO."""
PLUGIN_NAME = "no-todo-verifier"
PLUGIN_API = 1
PLUGIN_DESCRIPTION = "Sample verifier: fails when source files contain TODO markers"


def check(workspace):
    hits = []
    for p in workspace.rglob("*.*"):
        rel = p.relative_to(workspace)          # judge RELATIVE paths: the workspace itself may live under .hybriddev/
        if p.is_file() and ".git" not in rel.parts and ".hybriddev" not in rel.parts and "TODO" in p.read_text(errors="ignore"):
            hits.append(str(rel))
    return (not hits, "no TODO markers" if not hits else "TODO found in: " + ", ".join(hits))


def register(api):
    api.register_verifier("no-todo", check)
