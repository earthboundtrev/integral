"""Regression tests for #139 — release assets stay out of git; SHA256SUMS format."""

from __future__ import annotations

from pathlib import Path

import importlib.util
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "write_release_sha256sums",
    REPO_ROOT / "scripts" / "write_release_sha256sums.py",
)
assert _SPEC and _SPEC.loader
_mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _mod
_SPEC.loader.exec_module(_mod)
sha256_file = _mod.sha256_file
write_sha256sums = _mod.write_sha256sums


def test_gitignore_ignores_release_zip_and_exe() -> None:
    for name in ("Integral-v9.9.9-windows.zip", "Integral-v9.9.9.exe", "dist/foo.exe"):
        proc = subprocess.run(
            ["git", "check-ignore", "-v", name],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout


def test_no_tracked_root_release_zip() -> None:
    proc = subprocess.run(
        ["git", "ls-files", "Integral-v*-windows.zip"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == ""


def test_write_sha256sums_matches_file_digest(tmp_path: Path) -> None:
    sample = tmp_path / "Integral-v0.0.0-test.exe"
    payload = b"integral-release-test-payload"
    sample.write_bytes(payload)
    manifest = write_sha256sums(sample)
    text = manifest.read_text(encoding="ascii")
    expected = sha256_file(sample)
    assert text == f"{expected}  {sample.name}\n"


def test_write_sha256sums_script_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asset = tmp_path / "Integral-v1.2.3.exe"
    asset.write_bytes(b"cli-test")
    out = tmp_path / "SHA256SUMS"
    monkeypatch.chdir(tmp_path)
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "write_release_sha256sums.py"),
            str(asset),
            "-o",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Wrote" in proc.stdout
    line = out.read_text(encoding="ascii").strip()
    digest, _, name = line.partition("  ")
    assert name == asset.name
    assert digest == sha256_file(asset)