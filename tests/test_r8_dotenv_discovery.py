"""Phase 3H-R8a: how python-dotenv's automatic ``.env`` discovery really behaves for the
project's ``Config.load()`` - measured with the installed library and the real config module,
copied into synthetic layouts in a temporary directory (synthetic values only; no real
``.env`` is read).

Findings these tests pin down (and that R8 relies on):

* with a normal (non-editable) install, ``load_dotenv()`` without a path searches upward from
  the directory of ``mtg_notion_manager/config.py`` - through the venv into HOME and up to
  ``/`` - not from the working directory, for ``python -m`` and console-script style starts;
* only a start without a ``__main__`` file (``python -c``, a REPL) or under a tracer searches
  from the working directory;
* an editable install searches from the checkout (finds the repository's ``.env``);
* a stray ``.env`` cannot replace a variable that is already set, but it adds missing ones;
* ``PYTHON_DOTENV_DISABLED=1`` (which the launch plan sets) stops every form of discovery.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_cutover_readiness_bootstrap import cr

REPO_ROOT = Path(__file__).resolve().parent.parent
dotenv = pytest.importorskip("dotenv")

PROBE = """\
import json, os
from mtg_notion_manager.config import Config
try:
    Config.load()
except Exception as exc:
    pass
print(json.dumps({k: os.environ.get(k) for k in
                  ("NOTION_API_KEY", "NOTION_CARD_DATA_SOURCE_ID")}))
"""


class Layout:
    def __init__(self, tmp: Path, editable: bool = False) -> None:
        self.base = Path(os.path.realpath(tmp))
        for ancestor in self.base.parents:
            if (ancestor / ".env").exists():
                pytest.skip(f"an ancestor of the temporary directory has a .env: {ancestor}")
        self.home = self.base / "home"
        self.work = self.base / "work"
        self.work.mkdir(parents=True)
        if editable:
            self.repo = self.home / "Library/CloudStorage/Drive/mtg-notion-manager"
            self.site = self.repo / "src"
        else:
            self.site = self.home / ".local/share/mtg-notion-manager/venvs/prod" \
                / "lib/python3.14/site-packages"
        package = self.site / "mtg_notion_manager"
        package.mkdir(parents=True)
        for name in ("__init__.py", "config.py", "exceptions.py"):
            shutil.copy2(REPO_ROOT / "src/mtg_notion_manager" / name, package / name)
        shutil.copytree(Path(dotenv.__file__).parent, self.site / "dotenv",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.site / "r8_dotenv_probe.py").write_text(PROBE, encoding="utf-8")
        self.entry = self.site.parent / "bin-entry.py"
        self.entry.write_text(f"import sys\nsys.path.insert(0, {str(self.site)!r})\n"
                              "import r8_dotenv_probe\n", encoding="utf-8")

    def dotenv_at(self, directory: Path, **values: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()),
                                        encoding="utf-8")

    def run(self, mode: str, **extra: str) -> dict[str, str | None]:
        site = str(self.site)
        if mode == "module":  # python -m: __main__ has a file
            argv = ["-c", f"import runpy, sys; sys.path.insert(0, {site!r}); "
                          "runpy.run_module('r8_dotenv_probe', run_name='__main__', "
                          "alter_sys=True)"]
        elif mode == "script":  # a console-script style entry file
            argv = [str(self.entry)]
        else:  # python -c: no __main__ file
            argv = ["-c", f"import sys; sys.path.insert(0, {site!r}); import r8_dotenv_probe"]
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", **extra}
        result = subprocess.run([sys.executable, "-I", "-B", "-S", *argv], env=env,
                                cwd=str(self.work), capture_output=True, text=True, timeout=60,
                                check=False)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    return Layout(tmp_path)


@pytest.mark.parametrize("mode", ["module", "script"])
def test_normal_install_searches_from_the_package_not_the_working_directory(
        layout: Layout, mode: str) -> None:
    layout.dotenv_at(layout.work, NOTION_API_KEY="synthetic-cwd")
    assert layout.run(mode)["NOTION_API_KEY"] is None
    layout.dotenv_at(layout.home, NOTION_API_KEY="synthetic-home-ancestor")
    assert layout.run(mode)["NOTION_API_KEY"] == "synthetic-home-ancestor"


def test_a_start_without_a_main_file_searches_the_working_directory(layout: Layout) -> None:
    layout.dotenv_at(layout.work, NOTION_API_KEY="synthetic-cwd")
    layout.dotenv_at(layout.home, NOTION_API_KEY="synthetic-home-ancestor")
    assert layout.run("command")["NOTION_API_KEY"] == "synthetic-cwd"


def test_the_nearest_ancestor_wins(layout: Layout) -> None:
    layout.dotenv_at(layout.home, NOTION_API_KEY="synthetic-home-ancestor")
    layout.dotenv_at(layout.site.parent.parent.parent, NOTION_API_KEY="synthetic-venv")
    assert layout.run("module")["NOTION_API_KEY"] == "synthetic-venv"


def test_editable_install_finds_the_checkouts_env(tmp_path: Path) -> None:
    layout = Layout(tmp_path, editable=True)
    layout.dotenv_at(layout.repo, NOTION_API_KEY="synthetic-repository")
    assert layout.run("module")["NOTION_API_KEY"] == "synthetic-repository"


def test_a_stray_env_adds_missing_variables_but_does_not_replace_set_ones(
        layout: Layout) -> None:
    layout.dotenv_at(layout.home, NOTION_API_KEY="synthetic-stray",
                     NOTION_CARD_DATA_SOURCE_ID="0" * 32)
    seen = layout.run("module", NOTION_API_KEY="synthetic-configured")
    assert seen == {"NOTION_API_KEY": "synthetic-configured",
                    "NOTION_CARD_DATA_SOURCE_ID": "0" * 32}


@pytest.mark.parametrize("mode", ["module", "script", "command"])
def test_the_disable_variable_stops_every_discovery(layout: Layout, mode: str) -> None:
    for directory in (layout.work, layout.home, layout.site.parent):
        layout.dotenv_at(directory, NOTION_API_KEY="synthetic-stray",
                         NOTION_CARD_DATA_SOURCE_ID="0" * 32)
    assert layout.run(mode, PYTHON_DOTENV_DISABLED="1") == {
        "NOTION_API_KEY": None, "NOTION_CARD_DATA_SOURCE_ID": None}


def test_disable_also_covers_the_editable_layout(tmp_path: Path) -> None:
    layout = Layout(tmp_path, editable=True)
    layout.dotenv_at(layout.repo, NOTION_API_KEY="synthetic-repository")
    assert layout.run("module", PYTHON_DOTENV_DISABLED="1")["NOTION_API_KEY"] is None


def test_the_launch_plan_sets_the_disable_variable(layout: Layout) -> None:
    environment = cr.launch_environment({"HOME": str(layout.home)}, {})
    assert environment["PYTHON_DOTENV_DISABLED"] == "1"
    layout.dotenv_at(layout.home, NOTION_CARD_DATA_SOURCE_ID="0" * 32)
    plain = {k: v for k, v in environment.items() if isinstance(v, str)}
    plain.pop("PATH")
    plain.pop("HOME")
    assert layout.run("module", **plain)["NOTION_CARD_DATA_SOURCE_ID"] is None


def test_the_installed_dotenv_is_the_version_the_launcher_accepts() -> None:
    from importlib import metadata

    assert metadata.version("python-dotenv") in cr.DOTENV_DISABLE_VERSIONS
