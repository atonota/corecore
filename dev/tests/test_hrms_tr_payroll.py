"""Run the HRMS TR payroll scenarios and the parameter record checks without a site (AJA-7176)."""

import importlib
import importlib.util
import json
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2] / "apps" / "hrms_tr"
DOCTYPES = APP / "hrms_tr" / "hrms_tr" / "doctype"
SCENARIO_FILES = ("test_payroll.py", "test_severance.py", "test_leave_entitlement.py")
SET_DOCTYPE = "HRT Payroll Parameter Set"


def load_tests(loader, tests, pattern):
    """Add the scenario tests of the application, so GitHub CI runs them too."""
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    for name in SCENARIO_FILES:
        # The tests folder of the application is not a package, so the file is loaded by its path.
        spec = importlib.util.spec_from_file_location(
            f"hrms_tr_scenarios_{name[:-3]}", APP / "hrms_tr" / "tests" / name
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scenarios = loader.loadTestsFromModule(module)
        if not scenarios.countTestCases():
            raise AssertionError(f"{name} holds no test.")
        tests.addTests(scenarios)
    return tests


class ValidationError(Exception):
    pass


def fake_frappe(**overrides):
    def throw(message, exception=ValidationError):
        raise exception(message)

    values = {
        "_": lambda message, context=None: message,
        "throw": throw,
        "ValidationError": ValidationError,
    }
    return SimpleNamespace(**(values | overrides))


def settings_module(framework):
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    with patch.dict(sys.modules, {"frappe": framework}):
        sys.modules.pop("hrms_tr.payroll_settings", None)
        module = importlib.import_module("hrms_tr.payroll_settings")
    sys.modules.pop("hrms_tr.payroll_settings", None)
    return module


def row(key, number, *, status="Unverified", threshold=0, source=None):
    return SimpleNamespace(
        parameter_key=key, value=number, threshold=threshold, verification_status=status, source=source, idx=1
    )


def parameter_document(rows, *, valid_from=date(2026, 1, 1), valid_to=None):
    return SimpleNamespace(
        name="Test set",
        valid_from=valid_from,
        valid_to=valid_to,
        parameters=rows,
        check_permission=lambda kind: None,
    )


class ParameterRecordDefinitionTest(unittest.TestCase):
    def definition(self, folder):
        return json.loads((DOCTYPES / folder / f"{folder}.json").read_text(encoding="utf-8"))

    def test_row_keys_match_the_keys_of_the_calculation(self):
        sys.path.insert(0, str(APP))
        from hrms_tr.payroll_parameters import SCALAR_KEYS, TIERED_KEYS

        fields = {field["fieldname"]: field for field in self.definition("hrt_payroll_parameter")["fields"]}
        self.assertEqual(
            sorted(fields["parameter_key"]["options"].split("\n")), sorted(SCALAR_KEYS | TIERED_KEYS)
        )

    def test_new_row_starts_unverified(self):
        fields = {field["fieldname"]: field for field in self.definition("hrt_payroll_parameter")["fields"]}
        status = fields["verification_status"]
        self.assertEqual(status["options"], "Unverified\nVerified")
        self.assertEqual(status["default"], "Unverified")
        self.assertEqual(status["reqd"], 1)

    def test_only_the_system_manager_can_change_the_record(self):
        definition = self.definition("hrt_payroll_parameter_set")
        self.assertEqual([entry["role"] for entry in definition["permissions"]], ["System Manager"])
        self.assertEqual(definition["track_changes"], 1)
        self.assertEqual(definition["name"], SET_DOCTYPE)

    def test_application_ships_no_legal_value(self):
        # A shipped record would carry values that no accountant confirmed.
        fixtures = [path.name for path in (APP / "hrms_tr" / "fixtures").glob("*.json")]
        self.assertFalse([name for name in fixtures if "payroll" in name or "parameter" in name])
        for folder in ("hrt_payroll_parameter", "hrt_payroll_parameter_set"):
            for field in self.definition(folder)["fields"]:
                if field["fieldname"] in {"value", "threshold"}:
                    self.assertNotIn("default", field, field["fieldname"])


class ParameterRecordValidationTest(unittest.TestCase):
    def setUp(self):
        self.settings = settings_module(fake_frappe())

    def test_valid_record_passes(self):
        self.settings.validate_parameter_set(
            parameter_document(
                [
                    row("stamp_duty_rate", 0.01),
                    row("income_tax_rate", 0.1, threshold=0, status="Verified", source="Test source"),
                    row("income_tax_rate", 0.2, threshold=100),
                ],
                valid_to=date(2026, 12, 31),
            )
        )

    def test_verified_row_needs_a_source(self):
        for source in (None, "", "   "):
            with self.subTest(source=source), self.assertRaises(ValidationError):
                self.settings.validate_parameter_set(
                    parameter_document([row("stamp_duty_rate", 0.01, status="Verified", source=source)])
                )

    def test_broken_rows_are_rejected(self):
        cases = {
            "duplicate": [row("stamp_duty_rate", 0.01), row("stamp_duty_rate", 0.02)],
            "threshold on a single value": [row("stamp_duty_rate", 0.01, threshold=5)],
            "negative value": [row("stamp_duty_rate", -0.01)],
            "unknown key": [row("made_up_key", 1)],
            "unknown status": [row("stamp_duty_rate", 0.01, status="Checked")],
        }
        for name, rows in cases.items():
            with self.subTest(case=name), self.assertRaises(ValidationError):
                self.settings.validate_parameter_set(parameter_document(rows))

    def test_end_date_before_start_date_is_rejected(self):
        with self.assertRaises(ValidationError):
            self.settings.validate_parameter_set(
                parameter_document([], valid_from=date(2026, 6, 1), valid_to=date(2026, 5, 31))
            )

    def test_text_dates_from_a_request_are_compared_as_dates(self):
        self.settings.validate_parameter_set(
            parameter_document([], valid_from="2026-06-01", valid_to=date(2026, 6, 1))
        )
        with self.assertRaises(ValidationError):
            self.settings.validate_parameter_set(
                parameter_document([], valid_from=date(2026, 6, 1), valid_to="2026-05-31")
            )


class ParameterRecordLoadTest(unittest.TestCase):
    def load(self, records, on_date):
        """`records` maps a record name to its document, newest start date first."""
        calls = []

        def get_list(doctype, **arguments):
            calls.append((doctype, arguments))
            return [
                SimpleNamespace(name=name, valid_to=document.valid_to)
                for name, document in records.items()
                if document.valid_from <= on_date
            ]

        checked = []

        def get_doc(doctype, name):
            document = records[name]
            document.check_permission = checked.append
            return document

        settings = settings_module(fake_frappe(get_list=get_list, get_doc=get_doc))
        loaded = settings.load(on_date)
        self.assertEqual(calls[0][0], SET_DOCTYPE)
        self.assertEqual(calls[0][1]["filters"], {"valid_from": ("<=", on_date)})
        self.assertEqual(calls[0][1]["order_by"], "valid_from desc")
        self.assertEqual(checked, ["read"])
        return loaded

    def test_rows_become_decimal_parameters_with_their_status(self):
        records = {
            "2026": parameter_document(
                [
                    row("stamp_duty_rate", 0.01, status="Verified", source="Test source"),
                    row("income_tax_rate", 0.1, threshold=0),
                    row("income_tax_rate", 0.2, threshold=100.5),
                ]
            )
        }
        reader = self.load(records, date(2026, 3, 1)).reader()
        self.assertEqual(reader.scalar("stamp_duty_rate"), Decimal("0.01"))
        self.assertEqual(
            reader.tiers("income_tax_rate"),
            ((Decimal("0"), Decimal("0.1")), (Decimal("100.5"), Decimal("0.2"))),
        )
        self.assertEqual(reader.unverified, ("income_tax_rate",))

    def test_newest_record_that_covers_the_date_wins(self):
        records = {
            "2026 second half": parameter_document(
                [row("stamp_duty_rate", 0.03)], valid_from=date(2026, 7, 1)
            ),
            "2026 closed": parameter_document(
                [row("stamp_duty_rate", 0.02)], valid_from=date(2026, 2, 1), valid_to=date(2026, 2, 28)
            ),
            "2026": parameter_document([row("stamp_duty_rate", 0.01)]),
        }
        cases = (
            (date(2026, 1, 15), "0.01"),
            (date(2026, 2, 15), "0.02"),
            (date(2026, 3, 15), "0.01"),
            (date(2026, 7, 1), "0.03"),
        )
        for on_date, expected in cases:
            with self.subTest(on_date=on_date):
                self.assertEqual(
                    self.load(records, on_date).reader().scalar("stamp_duty_rate"), Decimal(expected)
                )

    def test_date_without_a_record_stops_the_calculation(self):
        settings = settings_module(fake_frappe(get_list=lambda doctype, **arguments: []))
        with self.assertRaises(ValidationError):
            settings.load(date(2025, 1, 1))


if __name__ == "__main__":
    unittest.main()
