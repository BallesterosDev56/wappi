import ast
from pathlib import Path

import pytest

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
API_DIR = REPO_ROOT / "api"
NEW_PACKAGES = ("ordering", "agent_graph", "channels", "turns", "auth")
ORDERING_FORBIDDEN = ("langgraph", "langchain", "langchain_core", "api.channels", "api.agent_graph")
AGENT_GRAPH_FORBIDDEN = ("api.ordering.mcp_gateway", "mcp")


# --- HELPERS ------------------------------------------------------------------


# Absolute module name of a relative "from . import x" inside a file.
def absolute_module(source_file: Path, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = list(source_file.relative_to(REPO_ROOT).parent.parts)
    base_parts = package_parts[: len(package_parts) - (node.level - 1)]
    return ".".join([*base_parts, *([node.module] if node.module else [])])


# Every module a file imports, from its syntax tree (submodules of from-imports included).
def imported_modules(source_file: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source_file.read_text(), filename=str(source_file))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = absolute_module(source_file, node)
            modules.add(base)
            modules.update(f"{base}.{alias.name}" for alias in node.names)
    return modules


# The forbidden modules a file imports, matching whole dotted prefixes.
def forbidden_imports(source_file: Path, forbidden: tuple[str, ...]) -> set[str]:
    return {
        module
        for module in imported_modules(source_file)
        for banned in forbidden
        if module == banned or module.startswith(f"{banned}.")
    }


# Every .py file under an api package.
def package_files(package: str) -> list[Path]:
    return sorted((API_DIR / package).rglob("*.py"))


# --- TESTS --------------------------------------------------------------------


# The SPEC section 3 packages exist and are real packages.
@pytest.mark.parametrize("package", NEW_PACKAGES)
def test_spec_packages_exist(package: str) -> None:
    assert (API_DIR / package / "__init__.py").is_file()


# ordering is framework-free: no LangGraph, no LangChain, no channels, no graph.
def test_ordering_imports_no_framework_or_channel() -> None:
    files = package_files("ordering")
    assert files, "api/ordering has no modules yet"
    offenders = {
        str(path.relative_to(REPO_ROOT)): found
        for path in files
        if (found := forbidden_imports(path, ORDERING_FORBIDDEN))
    }
    assert not offenders


# agent_graph only talks to ordering, never to the MCP client directly.
def test_agent_graph_never_imports_mcp_client() -> None:
    files = package_files("agent_graph")
    assert files, "api/agent_graph has no modules yet"
    offenders = {
        str(path.relative_to(REPO_ROOT)): found
        for path in files
        if (found := forbidden_imports(path, AGENT_GRAPH_FORBIDDEN))
    }
    assert not offenders


# New packages reach Postgres only through db_services, never repositories.
@pytest.mark.parametrize("package", NEW_PACKAGES)
def test_new_packages_never_import_repositories(package: str) -> None:
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in package_files(package)
        if forbidden_imports(path, ("api.repositories",))
    ]
    assert not offenders
