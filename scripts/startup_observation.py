"""Phase 3H-R8a: observe the real startup of the production interpreter (R8b only).

scripts/runtime_attestation.py *derives* what the interpreter will load. This module *observes*
it: after a schema-3 bootstrap PASS (and never otherwise), the interpreter is started inside a
macOS sandbox (sandbox-exec) that denies network access, every write, and reads below HOME
other than the runtime, the venv and the empty work directory - so code in a synced folder or
in the repository cannot even be read. The sandbox is probed first; if sandbox-exec is missing
or the probe does not show isolation, nothing is observed (BLOCKED): the interpreter is never
started without it. ``python -I`` and an empty environment alone are not treated as isolation.

The observation compares, exactly:

* ``sys.path`` with the derived one (runtime_attestation.expected_sys_path);
* ``sys.flags`` (isolated, no user site, no bytecode writes, safe path, site enabled);
* the executable, prefixes and version;
* every module loaded at startup (no sitecustomize/usercustomize; only the runtime's stdlib or
  built-in/frozen modules) and, after importing the CLI module, every module of the
  application (only the stdlib and the venv's site-packages, each file listed in the
  manifest; native extensions included);
* audit events: no socket or subprocess event while the application module is imported.

The trees are walked again afterwards (TOCTOU). Any mismatch, a non-zero exit or output that
is not exactly one well-formed observation is FAIL.

Run (R8b, after approval) with the system interpreter:

    /usr/bin/python3 -I -B scripts/startup_observation.py --manifest M --manifest-sha256 H \
        --python P --home-canary F --work W

PRODUCTION CUTOVER IS NOT AUTHORIZED.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
if "runtime_attestation" not in sys.modules:
    import importlib.util

    _spec = importlib.util.spec_from_file_location("runtime_attestation",
                                                   HERE / "runtime_attestation.py")
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["runtime_attestation"] = _module
    _spec.loader.exec_module(_module)
ra = sys.modules["runtime_attestation"]
cr = ra.cr
PASS, FAIL, BLOCKED = ra.PASS, ra.FAIL, ra.BLOCKED
Check = ra.Check

SANDBOX_TOOL = "/usr/bin/sandbox-exec"
MARKER = "R8-OBSERVATION "
TIMEOUT = 120
#: Reads below HOME are denied except the roots; metadata (stat) stays allowed so that path
#: resolution works; every write is denied (the interpreter runs with -B).
SANDBOX_PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write-data (literal "/dev/null"))
(deny file-read-data (subpath "{home}"))
(allow file-read-data (subpath "{runtime}") (subpath "{venv}") (subpath "{work}"))
"""

ISOLATION_PROBE = r"""
import errno, json, socket, sys
write_target, canary = sys.argv[1], sys.argv[2]
result = {}
try:
    socket.create_connection(("192.0.2.1", 9), timeout=3).close()
    result["network"] = "allowed"
except OSError as exc:
    denied = exc.errno in (errno.EPERM, errno.EACCES)
    result["network"] = "denied" if denied else f"error {exc.errno}"
for key, path, mode in (("write", write_target, "w"), ("read_home", canary, "r")):
    try:
        with open(path, mode) as handle:
            handle.write("x") if mode == "w" else handle.read(1)
        result[key] = "allowed"
    except OSError as exc:
        result[key] = "denied" if exc.errno in (errno.EPERM, errno.EACCES) else f"error {exc.errno}"
print(json.dumps(result))
"""
ISOLATION_EXPECTED = {"network": "denied", "write": "denied", "read_home": "denied"}

