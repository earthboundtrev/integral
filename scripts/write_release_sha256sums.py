"""Write a SHA256SUMS manifest for release binaries (GNU coreutils-style lines)."""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def write_sha256sums(asset_path: Path, output_path: Path | None = None) -> Path:
    asset_path = asset_path.resolve()
    if not asset_path.is_file():
        raise FileNotFoundError(asset_path)
    destination = output_path or (asset_path.parent / "SHA256SUMS")
    line = f"{sha256_file(asset_path)}  {asset_path.name}\n"
    destination.write_text(line, encoding="ascii", newline="\n")
    return destination


def parse_app_version(paths_py: Path) -> str:
    text = paths_py.read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
    if not match:
        raise ValueError(f"Could not parse APP_VERSION from {paths_py}")
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "asset",
        nargs="?",
        type=Path,
        help="Release file to hash (default: dist/Integral-v{APP_VERSION}.exe)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="SHA256SUMS output path (default: beside the asset)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root (for default asset path)",
    )
    args = parser.parse_args(argv)

    if args.asset is None:
        version = parse_app_version(args.repo_root / "paths.py")
        asset = args.repo_root / "dist" / f"Integral-v{version}.exe"
    else:
        asset = args.asset

    try:
        out = write_sha256sums(asset, args.output)
    except (FileNotFoundError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())