# SPDX-License-Identifier: MIT
"""Bench-free tests for legacy `Disabled` deletion records in `platform_core.identity.anonymization`."""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import hmac
import importlib.util
from pathlib import Path
import sys
import types
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
ANONYMIZATION_PATH = ROOT / "apps" / "platform_core" / "platform_core" / "identity" / "anonymization.py"
ISSUER = "https://id.example.test/realms/platform"
HMAC_KEY = "test-deletion-hmac-key"
LINK = "PLT Identity Link"
DELETION = "PLT Identity Deletion"
SUBJECT_A = "11111111-1111-4111-8111-111111111111"
SUBJECT_B = "22222222-2222-4222-8222-222222222222"
USER_A = "legacy.member@example.test"
USER_B = "other.member@example.test"


class ValidationError(Exception):
    http_status_code = 417


class ConflictError(ValidationError):
    http_status_code = 409


class NotFoundError(ValidationError):
    http_status_code = 404


class DeadlockError(Exception):
    pass


class RetryJobError(Exception):
    pass


class DictRow(dict):
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError as error:
            raise AttributeError(key) from error


def _digest(issuer: str, subject: str) -> str:
    return hmac.new(HMAC_KEY.encode(), f"{issuer}\n{subject}".encode(), hashlib.sha256).hexdigest()


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, attr in attrs.items():
        setattr(mod, key, attr)
    return mod


