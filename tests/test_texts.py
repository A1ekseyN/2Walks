"""Правило владельца (09.12.2026): в текстах, которые видит игрок, – короткое
тире, а не длинное. Тест просматривает строки в коде игры и шаблоны обоих
интерфейсов; комментарии и docstring'и под правило не подпадают."""

import ast
import glob
import io
import os
import re
import tokenize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LONG_DASH = "\u2014"
# Скрипты, которые игрок не видит: разовые инструменты разработчика.
SKIP = ("drop_test_montecarlo.py", "migrate_sheets.py")


def _string_literals_with_long_dash(path: str) -> list[int]:
    src = open(path, encoding="utf-8").read()
    if LONG_DASH not in src:
        return []
    doc_lines: set[int] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                doc_lines.update(range(body[0].lineno, (body[0].end_lineno or body[0].lineno) + 1))
    kinds = {tokenize.STRING}
    if hasattr(tokenize, "FSTRING_MIDDLE"):
        kinds.add(tokenize.FSTRING_MIDDLE)
    return [tok.start[0] for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type in kinds and LONG_DASH in tok.string and tok.start[0] not in doc_lines]


def _without_comments(text: str, patterns: list[str]) -> str:
    return re.sub("|".join(patterns), "", text, flags=re.S | re.M)


def test_no_long_dash_in_code_strings():
    found = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "web", "*.py"))):
        if path.endswith(SKIP):
            continue
        lines = _string_literals_with_long_dash(path)
        if lines:
            found[os.path.relpath(path, ROOT)] = lines
    assert found == {}, "длинное тире в тексте для игрока (нужно короткое «–»)"


def test_no_long_dash_in_templates_and_scripts():
    found = {}
    templates = glob.glob(os.path.join(ROOT, "web", "templates", "**", "*.html"), recursive=True)
    for path in sorted(templates):
        text = _without_comments(open(path, encoding="utf-8").read(),
                                 [r"\{#.*?#\}", r"<!--.*?-->", r"/\*.*?\*/", r"^[ \t]*//[^\n]*"])
        if LONG_DASH in text:
            found[os.path.relpath(path, ROOT)] = text.count(LONG_DASH)
    for path in sorted(glob.glob(os.path.join(ROOT, "web", "static", "v2", "*.js"))
                       + glob.glob(os.path.join(ROOT, "web", "static", "v2", "*.css"))):
        text = _without_comments(open(path, encoding="utf-8").read(), [r"/\*.*?\*/", r"^[ \t]*//[^\n]*"])
        if LONG_DASH in text:
            found[os.path.relpath(path, ROOT)] = text.count(LONG_DASH)
    assert len(templates) > 15
    assert found == {}, "длинное тире в тексте для игрока (нужно короткое «–»)"
