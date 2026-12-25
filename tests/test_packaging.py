"""The shell scripts, the desktop file and the Arch package.

Scripts run against copies of the checkout, with a temporary HOME. install.sh and
uninstall.sh get a PATH that holds only what is listed here, so they cannot reach
the real xdg-mime, systemd or the running application.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gi.repository import GLib

from deepl_linux import autostart

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "data" / "io.github.deepl_linux.desktop.in"
DESKTOP_ID = "io.github.deepl_linux.desktop"
# Everything a shell, a .desktop file or Lua could trip over (":" would split PYTHONPATH).
AWKWARD = """Ali's "depo" #1 $x `y` 100% & klasörü"""
BASH = shutil.which("bash")
TOOLS = ("bash", "cp", "dirname", "ln", "mkdir", "rm")


def copy_checkout(destination: Path) -> Path:
    for name in ("bin", "data", "deepl_linux"):
        shutil.copytree(ROOT / name, destination / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("install.sh", "uninstall.sh"):
        shutil.copy2(ROOT / name, destination / name)
    return destination


def exec_lines(path: Path) -> list[list[str]]:
    """The arguments of every Exec line, read the way GLib reads them."""
    keys = GLib.KeyFile()
    keys.load_from_file(str(path), GLib.KeyFileFlags.NONE)
    groups = keys.get_groups()[0]
    return [[a.replace("%%", "%") for a in GLib.shell_parse_argv(keys.get_string(g, "Exec"))[1]]
            for g in groups]


def validate(test: unittest.TestCase, path: Path) -> None:
    tool = shutil.which("desktop-file-validate")
    if tool:
        result = subprocess.run([tool, str(path)], capture_output=True, text=True)
        test.assertEqual((result.returncode, result.stdout), (0, ""))


class TempTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()


class ShellSyntaxTest(unittest.TestCase):
    def test_scripts_parse(self):
        for name in ("install.sh", "uninstall.sh", "bin/deepl-linux", "packaging/arch/PKGBUILD"):
            with self.subTest(name=name):
                result = subprocess.run([BASH, "-n", str(ROOT / name)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("shellcheck"), "shellcheck is not installed")
    def test_shellcheck(self):
        result = subprocess.run(["shellcheck", "install.sh", "uninstall.sh", "bin/deepl-linux"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)


class DesktopFileTest(TempTest):
    def fill(self, launcher: str) -> Path:
        path = self.tmp / DESKTOP_ID
        text = TEMPLATE.read_text(encoding="utf-8")
        path.write_text(text.replace("@LAUNCHER@", autostart.exec_quote(launcher)), encoding="utf-8")
        return path

    def test_plain_path_is_not_quoted(self):
        self.assertEqual(autostart.exec_quote("/usr/bin/deepl-linux"), "/usr/bin/deepl-linux")

    def test_quoting_is_written_as_the_specification_says(self):
        self.assertEqual(autostart.exec_quote("/a b/x"), '"/a b/x"')
        self.assertEqual(autostart.exec_quote("/a$b"), '"/a\\\\$b"')  # "/a\\$b" in the file
        self.assertEqual(autostart.exec_quote("/a\\b"), '"/a\\\\\\\\b"')  # four backslashes
        self.assertEqual(autostart.exec_quote("/100%"), "/100%%")

    def test_awkward_paths_survive(self):
        for launcher in ("/home/a b/bin/deepl-linux", f"/tmp/{AWKWARD}/bin/deepl-linux", "/tmp/a\\b c/x"):
            with self.subTest(launcher=launcher):
                path = self.fill(launcher)
                lines = exec_lines(path)
                self.assertEqual(lines[0], [launcher, "%U"])
                self.assertEqual([line[0] for line in lines], [launcher] * 6)
                self.assertEqual([line[1] for line in lines[1:]],
                                 ["--quick", "--ocr", "--show", "--history", "--settings"])

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate is not installed")
    def test_filled_template_is_valid(self):
        validate(self, self.fill("/home/a b/bin/deepl-linux"))

    def test_categories_keywords_and_actions(self):
        keys = GLib.KeyFile()
        keys.load_from_file(str(self.fill("/x")), GLib.KeyFileFlags.NONE)
        self.assertEqual(keys.get_string("Desktop Entry", "Categories"), "Office;")
        self.assertNotIn("deepl", keys.get_string("Desktop Entry", "Keywords").lower().split(";"))
        self.assertEqual(keys.get_string("Desktop Entry", "Actions"), "quick;ocr;web;history;settings;")


class AutostartTest(TempTest):
    def setUp(self):
        super().setUp()
        self.file = self.tmp / "autostart" / "deepl-linux.desktop"
        patcher = mock.patch.object(autostart, "AUTOSTART_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_entry_starts_the_launcher(self):
        autostart.set_autostart(True)
        self.assertEqual(exec_lines(self.file), [[str(autostart.LAUNCHER), "--background"]])

    def test_state_is_read_from_the_content(self):
        self.assertFalse(autostart.autostart_enabled())
        autostart.set_autostart(True)
        self.assertTrue(autostart.autostart_enabled())
        for line in ("Hidden=true", "Hidden = true", "X-GNOME-Autostart-enabled=false"):
            with self.subTest(line=line):
                self.file.write_text(f"[Desktop Entry]\nExec=x\n{line}\n")
                self.assertFalse(autostart.autostart_enabled())
        self.file.write_text("[Desktop Entry]\nHidden=false\n[Desktop Action x]\nHidden=true\n")
        self.assertTrue(autostart.autostart_enabled())

    def test_refresh_never_creates_the_entry(self):
        autostart.refresh_autostart()
        self.assertFalse(self.file.exists())

    def test_refresh_changes_only_the_exec_line(self):
        self.file.parent.mkdir()
        self.file.write_text("[Desktop Entry]\nExec=/old/deepl-linux --background\nHidden=true\n")
        autostart.refresh_autostart()
        self.assertEqual(self.file.read_text(),
                         f"[Desktop Entry]\nExec={autostart.EXEC}\nHidden=true\n")


class InstallTest(TempTest):
    def setUp(self):
        super().setUp()
        self.repo = copy_checkout(self.tmp / AWKWARD)
        self.home = self.tmp / "ev dizini"
        self.home.mkdir()
        self.bin = self.tmp / "fakebin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"
        for tool in TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))
        self.fake_python(layer_shell=1)
        for tool in ("xdg-mime", "update-desktop-database", "gtk-update-icon-cache", "systemctl"):
            self.fake(tool)
        self.data = self.home / ".local/share"
        self.desktop = self.data / "applications" / DESKTOP_ID
        self.autostart = self.home / ".config/autostart/deepl-linux.desktop"
        self.link = self.home / ".local/bin/deepl-linux"
        self.launcher = str(self.repo / "bin/deepl-linux")

    def fake(self, name: str, status: int = 0) -> None:
        path = self.bin / name
        path.unlink(missing_ok=True)
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "$CALLS"\nexit {status}\n')
        path.chmod(0o755)

    def fake_python(self, layer_shell: int) -> None:
        """The real python3, except that loading gtk4-layer-shell exits with this status."""
        path = self.bin / "python3"
        path.unlink(missing_ok=True)
        path.write_text(f'#!/bin/sh\ncase "$*" in *libgtk4-layer-shell*) exit {layer_shell};; esac\n'
                        f'exec {shlex.quote(os.path.realpath(sys.executable))} "$@"\n')
        path.chmod(0o755)

    def run_script(self, name: str, *args: str) -> subprocess.CompletedProcess:
        env = {"HOME": str(self.home), "PATH": str(self.bin), "CALLS": str(self.log),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([BASH, str(self.repo / name), *args], env=env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=30)

    def install(self, *args: str) -> subprocess.CompletedProcess:
        result = self.run_script("install.sh", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def snapshot(self) -> dict:
        state = {}
        for path in sorted(self.tmp.rglob("*")):
            info = path.lstat()
            state[str(path)] = (info.st_mode, info.st_mtime_ns, info.st_size)
        return state

    # ----- installing

    def test_installs_twice(self):
        self.install()
        self.assertEqual(os.readlink(self.link), self.launcher)
        self.assertTrue((self.data / "icons/hicolor/scalable/apps/deepl-linux.svg").is_file())
        self.assertEqual(exec_lines(self.desktop)[0], [self.launcher, "%U"])
        self.assertEqual(exec_lines(self.autostart), [[self.launcher, "--background"]])
        validate(self, self.desktop)
        first = self.desktop.read_bytes(), self.autostart.read_bytes()

        self.install()
        self.assertEqual((self.desktop.read_bytes(), self.autostart.read_bytes()), first)
        self.assertEqual(os.readlink(self.link), self.launcher)
        self.assertEqual(sorted(p.name for p in self.desktop.parent.iterdir()), [DESKTOP_ID])
        calls = self.log.read_text()
        self.assertEqual(calls.count(f"xdg-mime default {DESKTOP_ID} x-scheme-handler/deepl"), 2)
        self.assertNotIn("systemctl", calls)

    def test_autostart_stays_off_once_the_user_turned_it_off(self):
        self.install()
        self.autostart.unlink()
        self.install()
        self.assertFalse(self.autostart.exists())

    def test_autostart_disabled_by_a_key_stays_disabled_and_follows_the_checkout(self):
        self.install()
        self.autostart.write_text("[Desktop Entry]\nExec=/old/place --background\nHidden=true\n")
        self.install()
        self.assertIn("Hidden=true", self.autostart.read_text())
        self.assertEqual(exec_lines(self.autostart), [[self.launcher, "--background"]])

    def test_missing_tools_are_listed_and_do_not_stop_it(self):
        result = self.install()
        for tool in ("wl-copy", "grim", "slurp", "tesseract", "wtype", "gtk4-layer-shell", "chromium"):
            self.assertRegex(result.stderr, rf"- {tool} \(")

    def test_present_tools_are_not_listed(self):
        for tool in ("wl-copy", "grim", "slurp", "tesseract", "wtype", "chromium"):
            self.fake(tool)
        self.fake_python(layer_shell=0)
        self.assertNotIn("eksik", self.install().stderr)

    def test_failing_xdg_mime_is_only_a_warning(self):
        self.fake("xdg-mime", status=1)
        self.assertIn("deepl://", self.install().stderr)
        self.assertTrue(self.desktop.exists())

    def test_an_existing_entry_or_config_is_no_first_installation(self):
        config = self.home / ".config/deepl-linux/config.json"
        for path, text in ((config, "{}"), (self.autostart, "[Desktop Entry]\nHidden=true\n")):
            with self.subTest(path=path.name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                self.install()
                if path == config:
                    self.assertFalse(self.autostart.exists())
                else:
                    self.assertEqual(self.autostart.read_text(), text)
                path.unlink()
                self.desktop.unlink()

    def test_a_file_in_place_of_the_link_is_not_overwritten(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text("mine\n")
        before = self.snapshot()
        result = self.run_script("install.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.link), result.stderr)
        self.assertEqual(self.snapshot(), before)

    def fake_app(self, path: Path) -> None:
        """Never start the real application."""
        path.write_text('#!/bin/sh\necho "app $*" >> "$CALLS"\n')
        path.chmod(0o755)

    def test_uninstall(self):
        self.install()
        self.fake_app(Path(self.launcher))  # the copy that the link points to
        result = self.run_script("uninstall.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in (self.link, self.desktop, self.autostart):
            self.assertFalse(path.exists(), path)
        self.assertFalse(self.link.is_symlink())
        self.assertIn("app --quit", self.log.read_text())

    def test_uninstall_leaves_a_command_that_is_not_ours(self):
        other = self.tmp / "baska"
        self.fake_app(other)
        for kind in ("file", "link", "dangling"):
            with self.subTest(kind=kind):
                self.link.unlink(missing_ok=True)
                self.install()
                self.link.unlink()
                if kind == "file":
                    self.fake_app(self.link)
                else:
                    self.link.symlink_to(other if kind == "link" else self.tmp / "yok")
                result = self.run_script("uninstall.sh")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(str(self.link), result.stderr)
                self.assertTrue(os.path.lexists(self.link))
                self.assertFalse(self.desktop.exists() or self.autostart.exists())
                self.assertNotIn("app --quit", self.log.read_text())

    # ----- options

    def bound_commands(self, output: str, pattern: str, unescape) -> list[list[str]]:
        found = re.findall(pattern, output, re.MULTILINE)
        self.assertEqual(len(found), 3, output)
        # Hyprland hands the text to a shell.
        return [shlex.split(unescape(command)) for command in found]

    def test_bindings_classic(self):
        before = self.snapshot()
        output = self.install("--kisayollar").stdout
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.log.exists())
        commands = self.bound_commands(output, r"^bind = SUPER ALT, [DOT], exec, (.*)$",
                                       lambda c: c.replace("##", "#"))
        self.assertEqual(commands, [[self.launcher, "--quick"], [self.launcher, "--ocr"], [self.launcher]])

    def test_bindings_lua(self):
        hypr = self.home / ".config/hypr"
        hypr.mkdir(parents=True)
        (hypr / "bindings.lua").write_text("-- mine\n")
        before = self.snapshot()
        output = self.install("--kisayollar").stdout
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.log.exists())
        self.assertNotIn("bind = ", output)
        commands = self.bound_commands(
            output, r'^o\.bind\("SUPER \+ ALT \+ [DOT]", "DeepL: [^"]+", "((?:[^"\\]|\\.)*)"\)$',
            lambda c: re.sub(r"\\(.)", r"\1", c))
        self.assertEqual(commands, [[self.launcher, "--quick"], [self.launcher, "--ocr"], [self.launcher]])
        self.assertIn('"DeepL: seçili metni çevir"', output)

    def test_unknown_options_change_nothing(self):
        before = self.snapshot()
        for args in (["--nope"], ["--kisayollar", "x"], [""]):
            with self.subTest(args=args):
                self.assertEqual(self.run_script("install.sh", *args).returncode, 2)
        self.assertEqual(self.snapshot(), before)


class PackageTest(TempTest):
    """Runs package() of the PKGBUILD without makepkg."""

    def test_package_layout_works_through_the_symlink(self):
        src = copy_checkout(self.tmp / "src" / "deepl-linux")
        (src / "deepl_linux" / "__init__.py").write_text('__version__ = "0.0.0-paket"\n')
        pkg = self.tmp / "pkg"
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp / "home"), "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1"}
        script = 'set -e; startdir=$1; srcdir=$2; pkgdir=$3; source "$startdir/PKGBUILD"; package'
        result = subprocess.run(
            [BASH, "-c", script, "bash", str(ROOT / "packaging/arch"), str(src.parent), str(pkg)],
            env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        app = pkg / "usr/share/deepl-linux"
        link = pkg / "usr/bin/deepl-linux"
        self.assertEqual(link.resolve(), app / "bin/deepl-linux")
        self.assertTrue((app / "data/icons/hicolor/scalable/apps/deepl-linux.svg").is_file())
        self.assertTrue((pkg / "usr/share/icons/hicolor/scalable/apps/deepl-linux.svg").is_file())
        desktop = pkg / "usr/share/applications" / DESKTOP_ID
        self.assertEqual(exec_lines(desktop)[0], ["/usr/bin/deepl-linux", "%U"])
        validate(self, desktop)

        # Started elsewhere, so that only the launcher decides which copy is imported.
        version = subprocess.run([str(link), "--version"], env=env, cwd=self.tmp,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(version.stdout.strip(), "deepl-linux 0.0.0-paket", version.stderr)
        paths = subprocess.run(
            [sys.executable, "-c", "from deepl_linux import autostart; print(autostart.LAUNCHER)"],
            env={**env, "PYTHONPATH": str(app)}, cwd=self.tmp, capture_output=True, text=True)
        self.assertEqual(paths.stdout.strip(), str(app / "bin/deepl-linux"), paths.stderr)


if __name__ == "__main__":
    unittest.main()
