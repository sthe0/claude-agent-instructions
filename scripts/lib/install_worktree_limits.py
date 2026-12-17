"""Package a local pytest11 entry point for this Git repository and its linked worktrees.

Run with the destination venv's Python. Pass --wheel-dir to build without installing.
Remove with that interpreter's `-m pip uninstall core-worktree-limits`.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def build(directory: Path, destination: Path) -> None:
    source = Path(__file__).resolve().parent
    common = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True).strip()
    package = directory / "core_worktree_limits"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "_scope.py").write_text(f"COMMON = {str(Path(common).resolve())!r}\n")
    for file in ("test_slots.py", "pytest_worktree_limits.py"):
        shutil.copyfile(source / file, package / file)
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(package.glob("*.py")))).hexdigest()[:12]
    (directory / "pyproject.toml").write_text(f'''[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "core-worktree-limits"
version = "1.0+{digest}"

[project.entry-points.pytest11]
core_worktree_limits = "core_worktree_limits.pytest_worktree_limits"

[tool.setuptools]
packages = ["core_worktree_limits"]
''')
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
    subprocess.run([*pip, "wheel", "--no-build-isolation", "--no-index", "--no-deps", "--wheel-dir",
                    str(destination), str(directory)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", type=Path)
    args = parser.parse_args()
    if not args.wheel_dir and sys.prefix == sys.base_prefix:
        parser.error("install from a virtual environment")
    with tempfile.TemporaryDirectory(prefix="core-worker-limit-") as tmp:
        dest = args.wheel_dir or Path(tmp) / "wheels"
        dest.mkdir(exist_ok=True)
        build(Path(tmp), dest)
        if not args.wheel_dir:
            wheel, = dest.glob("*.whl")
            subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", "install",
                            "--no-deps", "--no-index", str(wheel)], check=True)


if __name__ == "__main__":
    main()
