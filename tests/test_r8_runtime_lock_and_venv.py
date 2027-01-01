"""Phase 3H-R8a: the runtime-only lock (requirements/prod-lock.txt, scripts/derive_runtime_lock.py)
and the production venv builder (scripts/setup_production_venv.py; never run against a real
target here - every step is replaced by a recorder)."""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest

from tests.test_r8_runtime_attestation import ra

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_LOCK = REPO_ROOT / "requirements" / "ci-lock.txt"
PROD_LOCK = REPO_ROOT / "requirements" / "prod-lock.txt"
packaging = pytest.importorskip("packaging")


def _load(name: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


derive = _load("derive_runtime_lock")
production = _load("setup_production_venv")


# --- the lock ----------------------------------------------------------------------------


def test_prod_lock_is_a_verbatim_subset_of_the_ci_lock() -> None:
    ci = derive.lock_blocks(CI_LOCK.read_text(encoding="utf-8"))
    prod = derive.lock_blocks(PROD_LOCK.read_text(encoding="utf-8"))
    assert prod and set(prod) <= set(ci)
    for name, entry in prod.items():
        assert entry == ci[name], name


def test_prod_lock_parses_for_the_attestation() -> None:
    pins = ra.parse_lock(PROD_LOCK.read_text(encoding="utf-8"))
    assert pins == {name: version for name, (version, _) in
                    derive.lock_blocks(PROD_LOCK.read_text(encoding="utf-8")).items()}


def test_prod_lock_has_no_development_or_build_distributions() -> None:
    pins = set(ra.parse_lock(PROD_LOCK.read_text(encoding="utf-8")))
    for name in ("pytest", "pytest-httpx", "mypy", "ruff", "hatchling", "editables", "pip",
                 "pluggy", "iniconfig", "pathspec", "trove-classifiers", "packaging"):
        assert name not in pins, name


def test_every_direct_runtime_dependency_is_locked() -> None:
    from packaging.requirements import Requirement

    pins = set(ra.parse_lock(PROD_LOCK.read_text(encoding="utf-8")))
    for spec in derive.runtime_specs():
        assert ra.canonical(Requirement(spec).name) in pins, spec


def _installed_matches_the_lock() -> bool:
    pins = ra.parse_lock(PROD_LOCK.read_text(encoding="utf-8"))
    try:
        return all(metadata.version(name) == version for name, version in pins.items())
    except metadata.PackageNotFoundError:
        return False


needs_locked_environment = pytest.mark.skipif(
    not _installed_matches_the_lock(),
    reason="the running environment does not have the locked versions (UNVERIFIED here)")


@needs_locked_environment
def test_prod_lock_is_the_derived_closure_of_the_installed_metadata() -> None:
    sites = {Path(d.locate_file("")) for d in metadata.distributions()
             if d.metadata["Name"] and ra.canonical(d.metadata["Name"]) == "httpx"}
    assert len(sites) == 1
    text = derive.derive(CI_LOCK.read_text(encoding="utf-8"),
                         derive.installed_metadata(sites.pop()), derive.runtime_specs())
    assert text == PROD_LOCK.read_text(encoding="utf-8")


@needs_locked_environment
def test_the_closure_agrees_with_an_independent_walk() -> None:
    """Walk Requires-Dist again through importlib.metadata (another reader of the same
    metadata) with the production markers, and compare the set of names."""
    from packaging.requirements import Requirement

    seen: set[str] = set()
    pending = [(Requirement(spec), "") for spec in derive.runtime_specs()]
    while pending:
        requirement, extra = pending.pop()
        environment = {**derive.PRODUCTION_ENVIRONMENT, "extra": extra}
        if requirement.marker is not None and not requirement.marker.evaluate(environment):
            continue
        name = ra.canonical(requirement.name)
        for wanted in ("", *sorted(requirement.extras)):
            if (name, wanted) in seen:
                continue
            seen.add((name, wanted))
            pending += [(Requirement(r), wanted)
                        for r in metadata.distribution(name).requires or []]
    assert {name for name, _ in seen} == set(ra.parse_lock(PROD_LOCK.read_text(encoding="utf-8")))


def test_a_version_that_differs_from_the_ci_lock_is_refused() -> None:
    items = [{"metadata": {"name": "rich", "version": "0.0.1", "requires_dist": []}}]
    with pytest.raises(derive.DeriveError, match="differs from the ci-lock pin"):
        derive.derive(CI_LOCK.read_text(encoding="utf-8"), items, ["rich"])


def test_a_dependency_missing_from_the_ci_lock_is_refused() -> None:
    items = [{"metadata": {"name": "notlocked", "version": "1.0", "requires_dist": []}}]
    with pytest.raises(derive.DeriveError, match="not in ci-lock"):
        derive.derive(CI_LOCK.read_text(encoding="utf-8"), items, ["notlocked"])


def test_markers_are_evaluated_for_the_production_target() -> None:
    items = [{"metadata": {"name": "rich", "version": "15.0.0", "requires_dist": [
        'pygments; sys_platform == "darwin"', 'linuxonly; sys_platform == "linux"']}},
             {"metadata": {"name": "pygments", "version": "2.21.0", "requires_dist": []}}]
    text = derive.derive(CI_LOCK.read_text(encoding="utf-8"), items, ["rich"])
    assert re.findall(r"^([a-z0-9_.-]+)==", text, re.M) == ["pygments", "rich"]


@pytest.mark.parametrize("text", ["rich==1 \\\n", "rich>=1\n",
                                  "rich==1 \\\n    --hash=sha256:" + "a" * 64 + " \\\n"])
def test_lock_blocks_are_strict(text: str) -> None:
    with pytest.raises(derive.DeriveError):
        derive.lock_blocks(text)


def test_ci_lock_closure_default_is_unchanged() -> None:
    lock = _load("lock_dependencies")
    items = [{"metadata": {"name": "a", "version": "1", "requires_dist": [
        'b; sys_platform == "linux"', 'c; sys_platform == "darwin"']}},
             {"metadata": {"name": "b", "version": "1", "requires_dist": []}},
             {"metadata": {"name": "c", "version": "1", "requires_dist": []}}]
    assert [i["metadata"]["name"] for i in lock.target_closure(["a"], items)] == ["a", "b"]
    assert [i["metadata"]["name"] for i in
            lock.target_closure(["a"], items, derive.PRODUCTION_ENVIRONMENT)] == ["a", "c"]


# --- the production venv builder -----------------------------------------------------------


def _wheel(tmp_path: Path, data: bytes = b"synthetic wheel") -> tuple[Path, str]:
    wheel = tmp_path / "mtg_notion_manager-0.1.0-py3-none-any.whl"
    wheel.write_bytes(data)
    return wheel, hashlib.sha256(data).hexdigest()


def test_commands_are_hash_locked_offline_and_compile_nothing(tmp_path: Path) -> None:
    commands = production.commands(Path("/v/bin/python"), "/t", Path("/t/pip.whl"),
                                   Path("/t/wheel/w.whl"))
    assert len(commands) == 4
    pip_bootstrap, locked, wheel, check = (list(map(str, c)) for c in commands)
    for command in commands:
        assert list(map(str, command[1:3])) == ["-I", "-B"]
        assert "--no-cache-dir" in map(str, command)
        assert not any(str(a).startswith(("--upgrade", "--index", "--extra-index", "-e"))
                       for a in command)
    for flag in ("--require-hashes", "--no-deps", "--no-index", "--only-binary=:all:",
                 "--no-compile"):
        assert flag in pip_bootstrap
    for flag in ("--require-hashes", "--no-deps", "--only-binary=:all:", "--no-compile"):
        assert flag in locked
    assert locked[-2:] == ["-r", "requirements/prod-lock.txt"]
    for flag in ("--no-deps", "--no-index", "--no-compile"):
        assert flag in wheel
    assert wheel[-1] == "/t/wheel/w.whl"
    assert check[-1] == "check"


def test_create_verifies_pip_before_the_venv_and_installs_the_verified_bytes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[Any] = []
    pip_wheel = tmp_path / "pip.whl"
    monkeypatch.setattr(production.setup, "pinned_pip", lambda: ("26.0.1", "0" * 64))
    monkeypatch.setattr(production.setup, "download_verified_pip",
                        lambda v, d, directory: events.append("download") or pip_wheel)
    monkeypatch.setattr(production.setup.venv.EnvBuilder, "create",
                        lambda self, target: events.append(("venv", self.with_pip)))

    def run(*command: Any) -> str:
        events.append(("run", [str(c) for c in command]))
        if str(command[-1]).endswith(".whl"):
            events.append(("wheel-bytes", Path(command[-1]).read_bytes()))
        return ""

    monkeypatch.setattr(production.setup, "run", run)
    target = tmp_path / "prod"
    production.create(target, "mtg_notion_manager-0.1.0-py3-none-any.whl", b"verified")
    assert events[0] == "download" and events[1] == ("venv", False)
    assert [e[0] for e in events[2:]] == ["run", "run", "run", "wheel-bytes", "run"]
    assert ("wheel-bytes", b"verified") in events


def test_main_refuses_a_wheel_with_another_sha256(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(production.setup, "check_base_interpreter", lambda: None)
    monkeypatch.setattr(production, "create", lambda *a: pytest.fail("create() was called"))
    wheel, _ = _wheel(tmp_path)
    assert production.main([str(tmp_path / "prod"), "--wheel", str(wheel),
                            "--wheel-sha256", "0" * 64]) == 1
    assert "sha256" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["other-0.1.0-py3-none-any.whl",
                                  "mtg_notion_manager-0.1.0-cp314-cp314-macosx_11_0_arm64.whl",
                                  "mtg_notion_manager-0.1.0.tar.gz"])
def test_main_refuses_files_that_are_not_a_project_wheel(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(production.setup, "check_base_interpreter", lambda: None)
    monkeypatch.setattr(production, "create", lambda *a: pytest.fail("create() was called"))
    path = tmp_path / name
    path.write_bytes(b"x")
    assert production.main([str(tmp_path / "prod"), "--wheel", str(path), "--wheel-sha256",
                            hashlib.sha256(b"x").hexdigest()]) == 1


@pytest.mark.parametrize("where", ["synced", "repository", "existing"])
def test_main_refuses_unsafe_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     where: str) -> None:
    monkeypatch.setattr(production.setup, "check_base_interpreter", lambda: None)
    monkeypatch.setattr(production, "create", lambda *a: pytest.fail("create() was called"))
    wheel, digest = _wheel(tmp_path)
    if where == "synced":
        target = tmp_path / "Library/CloudStorage/GoogleDrive-x/prod"
    elif where == "repository":
        target = REPO_ROOT / ".venv-production-r8a-test-never-created"
    else:
        target = tmp_path / "prod"
        target.mkdir()
    assert production.main([str(target), "--wheel", str(wheel), "--wheel-sha256", digest]) == 1
    if where == "repository":
        assert not target.exists()


def test_dry_run_creates_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(production.setup, "check_base_interpreter", lambda: None)
    monkeypatch.setattr(production, "create", lambda *a: pytest.fail("create() was called"))
    wheel, digest = _wheel(tmp_path)
    target = tmp_path / "prod"
    assert production.main([str(target), "--wheel", str(wheel), "--wheel-sha256", digest,
                            "--dry-run"]) == 0
    assert not target.exists()


def test_usage_errors(tmp_path: Path) -> None:
    assert production.main([]) == 2
    assert production.main([str(tmp_path), "--wheel", "w"]) == 2
