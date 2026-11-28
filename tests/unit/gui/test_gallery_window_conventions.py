"""A guard for the Gallery Properties window's conventions.

The window's cleanup (docs/superpowers/specs/2026-11-27-gallery-window-cleanup-design.md) retires a
list of patterns from its code and from its QSS sections. Each pattern is a case below. A case
that is still marked xfail names the task that clears it (the mark's reason); that task removes
the mark in its own commit, since strict mode reports a case that passes early as a failure.
The three unmarked text cases are already clean and must stay so.

Three kinds of check:
  identifier  a NAME token of the window's six source files (``tokenize``)
  text        a string constant of those files that isn't a docstring (``ast``; f-string parts too)
  QSS         the sections of dark.qss and light.qss between the gallery-window markers, comments
              stripped; selectors are the text before each ``{``
"""

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PROJECT_ROOT = Path(__file__).resolve().parents[3]

WINDOW_SOURCES = (
    "src/gui/dialogs/gallery_properties_window.py",
    "src/gui/widgets/gallery_properties_panel.py",
    "src/gui/widgets/gallery_journey.py",
    "src/gui/widgets/gallery_files_panel.py",
    "src/gui/widgets/gallery_attention_bar.py",
    "src/gui/widgets/gallery_widgets.py",
)
THEME_FILES = ("assets/styles/themes/dark.qss", "assets/styles/themes/light.qss")
QSS_BEGIN = "/* gallery-window:begin */"
QSS_END = "/* gallery-window:end */"

# --- the cases -------------------------------------------------------------------------------

# identifier cases: case_id is the NAME token
IDENTIFIER_CASES = (
    "format_day_time", "format_time_ago", "gallery_style", "statusBar", "QToolButton",
    "paint_rounded_pixmap", "RoundedImage", "GLYPH_NUDGE_PROPERTY", "cover_crop",
)

# text cases: case_id -> a substring or a compiled regex searched in each string constant
TEXT_CASES = {
    "galleryStyle": "galleryStyle",
    "glyph_⋯": "⋯",
    "glyph_⟳": "⟳",
    "glyph_✕": "✕",
    "glyph_↻": "↻",
    "glyph_⤢": "⤢",
    "glyph_⧉": "⧉",
    "glyph_↗": "↗",
    "glyph_\U0001f4c2": "\U0001f4c2",
    "middle_dot": " · ",
    "plural_s": re.compile(r"\w\(s\)"),
    "cannot": re.compile(r"\bcannot\b", re.IGNORECASE),
    "propertiesRole": "propertiesRole",
    "journeyRole": "journeyRole",
    "filesRole": "filesRole",
    # already clean: they stay so
    "glyphFont": "glyphFont",
    "glyphNudge": "glyphNudge",
}

# the source with comments stripped
STRFTIME = re.compile(r"strftime\(")

