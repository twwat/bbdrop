"""Every log message names BBDrop's gallery number as #N, never 'gallery N' or 'db_id=N'."""
import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src"
LOG_CALLS = {"log", "_log", "_log_callback", "log_callback"}
NUMBER_NAMES = ("db_id", "gallery_fk", "gallery_path")


def _call_name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _expr_name(expr):
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _offenders(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    rel = path.relative_to(SRC.parent).as_posix()
    strings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node.func) in LOG_CALLS:
            strings += [a for a in node.args if isinstance(a, ast.JoinedStr)]
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.JoinedStr):
            if any(isinstance(t, ast.Name) and t.id.endswith("tag") for t in node.targets):
                strings.append(node.value)
    for s in strings:
        prev = ""
        for part in s.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                prev = part.value
                continue
            if isinstance(part, ast.FormattedValue):
                name = _expr_name(part.value) or ""
                if name.endswith("gallery_path"):
                    # a folder path is fine to show; the code-style 'gallery_path=' isn't
                    is_number = prev.endswith("gallery_path=")
                else:
                    is_number = name.endswith(NUMBER_NAMES) or (
                        name == "gallery_id" and rel.endswith("gui/forum_controller.py"))
                if is_number and not prev.endswith("#"):
                    yield f"{rel}:{s.lineno}: {name}"
                prev = ""


def test_no_raw_gallery_numbers_in_log_text():
    found = [o for p in sorted(SRC.rglob("*.py")) for o in _offenders(p)]
    assert found == [], "\n".join(found)
