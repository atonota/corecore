"""The import contract preserves native records and checks permissions first."""

from datetime import date
from decimal import Decimal
from threading import Barrier, Lock, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_localization
from test_localization import FrappeFixture


class ExchangeImportTest(FrappeFixture):
    def test_missing_exchange_table_stops_before_network(self):
        self.frappe.db.table_exists.return_value = False
        api = self.load("api.exchange")
        with patch.object(api, "fetch_rates") as fetch, self.assertRaises(ValueError):
            api.import_rates()
        fetch.assert_not_called()
        self.frappe.get_doc.assert_not_called()

    rate = {
        "date": "2026-11-20",
        "from_currency": "USD",
        "to_currency": "TRY",
        "exchange_rate": Decimal("35.50"),
        "for_buying": 1,
        "for_selling": 0,
    }

    def concurrent_store(self, *, stored_rate=None):
        """Two requests both pass the existence check before either one inserts."""
        store, lock, checked = {}, Lock(), Barrier(2, timeout=5)

        def key(filters):
            return tuple(
                sorted(
                    (name, field_value)
                    for name, field_value in filters.items()
                    if name not in {"doctype", "exchange_rate"}
                )
            )

        def exists(doctype, filters):
            if doctype == "Currency":
                return True
            with lock:
                return key(filters) in store

        def get_doc(values):
            def insert():
                checked.wait()
                with lock:
                    if key(values) in store:
                        raise self.frappe.DuplicateEntryError(
                            "Currency Exchange", "2026-11-20-USD-TRY-Buying"
                        )
                    store[key(values)] = stored_rate if stored_rate is not None else values["exchange_rate"]

            return SimpleNamespace(insert=insert, name="2026-11-20-USD-TRY-Buying")

        def get_value(doctype, filters, fieldname, *, for_update=False):
            if not for_update:
                return None
            with lock:
                return store.get(key(filters))

        self.frappe.db.exists.side_effect = exists
        self.frappe.get_doc.side_effect = get_doc
        self.frappe.db.get_value.side_effect = get_value
        return store

    def run_twice_at_once(self, api):
        results, errors = [], []

        def request():
            try:
                results.append(api.import_rates())
            except Exception as error:  # noqa: BLE001 - the test reports every request failure
                errors.append(error)

        with patch.object(api, "fetch_rates", return_value=[dict(self.rate)]):
            threads = [Thread(target=request), Thread(target=request)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        return results, errors

    def test_same_bulletin_imported_twice_at_once_succeeds_once(self):
        api = self.load("api.exchange")
        store = self.concurrent_store()
        results, errors = self.run_twice_at_once(api)
        self.assertEqual(errors, [])
        self.assertEqual(len(store), 1)
        self.assertEqual(sorted(summary["inserted"] for summary in results), [0, 1])
        self.assertEqual(sorted(summary["unchanged"] for summary in results), [0, 1])
        self.frappe.db.rollback.assert_called_once()
        self.assertIn("save_point", self.frappe.db.rollback.call_args.kwargs)
        self.frappe.db.commit.assert_not_called()

    def test_concurrent_import_with_different_stored_rate_reports_conflict(self):
        api = self.load("api.exchange")
        self.concurrent_store(stored_rate=Decimal("99"))
        results, errors = self.run_twice_at_once(api)
        self.assertEqual(len(results), 1)
        self.assertEqual([type(error) for error in errors], [ValueError])
        self.frappe.throw.assert_called_with("An existing exchange rate conflicts with the bulletin.")

    def test_snapshot_conflict_replays_the_entire_bulletin_once(self):
        api = self.load("api.exchange")
        self.frappe.db.transaction_writes = 0
        self.frappe.db.exists.side_effect = lambda doctype, filters: doctype == "Currency"
        error = self.frappe.QueryDeadlockError()
        error.__cause__ = RuntimeError(1020, "stale snapshot")
        rows = [dict(self.rate, from_currency="EUR"), dict(self.rate)]
        self.frappe.get_doc.return_value.insert.side_effect = [None, error, None, None]
        with patch.object(api, "fetch_rates", return_value=rows) as fetch:
            self.assertEqual(api.import_rates()["inserted"], 2)
        fetch.assert_called_once()
        self.frappe.db.rollback.assert_called_once_with()
        self.assertEqual(self.frappe.has_permission.call_count, 2)
        self.assertEqual(self.frappe.get_doc.call_count, 4)
        self.frappe.db.commit.assert_not_called()

    def test_revoked_create_permission_stops_retry(self):
        api = self.load("api.exchange")
        self.frappe.db.transaction_writes = 0
        self.frappe.has_permission.side_effect = [True, False]
        self.frappe.throw.side_effect = PermissionError
        error = self.frappe.QueryDeadlockError()
        error.__cause__ = RuntimeError(1020, "stale snapshot")
        with patch.object(api, "fetch_rates", return_value=[self.rate]), patch.object(
            api, "store_rates", side_effect=error
        ) as store:
            with self.assertRaises(PermissionError):
                api.import_rates()
        store.assert_called_once()
        self.frappe.db.rollback.assert_called_once_with()

    def test_foreign_writes_other_errors_and_second_conflict_are_not_retried(self):
        api = self.load("api.exchange")
        self.frappe.db.exists.side_effect = lambda doctype, filters: doctype == "Currency"
        for earlier, code, retries in [(1, 1020, 0), (0, 1213, 0), (0, 1020, 1)]:
            self.frappe.db.transaction_writes = earlier
            error = self.frappe.QueryDeadlockError()
            error.__cause__ = RuntimeError(code)
            self.frappe.get_doc.return_value.insert.side_effect = error
            self.frappe.db.rollback.reset_mock()
            with patch.object(api, "fetch_rates", return_value=[dict(self.rate)]):
                with self.assertRaises(self.frappe.QueryDeadlockError):
                    api.import_rates()
            self.assertEqual(self.frappe.db.rollback.call_count, retries)

    def test_combined_record_does_not_hide_an_unrelated_duplicate(self):
        api = self.load("api.exchange")
        self.frappe.db.exists.side_effect = lambda doctype, filters: doctype == "Currency"
        self.frappe.db.get_value.side_effect = lambda doctype, filters, *args, **kw: (
            self.rate["exchange_rate"] if filters["for_selling"] else None
        )
        name = "2026-11-20-USD-TRY-Buying"
        self.frappe.get_doc.return_value.name = name
        with patch.object(api, "fetch_rates", return_value=[dict(self.rate)]):
            for table, row in (("Other", name), ("Currency Exchange", "other"), ("Currency Exchange", name)):
                self.frappe.get_doc.return_value.insert.side_effect = self.frappe.DuplicateEntryError(table, row)
                with self.subTest(table=table, row=row), self.assertRaises(self.frappe.DuplicateEntryError):
                    api.import_rates()

    def test_import_denies_wrong_role_before_network_even_with_create_permission(self):
        self.frappe.session.user = "sales@example.test"
        self.frappe.only_for.side_effect = PermissionError
        api = self.load("api.exchange")
        with patch.object(api, "fetch_rates") as fetch, self.assertRaises(PermissionError):
            api.import_rates()
        self.frappe.only_for.assert_called_once_with(("System Manager", "Accounts Manager"))
        fetch.assert_not_called()
        self.frappe.get_doc.assert_not_called()

    def test_import_skips_missing_currencies_and_keeps_available_quotes(self):
        api = self.load("api.exchange")
        xml = test_localization.ExchangeContractTest.xml
        payload = xml(self).replace(
            b"</Tarih_Date>",
            xml(self, code="AZN").split(b">", 1)[1].replace(b"</Tarih_Date>", b"")
            + xml(self, code="XDR", selling="").split(b">", 1)[1],
        )
        rates = self.load("exchange").parse_rates(payload, today=date(2026, 11, 23))
        self.frappe.db.exists.side_effect = lambda kind, filters: kind == "Currency" and filters == "USD"
        with patch.object(api, "fetch_rates", return_value=rates):
            imported = api.import_rates()
        self.assertEqual(
            imported,
            {
                "date": "2026-11-20",
                "inserted": 2,
                "unchanged": 0,
                "skipped_currencies": ["AZN", "XDR"],
                "skipped_currency_count": 2,
            },
        )
        self.assertEqual(self.frappe.get_doc.call_count, 2)
        for call in self.frappe.get_doc.call_args_list:
            self.assertEqual(call.args[0]["doctype"], "Currency Exchange")
            self.assertEqual(call.args[0]["from_currency"], "USD")
        self.frappe.db.commit.assert_not_called()

    def test_import_reports_bulletin_when_all_currencies_are_missing(self):
        api = self.load("api.exchange")
        rates = self.load("exchange").parse_rates(
            test_localization.ExchangeContractTest.xml(self, code="XDR", selling=""), today=date(2026, 11, 23)
        )
        self.frappe.db.exists.return_value = False
        with patch.object(api, "fetch_rates", return_value=rates):
            imported = api.import_rates()
        self.assertEqual(
            imported,
            {
                "date": "2026-11-20",
                "inserted": 0,
                "unchanged": 0,
                "skipped_currencies": ["XDR"],
                "skipped_currency_count": 1,
            },
        )
        self.frappe.get_doc.assert_not_called()

    def test_import_denies_guest_before_network(self):
        self.frappe.session.user = "Guest"
        self.frappe.throw.side_effect = PermissionError
        api = self.load("api.exchange")
        with patch.object(api, "fetch_rates") as fetch, self.assertRaises(PermissionError):
            api.import_rates()
        fetch.assert_not_called()

    def test_import_denies_currency_write_permission_before_network(self):
        self.frappe.has_permission.return_value = False
        self.frappe.throw.side_effect = PermissionError
        api = self.load("api.exchange")
        with patch.object(api, "fetch_rates") as fetch, self.assertRaises(PermissionError):
            api.import_rates()
        fetch.assert_not_called()

    def test_import_uses_native_currency_exchange_records(self):
        api = self.load("api.exchange")
        rate = {
            "date": "2026-11-20",
            "from_currency": "USD",
            "to_currency": "TRY",
            "exchange_rate": Decimal("35.50"),
            "for_buying": 1,
            "for_selling": 0,
        }
        self.frappe.db.exists.side_effect = lambda doctype, filters: doctype == "Currency"
        row = Mock()
        self.frappe.get_doc.return_value = row
        with patch.object(api, "fetch_rates", return_value=[rate]):
            imported = api.import_rates()
        self.assertEqual(
            imported,
            {
                "date": "2026-11-20",
                "inserted": 1,
                "unchanged": 0,
                "skipped_currencies": [],
                "skipped_currency_count": 0,
            },
        )
        self.frappe.get_doc.assert_called_once_with({"doctype": "Currency Exchange", **rate})
        row.insert.assert_called_once_with()
        self.frappe.db.commit.assert_not_called()

    def test_import_preserves_existing_rate_and_rejects_conflict(self):
        api = self.load("api.exchange")
        rate = {
            "date": "2026-11-20",
            "from_currency": "USD",
            "to_currency": "TRY",
            "exchange_rate": Decimal("35.50"),
            "for_buying": 1,
            "for_selling": 0,
        }
        self.frappe.db.exists.return_value = True
        self.frappe.db.get_value.return_value = 35.50
        with patch.object(api, "fetch_rates", return_value=[rate]):
            self.assertEqual(api.import_rates()["unchanged"], 1)
        self.frappe.db.get_value.return_value = 99
        with patch.object(api, "fetch_rates", return_value=[rate]), self.assertRaises(ValueError):
            api.import_rates()
        self.frappe.get_doc.assert_not_called()

    def test_import_rejects_conflicting_combined_buying_selling_record(self):
        api = self.load("api.exchange")
        rate = {
            "date": "2026-11-20",
            "from_currency": "USD",
            "to_currency": "TRY",
            "exchange_rate": Decimal("35.50"),
            "for_buying": 1,
            "for_selling": 0,
        }
        self.frappe.db.exists.side_effect = lambda kind, filters: (
            kind == "Currency" or (filters.get("for_buying") == 1 and filters.get("for_selling") == 1)
        )
        self.frappe.db.get_value.return_value = 99
        with patch.object(api, "fetch_rates", return_value=[rate]), self.assertRaises(ValueError):
            api.import_rates()
        self.frappe.get_doc.assert_not_called()

    def test_fetch_uses_fixed_tls_url_without_redirects_and_with_timeout(self):
        api = self.load("api.exchange")
        response = Mock()
        response.status_code = 200
        response.iter_content.return_value = [
            b'<Tarih_Date Date="11/20/2026"><Currency CurrencyCode="USD">',
            b"<Unit>1</Unit><ForexBuying>35.50</ForexBuying><ForexSelling>35.70</ForexSelling></Currency></Tarih_Date>",
        ]
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        client = SimpleNamespace(get=Mock(return_value=response), RequestException=RuntimeError)
        with (
            patch.dict("sys.modules", {"requests": client}),
            patch.object(api, "bulletin_today", return_value=date(2026, 11, 23)),
        ):
            self.assertEqual(len(api.fetch_rates()), 2)
        client.get.assert_called_once_with(
            "https://www.tcmb.gov.tr/kurlar/today.xml", timeout=(3, 10), allow_redirects=False, stream=True
        )

    def test_fetch_rejects_redirect_and_large_response(self):
        api = self.load("api.exchange")
        for status, chunks in [(302, []), (200, [b"x" * 262145])]:
            response = Mock(status_code=status)
            response.iter_content.return_value = chunks
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            client = SimpleNamespace(get=Mock(return_value=response), RequestException=RuntimeError)
            with patch.dict("sys.modules", {"requests": client}), self.assertRaises(ValueError):
                api.fetch_rates()
