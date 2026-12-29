"""Exercise the public pricing operation and the Site Plan save guard."""

import importlib
import sys
import unittest
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

if find_spec("babel") is None:
    raise unittest.SkipTest("Run with Babel 2.16.0, as pinned by Frappe 16.50.0")

# Keep Babel's locale classes loaded while the test replaces Frappe imports.
import babel.dates  # noqa: F401
import babel.numbers  # noqa: F401

APP = Path(__file__).resolve().parents[2] / "apps" / "press_tr"


class Record(SimpleNamespace):
    def get(self, field):
        return getattr(self, field, None)


class ValidationError(Exception):
    pass


def translate(message, **kwargs):
    return message


def reject(message):
    raise ValidationError(message)


class PriceRevisionTest(unittest.TestCase):
    def setUp(self):
        self.original = Mock(price_try=100, price_usd=5, price_inr=0, enabled=1)
        self.original.name = "old"
        self.successor = Mock()
        self.successor.name = "new"
        self.frappe = SimpleNamespace(
            _=translate,
            whitelist=lambda **kwargs: lambda function: function,
            only_for=Mock(),
            get_doc=Mock(),
            copy_doc=Mock(return_value=self.successor),
            sendmail=Mock(),
            get_all=Mock(return_value=["subscriber-a", "subscriber-b"]),
            throw=reject,
            utils=SimpleNamespace(getdate=lambda day=None: day or date(2026, 11, 23), rounded=round),
        )
        self.frappe.db = SimpleNamespace(get_value=Mock(return_value=date(2026, 12, 23)), set_value=Mock())
        self.contacts = Mock(return_value=["subscriber@example.test"])
        self.notice = Mock()
        self.frappe.get_doc.side_effect = [self.original, self.notice, self.notice]
        self.addCleanup(sys.modules.pop, "press_tr.pricing", None)
        contacts = "press.press.doctype.communication_info.communication_info"
        modules = {
            "frappe": self.frappe,
            contacts: SimpleNamespace(get_communication_info=self.contacts),
        }
        with patch.dict(sys.modules, modules), patch.object(sys, "path", [str(APP), *sys.path]):
            self.pricing = importlib.import_module("press_tr.pricing")

    def change(self, start="2026-12-23", try_price="125.50", usd_price="6"):
        return self.pricing.create_price_revision("old", "new", try_price, usd_price, start)

    def test_creates_disabled_copy_without_editing_the_original(self):
        before = (self.original.price_try, self.original.price_usd, self.original.enabled)
        self.assertEqual(self.change(), "new")
        self.frappe.only_for.assert_called_once_with("System Manager")
        self.frappe.copy_doc.assert_called_once_with(self.original)
        self.successor.insert.assert_called_once_with(set_name="new")
        self.assertEqual(float(self.successor.price_try), 125.50)
        self.assertEqual(self.successor.enabled, 0)
        self.assertEqual(self.successor.price_previous_plan, "old")
        self.assertEqual((self.original.price_try, self.original.price_usd, self.original.enabled), before)
        self.original.check_permission.assert_called_once_with("read")
        self.original.save.assert_not_called()

    def test_records_each_active_subscriber_team_at_thirty_day_boundary(self):
        self.change()
        self.frappe.get_all.assert_called_once_with(
            "Subscription",
            filters={"plan_type": "Site Plan", "plan": "old", "enabled": 1},
            pluck="team",
            distinct=True,
        )
        notices = [call.args[0] for call in self.frappe.get_doc.call_args_list[1:]]
        self.assertEqual([notice["team"] for notice in notices], ["subscriber-a", "subscriber-b"])
        self.assertEqual(self.frappe.sendmail.call_count, 2)
        self.assertFalse(any(call.kwargs.get("now") for call in self.frappe.sendmail.call_args_list))
        for notice in notices:
            self.assertEqual(notice["doctype"], "Press Notification")
            self.assertIn("23 Aralık 2026 Çarşamba", notice["message"])
            self.assertIn("125,50", notice["message"])
            self.assertIn("TRY", notice["message"])

    def test_missing_email_blocks_revision_before_any_writes(self):
        self.contacts.side_effect = [["subscriber@example.test"], []]
        with self.assertRaises(ValidationError):
            self.change()
        self.successor.insert.assert_not_called()
        self.notice.insert.assert_not_called()
        self.frappe.sendmail.assert_not_called()

    def test_failed_request_sends_no_email(self):
        self.notice.insert.side_effect = [self.notice, ValidationError("second notice failed")]
        with self.assertRaises(ValidationError):
            self.change()
        # Without now=True, Frappe writes the email to Email Queue in the request transaction.
        # The failed request rolls back that queue row, so no team receives an email.
        self.assertEqual(self.frappe.sendmail.call_count, 1)
        self.assertFalse(self.frappe.sendmail.call_args.kwargs.get("now"))

    def test_rejects_early_assignment_even_when_plan_name_is_known(self):
        subscription = SimpleNamespace(enabled=1, plan_type="Site Plan", plan="new")
        with self.assertRaises(ValidationError):
            self.pricing.reject_early_subscription(subscription)
        self.frappe.db.get_value.assert_called_once_with("Site Plan", "new", "price_effective_date")
        self.frappe.db.get_value.return_value = date(2026, 11, 23)
        self.pricing.reject_early_subscription(subscription)

    def test_rejects_less_than_thirty_days_without_writing(self):
        with self.assertRaises(ValidationError):
            self.change(start="2026-12-22")
        self.frappe.copy_doc.assert_not_called()
        self.notice.insert.assert_not_called()

    def test_rejects_direct_price_changes(self):
        for field in ("price_try", "price_usd", "price_inr"):
            changed = Record(price_try=100, price_usd=5, price_inr=0, enabled=1)
            changed.get_doc_before_save = lambda: self.original
            setattr(changed, field, 200)
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self.pricing.reject_price_edit(changed)

    def test_denied_role_cannot_read_or_write_plans(self):
        self.frappe.only_for.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.change()
        self.frappe.get_doc.assert_not_called()

    def test_requires_a_positive_usd_equivalent_only_for_paid_plans(self):
        for try_price, usd_price in (("100", "0"), ("0", "5")):
            with self.subTest(try_price=try_price), self.assertRaises(ValidationError):
                self.change(try_price=try_price, usd_price=usd_price)
        self.change(try_price="0", usd_price="0")
        self.assertEqual(self.successor.price_try, 0)

    def test_revision_cannot_be_enabled_early_or_have_its_start_date_edited(self):
        old = Record(
            price_try=125, price_inr=0, price_usd=6, price_effective_date=date(2026, 12, 23), enabled=0
        )
        changed = Record(**vars(old), get_doc_before_save=lambda: old)
        changed.enabled = 1
        with self.assertRaises(ValidationError):
            self.pricing.reject_price_edit(changed)
        changed.enabled = 0
        changed.price_effective_date = date(2026, 11, 23)
        with self.assertRaises(ValidationError):
            self.pricing.reject_price_edit(changed)

    def test_daily_price_accepts_only_turkish_lira(self):
        plan = self.pricing.SitePlanPricing()
        plan.price_try, plan.price_usd, plan.period = 125.5, 6, 30
        self.assertEqual(plan.get_price_per_day("TRY"), 4.18)
        for currency in ("USD", "INR", "", None):
            with self.subTest(currency=currency), self.assertRaises(ValidationError):
                plan.get_price_per_day(currency)

    def activate_revision(self, today):
        start = date(2026, 12, 23)
        before = Record(enabled=0, price_effective_date=start, price_previous_plan="old")
        revision = Record(**vars(before), name="new", get_doc_before_save=lambda: before)
        revision.enabled = 1
        self.frappe.utils.getdate = lambda day=None: day or today
        self.pricing.reject_price_edit(revision)
        self.pricing.move_subscriptions_on_activation(revision)

    def test_subscribers_stay_on_old_plan_the_day_before_start(self):
        subscription = Mock(plan="old", plan_type="Site Plan", enabled=1)
        self.frappe.get_doc.side_effect = None
        self.frappe.get_doc.return_value = subscription
        with self.assertRaises(ValidationError):
            self.activate_revision(date(2026, 12, 22))
        self.assertEqual(subscription.plan, "old")
        subscription.save.assert_not_called()

    def test_active_subscribers_move_on_the_start_day(self):
        subscriber = Mock(plan="old", plan_type="Site Plan", enabled=1, document_type="Team")
        already_changed = Mock(plan="unrelated", plan_type="Site Plan", enabled=1)
        self.frappe.get_all.return_value = ["active", "changed"]
        self.frappe.get_doc.side_effect = [subscriber, already_changed]
        self.activate_revision(date(2026, 12, 23))
        self.frappe.get_all.assert_called_once_with(
            "Subscription",
            filters={"plan_type": "Site Plan", "plan": "old", "enabled": 1},
            pluck="name",
            order_by="name",
        )
        self.assertEqual(
            self.frappe.get_doc.call_args_list,
            [
                call("Subscription", "active", for_update=True),
                call("Subscription", "changed", for_update=True),
            ],
        )
        self.assertEqual(subscriber.plan, "new")
        subscriber.save.assert_called_once_with()
        self.assertEqual(already_changed.plan, "unrelated")
        already_changed.save.assert_not_called()

    def test_site_subscribers_move_through_site_plan_change(self):
        subscription = Mock(
            plan="old", plan_type="Site Plan", enabled=1, document_type="Site", document_name="a.example"
        )
        site = Mock()
        self.frappe.get_all.return_value = ["active"]
        self.frappe.get_doc.side_effect = [subscription, site]
        self.activate_revision(date(2026, 12, 23))
        self.assertEqual(self.frappe.get_doc.call_args_list[1], call("Site", "a.example", for_update=True))
        # Press writes the Site Plan Change record and moves the subscription itself.
        site.change_plan.assert_called_once_with("new")
        subscription.save.assert_not_called()
        self.assertEqual(subscription.plan, "old")

    def test_old_plan_becomes_legacy_on_the_start_day(self):
        self.frappe.get_all.return_value = []
        self.activate_revision(date(2026, 12, 23))
        self.frappe.db.set_value.assert_called_once_with(
            "Site Plan",
            "old",
            {"enabled": 0, "legacy_plan": 1, "allow_downgrading_from_other_plan": 1},
        )

    def test_old_plan_stays_open_the_day_before_start(self):
        with self.assertRaises(ValidationError):
            self.activate_revision(date(2026, 12, 22))
        self.frappe.db.set_value.assert_not_called()

    def test_price_increase_preserves_existing_downgrade_policy(self):
        self.original.allow_downgrading_from_other_plan = 0
        self.successor.allow_downgrading_from_other_plan = 0
        self.change()
        self.assertEqual(self.successor.allow_downgrading_from_other_plan, 0)

    def test_new_plan_accepts_subscribers_when_the_price_drops(self):
        self.original.allow_downgrading_from_other_plan = 0
        self.change(try_price="80", usd_price="4")
        # Press calls a move to a cheaper plan a downgrade and needs this flag on the new plan.
        self.assertEqual(self.successor.allow_downgrading_from_other_plan, 1)
        self.assertEqual(self.successor.legacy_plan, 0)

    def regional_plan(self, country="DE", **values):
        plan = {"name": "new", "price_usd": 20}
        site = SimpleNamespace(get_site_plans=lambda: [plan])
        rows = [dict(parent="new", country_code="DE", currency_code="EUR", **values)]
        self.frappe.get_all.return_value = rows if country == "DE" else []
        with patch.dict(sys.modules, {"press.api": SimpleNamespace(site=site)}):
            quoted_plan = self.pricing.get_panel_plans(country, "EUR")[0]
        filters = self.frappe.get_all.call_args.kwargs["filters"]
        self.assertEqual(filters["parent"], ["in", ["new"]])
        self.assertEqual(filters["country_code"], country)
        self.assertEqual(filters["currency_code"], "EUR")
        return quoted_plan["currency"], quoted_plan["price"]

    def test_regional_price_cannot_be_removed_or_replaced(self):
        row = dict(country_code="DE", currency_code="EUR", fixed_price="19.99")
        original = Record(regional_prices=[row])
        for rows in ([], [dict(row, fixed_price="20")]):
            plan = Record(regional_prices=rows, get_doc_before_save=lambda: original)
            with self.assertRaises(ValidationError):
                self.pricing.reject_price_edit(plan)

    def test_duplicate_regional_price_is_rejected(self):
        row = dict(country_code="DE", currency_code="EUR", fixed_price="19.99")
        plan = Record(regional_prices=[row, row], get_doc_before_save=lambda: None)
        with self.assertRaises(ValidationError):
            self.pricing.reject_price_edit(plan)

    def test_german_fixed_price(self):
        self.assertEqual(self.regional_plan(fixed_price="19.99"), ("EUR", 19.99))

    def test_buffer_precedes_rounding(self):
        self.assertEqual(
            self.regional_plan(usd_rate="0.94", buffer_percent="5", rounding_rule="Whole"),
            ("EUR", 20),
        )
        self.assertEqual(
            self.regional_plan(usd_rate="0.96", buffer_percent="5", rounding_rule="End in .99"),
            ("EUR", 20.99),
        )

    def test_turkey_always_shows_the_lira_price(self):
        site = SimpleNamespace(get_site_plans=lambda: [Record(name="new", price_usd=6)])
        self.frappe.get_all.return_value = [{"name": "new", "price_try": 125.5}]
        with patch.dict(sys.modules, {"press.api": SimpleNamespace(site=site)}):
            plan = self.pricing.get_panel_plans("TR", "USD")[0]
        self.assertEqual((plan.currency, plan.price, plan.price_try), ("TRY", 125.5, 125.5))

    def test_missing_book_keeps_usd(self):
        self.assertEqual(self.regional_plan("FR"), ("USD", 20))

    def test_panel_plan_returns_currency_and_price_in_try(self):
        press_site = SimpleNamespace(get_site_plans=Mock(return_value=[Record(name="new", price_usd=6)]))
        self.frappe.get_all.return_value = [{"name": "new", "price_try": 125.5}]
        with patch.dict(sys.modules, {"press.api": SimpleNamespace(site=press_site)}):
            panel_plans = self.pricing.get_panel_plans()
        press_site.get_site_plans.assert_called_once_with()
        self.frappe.get_all.assert_called_once_with(
            "Site Plan", filters={"name": ["in", ["new"]]}, fields=["name", "price_try"]
        )
        self.assertEqual(panel_plans[0].currency, "TRY")
        self.assertEqual(panel_plans[0].price_try, 125.5)

    def test_application_registers_install_and_save_hooks(self):
        with patch.object(sys, "path", [str(APP), *sys.path]):
            hooks = importlib.import_module("press_tr.hooks")
        self.assertIn("press_tr.pricing_schema.sync_pricing_fields", hooks.after_install)
        self.assertIn("press_tr.pricing_schema.sync_pricing_fields", hooks.after_migrate)
        self.assertEqual(
            hooks.doc_events["Site Plan"]["on_update"], "press_tr.pricing.move_subscriptions_on_activation"
        )
        self.assertEqual(
            hooks.override_whitelisted_methods["press.api.site.get_site_plans"],
            "press_tr.pricing.get_panel_plans",
        )
        self.assertEqual(
            hooks.doc_events["Site Plan"]["validate"],
            ["press_tr.pricing.reject_price_edit", "press_tr.pricing.require_usd_equivalent"],
        )
        # G-10: Press writes USD or INR on a new team. press_tr runs after Press and writes TRY.
        self.assertEqual(hooks.doc_events["Team"]["before_insert"], "press_tr.pricing.set_team_currency")
        self.assertIn("press_tr.pricing.SitePlanPricing", hooks.extend_doctype_class["Site Plan"])
        self.assertEqual(
            hooks.doc_events["Subscription"]["validate"],
            [
                "press_tr.pricing.reject_early_subscription",
                "press_tr.pricing.require_lira_subscription",
            ],
        )

    def test_rejects_missing_try_price_for_existing_paid_plan(self):
        plan = self.pricing.SitePlanPricing()
        plan.price_try, plan.price_usd, plan.period = None, 6, 30
        with self.assertRaises(ValidationError):
            plan.get_price_per_day("TRY")

    def test_new_team_from_turkey_opens_in_lira(self):
        # Press's own Team.before_insert has already written USD for every country except India.
        for country in ("Türkiye", "Turkey"):
            team = Record(country=country, currency="USD")
            self.pricing.set_team_currency(team)
            with self.subTest(country=country):
                self.assertEqual(team.currency, "TRY")

    def test_new_team_from_another_country_keeps_press_currency(self):
        for country, currency in (("Germany", "USD"), ("India", "INR"), (None, "USD")):
            team = Record(country=country, currency=currency)
            self.pricing.set_team_currency(team)
            with self.subTest(country=country):
                self.assertEqual(team.currency, currency)

    def test_every_lira_plan_has_a_usd_equivalent(self):
        # Press's paid app gates and team tiers read price_usd, so the two prices go together.
        for price_try, price_usd in (
            (100, 0),
            (100, None),
            (0, 5),
            (None, 5),
            (100, -1),
            (-1, 50),
            (1, "NaN"),
            ("Infinity", 1),
            (1, "bad"),
        ):
            plan = Record(price_try=price_try, price_usd=price_usd)
            with self.subTest(price_try=price_try, price_usd=price_usd), self.assertRaises(ValidationError):
                self.pricing.require_usd_equivalent(plan)
        for price_try, price_usd in ((125.5, 6), (0, 0), (None, None)):
            plan = Record(price_try=price_try, price_usd=price_usd)
            with self.subTest(price_try=price_try, price_usd=price_usd):
                self.pricing.require_usd_equivalent(plan)

    def daily_usage_record(self, team_currency):
        """AJA-1887: follow Press v0.154.1 when it writes one day of a Site Plan subscription.

        Press ``Team.before_insert`` gives every team outside India the USD currency, so a team
        from Turkey is USD. ``Subscription.create_usage_record`` then calls
        ``plan.get_price_for_interval(interval, team.currency)`` and inserts a Usage Record.
        Frappe 16.56.0 puts ``extend_doctype_class`` classes before the Press class in the MRO.
        """

        class PressPlan:
            # Press v0.154.1 press/press/doctype/site_plan/plan.py
            def get_price_for_interval(self, interval, currency):
                price_per_day = self.get_price_per_day(currency)
                if interval == "Daily":
                    return price_per_day
                if interval == "Monthly":
                    return round(price_per_day * 30)
                return None

        class ExtendedSitePlan(self.pricing.SitePlanPricing, PressPlan):
            pass

        plan = ExtendedSitePlan()
        plan.price_try, plan.price_usd, plan.period = 125.5, 6, 30
        usage_record = Mock()
        amount = plan.get_price_for_interval("Daily", team_currency)
        usage_record.insert(amount=amount)
        return usage_record

    def test_usd_team_daily_usage_record_stops_with_a_clear_error(self):
        self.assertEqual(self.daily_usage_record("TRY").insert.call_args.kwargs, {"amount": 4.18})
        for currency in ("USD", "INR"):
            with self.subTest(currency=currency):
                with self.assertRaises(ValidationError) as error:
                    self.daily_usage_record(currency)
                # The scheduler only logs the error, so the log must name the team currency.
                self.assertEqual(
                    str(error.exception),
                    f"Site plans only support Turkish lira. The team currency is {currency}.",
                )
        with self.assertRaises(ValidationError) as error:
            self.daily_usage_record(None)
        self.assertEqual(
            str(error.exception), "Site plans only support Turkish lira. The team has no currency."
        )


if __name__ == "__main__":
    unittest.main()
