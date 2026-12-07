"""Import layering, enforced in CI.

Core safety modules must not depend on vendor SDKs or concrete sandbox
providers, so they stay testable without accounts and can't be bypassed by a
provider. Only the composition root (later: the Modal app entrypoint) wires
providers in.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "nightshift"

CORE_MODULES = ["states", "redaction", "fingerprint", "policy", "budget", "evidence", "capabilities", "tools"]
VENDOR_PACKAGES = {"modal", "anthropic", "docker", "supabase", "httpx", "requests", "github"}
PROVIDER_MODULES = {"nightshift.sandbox.docker", "nightshift.sandbox.modal_provider"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("module", CORE_MODULES)
def test_core_modules_do_not_import_vendors_or_providers(module):
    imports = _imports(SRC / f"{module}.py")
    vendors = {name for name in imports if name.split(".")[0] in VENDOR_PACKAGES}
    providers = imports & PROVIDER_MODULES
    assert not vendors, f"{module} imports vendor SDKs: {vendors}"
    assert not providers, f"{module} imports concrete sandbox providers: {providers}"


def test_sandbox_interface_does_not_import_providers_or_core_logic():
    imports = _imports(SRC / "sandbox" / "base.py")
    assert not (imports & PROVIDER_MODULES)
    assert not {i for i in imports if i.startswith("nightshift.") and not i.startswith("nightshift.sandbox")}


def test_pure_modules_have_no_nightshift_dependencies_beyond_allowed():
    """states/redaction/fingerprint/budget are leaves: they import nothing from the harness."""
    for module in ["states", "redaction", "fingerprint", "budget"]:
        imports = _imports(SRC / f"{module}.py")
        assert not {i for i in imports if i.startswith("nightshift")}, module