class FakeDeletionSite:
    def __init__(self):
        self.tables = {
            "User": {},
            LINK: {},
            DELETION: {},
            "Version": {},
            "Comment": {},
        }
        self.sessions: dict[str, list[str]] = {}
        self.session_queries: list[str | None] = []
        self.lock_order: list[tuple[str, str]] = []
        self.anonymized: list[tuple[str, str, str | None]] = []
        self.scrubbed: list[tuple[str, str]] = []
        self.passwords_deleted: list[str] = []
        self.after_commit: set = set()
        self.frappe = self._build_frappe()

    def _build_frappe(self):
        db = SimpleNamespace(
            get_value=self._get_value,
            set_value=self._set_value,
            exists=self._exists,
            delete=self._delete,
            table_exists=lambda doctype: doctype in self.tables,
            commit=self._commit,
            rollback=lambda: None,
            after_commit=SimpleNamespace(add=self.after_commit.add),
        )
        cache = SimpleNamespace(
            delete_key=lambda key: None,
            hdel=lambda name, key: None,
        )
        return _module(
            "frappe",
            __version__="16.60.0",
            _=lambda text, context=None: text,
            ValidationError=ValidationError,
            QueryDeadlockError=DeadlockError,
            QueryTimeoutError=DeadlockError,
            RetryBackgroundJobError=RetryJobError,
            _dict=DictRow,
            conf={"kimlik_deletion_hmac_key": HMAC_KEY},
            flags=SimpleNamespace(in_install=False, in_migrate=False, in_personal_data_deletion=False),
            db=db,
            cache=cache,
            get_all=self._get_all,
            get_doc=self._get_doc,
            new_doc=self._new_doc,
            enqueue=lambda *args, **kwargs: None,
            throw=self._throw,
        )

    @staticmethod
    def _throw(message, exc=ValidationError):
        raise exc(message)

    def _commit(self):
        for callback in list(self.after_commit):
            callback()

    def _match(self, row: dict, filters) -> bool:
        if isinstance(filters, str):
            return row.get("name") == filters
        for key, expected in (filters or {}).items():
            actual = row.get(key)
            if isinstance(expected, (list, tuple)) and len(expected) == 2:
                op, target = expected
                if op == ">" and not (actual is not None and actual > target):
                    return False
                if op == "in" and actual not in target:
                    return False
            elif actual != expected:
                return False
        return True

    def _find(self, doctype: str, filters):
        rows = [
            row
            for row in sorted(self.tables[doctype].values(), key=lambda stored_row: stored_row["name"])
            if self._match(row, filters)
        ]
        return rows[0] if rows else None

    def _exists(self, doctype: str, filters) -> bool:
        return self._find(doctype, filters) is not None

    def _get_value(self, doctype: str, filters, fieldname="name", as_dict=False, for_update=False):
        row = self._find(doctype, filters)
        if for_update:
            target = filters if isinstance(filters, str) else (row["name"] if row else str(filters))
            self.lock_order.append((doctype, target))
        if row is None:
            return None
        if isinstance(fieldname, (list, tuple)):
            if as_dict:
                return DictRow({key: row.get(key) for key in fieldname})
            return tuple(row.get(key) for key in fieldname)
        if as_dict:
            return DictRow({fieldname: row.get(fieldname)})
        return row.get(fieldname)

    def _set_value(self, doctype: str, name: str, fieldname, field_value=None, update_modified=True):
        row = self.tables[doctype][name]
        if isinstance(fieldname, dict):
            row.update(fieldname)
        else:
            row[fieldname] = field_value

    def _delete(self, doctype: str, filters):
        kept = {
            key: row
            for key, row in self.tables[doctype].items()
            if not self._match(row, filters)
        }
        self.tables[doctype] = kept

    def _get_all(self, doctype: str, filters=None, fields=None, order_by=None, limit=None):
        rows = [
            row
            for row in sorted(self.tables[doctype].values(), key=lambda stored_row: stored_row["name"])
            if self._match(row, filters)
        ]
        if limit is not None:
            rows = rows[:limit]
        selected = fields or ["name"]
        return [DictRow({field: row.get(field) for field in selected}) for row in rows]

    def _get_doc(self, doctype: str, name: str):
        row = self.tables[doctype][name]
        return SimpleNamespace(**row)

    def _new_doc(self, doctype: str):
        site = self
        fields: dict = {"doctype": doctype}

        class Doc:
            def update(self, updates: dict):
                fields.update(updates)

            def insert(self):
                self.name = fields.get("identity_hash") or f"doc-{len(site.tables[doctype]) + 1}"
                site.tables[doctype][self.name] = DictRow(name=self.name, **fields)
                return self

        return Doc()

    def get_sessions_to_clear(self, user=None, force=False):
        self.session_queries.append(user)
        if user is None:
            raise AssertionError("close_sessions must never query sessions with user=None")
        sids = list(self.sessions.get(user, ()))
        return sids[:100]

    def delete_session(self, sid=None, user=None, reason=None):
        if user in self.sessions and sid in self.sessions[user]:
            self.sessions[user].remove(sid)

    def rename_doc(self, doc=None, new=None, force=False, show_alert=False):
        old_row = dict(self.tables["User"].pop(doc.name))
        old_row["name"] = new
        self.tables["User"][new] = DictRow(old_row)

    def load_module(self):
        provisioning = _module(
            "platform_core.identity.provisioning",
            LINK=LINK,
            MAX_SUBJECT=255,
            _issuer=lambda payload: payload["issuer"],
            _text=lambda payload, key, limit: payload[key],
        )
        exceptions = _module(
            "platform_core.identity.exceptions",
            AnonymizationPending=ConflictError,
            DeletionKeyMissing=ValidationError,
            IdentityConflict=ConflictError,
            IdentityDeleted=ValidationError,
            IdentityNotFound=NotFoundError,
        )
        legal_hold = _module(
            "platform_core.privacy.legal_hold",
            HOLD="hold",
            ALLOW="allow",
            decide_for_person=lambda user: SimpleNamespace(action="allow", as_dict=lambda: {}),
        )
        user_controller = _module("frappe.core.doctype.user.user")
        stand_ins = {
            "frappe": self.frappe,
            "frappe.core": _module("frappe.core"),
            "frappe.core.doctype": _module("frappe.core.doctype"),
            "frappe.core.doctype.user": _module("frappe.core.doctype.user", user=user_controller),
            "frappe.core.doctype.user.user": user_controller,
            "frappe.model": _module("frappe.model"),
            "frappe.model.rename_doc": _module("frappe.model.rename_doc", rename_doc=self.rename_doc),
            "frappe.sessions": _module(
                "frappe.sessions",
                delete_session=self.delete_session,
                get_sessions_to_clear=self.get_sessions_to_clear,
            ),
            "frappe.utils": _module(
                "frappe.utils", __path__=[], now_datetime=lambda: datetime(2027, 1, 2, 12, 0)
            ),
            "frappe.utils.background_jobs": _module(
                "frappe.utils.background_jobs",
                get_job=lambda job_id: None,
                is_job_enqueued=lambda job_id: False,
            ),
            "frappe.utils.password": _module(
                "frappe.utils.password",
                delete_all_passwords_for=lambda doctype, user: self.passwords_deleted.append(user),
            ),
            "platform_core.identity": _module(
                "platform_core.identity",
                anonymization_scope=_module(
                    "anonymization_scope",
                    anonymize=lambda user, anon, deletion=None: self.anonymized.append((user, anon, deletion)),
                    scrub_after_rename=lambda user, anon: self.scrubbed.append((user, anon)),
                ),
                keycloak_session=_module("keycloak_session", forget=lambda sid, stored=False: None),
                provisioning=provisioning,
            ),
            "platform_core.identity.exceptions": exceptions,
            "platform_core.privacy": _module("platform_core.privacy", legal_hold=legal_hold),
            "platform_core.session_storage": _module(
                "platform_core.session_storage", stored_sid_argument=lambda sid: {"sid": sid}
            ),
        }
        spec = importlib.util.spec_from_file_location("platform_core_anonymization_legacy_test", ANONYMIZATION_PATH)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, stand_ins):
            spec.loader.exec_module(module)
        self._stand_ins = stand_ins
        return module

    @contextmanager
    def active(self):
        with patch.dict(sys.modules, self._stand_ins):
            yield


