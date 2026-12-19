"""Extract Python declarations and possible local import paths without importing code."""
from __future__ import annotations

import ast
from pathlib import PurePosixPath


def describe(path: str, source: bytes) -> tuple[list[str], list[str]]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return [], []
    symbols = []
    modules: list[tuple[str, int]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.append(node.name)
            if isinstance(node, ast.ClassDef):
                symbols.extend(f"{node.name}.{item.name}" for item in node.body
                               if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)))
        elif isinstance(node, ast.Import):
            modules.extend((alias.name, 0) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module:
                modules.append((module, node.level))
            modules.extend((".".join(filter(None, (module, alias.name))), node.level)
                           for alias in node.names if alias.name != "*")
    candidates = []
    parent = PurePosixPath(path).parent
    for module, level in modules[:64]:
        if level > len(parent.parts):
            continue
        roots = [parent.parents[level - 2] if level > 1 else parent] if level else [PurePosixPath(), PurePosixPath("src")]
        for root in roots:
            stem = root.joinpath(*module.split("."))
            candidates.extend([str(stem.with_suffix(".py")), str(stem / "__init__.py")])
    return symbols[:80], list(dict.fromkeys(candidates))
