"""Regression: docs-only PR CI policy is documented and wired in workflows."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WINDOWS_EXE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-exe.yml"
STUB_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "windows-exe-docs-only.yml"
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

HEAVY_STEP_NAMES = (
    "Install dependencies",
    "Configure Tcl/Tk for GitHub Actions",
    "Run pytest",
    "Build onefile exe (CI test data folder)",
    "Smoke test exe (test-data folder)",
    "Bundle artifact files (BUILD.txt, Run-Test.cmd)",
    "Upload PR build bundle",
)


def _load_ci_module():
    spec = importlib.util.spec_from_file_location("ci_docs_only_pr", CI_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["ci_docs_only_pr_policy"] = module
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


def test_no_stub_workflow_file() -> None:
    assert not STUB_WORKFLOW.exists()


def test_windows_exe_pull_request_has_no_path_filter() -> None:
    workflow = _read(WINDOWS_EXE_WORKFLOW)
    pr_block = workflow.split("pull_request:", 1)[1].split("\n  push:", 1)[0]
    assert "paths:" not in pr_block
    assert "paths-ignore:" not in pr_block


def test_windows_exe_classify_step_and_no_job_level_skip() -> None:
    workflow = _read(WINDOWS_EXE_WORKFLOW)
    assert "ci_docs_only_pr.py" in workflow
    assert "id: classify" in workflow
    build_job = workflow.split("jobs:", 1)[1].split("  release:", 1)[0]
    assert "if:" not in build_job.split("runs-on:", 1)[0]


def test_windows_exe_heavy_steps_gated_on_classify() -> None:
    workflow = _read(WINDOWS_EXE_WORKFLOW)
    gate = "steps.classify.outputs.docs_only != 'true'"
    for step_name in HEAVY_STEP_NAMES:
        section = workflow.split(f"- name: {step_name}", 1)[1].split("\n      - name:", 1)[0]
        assert gate in section, step_name


def test_git_diff_uses_no_renames() -> None:
    source = _read(CI_SCRIPT)
    assert '"--no-renames"' in source or "'--no-renames'" in source


def test_classifier_fails_closed_on_git_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_diff(*_args, **_kwargs):
        return subprocess.CompletedProcess(args=[], returncode=128, stdout="", stderr="fatal: bad")

    monkeypatch.setattr(ci.subprocess, "run", fail_diff)
    assert ci.main(["--base", "abc", "--head", "def", "--repo", str(tmp_path)]) == 1


@pytest.mark.parametrize("path,expected", IS_DOCS_ONLY_CASES, ids=[c[0] for c in IS_DOCS_ONLY_CASES])
def test_is_docs_only_path(path: str, expected: bool) -> None:
    assert ci.is_docs_only_path(path) is expected


def test_all_paths_docs_only_mixed_pr() -> None:
    assert ci.all_paths_docs_only(["README.md", "foo.py"]) is False
    assert ci.all_paths_docs_only(["README.md", "docs/x.md"]) is True
    assert ci.all_paths_docs_only([]) is False


def test_rename_to_docs_not_treated_as_docs_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "ci"], cwd=repo, check=True)
    (repo / "module.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "module.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "docs").mkdir()
    subprocess.run(["git", "mv", "module.py", "docs/readme.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "rename"], cwd=repo, check=True, capture_output=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    assert ci.classify_pr(base, head, repo) is False