class LegacyDisabledDeletionTests(unittest.TestCase):
    def setUp(self):
        self.site = FakeDeletionSite()
        self.anonymization = self.site.load_module()

    def _add_user(self, email: str, enabled: int = 1):
        self.site.tables["User"][email] = DictRow(name=email, enabled=enabled, api_key="key-1")

    def _add_link(self, name: str, subject: str, user: str):
        self.site.tables[LINK][name] = DictRow(name=name, issuer=ISSUER, subject=subject, user=user)

    def _add_deletion(self, subject: str, state: str = "Disabled", user: str | None = None):
        digest = _digest(ISSUER, subject)
        self.site.tables[DELETION][digest] = DictRow(
            name=digest,
            identity_hash=digest,
            state=state,
            user=user,
            deleted_at=datetime(2026, 12, 1, 9, 0),
        )
        return digest

    def test_legacy_disabled_record_without_user_backfills_from_link_and_completes(self):
        self._add_user(USER_A, enabled=0)
        self._add_link("link-a", SUBJECT_A, USER_A)
        digest = self._add_deletion(SUBJECT_A, state="Disabled", user=None)
        self.site.sessions[USER_A] = ["sid-1", "sid-2"]

        with self.site.active():
            outcome = self.anonymization.anonymize_user({"issuer": ISSUER, "subject": SUBJECT_A})

        self.assertEqual(outcome["status"], "Anonymized")
        self.assertTrue(outcome["anonymized"])
        self.assertTrue(outcome["found"])
        self.assertEqual(self.site.sessions[USER_A], [])
        self.assertNotIn(None, self.site.session_queries)
        self.assertNotIn(USER_A, self.site.tables["User"])
        self.assertEqual(self.site.tables[LINK], {})
        self.assertEqual(self.site.tables[DELETION][digest]["state"], "Anonymized")
        self.assertEqual(self.site.tables[DELETION][digest]["user"], outcome["user"])

    def test_disabled_record_without_identity_link_completes_from_recorded_user(self):
        self._add_user(USER_A, enabled=0)
        digest = self._add_deletion(SUBJECT_A, state="Disabled", user=USER_A)
        self.site.sessions[USER_A] = ["sid-1"]
        self.site.lock_order.clear()

        with self.site.active():
            outcome = self.anonymization.anonymize_user({"issuer": ISSUER, "subject": SUBJECT_A})

        self.assertEqual(outcome["status"], "Anonymized")
        self.assertEqual(self.site.sessions[USER_A], [])
        self.assertNotIn(USER_A, self.site.tables["User"])
        self.assertEqual(self.site.tables[DELETION][digest]["state"], "Anonymized")
        # Step 2 must lock User before PLT Identity Link and PLT Identity Deletion, never Link after Deletion.
        self.assertEqual(
            [doctype for doctype, _target in self.site.lock_order],
            [LINK, DELETION, DELETION, "User", LINK, LINK, DELETION, DELETION],
        )

    def test_disabled_record_without_own_link_refuses_address_rebound_to_another_identity(self):
        self._add_user(USER_A, enabled=1)
        self._add_link("link-b", SUBJECT_B, USER_A)
        digest = self._add_deletion(SUBJECT_A, state="Disabled", user=USER_A)

        with self.site.active(), self.assertRaises(ConflictError):
            self.anonymization.anonymize_user({"issuer": ISSUER, "subject": SUBJECT_A})

        self.assertIn(USER_A, self.site.tables["User"])
        self.assertEqual(self.site.tables["User"][USER_A]["enabled"], 1)
        self.assertEqual(self.site.tables[DELETION][digest]["state"], "Disabled")
        self.assertEqual(self.site.anonymized, [])

    def test_disabled_record_missing_both_user_and_link_never_clears_unscoped_sessions(self):
        self._add_deletion(SUBJECT_A, state="Disabled", user=None)

        with self.site.active(), self.assertRaises(NotFoundError):
            self.anonymization.anonymize_user({"issuer": ISSUER, "subject": SUBJECT_A})

        self.assertEqual(self.site.session_queries, [])

    def test_inspect_disabled_deletions_flags_unlinked_and_conflicting_records_without_personal_data(self):
        self._add_user(USER_A, enabled=0)
        self._add_user(USER_B, enabled=0)
        self._add_link("link-a", SUBJECT_A, USER_A)
        linked_digest = self._add_deletion(SUBJECT_A, state="Disabled", user=None)
        unlinked_with_user = self._add_deletion(SUBJECT_B, state="Disabled", user=USER_B)
        orphan_digest = _digest(ISSUER, "33333333-3333-4333-8333-333333333333")
        self.site.tables[DELETION][orphan_digest] = DictRow(
            name=orphan_digest,
            identity_hash=orphan_digest,
            state="Disabled",
            user=None,
            deleted_at=datetime(2026, 12, 2, 9, 0),
        )
        rebound_digest = _digest(ISSUER, "44444444-4444-4444-8444-444444444444")
        self.site.tables[DELETION][rebound_digest] = DictRow(
            name=rebound_digest,
            identity_hash=rebound_digest,
            state="Disabled",
            user=USER_A,
            deleted_at=datetime(2026, 12, 3, 9, 0),
        )

        with self.site.active():
            report = {row["identity_hash"]: row for row in self.anonymization.inspect_disabled_deletions()}

        self.assertEqual(set(report), {linked_digest, unlinked_with_user, orphan_digest, rebound_digest})
        self.assertFalse(report[linked_digest]["stuck"])
        self.assertTrue(report[linked_digest]["has_matching_link"])
        self.assertFalse(report[unlinked_with_user]["stuck"])
        self.assertTrue(report[unlinked_with_user]["has_user"])
        self.assertTrue(report[orphan_digest]["stuck"])
        self.assertTrue(report[rebound_digest]["stuck"])
        self.assertTrue(report[rebound_digest]["conflicting_link"])
        rendered = repr(report)
        for secret in (SUBJECT_A, SUBJECT_B, USER_A, USER_B):
            self.assertNotIn(secret, rendered)


if __name__ == "__main__":
    unittest.main()