#: Runs as ``python -I -B -c OBSERVE [--import-app]``. The startup modules are captured
#: before anything else is imported.
OBSERVE = r"""
import sys
_startup = {n: getattr(getattr(m, "__spec__", None), "origin", None)
            for n, m in list(sys.modules.items())}
import json
_flags = ("isolated", "ignore_environment", "no_user_site", "dont_write_bytecode", "no_site",
          "safe_path", "inspect", "interactive", "verbose", "dev_mode")
out = {"sys_path": list(sys.path), "flags": {k: int(getattr(sys.flags, k)) for k in _flags},
       "executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix,
       "exec_prefix": sys.exec_prefix, "base_exec_prefix": sys.base_exec_prefix,
       "version": sys.version.split()[0],
       "startup_modules": _startup, "events": []}
if "--import-app" in sys.argv[1:]:
    def _hook(event, args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.posix_spawn", "os.system",
                             "os.fork", "os.spawn")):
            out["events"].append(event)
    sys.addaudithook(_hook)
    import mtg_notion_manager.cli  # noqa: F401
    out["app_modules"] = {n: getattr(getattr(m, "__spec__", None), "origin", None)
                          for n, m in list(sys.modules.items())}
print("R8-OBSERVATION " + json.dumps(out, sort_keys=True))
"""
EXPECTED_FLAGS = {"isolated": 1, "ignore_environment": 1, "no_user_site": 1,
                  "dont_write_bytecode": 1, "no_site": 0, "safe_path": 1, "inspect": 0,
                  "interactive": 0, "verbose": 0, "dev_mode": 0}
OBSERVATION_KEYS = {"sys_path", "flags", "executable", "prefix", "base_prefix", "exec_prefix",
                    "base_exec_prefix", "version", "startup_modules", "events"}
NON_FILE_ORIGINS = (None, "built-in", "frozen")

Runner = Callable[..., subprocess.CompletedProcess]


def sandbox_profile(home: Path, runtime: Path, venv: Path, work: Path) -> str:
    paths = {name: os.path.realpath(path) for name, path in
             (("home", home), ("runtime", runtime), ("venv", venv), ("work", work))}
    if any('"' in p or "\\" in p or "\n" in p for p in paths.values()):
        raise cr.Rejected("a sandbox path contains a quote, backslash or newline")
    return SANDBOX_PROFILE.format(**paths)


def observation_environment(work: Path) -> dict[str, str]:
    """The whole environment of the observed process (nothing inherited)."""
    return {"HOME": str(work), "PATH": "/usr/bin:/bin", "LC_ALL": "C",
            "PYTHON_DOTENV_DISABLED": "1"}


def parse_observation(stdout: str, app: bool) -> dict[str, Any]:
    lines = [line for line in stdout.splitlines() if line.startswith(MARKER)]
    if len(lines) != 1 or len(stdout.strip().splitlines()) != 1:
        raise cr.Rejected("malformed probe output: expected exactly one observation line")
    try:
        data = ra.load_json(lines[0][len(MARKER):])
    except cr.Rejected as exc:
        raise cr.Rejected(f"malformed probe output: {exc}") from None
    keys = OBSERVATION_KEYS | ({"app_modules"} if app else set())
    if not isinstance(data, dict) or set(data) != keys:
        raise cr.Rejected("malformed probe output: unexpected keys")
    if not (isinstance(data["sys_path"], list) and all(isinstance(p, str) for p in data["sys_path"])
            and isinstance(data["flags"], dict) and isinstance(data["events"], list)
            and all(isinstance(e, str) for e in data["events"])):
        raise cr.Rejected("malformed probe output: unexpected types")
    for key in ("startup_modules", "app_modules") if app else ("startup_modules",):
        table = data[key]
        if not isinstance(table, dict) or not all(
                isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in table.items()):
            raise cr.Rejected(f"malformed probe output: {key}")
    return data


def module_problems(modules: dict[str, str | None], allowed: list[Path],
                    listed: set[str], label: str) -> list[str]:
    problems = []
    for name, origin in sorted(modules.items()):
        if cr.fold(name.split(".")[0]) in cr.STARTUP_HOOKS:
            problems.append(f"{label}: startup hook module loaded: {name}")
            continue
        if origin in NON_FILE_ORIGINS:
            continue
        # The observed process reports the origins: a relative one would be resolved against
        # this process's cwd, and a NUL byte would make realpath raise.
        if not os.path.isabs(origin) or "\0" in origin:
            problems.append(f"{label}: {name} has an origin that is not an absolute path: "
                            f"{origin!r}")
            continue
        path = os.path.normpath(origin)
        if ra.synced(path) or ra.inside_repository(path):
            problems.append(f"{label}: {name} loaded from a synced folder or the repository: "
                            f"{origin}")
        elif not any(cr._inside(Path(path), root) for root in allowed):
            problems.append(f"{label}: {name} loaded from outside the allowed directories: "
                            f"{origin}")
        elif path not in listed:
            problems.append(f"{label}: {name} loaded from a file the manifest does not list: "
                            f"{origin}")
    return problems[:40]


