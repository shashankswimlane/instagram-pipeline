"""The offline suite must be safe to collect: importing a test module may not touch the network.

`pytest tests` is documented as offline (no Groq quota). A module that runs code at import time
(e.g. posts to the live server, or calls sys.exit) breaks that promise as soon as pytest collects it.
"""
import ast
from pathlib import Path

TESTS = Path(__file__).parent
SAFE_TOP_LEVEL = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                  ast.Assign, ast.AnnAssign, ast.Expr, ast.If, ast.Try)


def _calls(node):
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)]


def _name(call):
    f = call.func
    parts = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
    return ".".join(reversed(parts))


def _is_main_guard(stmt):
    return (isinstance(stmt, ast.If) and isinstance(stmt.test, ast.Compare)
            and isinstance(stmt.test.left, ast.Name) and stmt.test.left.id == "__name__")


def test_no_test_module_has_import_time_side_effects():
    offenders = []
    for path in sorted(TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for stmt in tree.body:
            if _is_main_guard(stmt) or isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if not isinstance(stmt, SAFE_TOP_LEVEL):
                offenders.append(f"{path.name}:{stmt.lineno} top-level {type(stmt).__name__}")
                continue
            for call in _calls(stmt):
                name = _name(call)
                if name.startswith(("requests.", "httpx.", "sys.exit")) or name in {"exit", "print"}:
                    offenders.append(f"{path.name}:{stmt.lineno} calls {name}() at import time")
    assert offenders == [], "\n".join(offenders)
