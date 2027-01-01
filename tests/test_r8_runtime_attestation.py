"""Phase 3H-R8a: manifest schema 3 (scripts/runtime_attestation.py) on synthetic trees only.

No interpreter of a fixture is ever started; the "binaries" are synthetic Mach-O headers."""

from __future__ import annotations

import ast
import base64
import datetime
import hashlib
import importlib.util
import io
import json
import os
import struct
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "runtime_attestation.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("runtime_attestation", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ra = _load()
cr = ra.cr
SECRET = "synthetic-secret-value-r8a-0123456789"
SYSTEM = "/usr/lib/libSystem.B.dylib"


def macho(dylibs: tuple[str, ...] = (SYSTEM,), rpaths: tuple[str, ...] = (),
          tail: bytes = b"", others: tuple[tuple[int, str], ...] = ()) -> bytes:
    """A minimal 64-bit little-endian Mach-O header with LC_LOAD_DYLIB / LC_RPATH commands
    (and other string commands, e.g. LC_LOAD_DYLINKER / LC_DYLD_ENVIRONMENT)."""
    commands = b""
    entries = [(0xC, d) for d in dylibs] + [(0x8000001C, r) for r in rpaths] + list(others)
    for command, name in entries:
        text = name.encode() + b"\x00"
        fixed = 24 if command == 0xC else 12
        size = (fixed + len(text) + 7) // 8 * 8
        head = struct.pack("<IIIIII", command, size, 24, 2, 0x10000, 0x10000) if command == 0xC \
            else struct.pack("<III", command, size, 12)
        commands += (head + text).ljust(size, b"\x00")
    header = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, len(entries),
                         len(commands), 0, 0)
    return header + commands + tail


WHEEL_FILES = {
    "mtg_notion_manager/__init__.py": b"",
    "mtg_notion_manager/config.py": b"VALUE = 1\n",
    "mtg_notion_manager/cli.py": b"def main():\n    return 0\n",
    "mtg_notion_manager-0.1.0.dist-info/METADATA": b"Metadata-Version: 2.4\n"
                                                  b"Name: mtg-notion-manager\nVersion: 0.1.0\n",
    "mtg_notion_manager-0.1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\n",
    "mtg_notion_manager-0.1.0.dist-info/RECORD": b"",
}
LOCK_TEXT = ("# synthetic lock\n"
             "httpx==0.28.1 \\\n    --hash=sha256:" + "a" * 64 + "\n"
             "idna==3.20 \\\n    --hash=sha256:" + "b" * 64 + " \\\n"
             "    --hash=sha256:" + "c" * 64 + "\n")
COMMIT = "1" * 40


