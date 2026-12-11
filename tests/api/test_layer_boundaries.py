import ast
from pathlib import Path

import pytest

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
API_PACKAGE_DIR = REPO_ROOT / "api"
DB_SERVICES_DIR = API_PACKAGE_DIR / "db_services"
ROUTERS_DIR = API_PACKAGE_DIR / "routers"
REPOSITORIES_MODULE = "api.repositories"
DB_SERVICES_MODULE = "api.db_services"
ORDERING_DIR = API_PACKAGE_DIR / "ordering"
AGENT_GRAPH_DIR = API_PACKAGE_DIR / "agent_graph"
ORDERING_FORBIDDEN_MODULES = [
    "langgraph",
    "langchain",
    "langchain_core",
    "api.channels",
    "api.agent_graph",
    "api.turns",
]
MCP_CLIENT_FORBIDDEN_MODULES = ["api.ordering.mcp_gateway", "mcp"]


# --- HELPERS ------------------------------------------------------------------


# Every .py file in a folder, sorted so test ids stay stable.
def python_files_in(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


# Short test id like api/routers/health_router.py instead of the full path.
def repo_relative_id(source_file: Path) -> str:
    return str(source_file.relative_to(REPO_ROOT))


# Turns "from ..repositories import x" into "api.repositories" so relative imports cannot sneak by.
def to_absolute_module(source_file: Path, import_node: ast.ImportFrom) -> str:
    # 1. level 0 means it is already absolute ("from api.x import y").
    if import_node.level == 0:
        return import_node.module or ""
    # 2. One dot is the file's own package; each extra dot climbs one package up.
    package_parts = list(source_file.relative_to(REPO_ROOT).parent.parts)
    base_parts = package_parts[: len(package_parts) - (import_node.level - 1)]
    module_parts = [import_node.module] if import_node.module else []
    return ".".join([*base_parts, *module_parts])


# Every module a file imports, read from the syntax tree so comments and strings don't count.
def imported_modules(source_file: Path) -> set[str]:
    syntax_tree = ast.parse(source_file.read_text(), filename=str(source_file))
    modules = set()
    for node in ast.walk(syntax_tree):
        # 1. "import a.b" already gives the full name.
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        # 2. "from a import b" could import package a or submodule a.b, so keep both.
        elif isinstance(node, ast.ImportFrom):
            base_module = to_absolute_module(source_file, node)
            modules.add(base_module)
            modules.update(f"{base_module}.{alias.name}" for alias in node.names)
    return modules


# True if the file imports that module or anything inside it.
def imports_module(source_file: Path, forbidden_module: str) -> bool:
    return any(
        module == forbidden_module or module.startswith(f"{forbidden_module}.")
        for module in imported_modules(source_file)
    )


# --- TESTS --------------------------------------------------------------------


# Fails if any file outside api/db_services/ imports api.repositories.
@pytest.mark.parametrize("source_file", python_files_in(API_PACKAGE_DIR), ids=repo_relative_id)
def test_only_db_services_import_repositories(source_file):
    if source_file.is_relative_to(DB_SERVICES_DIR):
        return
    assert not imports_module(source_file, REPOSITORIES_MODULE), (
        f"{source_file} imports {REPOSITORIES_MODULE}; only api/db_services/ may do that"
    )


# Fails if a router imports api.db_services or api.repositories.
@pytest.mark.parametrize("source_file", python_files_in(ROUTERS_DIR), ids=repo_relative_id)
@pytest.mark.parametrize("forbidden_module", [DB_SERVICES_MODULE, REPOSITORIES_MODULE])
def test_routers_only_talk_to_services(source_file, forbidden_module):
    assert not imports_module(source_file, forbidden_module), (
        f"{source_file} imports {forbidden_module}; routers must go through api/services/"
    )


# Fails if ordering imports langgraph, langchain, channels or the agent graph.
@pytest.mark.parametrize("source_file", python_files_in(ORDERING_DIR), ids=repo_relative_id)
@pytest.mark.parametrize("forbidden_module", ORDERING_FORBIDDEN_MODULES)
def test_ordering_has_no_framework_or_channel_imports(source_file, forbidden_module):
    assert not imports_module(source_file, forbidden_module), (
        f"{source_file} imports {forbidden_module}; ordering must stay framework-free"
    )


# Fails if agent_graph imports the MCP client; it must go through ordering.
@pytest.mark.parametrize("source_file", python_files_in(AGENT_GRAPH_DIR), ids=repo_relative_id)
@pytest.mark.parametrize("forbidden_module", MCP_CLIENT_FORBIDDEN_MODULES)
def test_agent_graph_never_imports_mcp_client(source_file, forbidden_module):
    assert not imports_module(source_file, forbidden_module), (
        f"{source_file} imports {forbidden_module}; agent_graph must call ordering only"
    )
