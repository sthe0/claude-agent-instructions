"""Package a local pytest11 entry point for this Git repository and its linked worktrees.

Run with the destination venv's Python. Pass --wheel-dir to build without installing.
Optionally register one directory of legacy Python controllers with --controller-dir.
Remove with that interpreter's `-m pip uninstall core-worktree-limits`.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def controller_hook(directory: Path) -> str:
    """Keep the startup check cheap. Only the matching script imports the bridge."""
    root = directory.resolve(strict=True)
    st = root.stat()
    if not root.is_dir() or st.st_uid != os.getuid():
        raise ValueError("the controller directory must belong to this user")
    parents = tuple(sorted({str(root), os.path.abspath(directory)}))
    return (
        "import os,sys; sys.argv and sys.argv[0].endswith('.py') and "
        f"os.path.dirname(os.path.abspath(sys.argv[0])) in {parents!a} and "
        "__import__('core_worktree_limits.legacy_controller', fromlist=['enable'])"
        f".enable({str(root)!a}, {(st.st_dev, st.st_ino)!r})\n"
    )


def build(directory: Path, destination: Path, controller_dir: Path | None = None) -> None:
    source = Path(__file__).resolve().parent
    common = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True).strip()
    package = directory / "core_worktree_limits"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "_scope.py").write_text(f"COMMON = {str(Path(common).resolve())!r}\n")
    for file in ("test_slots.py", "pytest_worktree_limits.py"):
        shutil.copyfile(source / file, package / file)
    contents = b"".join(p.read_bytes() for p in sorted(package.glob("*.py")))
    if controller_dir is not None:
        hook = controller_hook(controller_dir)
        shutil.copyfile(source / "legacy_controller.py", package / "legacy_controller.py")
        (directory / "core_worktree_limits.pth").write_text(hook, encoding="ascii")
        # Install the marker in purelib as part of the wheel. pip then tracks
        # it in RECORD and removes it on uninstall or a plugin-only upgrade.
        (directory / "setup.py").write_text("""from setuptools import setup
from setuptools.command.build_py import build_py

class Build(build_py):
    def run(self):
        super().run()
        self.copy_file("core_worktree_limits.pth", self.build_lib)

setup(cmdclass={"build_py": Build})
""")
        contents += (package / "legacy_controller.py").read_bytes() + hook.encode("ascii")
    digest = hashlib.sha256(contents).hexdigest()[:12]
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
    parser.add_argument("--controller-dir", type=Path, help="opt in scripts directly in this directory")
    args = parser.parse_args()
    if not args.wheel_dir and sys.prefix == sys.base_prefix:
        parser.error("install from a virtual environment")
    with tempfile.TemporaryDirectory(prefix="core-worker-limit-") as tmp:
        dest = args.wheel_dir or Path(tmp) / "wheels"
        dest.mkdir(exist_ok=True)
        build(Path(tmp), dest, args.controller_dir)
        if not args.wheel_dir:
            wheel, = dest.glob("*.whl")
            subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", "install",
                            "--no-deps", "--no-index", str(wheel)], check=True)


if __name__ == "__main__":
    main()
