"""Static repository audit: only execute_entry may reach the live entry boundary."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent
IGNORED = {
    "conftest.py",
    "soak_naiso_longrun.py",  # deterministic mock exchange harness, not a live runtime module
}


class CallSiteVisitor(ast.NodeVisitor):
    def __init__(self):
        self.scope = []
        self.calls = []

    def visit_FunctionDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_AsyncFunctionDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_Call(self, node):
        name = None
        if isinstance(node.func, ast.Attribute):
            name = node.func.attr
        elif isinstance(node.func, ast.Name):
            name = node.func.id
        if name in {
            "open_position", "submit_market_entry", "create_order",
            "create_market_order", "createOrder",
        }:
            self.calls.append((name, tuple(self.scope), node.lineno))
        self.generic_visit(node)


def _runtime_call_sites():
    found = []
    for path in ROOT.rglob("*.py"):
        if path.name.startswith("test_") or path.name in IGNORED or "tests" in path.relative_to(ROOT).parts:
            continue
        visitor = CallSiteVisitor()
        visitor.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for name, scope, line in visitor.calls:
            found.append((path.relative_to(ROOT).as_posix(), name, scope[-1] if scope else "<module>", line))
    return found


def test_only_execute_entry_calls_open_position():
    calls = [row for row in _runtime_call_sites() if row[1] == "open_position"]
    assert len(calls) == 1
    assert calls[0][:3] == ("ggpbot.py", "open_position", "execute_entry")


def test_only_open_position_submits_the_market_entry_service():
    calls = [row for row in _runtime_call_sites() if row[1] == "submit_market_entry"]
    assert len(calls) == 1
    assert calls[0][:3] == ("ggpbot.py", "submit_market_entry", "open_position")


def test_raw_order_creation_is_confined_to_entry_close_and_stop_services():
    calls = [row for row in _runtime_call_sites() if row[1] in {"create_order", "create_market_order", "createOrder"}]
    observed = {(path, scope) for path, _name, scope, _line in calls}
    expected = {
        ("ggpbot.py", "_verified_market_reduce_impl"),  # verified close
        ("bingx_execution.py", "submit_market_entry"),  # single live entry
        ("bingx_execution.py", "place_and_verify_native_stop"),
        ("bingx_execution.py", "place_new"),  # stop replacement/restoration only
    }
    assert observed == expected
    assert all(name == "create_order" for _path, name, _scope, _line in calls)
