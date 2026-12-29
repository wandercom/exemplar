"""Load `exemplar` from src/ exactly as the installed package does.

A component that fails to import must fail the run, so nothing here catches
ImportError. Emission tests import components by their short name
(`governance.governance`), which resolves to the same module objects.
"""
import importlib
import importlib.util
import sys
from pathlib import Path

# These describe a `root` component that was never built, so they cannot run.
collect_ignore_glob = ["tests/root/*"]

_SRC = Path(__file__).parent / "src"
_COMPONENTS = [
    "assessor", "circuit", "cli", "config", "governance", "intake", "learner",
    "mcp_server", "reporter", "reviewers", "schemas",
]

if "exemplar" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "exemplar", _SRC / "__init__.py", submodule_search_locations=[str(_SRC)],
    )
    _package = importlib.util.module_from_spec(_spec)
    sys.modules["exemplar"] = _package
    _spec.loader.exec_module(_package)

for _name in _COMPONENTS:
    importlib.import_module(f"exemplar.{_name}")

# One module object per component, whichever name a test imports it by.
for _name in [name for name in sys.modules if name.startswith("exemplar.")]:
    sys.modules[_name.removeprefix("exemplar.")] = sys.modules[_name]
