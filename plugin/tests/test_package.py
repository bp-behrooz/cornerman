"""L5: the Decky zip has the layout Decky installs and the daemon needs."""
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "scripts" / "package.py"
HAVE_NATIVE = all(
    (ROOT / "plugin" / "bin" / f"cornerman-overlay-{arch}").exists()
    for arch in ("x86_64", "aarch64")
)


def build(out):
    cmd = [sys.executable, str(PACKAGE)]
    if not HAVE_NATIVE:
        cmd.append("--allow-missing-native")
    cmd.append(str(out))
    subprocess.run(cmd, check=True, capture_output=True)
    return out


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("node"), "needs node to build dist/index.js")
class Package(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.zip = build(Path(cls.tmp.name) / "cornerman.zip")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_zip_layout(self):
        names = set(zipfile.ZipFile(self.zip).namelist())
        for name in (
            "cornerman/plugin.json",
            "cornerman/package.json",
            "cornerman/main.py",
            "cornerman/dist/index.js",
            "cornerman/daemon/cornerman.py",
            "cornerman/daemon/osc7501/parser.py",
            "cornerman/daemon/rex/rex_manager.py",
            "cornerman/daemon/http/handler.py",
            "cornerman/backend/config_store.py",
            "cornerman/backend/daemon_manager.py",
            "cornerman/theme.json",
            "cornerman/fixtures/fake_agent.py",
            "cornerman/scripts/tts.py",
            "cornerman/scripts/setup-voice.sh",
            "cornerman/uninstall.sh",
            "cornerman/README.md",
            "cornerman/LICENSE",
            *(
                (
                    "cornerman/bin/cornerman-overlay-x86_64",
                    "cornerman/bin/cornerman-overlay-aarch64",
                )
                if HAVE_NATIVE
                else ()
            ),
        ):
            self.assertIn(name, names)
        # nothing absolute, nothing outside the plugin folder, no build junk
        self.assertTrue(all(n.startswith("cornerman/") for n in names))
        self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))

    def test_zip_package_json_declares_repository(self):
        with zipfile.ZipFile(self.zip) as z:
            data = json.loads(z.read("cornerman/package.json"))
        self.assertEqual(data.get("repository"), "https://github.com/bp-behrooz/cornerman")

    def test_extracted_plugin_main_imports(self):
        with tempfile.TemporaryDirectory() as dest:
            with zipfile.ZipFile(self.zip) as z:
                z.extractall(dest)
            main_py = Path(dest) / "cornerman" / "main.py"
            res = subprocess.run(
                [sys.executable, "-c",
                 "import importlib.util, sys, types; "
                 "d = types.ModuleType('decky'); "
                 "d.logger = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None, error=lambda *a: None); "
                 "d.DECKY_PLUGIN_SETTINGS_DIR = '/tmp'; "
                 "sys.modules['decky'] = d; "
                 "spec = importlib.util.spec_from_file_location('cornerman_main', sys.argv[1]); "
                 "mod = importlib.util.module_from_spec(spec); "
                 "spec.loader.exec_module(mod); "
                 "assert hasattr(mod, 'Plugin') and hasattr(mod, 'DAEMON_VERSION')",
                 str(main_py)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

    def test_extracted_daemon_answers_health(self):
        with tempfile.TemporaryDirectory() as dest:
            with zipfile.ZipFile(self.zip) as z:
                z.extractall(dest)
            root = Path(dest) / "cornerman"
            port = free_port()
            proc = subprocess.Popen(
                [sys.executable, "-u", str(root / "daemon" / "cornerman.py"),
                 str(port)],
                cwd=root, stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT)
            try:
                body = None
                for _ in range(80):
                    try:
                        with urllib.request.urlopen(
                                f"http://127.0.0.1:{port}/health",
                                timeout=0.3) as r:
                            body = json.load(r)
                            break
                    except Exception:
                        time.sleep(0.1)
                self.assertIsNotNone(body, "extracted daemon did not start")
                self.assertTrue(body.get("ok"))
                self.assertTrue(body.get("version"))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)


    def test_package_tree_rejects_missing_or_empty_dir(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("cornerman_package", PACKAGE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for target in (tmp_path / "missing", tmp_path):
                with self.assertRaises(SystemExit):
                    mod._package_tree(target, "x")


if __name__ == "__main__":
    unittest.main(verbosity=2)