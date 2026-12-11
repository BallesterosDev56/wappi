import ast
from pathlib import Path

import pytest

# --- CONSTANTS ----------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
API_DIR = REPO_ROOT / "api"
VOICE_DIR = API_DIR / "voice"
MEDIA_DIR = VOICE_DIR / "media"
ORDERING_DIR = API_DIR / "ordering"
VOICE_FORBIDDEN = ("langgraph", "langchain", "langchain_core", "api.agent_graph")
PIPECAT = "pipecat"
VOICE_PACKAGE = "api.voice"
EXPECTED_VOICE_MODULES = (
    "call_events.py",
    "calls_client.py",
    "receiver.py",
    "session_contracts.py",
    "confirmation.py",
    "metrics.py",
    "session.py",
    "launcher.py",
    "tool_runner.py",
)


# --- HELPERS ------------------------------------------------------------------


# Absolute module name of a relative "from . import x" inside a file.
def absolute_module(source_file: Path, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = list(source_file.relative_to(REPO_ROOT).parent.parts)
    base_parts = package_parts[: len(package_parts) - (node.level - 1)]
    return ".".join([*base_parts, *([node.module] if node.module else [])])


# Every module a file imports (submodules of from-imports included), lazy imports too.
def imported_modules(source_file: Path) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source_file.read_text(), filename=str(source_file))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = absolute_module(source_file, node)
            modules.add(base)
            modules.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module":
            modules.update(
                arg.value for arg in node.args if isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
            )
    return modules


# True when the file imports the module or one of its submodules.
def imports(source_file: Path, module: str) -> bool:
    return any(found == module or found.startswith(f"{module}.")
               for found in imported_modules(source_file))


# Every .py file under a directory, sorted (empty when the directory does not exist).
def python_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


# Pytest id: the path relative to the repo.
def relative_id(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


# --- TESTS --------------------------------------------------------------------


# The phase-2 package exists with its media subpackage and the SPEC modules.
def test_voice_package_layout() -> None:
    assert VOICE_DIR.is_dir() and MEDIA_DIR.is_dir()
    missing = [name for name in EXPECTED_VOICE_MODULES if not (VOICE_DIR / name).is_file()]
    assert missing == []


# api/voice never imports LangGraph, LangChain or the text agent graph.
@pytest.mark.parametrize("source_file", python_files(VOICE_DIR), ids=relative_id)
@pytest.mark.parametrize("forbidden", VOICE_FORBIDDEN)
def test_voice_has_no_langgraph(source_file: Path, forbidden: str) -> None:
    assert not imports(source_file, forbidden), f"{source_file} imports {forbidden}"


# Only api/voice/media imports pipecat, anywhere in api/.
@pytest.mark.parametrize("source_file", python_files(API_DIR), ids=relative_id)
def test_only_media_imports_pipecat(source_file: Path) -> None:
    if source_file.is_relative_to(MEDIA_DIR):
        return
    assert not imports(source_file, PIPECAT), f"{source_file} imports pipecat"


# The media layer really is where pipecat lives (guards against an empty or renamed media dir).
def test_media_uses_pipecat() -> None:
    assert any(imports(path, PIPECAT) for path in python_files(MEDIA_DIR))


# The ordering core does not know about voice.
@pytest.mark.parametrize("source_file", python_files(ORDERING_DIR), ids=relative_id)
def test_ordering_does_not_import_voice(source_file: Path) -> None:
    assert not imports(source_file, VOICE_PACKAGE), f"{source_file} imports api.voice"


# The non-media voice modules import cleanly without loading pipecat.
def test_voice_core_imports_without_pipecat() -> None:
    import subprocess
    import sys

    modules = ", ".join(f"api.voice.{name.removesuffix('.py')}" for name in EXPECTED_VOICE_MODULES)
    script = (
        f"import sys, importlib\n"
        f"for name in '{modules}'.split(', '):\n"
        f"    importlib.import_module(name)\n"
        f"loaded = [m for m in sys.modules if m == 'pipecat' or m.startswith('pipecat.')]\n"
        f"assert not loaded, loaded[:5]\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=REPO_ROOT, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
