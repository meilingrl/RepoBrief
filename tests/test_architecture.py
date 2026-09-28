"""Executable dependency policy: fail before architectural erosion ships."""

import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "repobrief"
REQUIRED_BACKEND_PINS = {
    "fastapi==0.141.1",
    "uvicorn==0.52.4",
    "keyring==25.7.0",
    "httpx==0.28.1",
}
FORBIDDEN_ARCHITECTURE_DEPENDENCIES = {
    "fastapi",
    "httpx",
    "requests",
    "sqlite3",
    "keyring",
    "subprocess",
    "uvicorn",
    "matplotlib",
    "tkinter",
}


def imports(path: Path) -> set[str]:
    result = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, (
                f"Use explicit package imports: {path}:{node.lineno}"
            )
            module = node.module or ""
            result.add(module)
            result.update(f"{module}.{alias.name}" for alias in node.names)
    return result


def test_backend_dependencies_are_exactly_pinned_in_runtime_and_dev_requirements():
    for requirements_name in ("requirements.txt", "requirements-dev.txt"):
        requirements = ROOT / requirements_name
        declared = {
            line.strip()
            for line in requirements.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        assert REQUIRED_BACKEND_PINS <= declared, requirements


def test_domain_and_application_have_no_outward_dependencies():
    for layer in ("domain", "application"):
        for path in (PACKAGE / layer).rglob("*.py"):
            for dependency in imports(path):
                assert dependency.split(".")[0] not in {
                    *FORBIDDEN_ARCHITECTURE_DEPENDENCIES,
                    "argparse",
                    "collect",
                    "analyze",
                }, (path, dependency)
                if dependency.startswith("repobrief."):
                    allowed = (
                        {"domain"}
                        if layer == "domain"
                        else {
                            "domain",
                            "application",
                        }
                    )
                    assert dependency.split(".")[1] in allowed, (path, dependency)


def test_desktop_application_has_no_transport_or_storage_dependencies():
    desktop_application = PACKAGE / "application" / "desktop"
    assert desktop_application.is_dir()

    forbidden = FORBIDDEN_ARCHITECTURE_DEPENDENCIES
    for path in desktop_application.rglob("*.py"):
        assert not {item.split(".")[0] for item in imports(path)} & forbidden


def test_desktop_boundaries_do_not_load_forbidden_dependencies():
    script = """
import importlib
import sys

loaded_before = {name.split(".")[0] for name in sys.modules}

for package_name in ("repobrief.api", "repobrief.application.desktop", "repobrief.adapters.desktop"):
    importlib.import_module(package_name)

loaded_after = {name.split(".")[0] for name in sys.modules}
for dependency in FORBIDDEN_DEPENDENCIES:
    assert dependency not in loaded_after - loaded_before, dependency
""".replace("FORBIDDEN_DEPENDENCIES", repr(sorted(FORBIDDEN_ARCHITECTURE_DEPENDENCIES)))
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_desktop_package_dependency_boundaries():
    boundaries = {
        PACKAGE / "api": {"domain", "application"},
        PACKAGE / "adapters" / "desktop": {"domain", "application"},
        PACKAGE / "application" / "desktop": {"domain", "application"},
    }
    for package, allowed in boundaries.items():
        for path in package.rglob("*.py"):
            for dependency in imports(path):
                if dependency.startswith("repobrief."):
                    assert dependency.split(".")[1] in allowed, (path, dependency)


def test_adapters_do_not_import_entrypoints_or_composition_root():
    for path in (PACKAGE / "adapters").rglob("*.py"):
        for dependency in imports(path):
            assert dependency not in {"collect", "analyze", "repobrief.runtime"}, (
                path,
                dependency,
            )
            assert not dependency.startswith("repobrief.cli"), (path, dependency)


def test_package_dependency_graph_is_acyclic():
    paths = list(PACKAGE.rglob("*.py"))
    modules = {}
    for path in paths:
        parts = ("repobrief", *path.relative_to(PACKAGE).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        modules[".".join(parts)] = path
    graph = {name: imports(path) & modules.keys() for name, path in modules.items()}

    def visit(name, ancestors):
        assert name not in ancestors, "Import cycle: " + " → ".join([*ancestors, name])
        if name in complete:
            return
        for dependency in graph[name]:
            visit(dependency, [*ancestors, name])
        complete.add(name)

    complete = set()
    for module in graph:
        visit(module, [])


def test_importing_application_does_not_load_network_or_plotting():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import repobrief.application.report; import repobrief.application.analysis; assert 'requests' not in sys.modules; assert 'matplotlib' not in sys.modules",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_cli_launchers_keep_help_contract():
    for arguments in (
        ["repobrief.py"],
        ["collect.py"],
        ["analyze.py"],
        ["-m", "repobrief"],
    ):
        result = subprocess.run(
            [sys.executable, *arguments, "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "usage:" in result.stdout


def test_platform_neutral_ci_excludes_macos_desktop_integration_tests():
    workflow = (ROOT / ".github" / "workflows" / "quality.yml").read_text(
        encoding="utf-8"
    )
    platform_neutral_command = workflow.split(
        "Unit, integration, architecture, and behavior contracts (platform-neutral)",
        maxsplit=1,
    )[1]

    for macos_only_test in (
        "tests/test_api.py",
        "tests/test_desktop_sidecar.py",
        "tests/test_desktop_workspace.py",
        "tests/test_desktop_snapshots.py",
    ):
        assert f"--ignore={macos_only_test}" in platform_neutral_command
