import ast
from pathlib import Path


def test_plugin_import_boundary():
    root = Path(__file__).resolve().parents[1] / "src"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            )
            assert all(
                not n.startswith("joseph_")
                or n.split(".")[0] in {"joseph_api", "joseph_trading_gw"}
                for n in names
            ), path
