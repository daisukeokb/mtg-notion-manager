"""Phase 3H-R8a: runtime attestation, manifest schema 3 (read-only checks; no execution).

R8 drops the editable install from the production candidate: the production venv holds the
runtime-only dependency lock (requirements/prod-lock.txt) and an ordinary wheel of an approved
commit, outside every synced folder. The application code is then part of the venv tree, so
schema 3 pins two trees (runtime, venv) and binds them to where they came from:

* the source commit, through a ``git ls-tree -r <commit> -- src/mtg_notion_manager`` listing:
  every package file of the wheel must have the git blob id of the listed file, and the wheel
  must contain exactly the listed files;
* the wheel (sha256, and every file installed from it, byte for byte);
* the dependency lock (sha256; the installed distributions must be exactly the lock's pins,
  the project and pip);
* the runtime archive and the Cutover Safety Gate run that verified it (the gate report,
  pinned by sha256; every gate PASS; finished shortly before the manifest was generated);
* the verifier itself (sha256 of this file and of scripts/cutover_readiness.py).

Generating a manifest and trusting it are separate steps. ``generate`` refuses to write a
manifest from a state that fails any check, writes it once (never overwrites), and prints its
sha256. The manifest is trusted only when a human has recorded that sha256 somewhere this
machine's session cannot write, and gives it back to ``bootstrap``; without it the result is
UNVERIFIED, never PASS. A recorded hash does not make a manifest trustworthy if it was taken
from a compromised state (trust on first use): it is meaningful only right after the gate run.

The verifier's own trust: run it with the macOS system Python (``/usr/bin/python3 -I -B``)
from a clean clone of the approved commit outside any synced folder, after comparing the
sha256 of both scripts with ``git show <approved>:scripts/<name> | shasum -a 256`` by hand.
The self-check below only detects a verifier that changed between generation and
verification; a modified verifier could skip it (it cannot vouch for itself).

Nothing here starts the runtime under test. scripts/startup_observation.py (separate, because
it has to start a process) observes the real startup after a PASS.
PRODUCTION CUTOVER IS NOT AUTHORIZED.
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime
import hashlib
import importlib.util
import io
import json
import os
import pwd
import re
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_sibling(name: str) -> Any:
    """scripts/ is not a package, and ``-I`` keeps the script directory off sys.path: the
    sibling is loaded from its fixed path next to this file."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cr = _load_sibling("cutover_readiness")
PASS, FAIL, BLOCKED, UNVERIFIED = cr.PASS, cr.FAIL, cr.BLOCKED, cr.UNVERIFIED
Check, Rejected, BootstrapResult = cr.Check, cr.Rejected, cr.BootstrapResult
REPO_ROOT = cr.REPO_ROOT

MANIFEST_SCHEMA = "mtg-notion-manager/runtime-manifest/3"
TREES = ("runtime", "venv")
PROJECT = "mtg_notion_manager"
PROJECT_DIST = "mtg-notion-manager"
SOURCE_PREFIX = f"src/{PROJECT}/"
LOCK = REPO_ROOT / "requirements" / "prod-lock.txt"
PIP_LOCK = REPO_ROOT / "requirements" / "ci-pip-lock.txt"
GATE_SCRIPT = REPO_ROOT / "scripts" / "verify_cutover_gate.py"
#: The gate ids of scripts/verify_cutover_gate.py GATE_IDS (tested equal).
GATE_IDS = ("step0", "1", "2", "3", "4", "5", "6-7", "8")
#: The manifest must be generated right after the gate run (trust on first use).
MAX_GATE_AGE_SECONDS = 3600
#: Folders that a sync client can change without a local action (folded, see cr.fold).
SYNCED_MARKERS = ("/library/cloudstorage/", "/library/mobile documents/", "/volumes/googledrive/")
#: Folder names that sync clients use (folded; matched as a whole path component, or as its
#: start for "Dropbox (Team)" / "OneDrive - Org" style names).
SYNCED_COMPONENTS = ("dropbox", "onedrive", "google drive", "googledrive", "box", "box sync",
                     "icloud drive", "pcloud drive", "mega", "sync")
#: Folders below HOME that iCloud "Desktop & Documents" may sync in place.
SYNCED_HOME_FOLDERS = ("desktop", "documents")
#: The runtime that Cutover Safety Gate item 4 verifies, relative to the account's home
#: directory (scripts/verify_cutover_gate.py RUNTIME_DIR / ARCHIVE_ROOT; tested equal).
GATE_RUNTIME_RELATIVE = ".local/share/mtg-notion-manager/runtimes/cpython-3.14.10+20261026/python"
#: Libraries a native binary may load from outside the trees (the signed system).
SYSTEM_LIBRARIES = ("/usr/lib/", "/System/Library/")
WHEEL_NAME = re.compile(r"^mtg_notion_manager-([0-9][0-9A-Za-z.+!-]*)-py3-none-any\.whl$")
_LISTING_LINE = re.compile(r"^(100644|100755) blob ([0-9a-f]{40})\t(.+)$")
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^ \\]+) \\$")
_SHA1 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MANIFEST_KEYS = {"schema", "created_at", "python_version", "runtime_root", "venv",
                  "interpreter", "trees", "build", "provenance", "verifier"}
_BUILD_KEYS = {"source_commit", "source_listing_sha256", "wheel_name", "wheel_sha256",
               "wheel_files", "lock_sha256", "distributions"}
_PROVENANCE_KEYS = {"archive_sha256", "gate_report", "gate_report_sha256"}
_VERIFIER_KEYS = {"cutover_readiness_sha256", "runtime_attestation_sha256"}
#: dist-info files that pip rewrites or adds at install time (not compared with the wheel).
INSTALLER_FILES = ("RECORD", "INSTALLER", "REQUESTED", "direct_url.json")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def site_relative(python_version: str) -> str:
    return f"lib/python{'.'.join(python_version.split('.')[:2])}/site-packages"


