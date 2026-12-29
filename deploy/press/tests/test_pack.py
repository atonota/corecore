# SPDX-License-Identifier: MIT
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import tomllib
import types
import unittest
from pathlib import Path

PACK = Path(__file__).resolve().parents[1] / "pack"
WEB = "fb024120bd2272e4374e11ff1adb7ef417dcf621"


def load_packer():
    """Load the extensionless script in this process, so the test starts no child process."""
    loader = importlib.machinery.SourceFileLoader("press_pack", str(PACK))
    packer = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(packer)
    return packer


PACKER = load_packer()
# The packer must work on the commit under test. A pinned old commit hides a removed app.
CORE = PACKER.git("rev-parse", "HEAD").decode().strip()


class PackTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.panel = self.root / "panel"
        (self.panel / ".vite").mkdir(parents=True)
        (self.panel / "assets").mkdir()
        (self.panel / "assets/main.js").write_text("export {};")
        (self.panel / ".vite/manifest.json").write_text(json.dumps({
            "index.html": {"isEntry": True, "file": "assets/main.js"},
        }))
        self.output = self.root / "output"

    def pack(self, core=CORE, web=WEB):
        stderr = io.StringIO()
        returncode = 0
        with contextlib.redirect_stderr(stderr):
            try:
                PACKER.main(["--core-commit", core, "--web-commit", web,
                             "--panel-dist", str(self.panel), "--output", str(self.output)])
            except SystemExit as stop:
                returncode = stop.code
        return types.SimpleNamespace(returncode=returncode, stderr=stderr.getvalue())

    def snapshot(self):
        return {
            path.relative_to(self.output): (hashlib.sha256(path.read_bytes()).hexdigest(),
                                            path.stat().st_mode, path.stat().st_mtime_ns)
            for path in self.output.rglob("*") if path.is_file()
        }

    def test_repeat_and_structure(self):
        pack_run = self.pack()
        self.assertEqual(pack_run.returncode, 0, pack_run.stderr)
        before = self.snapshot()
        head = PACKER.git("rev-parse", "HEAD")
        pack_run = self.pack()
        self.assertEqual(pack_run.returncode, 0, pack_run.stderr)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(head, PACKER.git("rev-parse", "HEAD"))
        self.assertEqual(sorted(p.name for p in self.output.iterdir()),
                         ["platform_core", "tr_localization"])
        for app in self.output.iterdir():
            self.assertEqual(tomllib.loads((app / "pyproject.toml").read_text())["project"]["name"],
                             app.name)
            self.assertEqual(json.loads((app / "PRESS_SOURCE.json").read_text()),
                             {"corecore": CORE, "corecore-web": WEB})
        platform = self.output / "platform_core"
        self.assertEqual(len(list((platform / "contracts").glob("*.openapi.yaml"))), 4)
        public = platform / "platform_core/public/panel"
        for path in ["assets/main.js", ".vite/manifest.json"]:
            self.assertEqual((public / path).read_bytes(), (self.panel / path).read_bytes())
        metadata = tomllib.loads((platform / "pyproject.toml").read_text())
        for package, location in {"oidc_verify": "libs/oidc_verify",
                                  "atonota_login": "identity/atonota_login"}.items():
            matching = [dep for dep in metadata["project"]["dependencies"] if dep.startswith(package)]
            self.assertEqual(matching, [
                f"{package} @ git+https://github.com/atonota/corecore@{CORE}#subdirectory={location}",
            ])
        self.assertEqual(metadata["deploy"]["dependencies"]["apt"]["packages"],
                         ["tesseract-ocr", "tesseract-ocr-tur", "tesseract-ocr-eng"])

    def test_rejects_movable_refs(self):
        for ref in ("main", "v1.0.0", CORE[:8], "x" * 40):
            with self.subTest(ref=ref):
                for pack_run in (self.pack(core=ref), self.pack(web=ref)):
                    self.assertNotEqual(pack_run.returncode, 0)
                    self.assertIn("40", pack_run.stderr)

    def test_rejects_broken_manifest(self):
        for chunk in (
            {"isEntry": True, "file": "assets/main.js", "imports": ["missing"]},
            {"isEntry": True, "file": "assets/main..js"},
        ):
            with self.subTest(chunk=chunk):
                (self.panel / "assets/main..js").write_text("export {};")
                (self.panel / ".vite/manifest.json").write_text(json.dumps({"index.html": chunk}))
                pack_run = self.pack()
                self.assertNotEqual(pack_run.returncode, 0)
                self.assertIn("Vite manifest", pack_run.stderr)
                self.assertFalse(self.output.exists())

    def test_rejects_secret_panel_inputs(self):
        for name, content in ((".env.production", "TOKEN=sample"),
                              ("test.pem", "placeholder"),
                              ("test.js", "-----BEGIN " + "PRIVATE KEY-----")):
            with self.subTest(name=name):
                path = self.panel / "assets" / name
                path.write_text(content)
                pack_run = self.pack()
                path.unlink()
                self.assertNotEqual(pack_run.returncode, 0)
                self.assertIn("secret", pack_run.stderr)
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
