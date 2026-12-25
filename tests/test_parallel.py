import ast

from tests.conftest import ROOT

SERVER_WIDE_VIEWS = ("pg_stat_activity", "pg_locks")
OWN_DATABASE = "current_database()"


def test_queries_on_server_wide_views_stay_inside_the_workers_database() -> None:
    unscoped = [
        f"{path.relative_to(ROOT)}:{node.lineno}"
        for path in (ROOT / "tests").rglob("*.py")
        if path.name != "test_parallel.py"
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(view in node.value for view in SERVER_WIDE_VIEWS)
        and OWN_DATABASE not in node.value
    ]

    assert unscoped == []
