"""Phase 3H-R8a: scripts/startup_observation.py with a fake process runner, plus integration
checks of the sandbox profile and of the probe code with the interpreter running the tests
(never a production interpreter: none exists in R8a)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_r8_runtime_attestation import SECRET, World, cr, ra

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "startup_observation.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("startup_observation", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


so = _load()
assert so.ra is ra


@pytest.fixture(autouse=True)
def _synthetic_account(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real = Path(os.path.realpath(tmp_path))
    monkeypatch.setattr(ra, "VERIFIER_DIR", real / "verifier")
    monkeypatch.setattr(ra, "account_home", lambda: real)
    monkeypatch.setattr(ra, "SOURCE_ROOT", real / "clean-clone")


class Setup:
    def __init__(self, tmp: Path) -> None:
        self.world = World(tmp).build()
        manifest = self.world.generate()
        self.manifest = manifest
        self.bootstrap = cr.BootstrapResult("PASS", [], manifest)
        self.python = str(self.world.venv / "bin/python3.14")
        self.home = self.world.tmp / "home"
        self.canary = self.world.write(self.home / "private.txt", b"canary\n")
        self.work = self.world.tmp / "work"
        self.work.mkdir()

    def observation(self, app: bool, **changes: Any) -> dict[str, Any]:
        runtime, site = self.world.runtime, self.world.site
        data: dict[str, Any] = {
            "sys_path": ra.expected_sys_path(self.manifest), "flags": dict(so.EXPECTED_FLAGS),
            "executable": self.python, "prefix": str(self.world.venv),
            "exec_prefix": str(self.world.venv), "base_prefix": str(runtime),
            "base_exec_prefix": str(runtime),
            "version": "3.14.10", "events": [],
            "startup_modules": {"sys": "built-in", "_frozen_importlib": "frozen",
                                "os": f"{runtime}/lib/python3.14/os.py",
                                "encodings": f"{runtime}/lib/python3.14/encodings/__init__.py",
                                "_ssl": f"{runtime}/lib/python3.14/lib-dynload/"
                                        "_ssl.cpython-314-darwin.so", "__main__": None}}
        if app:
            data["app_modules"] = {**data["startup_modules"],
                                   "mtg_notion_manager.cli": f"{site}/mtg_notion_manager/cli.py",
                                   "httpx": f"{site}/httpx/__init__.py"}
        data.update(changes)
        return data

    def runner(self, probe: dict[str, str] | None = None, startup: Any = None,
               app: Any = None, exit_code: int = 0, side_effect: Any = None) -> Any:
        calls: list[dict[str, Any]] = []

        def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
            calls.append({"argv": argv, **kwargs})
            index = len(calls)
            if index == 1:
                out = json.dumps(probe or so.ISOLATION_EXPECTED)
                return subprocess.CompletedProcess(argv, 0, out, "")
            if side_effect is not None:
                side_effect(index)
            payload = startup if index == 2 else app
            if payload is None:
                payload = self.observation(index == 3)
            text = payload if isinstance(payload, str) else \
                so.MARKER + json.dumps(payload, sort_keys=True) + "\n"
            return subprocess.CompletedProcess(argv, exit_code, text, "")

        run.calls = calls  # type: ignore[attr-defined]
        return run

    def observe(self, run: Any, **kwargs: Any) -> list[Any]:
        options = {"sandbox_tool": "/bin/sh", "platform": "darwin", **kwargs}
        return so.observe_startup(self.bootstrap, self.python, self.home, self.canary, self.work,
                                  run=run, **options)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def statuses(checks: list[Any]) -> dict[str, str]:
    return {c.name: c.status for c in checks}


def test_matching_observation_passes(setup: Setup) -> None:
    run = setup.runner()
    checks = setup.observe(run)
    assert statuses(checks) == {"isolation": "PASS", "startup_observation": "PASS",
                                "application_observation": "PASS", "toctou": "PASS"}, checks
    first, second, third = run.calls
    for call in run.calls:
        assert call["argv"][:2] == ["/bin/sh", "-p"]
        assert call["env"] == so.observation_environment(setup.work)
        assert call["cwd"] == str(setup.work)
    assert second["argv"][3:6] == [setup.python, "-I", "-B"]
    assert third["argv"][-1] == "--import-app"
    assert "-S" in first["argv"]


def test_no_interpreter_start_without_a_bootstrap_pass(setup: Setup) -> None:
    run = setup.runner()
    for result in (cr.BootstrapResult("UNVERIFIED", [], setup.manifest),
                   cr.BootstrapResult("FAIL", [], setup.manifest),
                   cr.BootstrapResult("PASS", [], {**setup.manifest, "schema": "x/2"})):
        checks = so.observe_startup(result, setup.python, setup.home, setup.canary, setup.work,
                                    run=run, sandbox_tool="/bin/sh", platform="darwin")
        assert statuses(checks) == {"startup_observation": "BLOCKED"}
    assert run.calls == []


@pytest.mark.parametrize("options", [{"platform": "linux"},
                                     {"sandbox_tool": "/nonexistent/sandbox-exec"}])
def test_no_start_without_the_sandbox(setup: Setup, options: dict[str, str]) -> None:
    run = setup.runner()
    assert statuses(setup.observe(run, **options)) == {"isolation": "BLOCKED"}
    assert run.calls == []


@pytest.mark.parametrize("probe", [
    {"network": "allowed", "write": "denied", "read_home": "denied"},
    {"network": "denied", "write": "allowed", "read_home": "denied"},
    {"network": "denied", "write": "denied", "read_home": "allowed"},
    {"network": "error 51", "write": "denied", "read_home": "denied"},
])
def test_insufficient_isolation_blocks_the_observation(setup: Setup, probe: dict[str, str]) -> None:
    run = setup.runner(probe=probe)
    assert statuses(setup.observe(run)) == {"isolation": "BLOCKED"}
    assert len(run.calls) == 1


@pytest.mark.parametrize("depth", [101, 20000, 40000, 100000, 330000])
def test_deeply_nested_probe_output_fails_without_a_crash(setup: Setup, depth: int) -> None:
    # Python 3.14 parses deeper JSON than it can print: between the two limits, which follow
    # the stack size, the value used to raise RecursionError in the message (ninth audit, d-1).
    deep = "[" * depth + "]" * depth
    fields = json.dumps(setup.observation(False, version="DEEP")).replace('"DEEP"', deep)
    for text in (deep, fields):
        checks = setup.observe(setup.runner(startup=so.MARKER + text + "\n"))
        assert statuses(checks)["startup_observation"] == "FAIL"
        assert checks[-1].detail == "malformed probe output: JSON nested deeper than 100 levels"

    def deep_probe(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 0, deep, "")

    assert statuses(setup.observe(deep_probe)) == {"isolation": "BLOCKED"}


@pytest.mark.parametrize("modules", [{"evil": "/x\ud800"}, {"evil\ud800": None}])
def test_lone_surrogates_in_the_observation_fail(setup: Setup, modules: dict[str, Any]) -> None:
    # Sixth audit, m-2: they used to raise in realpath or when the checks are printed.
    text = so.MARKER + json.dumps(setup.observation(False, startup_modules=modules)) + "\n"
    checks = setup.observe(setup.runner(startup=text))
    assert statuses(checks)["startup_observation"] == "FAIL"
    json.dumps([c.as_dict() for c in checks], ensure_ascii=False).encode("utf-8")


def test_undecodable_output_fails_without_a_crash(setup: Setup) -> None:
    # Sixth audit, m-3: with text=True subprocess.run itself raises UnicodeDecodeError.
    good = setup.runner()

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        if so.OBSERVE in argv:
            return subprocess.run([sys.executable, "-I", "-c",
                                   "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')"], **kwargs)
        return good(argv, **kwargs)

    assert statuses(setup.observe(run))["startup_observation"] == "FAIL"


def test_a_write_that_got_through_blocks(setup: Setup) -> None:
    def leaky(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        (setup.work / "must-not-exist").write_text("x")
        return subprocess.CompletedProcess(argv, 0, json.dumps(so.ISOLATION_EXPECTED), "")

    assert statuses(setup.observe(leaky)) == {"isolation": "BLOCKED"}


def test_wrong_interpreter_is_not_started(setup: Setup) -> None:
    run = setup.runner()
    checks = so.observe_startup(setup.bootstrap, "/usr/bin/python3", setup.home, setup.canary,
                                setup.work, run=run, sandbox_tool="/bin/sh", platform="darwin")
    assert statuses(checks) == {"startup_observation": "FAIL"} and run.calls == []


@pytest.mark.parametrize("problem", ["not_empty", "canary_in_root", "canary_outside_home",
                                     "work_synced"])
def test_unsafe_observation_setups_block(setup: Setup, problem: str) -> None:
    if problem == "not_empty":
        (setup.work / "x").write_text("x")
    elif problem == "canary_in_root":
        setup.canary = setup.world.write(setup.world.venv / "canary.txt", b"x")
        setup.home = setup.world.tmp
    elif problem == "canary_outside_home":
        setup.canary = setup.world.write(setup.world.tmp / "elsewhere.txt", b"x")
    else:
        setup.work = setup.world.tmp / "Library/CloudStorage/Drive/work"
        setup.work.mkdir(parents=True)
    run = setup.runner()
    assert statuses(setup.observe(run)) == {"isolation": "BLOCKED"} and run.calls == []


def _path_with(setup: Setup, extra: str) -> list[str]:
    return [*ra.expected_sys_path(setup.manifest), extra]


@pytest.mark.parametrize("change", [
    "sys_path_extra", "sys_path_reordered", "sys_path_missing", "flags", "prefix", "exec_prefix",
    "executable",
    "version", "startup_hook", "synced_import", "repo_import", "outside_import",
    "unlisted_import", "site_import_at_startup", "network_event", "nul_origin",
    "relative_origin",
])
def test_startup_mismatches_fail(setup: Setup, change: str) -> None:
    runtime = setup.world.runtime
    base = setup.observation(False)
    modules = dict(base["startup_modules"])
    changes: dict[str, Any] = {}
    if change == "sys_path_extra":
        changes["sys_path"] = _path_with(setup, "/Users/u/Library/CloudStorage/G/src")
    elif change == "sys_path_reordered":
        changes["sys_path"] = list(reversed(base["sys_path"]))
    elif change == "sys_path_missing":
        changes["sys_path"] = base["sys_path"][1:]
    elif change == "flags":
        changes["flags"] = {**base["flags"], "isolated": 0}
    elif change == "prefix":
        changes["base_prefix"] = "/opt/python"
    elif change == "exec_prefix":
        changes["base_exec_prefix"] = "/opt/python"
    elif change == "executable":
        changes["executable"] = "/usr/bin/python3"
    elif change == "version":
        changes["version"] = "3.14.11"
    elif change == "startup_hook":
        modules["sitecustomize"] = f"{runtime}/lib/python3.14/os.py"
    elif change == "synced_import":
        modules["evil"] = "/Users/u/Library/CloudStorage/GoogleDrive-x/evil.py"
    elif change == "repo_import":
        modules["evil"] = str(REPO_ROOT / "src/mtg_notion_manager/cli.py")
    elif change == "outside_import":
        modules["evil"] = "/opt/evil.py"
    elif change == "unlisted_import":
        modules["evil"] = f"{runtime}/lib/python3.14/unlisted.py"
    elif change == "site_import_at_startup":
        modules["httpx"] = f"{setup.world.site}/httpx/__init__.py"
    elif change == "network_event":
        changes["events"] = ["socket.connect"]
    elif change == "nul_origin":  # R8a verification closure: realpath used to raise
        modules["evil"] = f"{runtime}/lib/python3.14/os.py\0"
    elif change == "relative_origin":  # resolved against the verifier's cwd otherwise
        modules["evil"] = "lib/python3.14/os.py"
    if change in ("startup_hook", "synced_import", "repo_import", "outside_import",
                  "unlisted_import", "site_import_at_startup", "nul_origin",
                  "relative_origin"):
        changes["startup_modules"] = modules
    run = setup.runner(startup=setup.observation(False, **changes))
    checks = setup.observe(run)
    assert statuses(checks)["startup_observation"] == "FAIL", checks
    if change in ("synced_import", "repo_import"):
        failed = [c for c in checks if c.name == "startup_observation"][0]
        assert "synced folder or the repository" in failed.detail
    if change in ("nul_origin", "relative_origin"):
        failed = [c for c in checks if c.name == "startup_observation"][0]
        assert "not an absolute path" in failed.detail
    assert "application_observation" not in statuses(checks)


@pytest.mark.parametrize("change", ["synced", "network", "not_imported", "native_unlisted",
                                    "project_from_stdlib", "project_without_file",
                                    "project_frozen"])
def test_application_mismatches_fail(setup: Setup, change: str) -> None:
    base = setup.observation(True)
    modules = dict(base["app_modules"])
    changes: dict[str, Any] = {}
    if change == "synced":
        modules["mtg_notion_manager.cli"] = \
            "/Users/u/Library/CloudStorage/GoogleDrive-x/src/mtg_notion_manager/cli.py"
    elif change == "network":
        changes["events"] = ["socket.getaddrinfo"]
    elif change == "not_imported":
        del modules["mtg_notion_manager.cli"]
    elif change == "native_unlisted":
        modules["lxml.etree"] = f"{setup.world.site}/lxml/etree.cpython-314-darwin.so"
    elif change == "project_without_file":  # second audit, minor 2
        modules["mtg_notion_manager.config"] = None
    elif change == "project_frozen":
        modules["mtg_notion_manager.cli"] = "frozen"
    else:  # F4: a listed file of the runtime posing as the project
        modules["mtg_notion_manager.config"] = \
            f"{setup.world.runtime}/lib/python3.14/encodings/__init__.py"
    if change != "network":
        changes["app_modules"] = modules
    run = setup.runner(app=setup.observation(True, **changes))
    assert statuses(setup.observe(run))["application_observation"] == "FAIL"


@pytest.mark.parametrize("text", [
    "", "not an observation\n", so.MARKER + "{not json\n",
    so.MARKER + json.dumps({"sys_path": []}) + "\n",
    "noise\n" + so.MARKER + json.dumps({}) + "\n",
    "events_not_strings", "events_mixed",
])
def test_malformed_probe_output_fails(setup: Setup, text: str) -> None:
    # Fourth audit, minor 2: non-string events used to raise TypeError (a crash, not FAIL).
    if text in ("events_not_strings", "events_mixed"):
        events = [{}] if text == "events_not_strings" else [1, "a"]
        text = so.MARKER + json.dumps(setup.observation(False, events=events)) + "\n"
    run = setup.runner(startup=text)
    assert statuses(setup.observe(run))["startup_observation"] == "FAIL"


def test_extra_output_line_fails(setup: Setup) -> None:
    good = so.MARKER + json.dumps(setup.observation(False), sort_keys=True)
    run = setup.runner(startup=good + "\nextra\n")
    assert statuses(setup.observe(run))["startup_observation"] == "FAIL"


def test_non_zero_exit_fails(setup: Setup) -> None:
    run = setup.runner(exit_code=1)
    assert statuses(setup.observe(run))["startup_observation"] == "FAIL"


def test_change_during_the_observation_fails(setup: Setup) -> None:
    def tamper(index: int) -> None:
        if index == 3:
            (setup.world.site / "httpx/__init__.py").write_bytes(b"swapped\n")

    checks = setup.observe(setup.runner(side_effect=tamper))
    assert statuses(checks)["toctou"] == "FAIL"


def test_sandbox_profile_denies_network_writes_and_home_reads(tmp_path: Path) -> None:
    profile = so.sandbox_profile(tmp_path / "home", tmp_path / "rt", tmp_path / "venv",
                                 tmp_path / "work")
    real = os.path.realpath(tmp_path)
    assert "(deny network*)" in profile and "(deny file-write*)" in profile
    assert f'(deny file-read-data (subpath "{real}/home"))' in profile
    assert f'(subpath "{real}/rt")' in profile and f'(subpath "{real}/work")' in profile
    with pytest.raises(cr.Rejected):
        so.sandbox_profile(tmp_path / 'ho"me', tmp_path, tmp_path, tmp_path)


def test_observation_environment_inherits_nothing(setup: Setup,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTION_API_KEY", SECRET)
    monkeypatch.setenv("PYTHONPATH", "/tmp")
    env = so.observation_environment(setup.work)
    assert env == {"HOME": str(setup.work), "PATH": "/usr/bin:/bin", "LC_ALL": "C",
                   "PYTHON_DOTENV_DISABLED": "1"}
    checks = setup.observe(setup.runner())
    assert SECRET not in json.dumps([c.as_dict() for c in checks])


def test_module_starts_processes_only_through_the_runner() -> None:
    import ast

    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"system", "popen", "Popen", "call", "check_call",
                                     "check_output", "fork", "posix_spawn"} and \
                not node.attr.startswith(("execl", "execv", "spawn")), node.attr
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.count("subprocess.run") == 1  # the default of the runner parameter


# --- integration with the real sandbox and the test interpreter ----------------------------


needs_sandbox = pytest.mark.skipif(sys.platform != "darwin" or not os.access(so.SANDBOX_TOOL,
                                                                            os.X_OK),
                                   reason="sandbox-exec is macOS only (UNVERIFIED elsewhere)")


def _sandboxed(tmp_path: Path, argv: list[str]) -> subprocess.CompletedProcess:
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    (home / "private.txt").write_text("canary")
    profile = so.sandbox_profile(home, Path(sys.base_prefix), Path(sys.prefix), work)
    result = subprocess.run([so.SANDBOX_TOOL, "-p", profile, sys.executable, *argv],
                            env=so.observation_environment(work), cwd=str(work),
                            capture_output=True, text=True, timeout=60, check=False)
    if "sandbox_apply" in result.stderr:
        pytest.skip(f"sandbox-exec cannot apply a profile here: {result.stderr.strip()[:200]}")
    return result


@needs_sandbox
def test_real_sandbox_denies_network_writes_and_home_reads(tmp_path: Path) -> None:
    result = _sandboxed(tmp_path, ["-I", "-B", "-S", "-c", so.ISOLATION_PROBE,
                                   str(tmp_path / "work" / "must-not-exist"),
                                   str(tmp_path / "home" / "private.txt")])
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == so.ISOLATION_EXPECTED
    assert not (tmp_path / "work" / "must-not-exist").exists()


@pytest.mark.skipif(sys.version_info < (3, 11), reason="sys.flags.safe_path is 3.11+; the "
                                                       "production runtime is 3.14")
def test_probe_code_runs_and_parses_with_a_real_interpreter(tmp_path: Path) -> None:
    result = subprocess.run([sys.executable, "-I", "-B", "-c", so.OBSERVE],
                            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
                            cwd=str(tmp_path), capture_output=True, text=True, timeout=60,
                            check=False)
    assert result.returncode == 0, result.stderr
    data = so.parse_observation(result.stdout, app=False)
    assert data["flags"] == so.EXPECTED_FLAGS
    assert data["executable"] == sys.executable
    assert not any(cr.fold(n) in cr.STARTUP_HOOKS for n in data["startup_modules"])


@needs_sandbox
@pytest.mark.skipif(sys.version_info < (3, 11), reason="the production runtime is 3.14")
def test_probe_code_runs_inside_the_real_sandbox(tmp_path: Path) -> None:
    result = _sandboxed(tmp_path, ["-I", "-B", "-c", so.OBSERVE])
    assert result.returncode == 0, result.stderr
    assert so.parse_observation(result.stdout, app=False)["flags"] == so.EXPECTED_FLAGS


def test_a_verifier_changed_during_the_observation_fails(setup: Setup,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    def swap(index: int) -> None:
        if index == 3:
            monkeypatch.setattr(ra, "verifier_hashes", lambda: {
                "cutover_readiness_sha256": "0" * 64, "runtime_attestation_sha256": "0" * 64})

    checks = setup.observe(setup.runner(side_effect=swap))
    assert statuses(checks)["toctou"] == "FAIL"


def test_main_uses_the_account_home_not_the_environment(setup: Setup,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    # F5: $HOME is the caller's; the sandbox must deny the account's real home.
    seen: list[Path] = []
    monkeypatch.setattr(ra, "verify", lambda *a, **k: setup.bootstrap)
    monkeypatch.setattr(so, "observe_startup",
                        lambda b, python, home, canary, work: seen.append(home) or [])
    monkeypatch.setenv("HOME", "/tmp/not-the-account-home")
    so.main(["--manifest", "m", "--python", setup.python, "--home-canary", str(setup.canary),
             "--work", str(setup.work)])
    assert seen == [ra.account_home()]