def compare_observation(manifest: dict[str, Any], python: str, data: dict[str, Any],
                        app: bool) -> list[str]:
    problems = []
    expected_path = ra.expected_sys_path(manifest)
    if data["sys_path"] != expected_path:
        problems.append(f"sys.path differs from the derived one: observed {data['sys_path']}, "
                        f"derived {expected_path}")
    if data["flags"] != EXPECTED_FLAGS:
        problems.append(f"sys.flags differ: {data['flags']}")
    runtime, venv = manifest["runtime_root"], manifest["venv"]
    for key, expected in (("executable", python), ("prefix", venv), ("exec_prefix", venv),
                          ("base_prefix", runtime), ("base_exec_prefix", runtime),
                          ("version", manifest["python_version"])):
        if data[key] != expected:
            problems.append(f"{key} is {data[key]!r}, expected {expected!r}")
    if data["events"]:
        problems.append(f"unexpected network or process activity: {sorted(set(data['events']))}")
    major_minor = ".".join(manifest["python_version"].split(".")[:2])
    stdlib = Path(runtime) / "lib" / f"python{major_minor}"
    listed = {os.path.normpath(os.path.join(root, key))
              for root, tree in ((runtime, manifest["trees"]["runtime"]),
                                 (venv, manifest["trees"]["venv"])) for key in tree}
    problems += module_problems(data["startup_modules"], [stdlib], listed, "startup")
    if app:
        site = Path(venv) / ra.site_relative(manifest["python_version"])
        problems += module_problems(data["app_modules"], [stdlib, site], listed, "application")
        package = site / ra.PROJECT
        for name, origin in sorted(data["app_modules"].items()):
            # Every module of the project has a file in the package: none without one.
            if name.split(".")[0] == ra.PROJECT and (origin in NON_FILE_ORIGINS or not
                                                     cr._inside(Path(os.path.normpath(origin)),
                                                                package)):
                problems.append(f"application: {name} is not loaded from the venv's "
                                f"{ra.PROJECT} package: {origin}")
        if "mtg_notion_manager.cli" not in data["app_modules"]:
            problems.append("the application module was not imported")
    return problems


