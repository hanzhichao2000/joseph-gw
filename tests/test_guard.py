import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"


def imported_names(text):
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.module
            if node.module is None or node.module == "joseph_trading_gw":
                yield from (alias.name for alias in node.names)


def violations(text):
    return [
        name
        for name in imported_names(text)
        if name.startswith("joseph_trading_gw_")
        or (
            name.startswith("joseph_")
            and name.split(".")[0] not in {"joseph_trading_gw", "joseph_api"}
        )
    ]


def test_guard_detects_imports():
    assert violations("import joseph_trading_gw_example")
    assert violations("from joseph_trading_gw_example.foo import bar")
    assert violations("import joseph_mini")
    assert violations("from joseph_dal import host")
    assert not violations("from joseph_api.execution import OrderCommand")


def test_no_plugin_or_other_joseph_imports():
    for path in (ROOT / "joseph_trading_gw").rglob("*.py"):
        assert not violations(path.read_text(encoding="utf-8")), path


def test_no_plugin_literal():
    terms = ("gw-" + "bar", "gw_" + "bar")
    for path in ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        assert not any(term in text for term in terms), path