def account_home() -> Path:
    """The account's home directory from the password database (not $HOME, which the caller
    controls)."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def synced(path: str) -> bool:
    """A heuristic (fail closed on the known names; an unknown sync client is not detected):
    a path in a sync client's folder, or in Desktop / Documents of the account's home."""
    home = cr.fold(os.path.realpath(account_home()))
    for variant in {cr.fold(os.path.realpath(path)), cr.fold(os.path.normpath(path))}:
        if any(marker in variant + "/" for marker in SYNCED_MARKERS):
            return True
        if any(part == name or part.startswith((name + " ", name + "-", name + "("))
               for part in variant.split("/") for name in SYNCED_COMPONENTS):
            return True
        if any(variant == f"{home}/{name}" or variant.startswith(f"{home}/{name}/")
               for name in SYNCED_HOME_FOLDERS):
            return True
    return False


def gate_runtime_root() -> str:
    return os.path.realpath(account_home() / GATE_RUNTIME_RELATIVE)


def inside_repository(path: str) -> bool:
    real = os.path.realpath(path)
    return cr._inside(Path(real), Path(os.path.realpath(REPO_ROOT)))


def location_problems(label: str, path: str) -> list[str]:
    problems = []
    if synced(path):
        problems.append(f"{label} is in a synced folder")
    if inside_repository(path):
        problems.append(f"{label} is inside the repository")
    return problems


def file_sha256(path: Path) -> str:
    return cr.read_pinned(path).sha256


# --- the source commit and the wheel -----------------------------------------------------


def git_blob_id(data: bytes) -> str:
    """The id git gives a file's content (sha1 of ``blob <size>\\0<content>``)."""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()  # noqa: S324 (git's id)


def parse_source_listing(text: str) -> dict[str, str]:
    """``git ls-tree -r <commit> -- src/mtg_notion_manager``: {path: blob id}. Only regular
    files below the package; anything else (a symlink, a submodule, another path) is Rejected."""
    listing: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        match = _LISTING_LINE.match(line)
        if not match:
            raise Rejected(f"source listing line {number}: not a regular-file blob entry")
        _, blob, path = match.groups()
        if not path.startswith(SOURCE_PREFIX) or not cr._relative_ok(path) or path in listing:
            raise Rejected(f"source listing line {number}: unexpected path {path!r}")
        listing[path] = blob
    if not listing:
        raise Rejected("source listing is empty")
    return listing