def observe_startup(bootstrap: Any, python: str, home: Path, canary: Path, work: Path,
                    run: Runner = subprocess.run, sandbox_tool: str = SANDBOX_TOOL,
                    platform: str = sys.platform) -> list[Check]:
    """Start the interpreter (sandboxed) only after a schema-3 bootstrap PASS."""
    if bootstrap.status != PASS or bootstrap.manifest.get("schema") != ra.MANIFEST_SCHEMA:
        return [Check("startup_observation", BLOCKED,
                      "bootstrap did not pass for a schema-3 manifest: the interpreter is not "
                      "started")]
    manifest = bootstrap.manifest
    if python != str(Path(manifest["venv"]) / manifest["interpreter"]["path"]):
        return [Check("startup_observation", FAIL, f"unexpected Python path: {python}")]
    if platform != "darwin" or not os.access(sandbox_tool, os.X_OK):
        return [Check("isolation", BLOCKED, f"{sandbox_tool} is not available: not run "
                                            "without isolation")]
    problems = ra.location_problems("work directory", str(work))
    if not work.is_dir() or os.listdir(work):
        problems.append("work directory must be an existing, empty directory")
    if not canary.is_file() or not cr._inside(Path(os.path.realpath(canary)),
                                              Path(os.path.realpath(home))):
        problems.append("the home canary must be an existing file below HOME")
    for root in (manifest["runtime_root"], manifest["venv"], str(work)):
        if cr._inside(Path(os.path.realpath(canary)), Path(os.path.realpath(root))):
            problems.append("the home canary must not be inside a readable root")
    if problems:
        return [Check("isolation", BLOCKED, "; ".join(problems))]
    try:
        profile = sandbox_profile(home, Path(manifest["runtime_root"]), Path(manifest["venv"]),
                                  work)
    except cr.Rejected as exc:
        return [Check("isolation", BLOCKED, str(exc))]
    sandbox = [sandbox_tool, "-p", profile]
    environment = observation_environment(work)

    def start(arguments: list[str]) -> subprocess.CompletedProcess:
        return run([*sandbox, python, *arguments], env=environment, cwd=str(work),
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=TIMEOUT,
                   check=False)

    checks: list[Check] = []
    try:
        probe = start(["-I", "-B", "-S", "-c", ISOLATION_PROBE, str(work / "must-not-exist"),
                       str(canary)])
        observed = ra.load_json(probe.stdout) if probe.returncode == 0 else None
    except (cr.Rejected, ValueError, subprocess.SubprocessError, OSError):  # not UTF-8: ValueError
        observed = None
    if (work / "must-not-exist").exists():
        observed = {"write": "allowed"}
    if observed != ISOLATION_EXPECTED:
        return [Check("isolation", BLOCKED, f"the sandbox probe did not show isolation: "
                                            f"{observed}")]
    checks.append(Check("isolation", PASS, "network, writes and reads below HOME denied"))
    for name, app in (("startup_observation", False), ("application_observation", True)):
        try:
            result = start(["-I", "-B", "-c", OBSERVE, *(["--import-app"] if app else [])])
        except (ValueError, subprocess.SubprocessError, OSError) as exc:  # not UTF-8: ValueError
            checks.append(Check(name, FAIL, f"the interpreter did not run or its output is not "
                                            f"text: {exc}"))
            return checks
        if result.returncode != 0:
            checks.append(Check(name, FAIL, f"exit {result.returncode}"))
            return checks
        try:
            data = parse_observation(result.stdout, app)
        except cr.Rejected as exc:
            checks.append(Check(name, FAIL, str(exc)))
            return checks
        problems = compare_observation(manifest, python, data, app)
        if problems:
            checks.append(Check(name, FAIL, "; ".join(problems)))
            return checks
        checks.append(Check(name, PASS, f"{len(data['sys_path'])} sys.path entries and every "
                                        "module as derived"))
    changed = []
    for tree in ra.TREES:
        root = Path(manifest["venv" if tree == "venv" else "runtime_root"])
        try:
            changed += cr.compare_tree(tree, manifest["trees"][tree], cr.walk_tree(root))
        except cr.Rejected as exc:
            changed.append(str(exc))
    try:
        if ra.verifier_hashes() != manifest["verifier"]:
            changed.append("the verifier")
    except cr.Rejected:
        changed.append("the verifier")
    if changed or os.listdir(work):
        checks.append(Check("toctou", FAIL, f"changed during the observation: {changed[:10]}"))
        return checks
    checks.append(Check("toctou", PASS, "trees unchanged after the observation"))
    return checks


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Phase 3H-R8 startup observation")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--python", required=True)
    parser.add_argument("--home-canary", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args(argv)
    environ = dict(os.environ)
    bootstrap = ra.verify(args.manifest, args.manifest_sha256, args.python, environ)
    checks = list(bootstrap.checks)
    # The account's home from the password database: $HOME is the caller's to choose, and a
    # different one would leave the real home readable inside the sandbox.
    checks += observe_startup(bootstrap, args.python, ra.account_home(), args.home_canary,
                              args.work)
    status = cr.overall(checks)
    print(json.dumps({"status": status, "checks": [c.as_dict() for c in checks]}, indent=2,
                     ensure_ascii=False))
    return 0 if status == PASS else (1 if status == FAIL else 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
