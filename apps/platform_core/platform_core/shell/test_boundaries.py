import ast
import unittest
from pathlib import Path

# The shell reads the open markets from the same single setting as the purchase gate (AJA-1932).
# `market_gate` is an app-level module, not another layer, and imports no layer itself (AJA-7149).
# `locale_chain` holds the one locale rule of labels, bootstrap and notification emails (CC-P268).
# `time_values` holds calendar days, instants and the TZDB source. It uses only the standard library.
SHARED_MODULES = {"shell", "market_gate", "locale_chain", "time_values"}


class TestShellBoundary(unittest.TestCase):
	def test_shell_code_only_imports_its_own_platform_module(self):
		shell = Path(__file__).parent
		root = shell.parent
		sources = [
			root / "api" / "meta.py",
			root / "api" / "shell.py",
			root / "www" / "panel.py",
			*(path for path in shell.glob("*.py") if not path.stem.startswith("test_")),
		]
		for source in sources:
			tree = ast.parse(source.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if isinstance(node, ast.Import):
					modules = [alias.name for alias in node.names]
				elif isinstance(node, ast.ImportFrom):
					modules = [node.module or ""]
					if node.module == "platform_core":
						modules = [f"platform_core.{alias.name}" for alias in node.names]
				else:
					continue
				for module in modules:
					if module.startswith("platform_core."):
						with self.subTest(file=source.name, module=module):
							self.assertIn(module.split(".")[1], SHARED_MODULES)

	def test_shared_modules_import_no_platform_layer(self):
		root = Path(__file__).parent.parent
		for name in SHARED_MODULES - {"shell"}:
			tree = ast.parse((root / f"{name}.py").read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if isinstance(node, ast.ImportFrom):
					modules = [node.module or ""]
				elif isinstance(node, ast.Import):
					modules = [alias.name for alias in node.names]
				else:
					continue
				for module in modules:
					with self.subTest(file=name, module=module):
						self.assertFalse(module.startswith("platform_core"))
