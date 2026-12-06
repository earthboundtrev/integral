"""ADR-010 / #381: only sync_net may import socket; Quick Capture owns outbound oEmbed."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

SOCKET_ALLOWED_MODULES = frozenset({"sync_net"})
URLOPEN_ALLOWED_MODULES = frozenset({"quick_capture"})


def _iter_app_python_sources() -> list[tuple[str, Path]]:
    skip_dirs = {
        ".git",
        ".venv",
        "venv",
        "dist",
        "build",
        "__pycache__",
        "node_modules",
    }
    out: list[tuple[str, Path]] = []
    for path in REPO_ROOT.rglob("*.py"):
        if any(part in skip_dirs for part in path.parts):
            continue
        if "tests" in path.parts:
            continue
        rel = path.relative_to(REPO_ROOT)
        module = rel.with_suffix("").as_posix().replace("/", ".")
        out.append((module, path))
    return out


def _top_level_import_roots(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_only_sync_net_imports_socket_module():
    violations: list[str] = []
    for module, path in _iter_app_python_sources():
        if module in SOCKET_ALLOWED_MODULES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if "socket" in _top_level_import_roots(tree):
            violations.append(f"{module} ({path})")
    assert not violations, (
        "ADR-010: only sync_net may import the socket module for device-to-device sync; "
        f"found: {violations}"
    )


def test_only_quick_capture_uses_urllib_request_urlopen():
    violations: list[str] = []
    for module, path in _iter_app_python_sources():
        if module in URLOPEN_ALLOWED_MODULES:
            continue
        source = path.read_text(encoding="utf-8")
        if "urllib.request" in source and "urlopen" in source:
            violations.append(f"{module} ({path})")
    assert not violations, (
        "Outbound urllib.request.urlopen is limited to quick_capture.py (temporary YouTube "
        f"exception until #398); found: {violations}"
    )