def read_wheel(data: bytes) -> dict[str, bytes]:
    """Every member of the wheel; Rejected for duplicate, absolute, ``..``, folded-colliding,
    directory-only or symlink members (a wheel is installed file by file)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Rejected("the wheel is not a zip archive") from None
    members: dict[str, bytes] = {}
    folded: set[str] = set()
    with archive:
        infos = archive.infolist()
        for info in infos:
            name = info.filename
            if name.endswith("/"):
                continue
            if not cr._relative_ok(name) or "\\" in name:
                raise Rejected(f"wheel member with an unsafe path: {name!r}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise Rejected(f"wheel member is a symlink: {name!r}")
            if name in members or cr.fold(name) in folded:
                raise Rejected(f"duplicate wheel member: {name!r}")
            folded.add(cr.fold(name))
            members[name] = archive.read(info)
    return members


def check_wheel_source(members: dict[str, bytes], listing: dict[str, str]) -> list[str]:
    """The package files of the wheel are exactly the listed source files, byte for byte."""
    problems = []
    package = {name: data for name, data in members.items()
               if not name.split("/", 1)[0].endswith(".dist-info")}
    outside = sorted(n for n in package if not n.startswith(f"{PROJECT}/"))
    if outside:
        problems.append(f"wheel files outside the package: {outside[:20]}")
    expected = {SOURCE_PREFIX + n[len(PROJECT) + 1:]: n for n in package if n not in outside}
    missing = sorted(set(listing) - set(expected))
    extra = sorted(set(expected) - set(listing))
    if missing:
        problems.append(f"listed source files not in the wheel: {missing[:20]}")
    if extra:
        problems.append(f"wheel files not in the source listing: {extra[:20]}")
    differ = sorted(path for path in set(listing) & set(expected)
                    if git_blob_id(package[expected[path]]) != listing[path])
    if differ:
        problems.append(f"wheel files that differ from the source commit: {differ[:20]}")
    return problems


def wheel_file_table(members: dict[str, bytes]) -> dict[str, str]:
    """The files the wheel installs into site-packages and their sha256 (the dist-info files
    pip rewrites are left out)."""
    return {name: hashlib.sha256(data).hexdigest() for name, data in sorted(members.items())
            if not (name.split("/", 1)[0].endswith(".dist-info")
                    and name.rsplit("/", 1)[-1] in INSTALLER_FILES)}


def check_installed_wheel(wheel_files: dict[str, str], venv_tree: dict[str, str],
                          site: str) -> list[str]:
    """What the venv holds for the project is exactly what the wheel installs (no compiled
    cache, nothing added)."""
    problems = []
    for name, digest in sorted(wheel_files.items()):
        if venv_tree.get(f"{site}/{name}") != digest:
            problems.append(f"installed file differs from the wheel: {name}")
    project_entries = {k[len(site) + 1:] for k in venv_tree
                       if k.startswith(f"{site}/{PROJECT}/")}
    wheel_package = {n for n in wheel_files if n.startswith(f"{PROJECT}/")}
    added = sorted(project_entries - wheel_package)
    if added:
        problems.append(f"project files not from the wheel: {added[:20]}")
    return problems[:40]


# --- the dependency lock -----------------------------------------------------------------


def parse_lock(text: str) -> dict[str, str]:
    """{canonical name: version} of a ``--require-hashes`` lock; every pin needs a hash."""
    pins: dict[str, str] = {}
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    current: str | None = None
    hashes = 0
    for line in lines:
        match = _PIN.match(line)
        if match:
            if current is not None and hashes == 0:
                raise Rejected(f"lock pin without a hash: {current}")
            name = canonical(match.group(1))
            if name in pins:
                raise Rejected(f"lock pins {name} twice")
            pins[name], current, hashes = match.group(2), name, 0
        elif re.fullmatch(r" +--hash=sha256:[0-9a-f]{64}( \\)?", line) and current is not None:
            hashes += 1
        else:
            raise Rejected(f"unexpected lock line: {line[:80]!r}")
    if current is None or hashes == 0:
        raise Rejected("lock is empty or its last pin has no hash")
    return pins


def installed_distributions(venv_tree: dict[str, str], site: str) -> dict[str, str]:
    """{canonical name: version} from the ``*.dist-info`` directories of site-packages."""
    found: dict[str, str] = {}
    for key in venv_tree:
        if not key.startswith(site + "/"):
            continue
        top = key[len(site) + 1:].split("/", 1)[0]
        if top.endswith(".dist-info"):
            name, _, version = top[:-len(".dist-info")].rpartition("-")
            if not name or not version:
                raise Rejected(f"unparseable dist-info directory: {top}")
            if canonical(name) in found and found[canonical(name)] != version:
                raise Rejected(f"two versions of {name} installed")
            found[canonical(name)] = version
    return found


def expected_distributions(lock_pins: dict[str, str], project_version: str,
                           pip_version: str) -> dict[str, str]:
    return {**lock_pins, PROJECT_DIST: project_version, "pip": pip_version}


def pinned_pip_version() -> str:
    pins = parse_lock(PIP_LOCK.read_text(encoding="utf-8"))
    if set(pins) != {"pip"}:
        raise Rejected(f"{PIP_LOCK.name} must pin pip only")
    return pins["pip"]


# --- editable installs, .pth files, compiled caches --------------------------------------


#: Arrays and objects open at the same time; a scalar has depth 0, ``[]`` depth 1. The deepest
#: real input so far is a gate report (12).
MAX_JSON_DEPTH = 100
_JSON_TOKEN = re.compile(r'\\.|["\[\]{}]', re.DOTALL)


def json_too_deep(text: str) -> bool:
    """Scanned before parsing: the parser's own limit follows the host's stack size on Python
    3.14. Exact up to the first syntax error, and the parser stops there."""
    depth, in_string = 0, False
    for match in _JSON_TOKEN.finditer(text):
        token = match.group()
        if token == '"':
            in_string = not in_string
        elif not in_string and token in ("[", "{"):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return True
        elif not in_string and token in ("]", "}"):
            depth -= 1
    return False


def load_json(text: bytes | str) -> Any:
    """The one parser for untrusted JSON: Rejected for anything that is not UTF-8 JSON, is
    nested deeper than MAX_JSON_DEPTH or holds a lone surrogate (it would raise in a later
    path lookup or when the result is printed)."""
    try:
        decoded = text if isinstance(text, str) else text.decode("utf-8")
        if json_too_deep(decoded):
            raise Rejected(f"JSON nested deeper than {MAX_JSON_DEPTH} levels")
        value = json.loads(decoded)
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise Rejected(f"not valid UTF-8 JSON ({type(exc).__name__})") from None
    return value


def install_problems(venv: Path, venv_tree: dict[str, str], site: str) -> list[str]:
    """Schema 3 accepts no .pth file, no editable install and no compiled cache in the venv
    (installed with --no-compile and run with -B: nothing executes or loads from a cache that
    a wheel did not ship)."""
    problems = []
    for key, value in sorted(venv_tree.items()):
        base = cr.fold(key.rsplit("/", 1)[-1])
        if base.endswith(".pth"):
            problems.append(f".pth file in the venv: {key}")
        elif base.startswith(("__editable__", "_editable_impl")):
            problems.append(f"editable-install file in the venv: {key}")
        elif key.startswith(site + "/") and ("/__pycache__/" in f"/{cr.fold(key)}"
                                             or base.endswith((".pyc", ".pyo"))):
            problems.append(f"compiled cache in site-packages: {key}")
        elif base == "direct_url.json" and key.startswith(site + "/"):
            try:
                pinned = cr.read_pinned(venv / key, cr.CONFIG_LIMIT, keep=True)
                record = load_json(pinned.data)
            except (Rejected, ValueError) as exc:  # a NUL in the path: ValueError
                problems.append(f"unreadable {key}: {exc}")
                continue
            if pinned.sha256 != value:
                problems.append(f"{key} is not the file pinned by the manifest")
            elif not isinstance(record, dict) or \
                    not isinstance(record.get("dir_info", {}), dict) or \
                    record.get("dir_info", {}).get("editable"):
                problems.append(f"editable install recorded in {key}")
    return problems[:40]


def _record_digest(value: str) -> str | None:
    """RECORD's ``sha256=<urlsafe base64, no padding>`` as hex; None if absent or another
    algorithm."""
    if not value.startswith("sha256="):
        return None
    encoded = value[len("sha256="):]
    try:
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except ValueError:
        return None
    return raw.hex() if len(raw) == 32 else None


def ownership_problems(venv: Path, venv_tree: dict[str, str], site: str) -> list[str]:
    """Every file in site-packages belongs to exactly the distributions whose RECORD lists it,
    with the sha256 RECORD gives (a stray module that would shadow an optional import, or a
    file added to a dependency's directory, has no owner). RECORD itself is pinned by the
    tree inventory; only RECORD may list itself without a hash."""
    problems: list[str] = []
    owned: set[str] = set()
    records = sorted(k for k in venv_tree if k.startswith(site + "/")
                     and k.count("/") == site.count("/") + 2
                     and k.split("/")[-2].endswith(".dist-info") and k.endswith("/RECORD"))
    for key in records:
        try:
            pinned = cr.read_pinned(venv / key, cr.CONFIG_LIMIT * 64, keep=True)
            rows = list(csv.reader(io.StringIO(pinned.data.decode("utf-8"))))
        except (Rejected, UnicodeDecodeError, csv.Error) as exc:
            problems.append(f"unreadable {key}: {exc}")
            continue
        if pinned.sha256 != venv_tree[key]:
            problems.append(f"{key} is not the file pinned by the manifest")
            continue
        for row in rows:
            if not row:
                continue
            if len(row) != 3:
                problems.append(f"{key}: malformed row")
                break
            path = os.path.normpath(os.path.join(site, row[0]))
            if path.startswith("../") or os.path.isabs(path):
                problems.append(f"{key}: path outside the venv: {row[0]!r}")
                continue
            if not path.startswith(site + "/"):
                if path not in venv_tree:  # e.g. ../../../bin/<script>
                    problems.append(f"{key}: lists a missing file: {row[0]!r}")
                continue
            if path in owned:
                problems.append(f"{key}: a file owned twice: {row[0]!r}")
            owned.add(path)
            digest = _record_digest(row[1])
            if path == key and not row[1]:
                continue
            if path not in venv_tree:
                problems.append(f"{key}: lists a missing file: {row[0]!r}")
            elif digest is None or venv_tree[path] != digest:
                problems.append(f"{key}: hash differs from RECORD: {row[0]!r}")
    unowned = sorted(k for k in venv_tree if k.startswith(site + "/") and k not in owned)
    if unowned:
        problems.append(f"files in site-packages owned by no distribution: {unowned[:20]}")
    return problems[:40]


# --- the source checkout the verifier runs from --------------------------------------------

#: The checkout the verifier runs from (a clean clone of the approved commit; tests point it
#: at a synthetic one).
SOURCE_ROOT = REPO_ROOT


def checkout_problems(build: dict[str, Any]) -> list[str]:
    """The verifier's own checkout must be the approved commit (detached HEAD), and the
    project files of the wheel must be byte for byte its src/mtg_notion_manager (no file more,
    none less; compiled caches of the checkout are ignored)."""
    problems = []
    try:
        head = cr.read_pinned(SOURCE_ROOT / ".git" / "HEAD", 128, keep=True).data
    except Rejected as exc:
        return [f"the verifier's checkout has no readable .git/HEAD: {exc}"]
    if head != (build["source_commit"] + "\n").encode():
        problems.append("the verifier's checkout is not the source commit (detached HEAD "
                        "expected)")
    package = SOURCE_ROOT / "src" / PROJECT
    try:
        tree = cr.walk_tree(package)
    except Rejected as exc:
        return problems + [str(exc)]
    checkout = {f"{PROJECT}/{k}": v for k, v in tree.entries.items()
                if "__pycache__" not in k.split("/") and not k.endswith(".pyc")}
    wheel = {k: v for k, v in build["wheel_files"].items() if k.startswith(f"{PROJECT}/")}
    if checkout != wheel:
        differ = sorted(set(checkout.items()) ^ set(wheel.items()))
        problems.append(f"the wheel's package files differ from the checkout: "
                        f"{sorted({k for k, _ in differ})[:20]}")
    return problems


# --- native binaries (Mach-O load commands, parsed without loading anything) ---------------

_MH = {b"\xcf\xfa\xed\xfe": ("<", 32), b"\xce\xfa\xed\xfe": ("<", 28),
       b"\xfe\xed\xfa\xcf": (">", 32), b"\xfe\xed\xfa\xce": (">", 28)}
_FAT = {b"\xca\xfe\xba\xbe": 20, b"\xca\xfe\xba\xbf": 32}
_LOAD_COMMANDS = {0xC: "load", 0x80000018: "weak", 0x8000001F: "reexport", 0x20: "lazy",
                  0x80000023: "upward"}
LC_RPATH = 0x8000001C
LC_LOAD_DYLINKER = 0xE
#: Load commands that change how dyld itself behaves; none is accepted.
LC_DYLD_ENVIRONMENT = 0x27
MAX_LOAD_COMMANDS = 4096


def is_native(data: bytes) -> bool:
    return data[:4] in _MH or data[:4] in _FAT


def _cstring(blob: bytes, offset: int) -> str:
    if not 0 <= offset < len(blob):
        raise Rejected("Mach-O string offset out of range")
    end = blob.find(b"\x00", offset)
    raw = blob[offset:] if end < 0 else blob[offset:end]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Rejected("Mach-O string is not UTF-8") from None


def macho_imports(data: bytes) -> tuple[list[str], list[str]]:
    """(dylib names, rpaths) of a Mach-O file or of every slice of a fat file; Rejected for
    anything that does not parse completely."""
    magic = data[:4]
    if magic in _FAT:
        size = _FAT[magic]
        if len(data) < 8:
            raise Rejected("truncated fat header")
        (count,) = struct.unpack(">I", data[4:8])
        if count == 0 or count > 64:
            raise Rejected("implausible fat slice count")
        dylibs: list[str] = []
        rpaths: list[str] = []
        for index in range(count):
            start = 8 + index * size
            entry = data[start:start + size]
            if len(entry) != size:
                raise Rejected("truncated fat slice table")
            if size == 20:
                _, _, offset, length, _ = struct.unpack(">iiIII", entry)
            else:
                _, _, offset, length, _, _ = struct.unpack(">iiQQII", entry)
            if offset + length > len(data) or data[offset:offset + 4] not in _MH:
                raise Rejected("fat slice out of range or not Mach-O")
            more = macho_imports(data[offset:offset + length])
            dylibs += more[0]
            rpaths += more[1]
        return dylibs, rpaths
    if magic not in _MH:
        raise Rejected("not a Mach-O file")
    order, header_size = _MH[magic]
    if len(data) < header_size:
        raise Rejected("truncated Mach-O header")
    _, _, _, _, ncmds, sizeofcmds, _ = struct.unpack(order + "IiiIIII", data[:28])
    if ncmds > MAX_LOAD_COMMANDS or header_size + sizeofcmds > len(data):
        raise Rejected("Mach-O load commands out of range")
    dylibs, rpaths = [], []
    position = header_size
    end = header_size + sizeofcmds
    for _ in range(ncmds):
        if position + 8 > end:
            raise Rejected("truncated Mach-O load command")
        command, size = struct.unpack(order + "II", data[position:position + 8])
        if size < 8 or position + size > end:
            raise Rejected("Mach-O load command size out of range")
        blob = data[position:position + size]
        if command == LC_DYLD_ENVIRONMENT:
            raise Rejected("Mach-O LC_DYLD_ENVIRONMENT is not accepted")
        if command == LC_LOAD_DYLINKER:
            if size < 12:
                raise Rejected("Mach-O load command too short")
            (offset,) = struct.unpack(order + "I", blob[8:12])
            if _cstring(blob, offset) != "/usr/lib/dyld":
                raise Rejected("Mach-O dynamic linker is not /usr/lib/dyld")
        elif command in _LOAD_COMMANDS or command == LC_RPATH:
            if size < 12:
                raise Rejected("Mach-O load command too short")
            (offset,) = struct.unpack(order + "I", blob[8:12])
            (rpaths if command == LC_RPATH else dylibs).append(_cstring(blob, offset))
        position += size
    if position != end:
        raise Rejected("Mach-O load commands do not fill sizeofcmds")
    return dylibs, rpaths


def native_problems(roots: dict[str, Path], trees: dict[str, dict[str, str]],
                    executable_dir: Path) -> list[str]:
    """Every native binary of the trees may load only the signed system libraries or a file
    that one of the trees lists (@loader_path, @executable_path and @rpath resolved; an rpath
    must itself resolve to a directory inside a tree). Unknown or unresolvable: FAIL."""
    listed = {os.path.normpath(str(roots[name] / key)) for name in trees for key in trees[name]}
    tree_roots = [roots[name] for name in trees]
    problems = []
    for name in trees:
        for key, value in sorted(trees[name].items()):
            if value.startswith(cr.SYMLINK):
                continue
            path = roots[name] / key
            try:
                pinned = cr.read_pinned(path, keep=True)
            except Rejected as exc:
                problems.append(str(exc))
                continue
            if pinned.sha256 != value or not is_native(pinned.data):
                continue
            try:
                dylibs, rpaths = macho_imports(pinned.data)
            except Rejected as exc:
                problems.append(f"{name}:{key}: {exc}")
                continue
            loader = path.parent

            def resolve(reference: str, loader: Path = loader) -> str | None:
                for prefix, base in (("@loader_path/", loader),
                                     ("@executable_path/", executable_dir)):
                    if reference.startswith(prefix):
                        return os.path.normpath(str(base / reference[len(prefix):]))
                return reference if reference.startswith("/") else None

            bases = []
            for rpath in rpaths:
                resolved = resolve(rpath)
                if resolved is None or not any(cr._inside(Path(resolved), r) for r in tree_roots):
                    if resolved is None or not resolved.startswith(SYSTEM_LIBRARIES):
                        problems.append(f"{name}:{key}: rpath outside the trees: {rpath}")
                    continue
                bases.append(resolved)
            for dylib in dylibs:
                if dylib.startswith(SYSTEM_LIBRARIES) and ".." not in dylib.split("/"):
                    continue
                if dylib.startswith("@rpath/"):
                    candidates = [os.path.normpath(os.path.join(b, dylib[len("@rpath/"):]))
                                  for b in bases]
                else:
                    resolved = resolve(dylib)
                    candidates = [resolved] if resolved else []
                if not any(c in listed for c in candidates):
                    problems.append(f"{name}:{key}: loads an unlisted or unknown library: "
                                    f"{dylib}")
    return problems[:40]


# --- provenance: the gate run ------------------------------------------------------------


def _timestamp(value: Any) -> datetime.datetime:
    if not isinstance(value, str):
        raise Rejected("timestamp is not a string")
    try:
        parsed = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        raise Rejected(f"unparseable timestamp: {value!r}") from None
    return parsed.replace(tzinfo=datetime.timezone.utc)


def check_gate_report(provenance: dict[str, Any], created_at: str, runtime_root: str,
                      source_commit: str | None = None) -> Check:
    """PASS: the manifest names the archive verified by the Cutover Safety Gate and a report
    of a gate run (pinned by sha256) with every gate and the rollback precondition PASS, made
    by the gate script of this checkout, that finished before the manifest was generated and
    at most MAX_GATE_AGE_SECONDS earlier. The attestation (gate 3) is the gate's; this only
    checks that the recorded run is complete and consistent. Nothing recorded: UNVERIFIED."""
    archive = provenance.get("archive_sha256")
    report_path = provenance.get("gate_report")
    if runtime_root != gate_runtime_root():
        return Check("provenance", FAIL, "the manifest's runtime is not the runtime the Cutover "
                                         "Safety Gate verifies (scripts/verify_cutover_gate.py "
                                         "RUNTIME_DIR)")
    if archive is None or report_path is None:
        return Check("provenance", UNVERIFIED, "no archive or gate report recorded")
    if archive != cr.VERIFIED_ARCHIVE_SHA256:
        return Check("provenance", FAIL, "archive sha256 is not the archive verified by the "
                                         "Cutover Safety Gate")
    if not isinstance(report_path, str) or not os.path.isabs(report_path):
        return Check("provenance", FAIL, "gate report must be an absolute path")
    try:
        pinned = cr.read_pinned(Path(report_path), cr.CONFIG_LIMIT * 64, keep=True)
        report = load_json(pinned.data)
    except (Rejected, ValueError) as exc:  # a NUL in the path: ValueError
        return Check("provenance", FAIL, f"gate report not readable: {exc}")
    if pinned.sha256 != provenance.get("gate_report_sha256"):
        return Check("provenance", FAIL, "gate report sha256 differs from the manifest")
    try:
        metadata, gates = report["metadata"], report["gates"]
        recorded_archive = metadata["archive"]["sha256"]
        statuses = [(g["gate"], g["status"]) for g in gates]
        resolved = [g.get("evidence", {}).get("executable_prefix_base") for g in gates
                    if g["gate"] == "5"]
        gate_commit = metadata.get("commit")
        rollback = report["rollback_readiness"]["status"]
        finished = _timestamp(metadata["finished_at"])
        created = _timestamp(created_at)
        script = metadata["script_sha256"]
    except (KeyError, TypeError, AttributeError, Rejected) as exc:
        return Check("provenance", FAIL, f"gate report is incomplete: {exc}")
    if recorded_archive != archive:
        return Check("provenance", FAIL, "gate report verified another archive")
    if [gate for gate, _ in statuses] != list(GATE_IDS) or \
            any(status != PASS for _, status in statuses) or rollback != PASS:
        return Check("provenance", FAIL, "gate report does not record every gate PASS")
    # Gate 5 records the base prefix its venv resolved to: the runtime the gate verified,
    # whatever $HOME the gate ran with. It must be the manifest's runtime. sys.base_prefix is
    # always absolute: a relative value (a hand-made or exported report) would be resolved
    # against this process's cwd, and a NUL byte would make realpath raise.
    if len(resolved) != 1 or not isinstance(resolved[0], list) or len(resolved[0]) != 3 or \
            not isinstance(resolved[0][2], str) or not os.path.isabs(resolved[0][2]) or \
            "\0" in resolved[0][2] or os.path.realpath(resolved[0][2]) != runtime_root:
        return Check("provenance", FAIL, "the gate run did not verify the manifest's runtime "
                                         "(gate 5 base prefix)")
    if source_commit is not None and gate_commit != source_commit:
        return Check("provenance", FAIL, "the gate run was made at another commit than the "
                                         "source commit")
    try:
        gate_script = file_sha256(GATE_SCRIPT)
    except Rejected as exc:
        return Check("provenance", FAIL, str(exc))
    if script != gate_script:
        return Check("provenance", FAIL, "gate report was made by another gate script")
    age = (created - finished).total_seconds()
    if not 0 <= age <= MAX_GATE_AGE_SECONDS:
        return Check("provenance", FAIL, f"manifest generated {age:.0f}s after the gate run "
                                         f"(must be 0..{MAX_GATE_AGE_SECONDS}s)")
    return Check("provenance", PASS, f"gate run (report sha256 {pinned.sha256}) PASS for the "
                                     "verified archive; the attestation is the gate's")


# --- the verifier ------------------------------------------------------------------------


def verifier_hashes() -> dict[str, str]:
    return {"cutover_readiness_sha256": file_sha256(HERE / "cutover_readiness.py"),
            "runtime_attestation_sha256": file_sha256(HERE / "runtime_attestation.py")}


#: Where the verifier runs from (its location is checked; tests point it at a scratch copy).
VERIFIER_DIR = HERE


def check_verifier(recorded: dict[str, Any]) -> Check:
    # Only the synced-folder rule: the verifier is always inside its own checkout.
    if synced(str(VERIFIER_DIR)):
        return Check("verifier", FAIL, "the verifier is in a synced folder: run it from a clean "
                                       "clone outside synced folders")
    try:
        current = verifier_hashes()
    except Rejected as exc:
        return Check("verifier", FAIL, str(exc))
    if current != recorded:
        return Check("verifier", FAIL, "the verifier differs from the one that generated the "
                                       "manifest")
    return Check("verifier", PASS, "unchanged since generation (compare these hashes with the "
                                   f"approved commit by hand): {current}")


# --- manifest ----------------------------------------------------------------------------


def validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise Rejected(f"manifest keys must be exactly {sorted(_MANIFEST_KEYS)}")
    if manifest["schema"] != MANIFEST_SCHEMA:
        raise Rejected(f"manifest schema is not {MANIFEST_SCHEMA}")
    if not isinstance(manifest["python_version"], str) or not isinstance(manifest["created_at"],
                                                                           str):
        raise Rejected("manifest python_version and created_at must be strings")
    for key in ("runtime_root", "venv"):
        value = manifest[key]
        if not isinstance(value, str) or not os.path.isabs(value) \
                or value != os.path.normpath(value) or "//" in value or "\0" in value:
            raise Rejected(f"manifest {key} must be a normalized absolute path")
    interpreter = manifest["interpreter"]
    if not (isinstance(interpreter, dict) and set(interpreter) == {"path", "sha256"}
            and cr._relative_ok(interpreter["path"]) and isinstance(interpreter["sha256"], str)
            and _SHA256.fullmatch(interpreter["sha256"])):
        raise Rejected("manifest interpreter must be a relative path and a sha256")
    trees = manifest["trees"]
    if not isinstance(trees, dict) or set(trees) != set(TREES):
        raise Rejected(f"manifest trees must be exactly {list(TREES)}")
    for name in TREES:
        if not isinstance(trees[name], dict):
            raise Rejected(f"manifest tree {name} must be an object")
        for relative, value in trees[name].items():
            if not cr._relative_ok(relative) or not isinstance(value, str) or not (
                    _SHA256.fullmatch(value) or value.startswith(cr.SYMLINK)):
                raise Rejected(f"manifest tree {name}: invalid entry {relative!r}")
    build = manifest["build"]
    if not isinstance(build, dict) or set(build) != _BUILD_KEYS:
        raise Rejected(f"manifest build keys must be exactly {sorted(_BUILD_KEYS)}")
    if not (isinstance(build["source_commit"], str) and _SHA1.fullmatch(build["source_commit"])):
        raise Rejected("manifest build source_commit must be a full commit id")
    for key in ("source_listing_sha256", "wheel_sha256", "lock_sha256"):
        if not (isinstance(build[key], str) and _SHA256.fullmatch(build[key])):
            raise Rejected(f"manifest build {key} must be a sha256")
    if not (isinstance(build["wheel_name"], str) and WHEEL_NAME.match(build["wheel_name"])):
        raise Rejected("manifest build wheel_name is not a wheel of the project")
    for key in ("wheel_files", "distributions"):
        if not isinstance(build[key], dict) or not build[key] or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in build[key].items()):
            raise Rejected(f"manifest build {key} must be a non-empty object of strings")
    if not isinstance(manifest["provenance"], dict) or \
            set(manifest["provenance"]) != _PROVENANCE_KEYS:
        raise Rejected(f"manifest provenance keys must be exactly {sorted(_PROVENANCE_KEYS)}")
    if not isinstance(manifest["verifier"], dict) or set(manifest["verifier"]) != _VERIFIER_KEYS:
        raise Rejected(f"manifest verifier keys must be exactly {sorted(_VERIFIER_KEYS)}")
    return manifest


def build_problems(manifest: dict[str, Any], lock_text: str) -> list[str]:
    """The manifest's build record against the venv inventory and the lock of this checkout."""
    build, venv_tree = manifest["build"], manifest["trees"]["venv"]
    site = site_relative(manifest["python_version"])
    problems = []
    if hashlib.sha256(lock_text.encode("utf-8")).hexdigest() != build["lock_sha256"]:
        problems.append("the dependency lock differs from the one recorded in the manifest")
    try:
        pins = parse_lock(lock_text)
        expected = expected_distributions(pins, WHEEL_NAME.match(build["wheel_name"]).group(1),
                                          pinned_pip_version())
        installed = installed_distributions(venv_tree, site)
    except Rejected as exc:
        return problems + [str(exc)]
    if installed != expected or build["distributions"] != expected:
        diff = sorted(set(installed.items()) ^ set(expected.items()))
        problems.append(f"installed distributions differ from the lock: {diff[:20]}")
    problems += check_installed_wheel(build["wheel_files"], venv_tree, site)
    return problems


def generate(runtime_root: Path, venv: Path, wheel: Path, source_commit: str,
             source_listing: Path, gate_report: Path, lock: Path = LOCK,
             python_version: str = cr.KNOWN_VERSIONS[0],
             now: datetime.datetime | None = None) -> dict[str, Any]:
    """Build a schema-3 manifest from the current state; Rejected (nothing written) if any
    check that does not need the manifest's own trust fails. It records; it does not trust."""
    created = (now or datetime.datetime.now(datetime.timezone.utc)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")
    runtime_text, venv_text = str(runtime_root), str(venv)
    problems = location_problems("runtime_root", runtime_text) + \
        location_problems("venv", venv_text)
    for label, path in (("runtime_root", runtime_text), ("venv", venv_text)):
        if not os.path.isabs(path) or os.path.normpath(path) != path or \
                os.path.realpath(path) != path:
            problems.append(f"{label} must be an absolute, normalized path without symlinks")
    if not _SHA1.fullmatch(source_commit):
        problems.append("source commit must be a full commit id")
    if problems:
        raise Rejected("; ".join(problems))
    wheel_pinned = cr.read_pinned(wheel, keep=True)
    if not WHEEL_NAME.match(wheel.name):
        raise Rejected(f"not a wheel of the project: {wheel.name}")
    members = read_wheel(wheel_pinned.data)
    listing_pinned = cr.read_pinned(source_listing, cr.CONFIG_LIMIT * 16, keep=True)
    try:
        listing = parse_source_listing(listing_pinned.data.decode("utf-8"))
    except UnicodeDecodeError:
        raise Rejected("source listing is not UTF-8") from None
    problems += check_wheel_source(members, listing)
    lock_pinned = cr.read_pinned(lock, cr.CONFIG_LIMIT * 16, keep=True)
    lock_text = lock_pinned.data.decode("utf-8")
    trees = {"runtime": cr.walk_tree(runtime_root).entries, "venv": cr.walk_tree(venv).entries}
    major_minor = ".".join(python_version.split(".")[:2])
    interpreter_path = f"bin/python{major_minor}"
    if not _SHA256.fullmatch(trees["venv"].get(interpreter_path, "")):
        raise Rejected(f"the venv has no {interpreter_path}")
    report_pinned = cr.read_pinned(gate_report, cr.CONFIG_LIMIT * 64)
    manifest = {
        "schema": MANIFEST_SCHEMA, "created_at": created, "python_version": python_version,
        "runtime_root": runtime_text, "venv": venv_text,
        "interpreter": {"path": interpreter_path,
                        "sha256": trees["venv"][interpreter_path]},
        "trees": trees,
        "build": {"source_commit": source_commit,
                  "source_listing_sha256": listing_pinned.sha256,
                  "wheel_name": wheel.name, "wheel_sha256": wheel_pinned.sha256,
                  "wheel_files": wheel_file_table(members),
                  "lock_sha256": lock_pinned.sha256, "distributions": {}},
        "provenance": {"archive_sha256": cr.VERIFIED_ARCHIVE_SHA256,
                       "gate_report": str(gate_report),
                       "gate_report_sha256": report_pinned.sha256},
        "verifier": verifier_hashes(),
    }
    try:
        manifest["build"]["distributions"] = expected_distributions(
            parse_lock(lock_text), WHEEL_NAME.match(wheel.name).group(1), pinned_pip_version())
    except Rejected as exc:
        problems.append(str(exc))
    checks = [check_gate_report(manifest["provenance"], created, runtime_text,
                                source_commit)] + \
        static_checks(manifest, lock_text)
    if all(c.status == PASS for c in checks):
        checks += cr.check_startup_paths(runtime_root, venv, [runtime_root, venv], major_minor)[0]
    problems += [f"{c.name}: {c.detail}" for c in checks if c.status != PASS]
    if problems:
        raise Rejected("refusing to generate a manifest: " + "; ".join(problems[:40]))
    return manifest


def write_manifest(path: Path, manifest: dict[str, Any]) -> str:
    """Write once (never overwrite), owner-only; return the sha256 of the bytes written."""
    data = (json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return hashlib.sha256(data).hexdigest()


def static_checks(manifest: dict[str, Any], lock_text: str) -> list[Check]:
    """The checks that read only the manifest, the trees on disk and this checkout (shared by
    generation and verification): layout, location, build record, installs, native code."""
    runtime, venv = Path(manifest["runtime_root"]), Path(manifest["venv"])
    checks = [cr.check_runtime_layout(manifest, venv, TREES)]
    if checks[-1].status != PASS:
        return checks
    location = location_problems("runtime_root", str(runtime)) + \
        location_problems("venv", str(venv))
    checks.append(Check("location", FAIL if location else PASS,
                        "; ".join(location) or "outside synced folders and the repository"))
    problems = build_problems(manifest, lock_text) + checkout_problems(manifest["build"])
    checks.append(Check("build", FAIL if problems else PASS, "; ".join(problems) or
                        f"wheel {manifest['build']['wheel_name']} from "
                        f"{manifest['build']['source_commit']}, lock "
                        f"{manifest['build']['lock_sha256']}"))
    site = site_relative(manifest["python_version"])
    problems = install_problems(venv, manifest["trees"]["venv"], site) + \
        ownership_problems(venv, manifest["trees"]["venv"], site)
    checks.append(Check("installs", FAIL if problems else PASS, "; ".join(problems) or
                        "no .pth, editable install or compiled cache in the venv"))
    roots = {"runtime": runtime, "venv": venv}
    problems = native_problems(roots, manifest["trees"],
                               venv / Path(manifest["interpreter"]["path"]).parent)
    checks.append(Check("native", FAIL if problems else PASS, "; ".join(problems) or
                        "every native binary loads system or listed libraries only"))
    return checks


def expected_sys_path(manifest: dict[str, Any]) -> list[str]:
    """The sys.path getpath and site.py build for ``-I`` in this layout (no .pth is accepted):
    the stdlib zip (listed although absent), the stdlib, lib-dynload, the venv site-packages."""
    major_minor = ".".join(manifest["python_version"].split(".")[:2])
    runtime, venv = manifest["runtime_root"], manifest["venv"]
    return [f"{runtime}/lib/python{major_minor.replace('.', '')}.zip",
            f"{runtime}/lib/python{major_minor}",
            f"{runtime}/lib/python{major_minor}/lib-dynload",
            f"{venv}/{site_relative(manifest['python_version'])}"]


def verify(manifest_path: Path, expected_manifest_sha256: str | None, requested_python: str,
           environ: dict[str, str], lock: Path = LOCK) -> BootstrapResult:
    """Schema-3 bootstrap verification; read-only, before the runtime is ever started."""
    checks: list[Check] = []

    def stop(name: str, status: str, detail: str) -> BootstrapResult:
        checks.append(Check(name, status, detail))
        return BootstrapResult(cr.overall(checks), checks)

    try:
        manifest_file = cr.read_pinned(manifest_path, cr.CONFIG_LIMIT * 256, keep=True)
    except Rejected as exc:
        return stop("manifest_present", FAIL, f"missing expected manifest: {exc}")
    if expected_manifest_sha256 is None:
        checks.append(Check("manifest_integrity", UNVERIFIED,
                            "no independently recorded manifest sha256 was given (the manifest "
                            "is generated, not approved)"))
    elif manifest_file.sha256 != expected_manifest_sha256:
        return stop("manifest_integrity", FAIL, "manifest sha256 differs from the recorded value")
    else:
        checks.append(Check("manifest_integrity", PASS, manifest_file.sha256))
    try:
        manifest = validate_manifest(load_json(manifest_file.data))
    except (Rejected, ValueError) as exc:
        return stop("manifest_schema", FAIL, str(exc))
    checks.append(Check("manifest_schema", PASS, MANIFEST_SCHEMA))
    checks.append(check_verifier(manifest["verifier"]))
    if checks[-1].status != PASS:
        return BootstrapResult(cr.overall(checks), checks)
    checks.append(check_gate_report(manifest["provenance"], manifest["created_at"],
                                    manifest["runtime_root"], manifest["build"]["source_commit"]))

    runtime, venv = Path(manifest["runtime_root"]), Path(manifest["venv"])
    expected_python = venv / manifest["interpreter"]["path"]
    if not os.path.isabs(requested_python) or Path(requested_python) != expected_python:
        return stop("interpreter_path", FAIL, f"unexpected Python path: {requested_python}")
    checks.append(Check("interpreter_path", PASS, str(expected_python)))
    try:
        interpreter = cr.read_pinned(expected_python)
    except Rejected as exc:
        return stop("interpreter_integrity", FAIL, str(exc))
    if interpreter.sha256 != manifest["interpreter"]["sha256"] or \
            manifest["trees"]["venv"].get(manifest["interpreter"]["path"]) != interpreter.sha256:
        return stop("interpreter_integrity", FAIL, "executable hash mismatch")
    checks.append(Check("interpreter_integrity", PASS, interpreter.sha256))

    roots = {"runtime": runtime, "venv": venv}
    walked: dict[str, Any] = {}
    problems: list[str] = []
    for name in TREES:
        try:
            walked[name] = cr.walk_tree(roots[name])
        except Rejected as exc:
            problems.append(f"{name}: {exc}")
            continue
        problems += cr.compare_tree(name, manifest["trees"][name], walked[name])
    if problems:
        return stop("tree_inventory", FAIL, "; ".join(problems))
    checks.append(Check("tree_inventory", PASS, ", ".join(
        f"{name} {len(walked[name].entries)} entries" for name in TREES)))

    try:
        lock_file = cr.read_pinned(lock, cr.CONFIG_LIMIT * 16, keep=True)
        lock_text = lock_file.data.decode("utf-8")
    except (Rejected, UnicodeDecodeError) as exc:
        return stop("build", FAIL, f"dependency lock not readable: {exc}")
    for check in static_checks(manifest, lock_text):
        checks.append(check)
        if check.status != PASS:
            return BootstrapResult(cr.overall(checks), checks)

    major_minor = ".".join(manifest["python_version"].split(".")[:2])
    path_checks, _ = cr.check_startup_paths(runtime, venv, list(roots.values()), major_minor)
    checks.extend(path_checks)
    if path_checks[-1].status != PASS:
        return BootstrapResult(cr.overall(checks), checks)

    injected = cr.injected_variables(environ)
    if injected:
        return stop("environment", FAIL, f"unexpected environment variables: {injected}")
    checks.append(Check("environment", PASS, "no PYTHON*/DYLD_*/LD_*/NOTION_*/PIP_* variable"))

    changed = []
    for name in TREES:
        try:
            again = cr.walk_tree(roots[name])
        except Rejected as exc:
            changed.append(f"{name}: {exc}")
            continue
        if again.identities != walked[name].identities or again.entries != walked[name].entries:
            changed.append(name)
    if not cr._same_file(manifest_path, manifest_file):
        changed.append("the manifest")
    if not cr._same_file(lock, lock_file):
        changed.append("the dependency lock")
    try:
        if verifier_hashes() != manifest["verifier"]:
            changed.append("the verifier")
        if [c.status for c in checks if c.name == "provenance"] == [PASS] and file_sha256(
                Path(manifest["provenance"]["gate_report"])) != \
                manifest["provenance"]["gate_report_sha256"]:
            changed.append("the gate report")
    except Rejected:
        changed.append("the verifier or the gate report")
    if changed:
        return stop("toctou", FAIL, f"changed after it was verified: {changed}")
    checks.append(Check("toctou", PASS, "trees, manifest, lock, verifier and gate report "
                                        "unchanged at the end"))
    return BootstrapResult(cr.overall(checks), checks, manifest)


# --- command line -------------------------------------------------------------------------


def main(argv: list[str], environ: dict[str, str] | None = None) -> int:
    environ = dict(os.environ if environ is None else environ)
    parser = argparse.ArgumentParser(description="Phase 3H-R8a runtime attestation (schema 3)")
    sub = parser.add_subparsers(dest="action", required=True)
    gen = sub.add_parser("generate")
    for name in ("--runtime", "--venv", "--wheel", "--source-listing", "--gate-report", "--out"):
        gen.add_argument(name, type=Path, required=True)
    gen.add_argument("--source-commit", required=True)
    ver = sub.add_parser("bootstrap")
    ver.add_argument("--manifest", type=Path, required=True)
    ver.add_argument("--manifest-sha256")
    ver.add_argument("--python", required=True)
    for p in (gen, ver):
        p.add_argument("--lock", type=Path, default=LOCK,
                       help="the dependency lock (default requirements/prod-lock.txt; its "
                            "sha256 is bound in the manifest)")
    args = parser.parse_args(argv)
    if args.action == "generate":
        try:
            manifest = generate(args.runtime, args.venv, args.wheel, args.source_commit,
                                args.source_listing, args.gate_report, lock=args.lock)
            digest = write_manifest(args.out, manifest)
        except (Rejected, OSError) as exc:
            print(json.dumps({"status": FAIL, "detail": str(exc)}, indent=2, ensure_ascii=False))
            return 1
        print(json.dumps({"status": "GENERATED_NOT_APPROVED", "manifest": str(args.out),
                          "manifest_sha256": digest, "verifier": manifest["verifier"],
                          "next": "record manifest_sha256 outside this machine's session, "
                                  "then run bootstrap with --manifest-sha256"}, indent=2))
        return 2
    result = verify(args.manifest, args.manifest_sha256, args.python, environ, lock=args.lock)
    report = result.as_dict()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] == PASS else (1 if report["status"] == FAIL else 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