# QSS cases: matched on the declarations (the text inside the braces) ...
QSS_DECLARATION_CASES = {
    "qss_font": re.compile(r"font-"),
    "qss_radius": re.compile(r"border-radius"),
    "qss_literal_colour": re.compile(
        r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|(?<![\w#-])(?:white|black)(?![\w-])"),
}
# ... or on the selectors (the text before the brace)
QSS_SELECTOR_CASES = {
    "qss_widget_looks": re.compile(
        r"\b(?:QPushButton|QToolButton|QTabBar|QProgressBar|QComboBox|QTreeWidget|QHeaderView)\b"),
}

# case_id -> the task that clears it; the already-clean cases have no owner
OWNERS = {
    "format_day_time": "T8", "format_time_ago": "T7", "gallery_style": "T8", "statusBar": "T4",
    "QToolButton": "T7", "paint_rounded_pixmap": "T8", "RoundedImage": "T2",
    "GLYPH_NUDGE_PROPERTY": "T8", "cover_crop": "T8",
    "galleryStyle": "T4", "glyph_⋯": "T7", "glyph_⟳": "T7", "glyph_✕": "T7",
    "glyph_↻": "T6", "glyph_⤢": "T6", "glyph_⧉": "T8", "glyph_↗": "T8",
    "glyph_\U0001f4c2": "T8", "middle_dot": "T7", "plural_s": "T8", "cannot": "T8",
    "propertiesRole": "T5", "journeyRole": "T7", "filesRole": "T8",
    "qss_font": "T8", "qss_radius": "T8", "qss_literal_colour": "T8", "qss_widget_looks": "T8",
}

ALL_CASES = (*IDENTIFIER_CASES, *TEXT_CASES, "strftime", *QSS_DECLARATION_CASES, *QSS_SELECTOR_CASES)


# --- the scanner -----------------------------------------------------------------------------

def _docstring_nodes(tree: ast.AST) -> set:
    nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                nodes.add(id(body[0].value))
    return nodes


def _strip_comments(source: str) -> str:
    lines = source.splitlines(keepends=True)
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            row, col = tok.start
            lines[row - 1] = lines[row - 1][:col] + lines[row - 1][col + len(tok.string):]
    return "".join(lines)


def scan_python(source: str, label: str = "<source>") -> dict:
    """case_id -> where it was found, for the identifier, text and strftime cases."""
    found: dict = {}

    def hit(case: str, line: int) -> None:
        found.setdefault(case, []).append(f"{label}:{line}")

    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.NAME and tok.string in IDENTIFIER_CASES:
            hit(tok.string, tok.start[0])

    tree = ast.parse(source)
    docstrings = _docstring_nodes(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            for case, needle in TEXT_CASES.items():
                matched = needle.search(node.value) if isinstance(needle, re.Pattern) else needle in node.value
                if matched:
                    hit(case, node.lineno)

    for match in STRFTIME.finditer(_strip_comments(source)):
        hit("strftime", source.count("\n", 0, match.start()) + 1)
    return found


def scan_qss(section: str, label: str = "<qss>") -> dict:
    """case_id -> where it was found, for the QSS cases, in a section whose comments are stripped here."""
    found: dict = {}
    text = re.sub(r"/\*.*?\*/", "", section, flags=re.DOTALL)
    for selectors, declarations in re.findall(r"([^{}]*)\{([^{}]*)\}", text):
        name = " ".join(selectors.split())[:80]
        for case, pattern in QSS_DECLARATION_CASES.items():
            if pattern.search(declarations):
                found.setdefault(case, []).append(f"{label}: {name}")
        for case, pattern in QSS_SELECTOR_CASES.items():
            if pattern.search(selectors):
                found.setdefault(case, []).append(f"{label}: {name}")
    return found


def marked_sections(qss: str) -> list:
    sections = re.findall(re.escape(QSS_BEGIN) + r"(.*?)" + re.escape(QSS_END), qss, flags=re.DOTALL)
    assert sections, f"the {QSS_BEGIN} / {QSS_END} markers are missing"
    return sections


def _merge(into: dict, more: dict) -> None:
    for case, places in more.items():
        into.setdefault(case, []).extend(places)


@pytest.fixture(scope="module")
def findings() -> dict:
    found: dict = {}
    for rel in WINDOW_SOURCES:
        source = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        _merge(found, scan_python(source, rel))
    for rel in THEME_FILES:
        qss = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        for section in marked_sections(qss):
            _merge(found, scan_qss(section, rel))
    return found


# --- the tests -------------------------------------------------------------------------------

def _params():
    for case in ALL_CASES:
        owner = OWNERS.get(case)
        marks = [pytest.mark.xfail(strict=True, reason=owner)] if owner else []
        yield pytest.param(case, marks=marks, id=case)


@pytest.mark.parametrize("case_id", _params())
def test_convention(case_id, findings):
    places = findings.get(case_id, [])
    assert not places, f"{case_id} found at: " + "; ".join(places[:8])


def test_guard_catches_a_reintroduced_pattern():
    code = 'x = format_day_time(x)\ny = "a · b"\nz = "Cannot"\n'
    assert {"format_day_time", "middle_dot", "cannot"} <= set(scan_python(code))
    assert "qss_font" in scan_qss("X { font-size: 9pt; }")

    assert scan_qss("/* QPushButton */ X { margin: 0; }") == {}
    assert scan_python('"""format_day_time and Cannot and a · b."""\n# strftime(x) · cannot\n') == {}
