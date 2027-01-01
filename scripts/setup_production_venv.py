"""Phase 3H-R8a: create a NEW production venv (run only in R8b, after its approval).

    BASE_PYTHON -I -B scripts/setup_production_venv.py VENV_DIR --wheel WHEEL \
        --wheel-sha256 SHA256 [--dry-run]

The development venv installs the repository editable (``.pth`` files that point into this
checkout, which may live in a synced folder). The production venv instead holds:

1. pip from requirements/ci-pip-lock.txt, hash-verified before any of its code runs (the
   steps of scripts/setup_local_venv.py, whose functions are reused unchanged);
2. requirements/prod-lock.txt (runtime dependencies only) with --require-hashes --no-deps
   --only-binary=:all:;
3. one ordinary wheel of the approved commit (``mtg_notion_manager-<v>-py3-none-any.whl``),
   whose sha256 must equal --wheel-sha256 before it is installed, offline and without
   dependencies;
4. pip check.

Every install uses --no-compile and every interpreter of the venv runs with -I -B, so the venv
contains no compiled cache and no .pth file (scripts/runtime_attestation.py fails both).
VENV_DIR must not exist, must not be in a synced folder and must not be inside the repository.
Existing environments are never modified. The script reads no .env file and no credentials.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _load(name: str) -> Any:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


setup = _load("setup_local_venv")
ra = _load("runtime_attestation")
PROD_LOCK = "requirements/prod-lock.txt"
SetupError = setup.SetupError


def check_location(target: Path) -> None:
    problems = ra.location_problems("the production venv", str(target))
    if problems:
        raise SetupError("; ".join(problems))


def read_verified_wheel(wheel: Path, expected_sha256: str) -> bytes:
    if not ra.WHEEL_NAME.match(wheel.name):
        raise SetupError(f"not a wheel of the project: {wheel.name}")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise SetupError("--wheel-sha256 must be a sha256")
    try:
        data = ra.cr.read_pinned(wheel, keep=True).data
    except ra.Rejected as exc:
        raise SetupError(str(exc)) from None
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise SetupError("the wheel's sha256 differs from --wheel-sha256")
    return data


def commands(python: Path, tmp: str, pip_wheel: Path, wheel_copy: Path) -> list[list[Any]]:
    """The commands create() runs, in order (tested)."""
    return [
        [python, "-I", "-B", pip_wheel / "pip", "install", "--no-cache-dir", "--require-hashes",
         "--no-deps", "--no-index", "--only-binary=:all:", "--no-compile", "--find-links", tmp,
         "-r", setup.PIP_LOCK],
        [python, "-I", "-B", "-m", "pip", "install", "--no-cache-dir", "--require-hashes",
         "--no-deps", "--only-binary=:all:", "--no-compile", "-r", PROD_LOCK],
        [python, "-I", "-B", "-m", "pip", "install", "--no-cache-dir", "--no-deps", "--no-index",
         "--no-compile", wheel_copy],
        [python, "-I", "-B", "-m", "pip", "--no-cache-dir", "check"],
    ]


def create(target: Path, wheel_name: str, wheel_data: bytes) -> None:
    version, digest = setup.pinned_pip()
    with tempfile.TemporaryDirectory() as tmp:
        pip_wheel = setup.download_verified_pip(version, digest, Path(tmp))
        wheel_dir = Path(tmp) / "wheel"
        wheel_dir.mkdir()
        wheel_copy = wheel_dir / wheel_name
        wheel_copy.write_bytes(wheel_data)  # the verified bytes, not the original path again
        target.parent.mkdir(parents=True, exist_ok=True)
        target.mkdir()  # fails if the path appeared in the meantime
        setup.venv.EnvBuilder(with_pip=False).create(target)
        python = target / "bin" / "python"
        for command in commands(python, tmp, pip_wheel, wheel_copy):
            setup.run(*command)


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    args = [arg for arg in argv if arg != "--dry-run"]
    if len(args) != 5 or args[1] != "--wheel" or args[3] != "--wheel-sha256":
        print(f"usage: {sys.argv[0]} VENV_DIR --wheel WHEEL --wheel-sha256 SHA256 [--dry-run]",
              file=sys.stderr)
        return 2
    target, wheel, expected = Path(args[0]).absolute(), Path(args[2]), args[4]
    try:
        setup.check_base_interpreter()
        setup.check_target(target)
        check_location(target)
        data = read_verified_wheel(wheel, expected)
        if dry_run:
            print(f"dry-run: would create {target} with {sys.executable}, "
                  f"{PROD_LOCK} and {wheel.name}")
            return 0
        create(target, wheel.name, data)
    except (SetupError, OSError) as exc:
        print(f"PRODUCTION VENV SETUP FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"created {target}; NOT TRUSTED until a manifest of it is generated and approved")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
