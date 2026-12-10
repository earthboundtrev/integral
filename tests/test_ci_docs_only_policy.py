"""Regression: docs-only PR CI policy is documented and wired in workflows."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WINDOWS_EXE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-exe.yml"
DOCS_ONLY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-exe-docs-only.yml"
CI_SCRIPT = REPO_ROOT / "scripts" / "ci_docs_only_pr.py"

DOCS_ONLY_POLICY_PHRASES = (
    "docs-only PRs skip full tests",
    "main runs the full suite after merge",
    "when unsure, run the tests",
)

IS_DOCS_ONLY_CASES = [
    ("README.md", True),
    ("docs/specs/phase-1/005-storage.md", True),
    ("docs/DATA_MODEL.json", False),
    (".cursor/agents/foo.md", False),
    (".cursor/skills/review/SKILL.md", False),
    (".cursor/rules/core.mdc", False),
    ("personal_dev_tracker.py", False),
    ("tutorials/getting-started.md", True),
    ("tutorials/assets/icon.png", False),
]


def _load_ci_module():
    spec = importlib.util.spec_from_file_location("ci_docs_only_pr", CI_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_docs_only_pr"] = module
    spec.loader.exec_module(module)
    return module


ci = _load_ci_module()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_docs_only_policy_documented_in_build_release_rules() -> None:
    rules_lower = _read(REPO_ROOT / ".cursor" / "rules" / "build-release.mdc").lower()
    for phrase in DOCS_ONLY_POLICY_PHRASES:
        assert phrase.lower() in rules_lower


def test_docs_only_policy_documented_in_readme() -> None:
    readme_lower = _read(REPO_ROOT / "README.md").lower()
    for phrase in DOCS_ONLY_POLICY_PHRASES:
        assert phrase.lower() in readme_lower


def test_windows_exe_pull_request_paths_filter() -> None:
    workflow = _read(WINDOWS_EXE_WORKFLOW)
    assert "pull_request:" in workflow
    assert "paths:" in workflow
    pr_block = workflow.split("pull_request:", 1)[1].split("\n  push:", 1)[0]
    assert "paths-ignore:" not in pr_block
    for entry in ci.WORKFLOW_PATHS_POSITIVE:
        assert f'"{entry}"' in pr_block
    for entry in ci.WORKFLOW_PATHS_NEGATIVE:
        assert f'"!{entry}"' in pr_block
    for forbidden in ci.FORBIDDEN_FOLDER_WIDE_GLOBS:
        bare = f"- \"{forbidden}\""
        assert bare not in pr_block


def test_stub_workflow_classifies_all_prs_without_paths_filter() -> None:
    workflow = _read(DOCS_ONLY_WORKFLOW)
    assert "ci_docs_only_pr.py" in workflow
    assert "classify:" in workflow
    assert "needs: classify" in workflow
    assert "docs_only == 'true'" in workflow
    pr_block = workflow.split("pull_request:", 1)[1].split("\n\n", 1)[0]
    assert "paths:" not in pr_block
    assert "paths-ignore:" not in pr_block


@pytest.mark.parametrize("path,expected", IS_DOCS_ONLY_CASES, ids=[c[0] for c in IS_DOCS_ONLY_CASES])
def test_is_docs_only_path(path: str, expected: bool) -> None:
    assert ci.is_docs_only_path(path) is expected


def test_all_paths_docs_only_mixed_pr() -> None:
    assert ci.all_paths_docs_only(["README.md", "foo.py"]) is False
    assert ci.all_paths_docs_only(["README.md", "docs/x.md"]) is True
    assert ci.all_paths_docs_only([]) is False