def make_wheel(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def listing_for(files: dict[str, bytes]) -> str:
    return "".join(f"100644 blob {ra.git_blob_id(data)}\tsrc/{name}\n"
                   for name, data in sorted(files.items())
                   if name.startswith("mtg_notion_manager/"))


class World:
    """A runtime, a production venv installed from a synthetic wheel, a lock, a source listing
    and a gate report, all under tmp_path (outside synced folders and the repository)."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = Path(os.path.realpath(tmp))  # also the synthetic account home
        self.runtime = self.tmp / ra.GATE_RUNTIME_RELATIVE
        self.checkout = self.tmp / "clean-clone"
        self.venv = self.tmp / "venvs" / "prod"
        self.site = self.venv / "lib/python3.14/site-packages"
        self.wheel = self.tmp / "dist" / "mtg_notion_manager-0.1.0-py3-none-any.whl"
        self.listing = self.tmp / "listing.txt"
        self.lock = self.tmp / "prod-lock.txt"
        self.report = self.tmp / "gate-report.json"
        self.manifest_path = self.tmp / "manifest.json"
        self.environ = {"HOME": str(self.tmp), "PATH": "/usr/bin:/bin"}
        self.wheel_files = dict(WHEEL_FILES)
        #: extra site-packages files and the dist-info that owns them in RECORD
        self.extra_owned: dict[str, str] = {}

    def write(self, path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def build(self, finished_ago: float = 60) -> World:
        binary = macho(tail=b"interpreter")
        self.write(self.runtime / "bin/python3.14", binary)
        self.write(self.runtime / "lib/python3.14/os.py", b"# os\n")
        self.write(self.runtime / "lib/python3.14/encodings/__init__.py", b"# enc\n")
        self.write(self.runtime / "lib/python3.14/lib-dynload/_ssl.cpython-314-darwin.so",
                   macho((SYSTEM, "@loader_path/../../libssl.3.dylib")))
        self.write(self.runtime / "lib/libssl.3.dylib", macho())
        self.write(self.venv / "bin/python3.14", binary)
        bin_dir = self.runtime / "bin"
        self.write(self.venv / "pyvenv.cfg", (
            f"home = {bin_dir}\ninclude-system-site-packages = false\nversion = 3.14.10\n"
            f"executable = {bin_dir}/python3.14\ncommand = {bin_dir}/python3.14 -m venv "
            f"{self.venv}\n").encode())
        for name, version in (("httpx", "0.28.1"), ("idna", "3.20"), ("pip", "26.0.1")):
            self.write(self.site / f"{name}-{version}.dist-info/METADATA",
                       f"Name: {name}\nVersion: {version}\n".encode())
            self.write(self.site / f"{name}/__init__.py", b"")
        self.write(self.wheel, make_wheel(self.wheel_files))
        for name, data in self.wheel_files.items():
            if not name.endswith("/RECORD"):
                self.write(self.site / name, data)
        info = self.site / "mtg_notion_manager-0.1.0.dist-info"
        self.write(info / "RECORD", b"synthetic\n")
        self.write(info / "INSTALLER", b"pip\n")
        self.write(info / "direct_url.json", json.dumps(
            {"archive_info": {}, "url": f"file://{self.wheel}"}).encode())
        self.write(self.listing, listing_for(self.wheel_files).encode())
        self.write(self.checkout / ".git/HEAD", (COMMIT + "\n").encode())
        for name, data in self.wheel_files.items():
            if name.startswith("mtg_notion_manager/"):
                self.write(self.checkout / "src" / name, data)
        self.write_records()
        self.write(self.lock, LOCK_TEXT.encode())
        self.write_report(finished_ago)
        return self

    def write_records(self) -> None:
        """A RECORD per distribution listing its files with their hashes, as pip writes it."""
        groups: dict[str, list[str]] = {}
        for path in sorted(self.site.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            relative = str(path.relative_to(self.site))
            top = relative.split("/", 1)[0]
            owner = self.extra_owned.get(relative) or (top if top.endswith(".dist-info") else next(
                (d.name for d in self.site.glob("*.dist-info")
                 if d.name.split("-")[0] == top), None))
            if owner is not None:
                groups.setdefault(owner, []).append(relative)
        for owner, files in groups.items():
            record = self.site / owner / "RECORD"
            rows = []
            for relative in files:
                if relative == f"{owner}/RECORD":
                    continue
                digest = hashlib.sha256((self.site / relative).read_bytes()).digest()
                encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                size = (self.site / relative).stat().st_size
                rows.append(f"{relative},sha256={encoded},{size}\n")
            rows.append(f"{owner}/RECORD,,\n")
            record.write_text("".join(rows))

    def write_report(self, finished_ago: float = 60, **changes: Any) -> None:
        finished = datetime.datetime.now(datetime.timezone.utc) - \
            datetime.timedelta(seconds=finished_ago)
        report = {"metadata": {"archive": {"sha256": cr.VERIFIED_ARCHIVE_SHA256},
                               "script_sha256": hashlib.sha256(
                                   (REPO_ROOT / "scripts/verify_cutover_gate.py").read_bytes()
                               ).hexdigest(),
                               "finished_at": finished.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                               "commit": COMMIT},
                  "gates": [{"gate": g, "name": g, "status": "PASS", "evidence": {
                      "executable_prefix_base": ["/v/bin/python", "/v", str(self.runtime)]}
                      if g == "5" else {}} for g in ra.GATE_IDS],
                  "rollback_readiness": {"status": "PASS"}}
        for key, value in changes.items():
            report[key] = value
        if self.report.exists():
            self.report.unlink()
        self.write(self.report, json.dumps(report).encode())

    def generate(self) -> dict[str, Any]:
        return ra.generate(self.runtime, self.venv, self.wheel, COMMIT, self.listing,
                           self.report, lock=self.lock)

    def approve(self) -> str:
        return ra.write_manifest(self.manifest_path, self.generate())

    def verify(self, digest: str | None, python: str | None = None,
               environ: dict[str, str] | None = None) -> Any:
        return ra.verify(self.manifest_path, digest, python or str(self.venv / "bin/python3.14"),
                         environ or self.environ, lock=self.lock)


@pytest.fixture(autouse=True)
def _synthetic_account(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The checkout running the tests may itself be in a synced folder; the location rule is
    # tested separately below. tmp_path is the synthetic account home (the gate's runtime is
    # below it) and holds the synthetic clean clone the verifier "runs from".
    real = Path(os.path.realpath(tmp_path))
    monkeypatch.setattr(ra, "VERIFIER_DIR", real / "verifier")
    monkeypatch.setattr(ra, "account_home", lambda: real)
    monkeypatch.setattr(ra, "SOURCE_ROOT", real / "clean-clone")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path).build()


def status(result: Any, name: str) -> str:
    return {c.name: c.status for c in result.checks}.get(name, "MISSING")


def detail(result: Any) -> str:
    return " ".join(c.detail for c in result.checks)


# --- the happy path and the separation of generation and approval -------------------------


def test_generated_and_approved_manifest_passes(world: World) -> None:
    digest = world.approve()
    result = world.verify(digest)
    assert result.status == "PASS", result.as_dict()
    assert [c.name for c in result.checks] == [
        "manifest_integrity", "manifest_schema", "verifier", "provenance", "interpreter_path",
        "interpreter_integrity", "tree_inventory", "runtime_version", "location", "build",
        "installs", "native", "pth_files", "startup_hooks", "environment", "toctou"]


def test_a_generated_manifest_without_a_recorded_hash_is_unverified(world: World) -> None:
    world.approve()
    result = world.verify(None)
    assert result.status == "UNVERIFIED"
    assert status(result, "manifest_integrity") == "UNVERIFIED"


def test_manifest_is_written_once_owner_only(world: World) -> None:
    digest = world.approve()
    assert hashlib.sha256(world.manifest_path.read_bytes()).hexdigest() == digest
    assert world.manifest_path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        ra.write_manifest(world.manifest_path, world.generate())


def test_cli_generate_does_not_approve(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    code = ra.main(["generate", "--runtime", str(world.runtime), "--venv", str(world.venv),
                    "--wheel", str(world.wheel), "--source-listing", str(world.listing),
                    "--gate-report", str(world.report), "--out", str(world.manifest_path),
                    "--source-commit", COMMIT, "--lock", str(world.lock)],
                   environ=world.environ)
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["status"] == "GENERATED_NOT_APPROVED"
    assert out["manifest_sha256"] == hashlib.sha256(world.manifest_path.read_bytes()).hexdigest()


def test_manifest_binds_every_required_element(world: World) -> None:
    manifest = world.generate()
    build = manifest["build"]
    assert build["source_commit"] == COMMIT
    assert build["wheel_sha256"] == hashlib.sha256(world.wheel.read_bytes()).hexdigest()
    assert build["lock_sha256"] == hashlib.sha256(world.lock.read_bytes()).hexdigest()
    assert build["source_listing_sha256"] == hashlib.sha256(world.listing.read_bytes()).hexdigest()
    assert manifest["provenance"]["archive_sha256"] == cr.VERIFIED_ARCHIVE_SHA256
    assert manifest["provenance"]["gate_report_sha256"] == \
        hashlib.sha256(world.report.read_bytes()).hexdigest()
    assert set(manifest["trees"]) == {"runtime", "venv"}
    assert manifest["verifier"] == ra.verifier_hashes()
    assert build["distributions"] == {"httpx": "0.28.1", "idna": "3.20", "pip": "26.0.1",
                                      "mtg-notion-manager": "0.1.0"}


# --- manifest mismatch, schema, verifier ----------------------------------------------------


def test_manifest_mismatch_fails(world: World) -> None:
    world.approve()
    assert world.verify("0" * 64).status == "FAIL"


def test_edited_manifest_fails_against_the_recorded_hash(world: World) -> None:
    digest = world.approve()
    data = json.loads(world.manifest_path.read_text())
    data["build"]["wheel_sha256"] = "f" * 64
    world.manifest_path.unlink()
    world.manifest_path.write_text(json.dumps(data))
    assert status(world.verify(digest), "manifest_integrity") == "FAIL"


@pytest.mark.parametrize("key, value", [
    ("venv", "/tmp/../tmp/x"), ("venv", "relative/x"), ("schema", "mtg-notion-manager/2"),
    ("extra", 1), ("runtime_root", "/tmp/x\0"), ("venv", "/tmp/x\0")])
def test_manifest_schema_is_strict(world: World, key: str, value: Any) -> None:
    data = world.generate()
    data[key] = value
    with pytest.raises(cr.Rejected):
        ra.validate_manifest(data)


@pytest.mark.parametrize("key", ["runtime_root", "venv"])
def test_a_nul_in_an_approved_manifest_path_fails_without_a_crash(world: World, key: str) -> None:
    # Fourth audit, minor 1: a NUL byte in runtime_root passed the schema, and the tree walk
    # raised ValueError (a traceback instead of FAIL) even with the manifest's hash recorded.
    data = world.generate()
    data[key] = data[key] + "\0"
    world.manifest_path.write_text(json.dumps(data))
    digest = hashlib.sha256(world.manifest_path.read_bytes()).hexdigest()
    result = world.verify(digest)
    assert result.status == "FAIL" and status(result, "manifest_schema") == "FAIL"


def test_verifier_changed_since_generation_fails(world: World,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    digest = world.approve()
    monkeypatch.setattr(ra, "verifier_hashes", lambda: {
        "cutover_readiness_sha256": "0" * 64, "runtime_attestation_sha256": "0" * 64})
    assert status(world.verify(digest), "verifier") == "FAIL"


def test_verifier_in_a_synced_folder_fails(world: World, monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    digest = world.approve()
    monkeypatch.setattr(ra, "VERIFIER_DIR", tmp_path / "Library/CloudStorage/Drive/scripts")
    result = world.verify(digest)
    assert status(result, "verifier") == "FAIL" and "synced" in detail(result)


# --- provenance --------------------------------------------------------------------------


@pytest.mark.parametrize("change, expected", [
    ({"gates": [{"gate": g, "status": "PASS"} for g in ra.GATE_IDS[:-1]]}, "every gate PASS"),
    ({"gates": [{"gate": g, "status": "FAIL" if g == "4" else "PASS"} for g in ra.GATE_IDS]},
     "every gate PASS"),
    ({"rollback_readiness": {"status": "BLOCKED"}}, "every gate PASS"),
    ({"metadata": {"archive": {"sha256": "0" * 64}, "script_sha256": "x",
                   "finished_at": "2026-01-01T00:00:00.000000Z"}}, "another archive"),
])
def test_incomplete_gate_runs_fail_generation(world: World, change: dict[str, Any],
                                              expected: str) -> None:
    # The reason is asserted: without the gate 5 evidence these reports failed for that instead.
    evidence = {g["gate"]: g["evidence"] for g in json.loads(world.report.read_text())["gates"]}
    gates = [{**g, "evidence": evidence[g["gate"]]} for g in change.get("gates", [])]
    world.write_report(**{**change, **({"gates": gates} if gates else {})})
    with pytest.raises(cr.Rejected, match=expected):
        world.generate()


@pytest.mark.parametrize("ago", [ra.MAX_GATE_AGE_SECONDS + 120, -600])
def test_stale_or_future_gate_run_fails(world: World, ago: float) -> None:
    world.write_report(finished_ago=ago)
    with pytest.raises(cr.Rejected, match="gate run"):
        world.generate()


def test_gate_report_from_another_script_fails(world: World) -> None:
    report = json.loads(world.report.read_text())
    report["metadata"]["script_sha256"] = "0" * 64
    world.write_report(metadata=report["metadata"])
    with pytest.raises(cr.Rejected, match="another gate script"):
        world.generate()


def test_gate_report_changed_after_generation_fails(world: World) -> None:
    digest = world.approve()
    world.write_report(finished_ago=30)
    assert status(world.verify(digest), "provenance") == "FAIL"


DEEP_JSON = "[" * 100000 + "]" * 100000
TOO_DEEP = "JSON nested deeper than 100 levels"


def nested(depth: int, kind: str = "array") -> str:
    """Valid JSON with exactly ``depth`` arrays / objects open at its deepest point."""
    opening = {"array": ["["], "object": ['{"k":'], "mixed": ["[", '{"k":']}[kind]
    levels = [opening[i % len(opening)] for i in range(depth)]
    return "".join(levels) + "0" + "".join("]" if x == "[" else "}" for x in reversed(levels))


@pytest.mark.parametrize("where", ["manifest", "gate_report"])
def test_deeply_nested_json_fails_without_a_crash(
        world: World, where: str, capsys: pytest.CaptureFixture[str]) -> None:
    # The parser's own limit is a RecursionError and follows the host's stack size on Python
    # 3.14 (CI run 53131492686): the fixed limit gives every host the same result.
    if where == "manifest":
        for text in (DEEP_JSON, nested(101, "mixed")):
            world.manifest_path.write_text(text)
            digest = hashlib.sha256(world.manifest_path.read_bytes()).hexdigest()
            result = world.verify(digest)
            assert status(result, "manifest_schema") == "FAIL" and TOO_DEEP in detail(result)
        return
    assert status(world.verify(world.approve()), "provenance") == "PASS"  # the intact report
    out = world.tmp / "refused.json"
    unreadable = f"gate report not readable: {TOO_DEEP}"
    for text, reason in (
            (DEEP_JSON, unreadable), (nested(101, "mixed"), unreadable),
            (nested(100), "gate report is incomplete: list indices must be integers or slices, "
                          "not str")):  # parsed on every host, refused for its content
        world.report.unlink()
        world.report.write_text(text)
        check = ra.check_gate_report(
            {"archive_sha256": cr.VERIFIED_ARCHIVE_SHA256, "gate_report": str(world.report),
             "gate_report_sha256": hashlib.sha256(text.encode()).hexdigest()},
            "2027-01-01T00:00:00Z", str(world.runtime))
        assert (check.status, check.detail) == ("FAIL", reason)
        capsys.readouterr()
        code = ra.main(["generate", "--runtime", str(world.runtime), "--venv", str(world.venv),
                        "--wheel", str(world.wheel), "--source-listing", str(world.listing),
                        "--gate-report", str(world.report), "--out", str(out),
                        "--source-commit", COMMIT, "--lock", str(world.lock)])
        captured = capsys.readouterr()
        assert (code, captured.err, out.exists()) == (1, "", False)
        assert json.loads(captured.out) == {
            "status": "FAIL", "detail": f"refusing to generate a manifest: provenance: {reason}"}


@pytest.mark.parametrize("kind", ["array", "object", "mixed"])
def test_json_nesting_limit_is_exact_and_checked_before_parsing(
        kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for depth in (0, 1, 99, 100):
        assert ra.load_json(nested(depth, kind)) == json.loads(nested(depth, kind))
    siblings = f"[{','.join([nested(99, kind)] * 3)}]"  # depth, not the number of brackets
    assert ra.load_json(siblings.encode()) == json.loads(siblings)
    monkeypatch.setattr(ra.json, "loads", lambda text: pytest.fail("parsed before the check"))
    for text in (nested(101, kind), nested(100000, kind), nested(101, kind).split("0")[0]):
        with pytest.raises(cr.Rejected, match=f"^{TOO_DEEP}$"):
            ra.load_json(text)


def test_brackets_in_strings_do_not_count_as_nesting() -> None:
    many = "[{" * 200
    value = {many: [many, f'"{many}', f"\\{many}", f'\\"{many}', "\\", "é\u2028😀\n" + many]}
    for ascii_only in (True, False):
        text = json.dumps(value, ensure_ascii=ascii_only)
        assert ra.load_json(text) == ra.load_json(text.encode()) == value
    for closed in ('"\\\\"', '"\\""', '"\\u005b"', '"é"'):  # a closed string hides nothing after it
        assert ra.load_json(f"[{closed},{nested(99)}]")
        with pytest.raises(cr.Rejected, match=TOO_DEEP):
            ra.load_json(f"[{closed},{nested(100)}]")


def test_json_nesting_result_does_not_depend_on_the_stack_size() -> None:
    def outcomes() -> list[str]:
        result = []
        for depth in (99, 100, 101, 900, 5000, 40000, 100000, 330000):
            try:
                repr(ra.load_json(nested(depth)))  # the observation prints parsed values
                result.append("accepted")
            except Exception as exc:
                result.append(f"{type(exc).__name__}: {exc}")
        return result

    for size in (1 << 20, 8 << 20, 64 << 20):
        seen: list[list[str]] = []
        previous = threading.stack_size(size)
        try:
            thread = threading.Thread(target=lambda into=seen: into.append(outcomes()))
            thread.start()
        finally:
            threading.stack_size(previous)
        thread.join()
        assert seen == [["accepted"] * 2 + [f"Rejected: {TOO_DEEP}"] * 6], size


def test_a_recursion_error_of_the_parser_is_a_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    # Within the limit it takes a caller that is itself almost out of stack.
    def exhausted(text: str) -> Any:
        raise RecursionError

    monkeypatch.setattr(ra.json, "loads", exhausted)
    with pytest.raises(cr.Rejected, match="RecursionError"):
        ra.load_json("[]")


@pytest.mark.parametrize("text", [
    "[" * 1500 + "]" * 1500, "[" * 65536, '{"x": "\\ud800"}', "\\xff", '{"dir_info": [1]}',
    '{"dir_info": "x"}', '{"dir_info": null}', "[]"],
    ids=["deep_3_9", "deep_unbalanced", "surrogate", "not_json", "dir_info_list", "dir_info_str",
         "dir_info_null", "not_object"])
def test_malformed_direct_url_is_a_problem_not_a_crash(world: World, text: str) -> None:
    # Sixth audit, m-1 / m-4: RecursionError from about 1000 levels on Python 3.9 (the
    # /usr/bin/python3 of the R8b plan), AttributeError for a dir_info that is no object.
    key = f"{ra.site_relative('3.14.10')}/x-1.dist-info/direct_url.json"
    path = world.venv / key
    path.parent.mkdir(parents=True)
    path.write_text(text)
    tree = {key: hashlib.sha256(path.read_bytes()).hexdigest()}
    assert ra.install_problems(world.venv, tree, ra.site_relative("3.14.10"))


def test_lone_surrogates_fail_without_a_crash(world: World) -> None:
    # Sixth audit, m-2: they decode from JSON escapes and raise in path lookups and in print.
    data = world.generate()
    data["runtime_root"] += "\ud800"
    world.manifest_path.write_text(json.dumps(data))
    digest = hashlib.sha256(world.manifest_path.read_bytes()).hexdigest()
    assert status(world.verify(digest), "manifest_schema") == "FAIL"
    _report_with(world, gate5_base="/x\ud800")
    with pytest.raises(cr.Rejected, match="gate report not readable"):
        world.generate()


def test_a_nul_in_a_file_path_fails_without_a_crash(world: World) -> None:
    # Seventh audit, n-1: os.open raises ValueError, not OSError, for an embedded NUL.
    data = world.generate()
    data["provenance"]["gate_report"] = "/x\0"
    world.manifest_path.write_text(json.dumps(data))
    digest = hashlib.sha256(world.manifest_path.read_bytes()).hexdigest()
    assert status(world.verify(digest), "provenance") == "FAIL"
    site = ra.site_relative("3.14.10")
    assert ra.install_problems(world.venv, {f"{site}/x\0/direct_url.json": "0" * 64}, site)


def test_missing_provenance_is_unverified() -> None:
    check = ra.check_gate_report({"archive_sha256": None, "gate_report": None,
                                  "gate_report_sha256": None}, "2026-01-01T00:00:00.000000Z",
                                 ra.gate_runtime_root())
    assert check.status == "UNVERIFIED"


def test_gate_ids_equal_the_gate_script() -> None:
    gate = importlib.util.spec_from_file_location("gate_ids_probe",
                                                  REPO_ROOT / "scripts/verify_cutover_gate.py")
    source = (REPO_ROOT / "scripts/verify_cutover_gate.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    ids = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
           and any(isinstance(t, ast.Name) and t.id == "GATE_IDS" for t in node.targets)]
    assert gate is not None and len(ids) == 1
    assert tuple(ast.literal_eval(ids[0])) == ra.GATE_IDS


# --- wheel, source commit, lock --------------------------------------------------------------


def test_wheel_that_differs_from_the_source_commit_fails(world: World) -> None:
    files = dict(world.wheel_files)
    world.listing.write_text(listing_for({**files, "mtg_notion_manager/cli.py": b"other\n"}))
    with pytest.raises(cr.Rejected, match="differ from the source commit"):
        world.generate()


def test_wheel_with_an_unlisted_file_fails(world: World) -> None:
    listing = listing_for({k: v for k, v in world.wheel_files.items()
                           if not k.endswith("cli.py")})
    world.listing.write_text(listing)
    with pytest.raises(cr.Rejected, match="not in the source listing"):
        world.generate()


def test_listed_source_missing_from_the_wheel_fails(world: World) -> None:
    world.listing.write_text(listing_for({**world.wheel_files,
                                          "mtg_notion_manager/extra.py": b"x\n"}))
    with pytest.raises(cr.Rejected, match="not in the wheel"):
        world.generate()


@pytest.mark.parametrize("line", [
    "120000 blob " + "a" * 40 + "\tsrc/mtg_notion_manager/link",
    "160000 commit " + "a" * 40 + "\tsrc/mtg_notion_manager/sub",
    "100644 blob " + "a" * 40 + "\tsrc/other/x.py",
    "100644 blob " + "a" * 40 + "\tsrc/mtg_notion_manager/../../x.py",
])
def test_source_listing_is_strict(line: str) -> None:
    with pytest.raises(cr.Rejected):
        ra.parse_source_listing(line + "\n")


def test_git_blob_id_is_gits() -> None:
    # `printf 'hello\n' | git hash-object --stdin`
    assert ra.git_blob_id(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


@pytest.mark.parametrize("files", [
    {"../evil.py": b"x"}, {"/abs.py": b"x"}, {"a\\b.py": b"x"},
])
def test_unsafe_wheel_members_are_refused(files: dict[str, bytes]) -> None:
    with pytest.raises(cr.Rejected):
        ra.read_wheel(make_wheel(files))


def test_duplicate_wheel_members_are_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mtg_notion_manager/a.py", b"1")
        archive.writestr("MTG_NOTION_MANAGER/A.py", b"2")
    with pytest.raises(cr.Rejected, match="duplicate"):
        ra.read_wheel(buffer.getvalue())


def test_symlink_wheel_member_is_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("mtg_notion_manager/link.py")
        info.external_attr = (0o120777 << 16)
        archive.writestr(info, b"/etc/passwd")
    with pytest.raises(cr.Rejected, match="symlink"):
        ra.read_wheel(buffer.getvalue())


def test_installed_file_that_differs_from_the_wheel_fails_generation(world: World) -> None:
    (world.site / "mtg_notion_manager/config.py").write_bytes(b"VALUE = 2\n")
    with pytest.raises(cr.Rejected, match="differs from the wheel"):
        world.generate()


def test_project_file_not_from_the_wheel_fails_generation(world: World) -> None:
    world.write(world.site / "mtg_notion_manager/injected.py", b"x\n")
    with pytest.raises(cr.Rejected, match="not from the wheel"):
        world.generate()


def test_dependency_lock_changed_after_generation_fails(world: World) -> None:
    digest = world.approve()
    world.lock.write_text(LOCK_TEXT.replace("3.20", "3.21"))
    result = world.verify(digest)
    assert status(result, "build") == "FAIL" and "lock" in detail(result)


def test_distribution_not_in_the_lock_fails_generation(world: World) -> None:
    world.write(world.site / "requests-2.0.0.dist-info/METADATA", b"Name: requests\n")
    with pytest.raises(cr.Rejected, match="differ from the lock"):
        world.generate()


def test_missing_locked_distribution_fails_generation(world: World) -> None:
    for path in sorted((world.site / "idna-3.20.dist-info").iterdir()):
        path.unlink()
    (world.site / "idna-3.20.dist-info").rmdir()
    with pytest.raises(cr.Rejected, match="differ from the lock"):
        world.generate()


@pytest.mark.parametrize("text", [
    "httpx==1 \\\n",  # no hash
    "httpx==1 \\\n    --hash=sha256:" + "a" * 64
    + "\nhttpx==2 \\\n    --hash=sha256:" + "a" * 64 + "\n",
    "httpx>=1\n",
    "",
])
def test_lock_parser_is_strict(text: str) -> None:
    with pytest.raises(cr.Rejected):
        ra.parse_lock(text)


# --- .pth, editable installs, compiled caches, startup hooks -------------------------------


@pytest.mark.parametrize("name, data, match", [
    ("evil.pth", b"/tmp\n", ".pth"),
    ("_editable_impl_mtg_notion_manager.pth", b"/src\n", ".pth"),
    ("__editable___mtg_finder.py", b"x\n", "editable"),
    ("mtg_notion_manager/__pycache__/config.cpython-314.pyc", b"x", "compiled cache"),
    ("sitecustomize.py", b"import os\n", "startup hook"),
    ("usercustomize/__init__.py", b"x\n", "startup hook"),
    ("SiteCustomize.py", b"x\n", "startup hook"),
])
def test_startup_code_in_the_venv_fails_generation(world: World, name: str, data: bytes,
                                                   match: str) -> None:
    # Owned by a distribution (RECORD), so that the specific rule - not the ownership rule -
    # has to refuse it.
    world.write(world.site / name, data)
    world.extra_owned[name] = "httpx-0.28.1.dist-info"
    world.write_records()
    with pytest.raises(cr.Rejected, match=match):
        world.generate()


def test_pth_pointing_inside_the_trees_is_refused_too(world: World) -> None:
    # R7 accepts a path-only .pth inside the trees; schema 3 accepts no .pth at all.
    world.write(world.site / "inside.pth", f"{world.site / 'httpx'}\n".encode())
    with pytest.raises(cr.Rejected, match=r"\.pth file in the venv"):
        world.generate()


def test_lock_changed_without_changing_its_pins_fails(world: World) -> None:
    digest = world.approve()
    world.lock.write_text(LOCK_TEXT.replace("# synthetic lock", "# synthetic lock (edited)"))
    result = world.verify(digest)
    assert status(result, "build") == "FAIL"
    assert "differs from the one recorded" in detail(result)


def test_pth_added_after_approval_fails(world: World) -> None:
    digest = world.approve()
    world.write(world.site / "zz.pth", b"/tmp\n")
    assert status(world.verify(digest), "tree_inventory") == "FAIL"


def test_editable_direct_url_fails_generation(world: World) -> None:
    info = world.site / "mtg_notion_manager-0.1.0.dist-info/direct_url.json"
    info.write_text(json.dumps({"dir_info": {"editable": True}, "url": "file:///src"}))
    with pytest.raises(cr.Rejected, match="editable install recorded"):
        world.generate()


# --- location: synced folders and the repository -----------------------------------------


def test_venv_in_a_synced_folder_fails_generation(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.venv = world.tmp / "Library" / "CloudStorage" / "GoogleDrive-x" / "venv"
    world.site = world.venv / "lib/python3.14/site-packages"
    world.build()
    with pytest.raises(cr.Rejected, match="synced folder"):
        world.generate()


@pytest.mark.parametrize("path, expected", [
    ("/Users/u/Library/CloudStorage/GoogleDrive-a/x", True),
    ("/Users/u/Library/Mobile Documents/com~apple~CloudDocs/x", True),
    ("/Users/u/LIBRARY/cloudstorage/x", True),
    ("/Users/u/.local/share/mtg-notion-manager/venvs/prod", False),
])
def test_synced_folder_detection(path: str, expected: bool) -> None:
    assert ra.synced(path) is expected


def test_venv_inside_the_repository_is_refused() -> None:
    assert ra.location_problems("venv", str(REPO_ROOT / ".venv-prod")) == \
        ["venv is inside the repository"] or ra.synced(str(REPO_ROOT))


# --- symlinks and tampering -----------------------------------------------------------------


def test_symlink_replacement_after_approval_fails(world: World) -> None:
    digest = world.approve()
    target = world.site / "httpx/__init__.py"
    other = world.write(world.site / "httpx/_real.py", b"")
    target.unlink()
    target.symlink_to(other)
    assert status(world.verify(digest), "tree_inventory") == "FAIL"


def test_symlink_to_a_directory_is_refused(world: World) -> None:
    (world.site / "linked").symlink_to(world.tmp)
    with pytest.raises(cr.Rejected, match="symlink"):
        world.generate()


def test_runtime_tampering_after_approval_fails(world: World) -> None:
    digest = world.approve()
    (world.runtime / "lib/python3.14/os.py").write_bytes(b"# changed\n")
    assert status(world.verify(digest), "tree_inventory") == "FAIL"


def test_interpreter_tampering_after_approval_fails(world: World) -> None:
    digest = world.approve()
    (world.venv / "bin/python3.14").write_bytes(macho(tail=b"other"))
    assert status(world.verify(digest), "interpreter_integrity") == "FAIL"


def test_wrong_interpreter_path_fails(world: World) -> None:
    digest = world.approve()
    result = world.verify(digest, python=str(world.venv / "bin/../bin/python3.14"))
    assert status(result, "interpreter_path") == "FAIL"


# --- native binaries ---------------------------------------------------------------------


@pytest.mark.parametrize("dylibs, rpaths, ok", [
    ((SYSTEM,), (), True),
    (("/System/Library/Frameworks/Security.framework/Versions/A/Security",), (), True),
    (("/opt/homebrew/lib/libssl.3.dylib",), (), False),
    (("@rpath/libssl.3.dylib",), ("@loader_path/../..",), True),
    (("@rpath/libssl.3.dylib",), (), False),
    (("@rpath/libmissing.dylib",), ("@loader_path/../..",), False),
    (("@loader_path/../../libssl.3.dylib",), (), True),
    (("@loader_path/../../../../../../outside.dylib",), (), False),
    (("/usr/lib/../../opt/evil.dylib",), (), False),
    ((SYSTEM,), ("/opt/homebrew/lib",), False),
])
def test_native_dependencies(world: World, dylibs: tuple[str, ...], rpaths: tuple[str, ...],
                             ok: bool) -> None:
    path = world.runtime / "lib/python3.14/lib-dynload/_ssl.cpython-314-darwin.so"
    path.write_bytes(macho(dylibs, rpaths))
    if ok:
        world.generate()
    else:
        with pytest.raises(cr.Rejected, match="native"):
            world.generate()


@pytest.mark.parametrize("data", [
    b"\xcf\xfa\xed\xfe" + b"\x00" * 8,
    macho()[:40],
    struct.pack("<IiiIIIII", 0xFEEDFACF, 0, 0, 6, 1, 4, 0, 0) + b"\x0c\x00\x00\x00",
    b"\xca\xfe\xba\xbe\x00\x00\x00\x09",
])
def test_unparseable_native_binaries_fail(world: World, data: bytes) -> None:
    world.write(world.site / "httpx/_native.so", data)
    with pytest.raises(cr.Rejected, match="native"):
        world.generate()


def test_fat_binary_slices_are_all_checked() -> None:
    good, bad = macho(), macho(("/opt/x.dylib",))
    header = struct.pack(">II", 0xCAFEBABE, 2)
    offset1, offset2 = 64, 64 + len(good)
    table = struct.pack(">iiIII", 0, 0, offset1, len(good), 0) + \
        struct.pack(">iiIII", 0, 0, offset2, len(bad), 0)
    data = (header + table).ljust(64, b"\x00") + good + bad
    dylibs, _ = ra.macho_imports(data)
    assert dylibs == [SYSTEM, "/opt/x.dylib"]


# --- environment, TOCTOU, secrets ----------------------------------------------------------


@pytest.mark.parametrize("name", ["PYTHONPATH", "DYLD_INSERT_LIBRARIES", "NOTION_API_KEY",
                                  "PIP_INDEX_URL", "__PYVENV_LAUNCHER__", "LD_PRELOAD"])
def test_injected_environment_fails_without_showing_the_value(world: World, name: str) -> None:
    digest = world.approve()
    result = world.verify(digest, environ={**world.environ, name: SECRET})
    assert status(result, "environment") == "FAIL"
    assert SECRET not in json.dumps(result.as_dict())


def test_change_during_verification_fails(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    digest = world.approve()
    original = ra.static_checks

    def mutate(manifest: dict[str, Any], lock_text: str) -> Any:
        checks = original(manifest, lock_text)
        (world.site / "httpx/__init__.py").write_bytes(b"swapped\n")
        return checks

    monkeypatch.setattr(ra, "static_checks", mutate)
    assert status(world.verify(digest), "toctou") == "FAIL"


def test_lock_replaced_during_verification_fails(world: World,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    digest = world.approve()
    original = ra.static_checks

    def mutate(manifest: dict[str, Any], lock_text: str) -> Any:
        checks = original(manifest, lock_text)
        world.lock.unlink()
        world.lock.write_text(LOCK_TEXT)
        return checks

    monkeypatch.setattr(ra, "static_checks", mutate)
    result = world.verify(digest)
    assert status(result, "toctou") == "FAIL" and "lock" in detail(result)


def test_secret_files_in_a_tree_appear_only_as_hashes(world: World) -> None:
    world.write(world.venv / "bin/.env", f"NOTION_API_KEY={SECRET}\n".encode())
    digest = world.approve()
    assert SECRET not in world.manifest_path.read_text()
    result = world.verify(digest)
    assert result.status == "PASS" and SECRET not in json.dumps(result.as_dict())


# --- the module cannot execute anything ----------------------------------------------------


def test_module_has_no_execution_or_network_code() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "argparse", "base64", "csv", "datetime", "hashlib",
                        "importlib", "io", "json", "os", "pwd", "re", "struct", "sys", "zipfile",
                        "pathlib", "typing"}
    forbidden = {"system", "popen", "posix_spawn", "posix_spawnp", "fork", "forkpty", "kill",
                 "killpg", "startfile", "subprocess", "socket", "ctypes", "eval", "exec"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in forbidden and not node.attr.startswith(
                ("execl", "execv", "spawn")), node.attr
        if isinstance(node, ast.Name):
            assert node.id not in forbidden, node.id
    # importlib only loads the fixed sibling scripts/cutover_readiness.py
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "spec_from_file_location"]
    assert len(calls) == 1


def test_expected_sys_path(world: World) -> None:
    manifest = world.generate()
    assert ra.expected_sys_path(manifest) == [
        f"{world.runtime}/lib/python314.zip", f"{world.runtime}/lib/python3.14",
        f"{world.runtime}/lib/python3.14/lib-dynload",
        f"{world.venv}/lib/python3.14/site-packages"]


# --- second-audit findings (F1-F7) ---------------------------------------------------------


def test_a_runtime_other_than_the_gates_fails_provenance(tmp_path: Path) -> None:
    # F1: a copy of the runtime elsewhere must not inherit the gate run of the real one.
    world = World(tmp_path)
    world.runtime = world.tmp / "copies" / "python"
    world.build()
    with pytest.raises(cr.Rejected, match="not the runtime the Cutover Safety Gate verifies"):
        world.generate()


def test_gate_runtime_is_the_gate_scripts_runtime() -> None:
    spec = importlib.util.spec_from_file_location("gate_for_r8",
                                                  REPO_ROOT / "scripts/verify_cutover_gate.py")
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    expected = (gate.RUNTIME_DIR / gate.ARCHIVE_ROOT).relative_to(Path.home())
    assert str(expected) == ra.GATE_RUNTIME_RELATIVE


def test_the_account_home_does_not_come_from_the_environment(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real function, not the fixture's synthetic account
    monkeypatch.setenv("HOME", "/tmp/elsewhere")
    import pwd

    assert str(ra.account_home()) == pwd.getpwuid(os.getuid()).pw_dir


@pytest.mark.parametrize("change", ["head", "edited", "extra", "missing"])
def test_the_verifier_checkout_must_be_the_source_commit(world: World, change: str) -> None:
    # F2: the source commit is checked against the checkout the verifier runs from.
    if change == "head":
        (world.checkout / ".git/HEAD").write_text("2" * 40 + "\n")
    elif change == "edited":
        (world.checkout / "src/mtg_notion_manager/cli.py").write_text("changed\n")
    elif change == "extra":
        world.write(world.checkout / "src/mtg_notion_manager/extra.py", b"x\n")
    else:
        (world.checkout / "src/mtg_notion_manager/cli.py").unlink()
    with pytest.raises(cr.Rejected, match="checkout"):
        world.generate()


def test_a_checkout_changed_after_approval_fails(world: World) -> None:
    digest = world.approve()
    (world.checkout / ".git/HEAD").write_text("ref: refs/heads/main\n")
    result = world.verify(digest)
    assert status(result, "build") == "FAIL" and "source commit" in detail(result)


@pytest.mark.parametrize("name", ["brotli.py", "evilpkg/__init__.py", "httpx/_added.py"])
def test_files_no_distribution_owns_fail_generation(world: World, name: str) -> None:
    # F3: a stray module (e.g. one an optional import would pick up) has no RECORD owner.
    world.write(world.site / name, b"x = 1\n")
    with pytest.raises(cr.Rejected, match="owned by no distribution"):
        world.generate()


def test_sourceless_pyc_fails_generation(world: World) -> None:
    world.write(world.site / "foo.pyc", b"\x00" * 16)
    world.extra_owned["foo.pyc"] = "httpx-0.28.1.dist-info"
    world.write_records()
    with pytest.raises(cr.Rejected, match="compiled cache"):
        world.generate()


def test_a_file_that_differs_from_its_record_fails_generation(world: World) -> None:
    (world.site / "idna/__init__.py").write_bytes(b"tampered\n")
    with pytest.raises(cr.Rejected, match="hash differs from RECORD"):
        world.generate()


def test_a_record_listing_a_missing_file_fails_generation(world: World) -> None:
    (world.site / "idna/__init__.py").unlink()
    with pytest.raises(cr.Rejected, match="lists a missing file"):
        world.generate()


@pytest.mark.parametrize("path, expected", [
    ("Dropbox/x", True), ("Dropbox (Team)/x", True), ("OneDrive - Org/x", True),
    ("Google Drive/x", True), ("Documents/venv", True), ("Desktop/venv", True),
    (".local/share/mtg-notion-manager/venvs/prod", False), ("Developer/venv", False),
])
def test_more_sync_providers_are_detected(path: str, expected: bool) -> None:
    # F6 (a heuristic: an unknown sync client is not detected; R8-19)
    assert ra.synced(str(ra.account_home() / path)) is expected
    assert ra.synced("/Volumes/GoogleDrive/My Drive/x") is True


def test_dyld_environment_load_command_is_refused(world: World) -> None:
    # F7
    path = world.runtime / "lib/python3.14/lib-dynload/_ssl.cpython-314-darwin.so"
    path.write_bytes(macho(others=((0x27, "DYLD_INSERT_LIBRARIES=/tmp/evil.dylib"),)))
    with pytest.raises(cr.Rejected, match="LC_DYLD_ENVIRONMENT"):
        world.generate()


@pytest.mark.parametrize("linker, ok", [("/usr/lib/dyld", True), ("/tmp/dyld", False)])
def test_only_the_system_dynamic_linker_is_accepted(world: World, linker: str, ok: bool) -> None:
    binary = macho(tail=b"interpreter", others=((0xE, linker),))
    (world.runtime / "bin/python3.14").write_bytes(binary)
    (world.venv / "bin/python3.14").write_bytes(binary)
    if ok:
        world.generate()
    else:
        with pytest.raises(cr.Rejected, match="dynamic linker"):
            world.generate()


def test_the_verifier_at_its_real_location_passes_the_location_rule(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    # Self-found defect: the verifier lives in its own checkout's scripts/, which the
    # repository rule would always refuse; only the synced-folder rule applies to it.
    if ra.synced(str(ra.HERE)):
        pytest.skip("this checkout is in a synced folder (the verifier rule refuses it)")
    monkeypatch.setattr(ra, "VERIFIER_DIR", ra.HERE)
    assert ra.check_verifier(ra.verifier_hashes()).status == "PASS"


def _report_with(world: World, gate5_base: str | None = None, commit: str = COMMIT) -> None:
    report = json.loads(world.report.read_text())
    report["metadata"]["commit"] = commit
    for gate in report["gates"]:
        if gate["gate"] == "5" and gate5_base is not None:
            gate["evidence"]["executable_prefix_base"][2] = gate5_base
    world.write_report(metadata=report["metadata"], gates=report["gates"])


def test_a_gate_run_that_verified_another_runtime_fails(world: World) -> None:
    # Second audit, minor 1: the gate's RUNTIME_DIR follows the gate's $HOME; gate 5 records
    # which runtime its venv really resolved to.
    _report_with(world, gate5_base=str(world.tmp / "elsewhere/python"))
    with pytest.raises(cr.Rejected, match="gate 5 base prefix"):
        world.generate()


def test_a_gate_run_without_the_gate5_record_fails(world: World) -> None:
    report = json.loads(world.report.read_text())
    for gate in report["gates"]:
        gate.pop("evidence", None)
    world.write_report(metadata=report["metadata"], gates=report["gates"])
    with pytest.raises(cr.Rejected, match="gate 5 base prefix"):
        world.generate()


@pytest.mark.parametrize("form", ["relative", "dot_relative", "empty", "export_tilde", "nul"])
def test_gate5_base_prefix_must_be_an_absolute_path(
        world: World, monkeypatch: pytest.MonkeyPatch, form: str) -> None:
    # Third audit, info (R8a verification closure): gate 5 records sys.base_prefix, which
    # CPython always reports as an absolute path. A relative value can only come from a
    # hand-made or exported report (--export-evidence writes "~/..."); it used to be resolved
    # against the verifier's working directory, so the result depended on the cwd. Each case
    # below picks a cwd that made the old check accept it. A NUL byte used to raise ValueError
    # outside the check (a crash instead of FAIL).
    values = {"relative": (world.runtime.parent, world.runtime.name),
              "dot_relative": (world.runtime.parent, "./" + world.runtime.name),
              "empty": (world.runtime, ""),
              "export_tilde": (world.tmp, "~/" + ra.GATE_RUNTIME_RELATIVE),
              "nul": (world.tmp, str(world.runtime) + "\0")}
    cwd, value = values[form]
    if form == "export_tilde":
        (world.tmp / "~").symlink_to(world.tmp)
    monkeypatch.chdir(cwd)
    _report_with(world, gate5_base=value)
    with pytest.raises(cr.Rejected, match="gate 5 base prefix"):
        world.generate()


@pytest.mark.parametrize("form", ["dotdot", "symlink"])
def test_an_absolute_gate5_prefix_is_compared_resolved(world: World, form: str) -> None:
    # Like the gate itself (gate 5 compares realpaths), an absolute prefix naming the same
    # directory through ".." or a symlink is the same runtime.
    if form == "dotdot":
        value = str(world.runtime.parent / "x" / ".." / world.runtime.name)
    else:
        link = world.tmp / "runtime-link"
        link.symlink_to(world.runtime)
        value = str(link)
    _report_with(world, gate5_base=value)
    world.generate()


@pytest.mark.parametrize("commit", ["2" * 40, None])
def test_a_gate_run_at_another_commit_fails(world: World, commit: Any) -> None:
    _report_with(world, commit=commit)
    with pytest.raises(cr.Rejected, match="another commit"):
        world.generate()


@pytest.mark.parametrize("gates", [["5"], [None], [{"gate": "5", "status": "PASS",
                                                    "evidence": "x"}]])
def test_malformed_gate_entries_fail_closed(world: World, gates: list[Any]) -> None:
    world.write_report(gates=gates)
    with pytest.raises(cr.Rejected, match="provenance"):
        world.generate()
