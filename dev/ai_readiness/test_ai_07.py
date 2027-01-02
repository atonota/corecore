# SPDX-License-Identifier: MIT
"""AI-07: the gate records each class with its responsibility, module and dependencies."""

import io
import json
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gate

APP = "apps/class_app/class_app"
SOURCE_MARKER = "SENTINEL-SOURCE-TEXT-07c2"


class AiClassInventoryTests(unittest.TestCase):
    def setUp(self):
        # The fixture lives outside any repository, so Git based checks see no tracked files.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.write(f"{APP}/__init__.py", "")
        self.write(f"{APP}/hooks.py", 'app_name = "class_app"\n')

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")

    def classes(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["ai-readiness", "--root", str(self.root), "--json"]
        with patch("sys.argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = gate.main()
        self.assertIn(code, (0, 1), stderr.getvalue())
        self.assertNotIn(SOURCE_MARKER, stdout.getvalue() + stderr.getvalue())
        return {entry["name"]: entry for entry in json.loads(stdout.getvalue())["classes"]}

    def test_inheritance_and_composition_match_class_module_and_dependency(self):
        self.write(
            f"{APP}/parts.py",
            f'''
            class Engine:
                """Turn the wheels. {SOURCE_MARKER}"""

                def start(self):
                    pass


            class Wheel:
                pass
            ''',
        )
        self.write(
            f"{APP}/vehicles.py",
            '''
            from class_app import parts
            from class_app.parts import Engine as Motor


            class Vehicle:
                """Move people."""

                wheels: list["parts.Wheel"]

                def drive(self):
                    pass

                def _brake(self):
                    pass


            class Car(Vehicle, dict):
                def __init__(self):
                    self.motor = Motor()
                    self.name = str()
            ''',
        )
        self.write(f"{APP}/tests/test_cars.py", "class Fake:\n    pass\n")

        classes = self.classes()

        self.assertEqual(
            classes["class_app.vehicles.Car"],
            {
                "name": "class_app.vehicles.Car",
                "owner": {"app": "class_app", "module": "class_app.vehicles", "scope": "class_app.vehicles"},
                "responsibility": {"documented": False, "methods": []},
                "inherits": ["class_app.vehicles.Vehicle", "dict"],
                "composes": ["class_app.parts.Engine"],
                "ancestors": ["class_app.vehicles.Vehicle", "dict"],
                "depends_on": ["class_app.parts"],
            },
        )
        self.assertEqual(
            classes["class_app.vehicles.Vehicle"],
            {
                "name": "class_app.vehicles.Vehicle",
                "owner": {"app": "class_app", "module": "class_app.vehicles", "scope": "class_app.vehicles"},
                "responsibility": {"documented": True, "methods": ["drive"]},
                "inherits": [],
                "composes": ["class_app.parts.Wheel"],
                "ancestors": [],
                "depends_on": ["class_app.parts"],
            },
        )
        self.assertEqual(classes["class_app.parts.Engine"]["responsibility"], {"documented": True, "methods": ["start"]})
        self.assertNotIn("class_app.tests.test_cars.Fake", classes)

    def test_cyclic_inheritance_and_composition_end_with_a_finite_answer(self):
        self.write(
            f"{APP}/first.py",
            '''
            from class_app.second import Second


            class First(Second):
                def __init__(self):
                    self.other = Second()
                    self.me = First()
            ''',
        )
        self.write(
            f"{APP}/second.py",
            '''
            from class_app.first import First


            class Second(First):
                def __init__(self):
                    self.other = First()
            ''',
        )

        classes = self.classes()

        first, second = classes["class_app.first.First"], classes["class_app.second.Second"]
        self.assertEqual(first["ancestors"], ["class_app.first.First", "class_app.second.Second"])
        self.assertEqual(second["ancestors"], ["class_app.first.First", "class_app.second.Second"])
        self.assertEqual(first["composes"], ["class_app.first.First", "class_app.second.Second"])
        self.assertEqual(first["depends_on"], ["class_app.second"])
        self.assertEqual(second["depends_on"], ["class_app.first"])


if __name__ == "__main__":
    unittest.main()
