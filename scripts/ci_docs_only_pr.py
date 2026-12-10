#!/usr/bin/env python3
"""Classify pull-request file lists as documentation-only (Windows EXE CI skip).

Used by `.github/workflows/windows-exe.yml` step `classify` on pull_request events.
Tests: `tests/test_ci_docs_only_policy.py`.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def normalize_repo_path(path: str) -> str:
    p = path.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    return p


def is_docs_only_path(path: str) -> bool:
    """Return True when a single changed path is documentation-only."""
    p = normalize_repo_path(path)
    if not p:
        return False
    if p == ".cursor" or p.startswith(".cursor/"):
        return False
    if p.startswith("docs/"):
        return p.endswith(".md")
    if p.startswith("tutorials/"):
        return p.endswith(".md")
    return p.endswith(".md")


def all_paths_docs_only(paths: list[str]) -> bool:
    if not paths:
        return False
    return all(is_docs_only_path(p) for p in paths)


def git_changed_files(base: str, head: str, repo: Path) -> list[str]:
    result = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "--no-renames",
            f"{base}...{head}",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        raise RuntimeError(
            f"git diff --name-only --no-renames {base}...{head} failed ({result.returncode}): {stderr}"
        )
    return [line for line in result.stdout.splitlines() if line.strip()]


def write_github_output(name: str, value: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if out_path:
        with Path(out_path).open("a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    else:
        print(f"{name}={value}")


def classify_pr(base: str, head: str, repo: Path) -> bool:
    files = git_changed_files(base, head, repo)
    return all_paths_docs_only(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="PR base SHA")
    parser.add_argument("--head", required=True, help="PR head SHA")
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root",
    )
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="Write docs_only=true|false to GITHUB_OUTPUT",
    )
    args = parser.parse_args(argv)

    try:
        docs_only = classify_pr(args.base, args.head, args.repo)
    except Exception as exc:
        print(f"ci_docs_only_pr: {exc}", file=sys.stderr)
        return 1

    value = "true" if docs_only else "false"
    if args.github_output:
        write_github_output("docs_only", value)
    else:
        print(value)

    return 0


if __name__ == "__main__":
    sys.exit(main())