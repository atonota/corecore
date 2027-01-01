# SPDX-License-Identifier: MIT
"""CC-P403: verify Turkish alphabetical order across page boundaries and prevent order breaks.

Exercises the product HTTP entry point `platform_core.api.collection.list_records` on both a
real bench test site (`test-cc-p403.localhost`) and a lightweight stand-in boundary when no
bench virtualenv is active:

- CC-P403-A: 61 synthetic records with `C`, `C-cedilla`, `I`, `I-dot`, `dotless-i`, `i`, `S`
  and `S-cedilla` read in 20-row pages match an independent Turkish alphabetical reference
  with no missing or duplicate rows.
- CC-P403-B: equal Turkish names sorted in ascending and descending directions resolve ties
  deterministically across re-reads while preserving filters and record permissions.
- CC-P403-C: large list pagination records query count, duration and fetched row count without
  loading the whole table into memory, and refuses hidden, restricted or masked sort fields.
"""

from __future__ import annotations

import json
import sys
import unicodedata
import unittest
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

from platform_core.tests.cc_p403_bench_sandbox import (  # noqa: E402
	CCP403BenchSandbox,
	_make_sandbox,
)
from platform_core.tests.cc_p403_runtime import (  # noqa: E402
	HAS_PYDANTIC,
	HAS_PYPIKA,
	REAL_FRAPPE,
	MissingDocumentError,
	PermissionDeniedError,
	ValidationFailedError,
	collection_api,
	collection_mod,
	company_limit_mod,
	field_purpose_mod,
	frappe_mod,
	list_export_mod,
	pypika_mod,
	session_locale_mod,
)
from platform_core.tests.cc_p403_stand_in_sandbox import (  # noqa: E402
	CCP403StandInSandbox,
	_FakeMeta,
)

__all__ = [
	"CCP403BenchSandbox",
	"CCP403StandInSandbox",
	"HAS_PYDANTIC",
	"HAS_PYPIKA",
	"MissingDocumentError",
	"PACKAGE",
	"PermissionDeniedError",
	"REAL_FRAPPE",
	"SYNTHETIC_61_TITLES",
	"TestCCP403CrossPageTurkishOrdering",
	"ValidationFailedError",
	"collection_api",
	"collection_mod",
	"company_limit_mod",
	"field_purpose_mod",
	"frappe_mod",
	"independent_turkish_key",
	"list_export_mod",
	"pypika_mod",
	"session_locale_mod",
]


# Independent Turkish reference rule from TDK 29-letter order plus ASCII digits and Q/W/X.
# Never imported from the module under test (rule D-1).
_REFERENCE_TR_ORDER = "0123456789abc\u00e7defg\u011fh\u0131ijklmno\u00f6pqrs\u015ftu\u00fcvwxyz"
_REFERENCE_TR_INDEX = {char: index for index, char in enumerate(_REFERENCE_TR_ORDER)}
_REFERENCE_CIRCUMFLEX = str.maketrans({"\u00e2": "a", "\u00ee": "i", "\u00fb": "u"})


def independent_turkish_key(raw_text: str) -> tuple[tuple[int, int], ...]:
	"""Independent Turkish alphabetical key derived directly from specification rules."""
	composed = unicodedata.normalize("NFC", raw_text)
	turkic_lower = composed.replace("\u0130", "i").replace("I", "\u0131").lower()
	folded = unicodedata.normalize("NFC", turkic_lower.casefold()).translate(_REFERENCE_CIRCUMFLEX)
	fallback_rank = len(_REFERENCE_TR_INDEX)
	return tuple((_REFERENCE_TR_INDEX.get(ch, fallback_rank), ord(ch)) for ch in folded)



SYNTHETIC_61_TITLES: tuple[str, ...] = (
	"Candan Kaya",
	"caner ayd\u0131n",
	"Cansu Y\u0131ld\u0131z",
	"Cemal Arslan",
	"cemile ko\u00e7",
	"Cemre Polat",
	"Cengiz Aksoy",
	"Ceren \u00d6zt\u00fcrk",
	"Cevdet Kurt",
	"Ceyda \u015een",
	"Ceyhun Erdem",
	"\u00c7a\u011fatay Demir",
	"\u00e7a\u011fla y\u0131lmaz",
	"\u00c7a\u011flar Tekin",
	"\u00c7a\u011fr\u0131 Bulut",
	"\u00c7etin Karaca",
	"\u00e7i\u00e7ek do\u011fan",
	"\u00c7i\u011fdem Acar",
	"\u00c7\u0131nar Yal\u00e7\u0131n",
	"\u00c7olpan G\u00fcler",
	"\u00c7orum \u015eubesi",
	"I\u011fd\u0131r Deposu",
	"Ilgaz Ak\u0131n",
	"Ilg\u0131n Boz",
	"Il\u0131ca Merkezi",
	"Irmak \u00c7elik",
	"Isparta Birimi",
	"I\u015f\u0131k Toprak",
	"I\u015f\u0131l Ekinci",
	"I\u015f\u0131lay Mutlu",
	"\u0131l\u0131k r\u00fczgar",
	"\u0131lg\u0131m tan",
	"\u0131rmak su",
	"\u0131s\u0131tma hatt\u0131",
	"\u0131\u015f\u0131l g\u00fcne\u015f",
	"\u0131\u015f\u0131lt\u0131 at\u00f6lyesi",
	"\u0130brahim Korkmaz",
	"\u0130clal Yavuz",
	"\u0130dil Yaman",
	"\u0130hsan Sezer",
	"\u0130layda K\u0131l\u0131\u00e7",
	"\u0130lhan \u00c7etin",
	"\u0130lker Uysal",
	"\u0130nci Bayram",
	"\u0130pek Soylu",
	"\u0130zmir Ofisi",
	"ibrahim duman",
	"idris kaplan",
	"iklim enerji",
	"ilknur bal",
	"imran kaya",
	"inan\u00e7 g\u00fcnd\u00fcz",
	"Sabri Eren",
	"Sadiye Avc\u0131",
	"Salih Ta\u015f",
	"Samsun Liman\u0131",
	"Selim \u00dcnsal",
	"ufuk s\u00f6nmez",
	"Sinop \u0130skelesi",
	"\u015eahin Beyaz",
	"\u015eeyma Aktaş",
)


class TestCCP403CrossPageTurkishOrdering(unittest.TestCase):
	"""Verify cross-page Turkish alphabetical ordering, deterministic tie resolution and query bounds."""

	def test_cc_p403_a_sixty_one_turkish_records_keep_order_across_twenty_row_pages(self):
		"""CC-P403-A: 61 synthetic records across 20-row pages match the independent Turkish reference."""
		titles = list(SYNTHETIC_61_TITLES)
		# Replace index 57 so every entry starts with C, C-cedilla, I, dotless-i, I-dot, i, S or S-cedilla.
		titles[57] = "\u015eule Aydo\u011fan"
		self.assertEqual(len(titles), 61)
		required_initials = {"C", "\u00c7", "I", "\u0130", "\u0131", "i", "S", "\u015e"}
		observed_initials = {entry[0] for entry in titles}
		self.assertTrue(required_initials.issubset(observed_initials))

		# Shuffle deterministic record IDs relative to alphabetical titles so neither insertion
		# order nor primary-key order accidentally coincides with Turkish alphabetical order.
		records = [
			{
				"name": f"CCP403-A-{((idx * 19) % 61) + 1:03d}",
				"title": title_text,
				"department": "Operasyon",
				"access_scope": "public",
			}
			for idx, title_text in enumerate(titles)
		]
		sandbox = _make_sandbox(self, records)

		for direction in ("asc", "desc"):
			with self.subTest(direction=direction):
				page_lengths = []
				combined_rows: list[dict] = []
				for start in (0, 20, 40, 60):
					page = sandbox.call_list_records(
						fields=json.dumps(["name", "title"]),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					page_lengths.append(len(page))
					combined_rows.extend(page)

				self.assertEqual(page_lengths, [20, 20, 20, 1])
				returned_ids = [row["name"] for row in combined_rows]
				self.assertEqual(len(returned_ids), 61)
				self.assertEqual(len(set(returned_ids)), 61)

				# Independent Turkish reference: primary Turkish key in `direction`, tie-broken by `name asc`.
				expected = sorted(records, key=lambda record: record["name"])
				expected.sort(
					key=lambda record: independent_turkish_key(record["title"]),
					reverse=(direction == "desc"),
				)
				self.assertEqual(
					[(row["name"], row["title"]) for row in combined_rows],
					[(row["name"], row["title"]) for row in expected],
				)

	def test_cc_p403_b_equal_names_resolve_ties_stably_in_both_directions_with_filters_and_permissions(self):
		"""CC-P403-B: equal Turkish names resolve ties stably while keeping filters and permissions."""
		# 26 permitted rows in `Operasyon` (crossing the 20-row page boundary!) plus filtered-out
		# rows in `Finans` and unpermitted rows in `restricted`.
		equal_clusters = [
			("CCP403-B-03", "\u00e7a\u011fla"),
			("CCP403-B-01", "\u00c7a\u011fla"),
			("CCP403-B-02", "\u00c7A\u011eLA"),
			("CCP403-B-06", "cem"),
			("CCP403-B-04", "Cem"),
			("CCP403-B-05", "CEM"),
			("CCP403-B-09", "\u0131\u015f\u0131k"),
			("CCP403-B-07", "I\u015f\u0131k"),
			("CCP403-B-08", "I\u015eIK"),
			("CCP403-B-12", "ipek"),
			("CCP403-B-10", "\u0130pek"),
			("CCP403-B-11", "\u0130PEK"),
			("CCP403-B-15", "selim"),
			("CCP403-B-13", "Selim"),
			("CCP403-B-14", "SEL\u0130M"),
			("CCP403-B-18", "\u015fahin"),
			("CCP403-B-16", "\u015eahin"),
			("CCP403-B-17", "\u015eAH\u0130N"),
			("CCP403-B-21", "\u00e2dem"),
			("CCP403-B-19", "Adem"),
			("CCP403-B-20", "\u00c2dem"),
			("CCP403-B-24", "candan"),
			("CCP403-B-22", "Candan"),
			("CCP403-B-23", "CANDAN"),
			("CCP403-B-26", "\u015fule"),
			("CCP403-B-25", "\u015eule"),
		]
		records = [
			{
				"name": rec_id,
				"title": title_text,
				"department": "Operasyon",
				"access_scope": "team-open",
			}
			for rec_id, title_text in equal_clusters
		]
		# Add noise rows that must be excluded by filter (`Finans`) or by row permission (`team-secret`).
		records.extend(
			[
				{
					"name": "CCP403-B-FIN-01",
					"title": "Cem",
					"department": "Finans",
					"access_scope": "team-open",
				},
				{
					"name": "CCP403-B-FIN-02",
					"title": "I\u015f\u0131k",
					"department": "Finans",
					"access_scope": "team-open",
				},
				{
					"name": "CCP403-B-SEC-01",
					"title": "Cem",
					"department": "Operasyon",
					"access_scope": "team-secret",
				},
				{
					"name": "CCP403-B-SEC-02",
					"title": "\u0130pek",
					"department": "Operasyon",
					"access_scope": "team-secret",
				},
			]
		)
		reader_email = CCP403BenchSandbox.READER_USER if REAL_FRAPPE else CCP403StandInSandbox.READER_USER
		sandbox = _make_sandbox(
			self,
			records,
			allowed_scopes_by_user={reader_email: {"team-open"}},
		)
		permitted_operasyon = [
			row for row in records if row["department"] == "Operasyon" and row["access_scope"] == "team-open"
		]
		self.assertEqual(len(permitted_operasyon), 26)

		for direction in ("asc", "desc"):
			with self.subTest(direction=direction):
				first_pass: list[dict] = []
				second_pass: list[dict] = []
				for start in (0, 20):
					page_one = sandbox.call_list_records(
						user=reader_email,
						fields=json.dumps(["name", "title", "department"]),
						filters=json.dumps({"department": "Operasyon"}),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					page_repeat = sandbox.call_list_records(
						user=reader_email,
						fields=json.dumps(["name", "title", "department"]),
						filters=json.dumps({"department": "Operasyon"}),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					self.assertEqual(page_one, page_repeat)
					first_pass.extend(page_one)
					second_pass.extend(page_repeat)

				self.assertEqual(first_pass, second_pass)
				self.assertEqual(len(first_pass), 26)
				returned_names = [row["name"] for row in first_pass]
				self.assertFalse(any(name.startswith("CCP403-B-FIN-") for name in returned_names))
				self.assertFalse(any(name.startswith("CCP403-B-SEC-") for name in returned_names))

				expected = sorted(permitted_operasyon, key=lambda record: record["name"])
				expected.sort(
					key=lambda record: independent_turkish_key(record["title"]),
					reverse=(direction == "desc"),
				)
				self.assertEqual(returned_names, [record["name"] for record in expected])

	def test_cc_p403_c_large_list_measures_query_count_duration_memory_bound_and_blocks_hidden_fields(self):
		"""CC-P403-C: large list reads one 20-row page, records metrics and denies hidden sort fields."""
		prefixes = (
			"Cem",
			"\u00c7a\u011fla",
			"I\u011fd\u0131r",
			"\u0131\u015f\u0131k",
			"\u0130zmir",
			"ipek",
			"Selim",
			"\u015eahin",
			"Ceyhan",
			"\u00c7\u0131nar",
		)
		large_records = [
			{
				"name": f"CCP403-C-{index:04d}",
				"title": f"{prefixes[index % len(prefixes)]} Kay\u0131t {(index * 37) % 400:03d}",
				"department": "Operasyon",
				"access_scope": "public",
			}
			for index in range(400)
		]
		sandbox = _make_sandbox(self, large_records)

		recorder_cls = getattr(collection_mod, "ListPageMetricsRecorder", None)
		self.assertIsNotNone(
			recorder_cls,
			"Expected OOP ListPageMetricsRecorder in platform_core.shell.collection for CC-P403-C.",
		)
		recorder = recorder_cls()

		sandbox.reset_counters()
		started = perf_counter()
		middle_page = sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
			limit_start=120,
			limit_page_length=20,
		)
		elapsed_ms = (perf_counter() - started) * 1000.0

		self.assertEqual(len(middle_page), 20)
		# Entire 400-row table must not be fetched into Python memory, and only one table SELECT runs.
		self.assertEqual(sandbox.rows_materialized, 20)
		self.assertEqual(sandbox.executed_queries, 1)

		expected_all = sorted(large_records, key=lambda record: record["name"])
		expected_all.sort(key=lambda record: independent_turkish_key(record["title"]))
		self.assertEqual(
			[(row["name"], row["title"]) for row in middle_page],
			[(row["name"], row["title"]) for row in expected_all[120:140]],
		)

		self.assertEqual(len(recorder.measurements), 1)
		measurement = recorder.measurements[0]
		# Cold-cache Frappe permission/schema lookups add a small O(1) number of metadata queries,
		# never O(N) queries across the 400-row table.
		self.assertGreaterEqual(measurement.query_count, 1)
		self.assertLessEqual(measurement.query_count, 10)
		self.assertEqual(measurement.rows_fetched, 20)
		self.assertTrue(measurement.pre_paginated_locale_order)
		self.assertFalse(measurement.post_pagination_fallback)
		self.assertGreaterEqual(measurement.duration_ms, 0.0)
		self.assertLessEqual(measurement.duration_ms, elapsed_ms + 50.0)

		# A warm repeat read executes no more queries than the cold read and still fetches 20 rows.
		warm_page = sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
			limit_start=120,
			limit_page_length=20,
		)
		self.assertEqual(warm_page, middle_page)
		self.assertEqual(len(recorder.measurements), 2)
		warm_measurement = recorder.measurements[1]
		self.assertGreaterEqual(warm_measurement.query_count, 1)
		self.assertLessEqual(warm_measurement.query_count, measurement.query_count)
		self.assertEqual(warm_measurement.rows_fetched, 20)

		# Hidden (`hidden=1`), higher-permlevel, masked, sensitivity-protected and export-only
		# fields must never open for sorting and must fail closed before executing any list query.
		privileged_user = (
			CCP403BenchSandbox.PRIVILEGED_USER if REAL_FRAPPE else CCP403StandInSandbox.PRIVILEGED_USER
		)
		reader_user = CCP403BenchSandbox.READER_USER if REAL_FRAPPE else CCP403StandInSandbox.READER_USER
		denied_before = recorder.denied_sort_count
		expected_denials = 0
		for forbidden_field in (
			"hidden_note",
			"internal_note",
			"masked_code",
			"tax_identity",
			"audit_only_tag",
		):
			for direction in ("asc", "desc"):
				with self.subTest(forbidden_field=forbidden_field, direction=direction):
					sandbox.reset_counters()
					expected_denials += 1
					with self.assertRaises(frappe_mod.PermissionError):
						sandbox.call_list_records(
							user=reader_user,
							observer=recorder,
							fields=json.dumps(["name", "title"]),
							order_by=f"{forbidden_field} {direction}",
							limit_start=0,
							limit_page_length=20,
						)
					self.assertEqual(sandbox.executed_queries, 0)
					self.assertEqual(sandbox.rows_materialized, 0)

		# Even a privileged role cannot sort by a `hidden=1` field.
		for direction in ("asc", "desc"):
			sandbox.reset_counters()
			expected_denials += 1
			with self.assertRaises(frappe_mod.PermissionError):
				sandbox.call_list_records(
					user=privileged_user,
					observer=recorder,
					fields=json.dumps(["name", "title"]),
					order_by=f"hidden_note {direction}",
					limit_start=0,
					limit_page_length=20,
				)
			self.assertEqual(sandbox.executed_queries, 0)
			self.assertEqual(sandbox.rows_materialized, 0)

		self.assertEqual(recorder.denied_sort_count - denied_before, expected_denials)

	def test_constructor_injection_decomposed_text_and_name_tie_break(self):
		"""OOP collaborators validate inputs, fold NFD text and omit unrequested `name` columns."""
		with self.assertRaises(ValueError):
			collection_mod.CollateExpression(pypika_mod.Table("tabSample")["title"], "utf8mb4_invalid")
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(locale_resolver="not-callable")
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(order_compiler=object())
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(observer=object())
		with self.assertRaises(TypeError):
			collection_mod.ListPageMetricsRecorder().record("not-a-measurement")

		# NFD decomposed `I` + dot above and `c` + cedilla sort identically to composed NFC forms,
		# and omitted `name` in `fields` does not leak into returned dictionaries.
		nfd_records = [
			{
				"name": f"CCP403-D-{index:02d}",
				"title": (
					"I\u0307zmir NFD"
					if index == 0
					else ("c\u0327a\u011fla NFD" if index == 1 else f"Cem Sat\u0131r {index:02d}")
				),
				"department": "Operasyon",
				"access_scope": "public",
			}
			for index in range(25)
		]
		sandbox = _make_sandbox(self, nfd_records)
		combined_titles: list[str] = []
		for start in (0, 20):
			page = sandbox.call_list_records(
				fields=json.dumps(["title"]),
				order_by="title asc",
				limit_start=start,
				limit_page_length=20,
			)
			for row in page:
				self.assertEqual(list(row.keys()), ["title"])
				combined_titles.append(row["title"])

		self.assertEqual(len(combined_titles), 25)
		# All 23 `Cem Satir ..` entries must come before `c-cedilla` NFD, which comes before `I-dot` NFD.
		self.assertEqual(combined_titles[-2:], ["c\u0327a\u011fla NFD", "I\u0307zmir NFD"])

	def test_hidden_autoname_measured_sql_count_bounded_recorder_and_multi_column_sort(self):
		"""Verify hidden autoname protection, real SQL counting, bounded metrics and multi-column sorts."""
		# 1. `autoname` derived from a `hidden=1` field refuses `order_by="name asc|desc"` and falls
		# back to `creation` tie-breaking instead of exposing hidden order.
		autoname_rows = [
			{
				"name": "Z-HIDDEN-9",
				"title": "Ayn\u0131 Ba\u015fl\u0131k",
				"hidden_note": "Z-HIDDEN-9",
				"creation": "2026-12-27 09:00:00",
			},
			{
				"name": "A-HIDDEN-1",
				"title": "Ayn\u0131 Ba\u015fl\u0131k",
				"hidden_note": "A-HIDDEN-1",
				"creation": "2026-12-27 10:00:00",
			},
		]
		hidden_id_sandbox = CCP403StandInSandbox(autoname_rows, autoname="field:hidden_note")
		recorder = collection_mod.ListPageMetricsRecorder(max_samples=3)
		for direction in ("asc", "desc"):
			hidden_id_sandbox.reset_counters()
			with self.assertRaises(PermissionDeniedError):
				hidden_id_sandbox.call_list_records(
					observer=recorder,
					fields=json.dumps(["title"]),
					order_by=f"name {direction}",
				)
			self.assertEqual(hidden_id_sandbox.executed_queries, 0)
		self.assertEqual(recorder.denied_sort_count, 2)

		# Allowed sort on `title` succeeds and breaks ties by `creation asc` rather than hidden `name`.
		safe_rows = hidden_id_sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
		)
		self.assertEqual([row["name"] for row in safe_rows], ["Z-HIDDEN-9", "A-HIDDEN-1"])

		# 2. Bounded capacity + company isolation on `ListPageMetricsRecorder`.
		with self.assertRaises(ValueError):
			collection_mod.ListPageMetricsRecorder(max_samples=0)
		with self.assertRaises(ValueError):
			collection_mod.ListPageMetricsRecorder(max_samples=True)
		with self.assertRaises(TypeError):
			collection_mod.ListPageMetricsRecorder(company_reader="invalid")

		active_company = ["company-alpha"]
		isolated_recorder = collection_mod.ListPageMetricsRecorder(
			max_samples=3,
			company_reader=lambda: active_company[0],
		)
		for idx in range(5):
			isolated_recorder.record(
				collection_mod.ListPageMeasurement(
					query_count=idx + 1,
					duration_ms=float(idx),
					rows_fetched=20,
					pre_paginated_locale_order=True,
				)
			)
		active_company[0] = "company-beta"
		isolated_recorder.record_denied_sort()
		self.assertEqual(
			[m.query_count for m in isolated_recorder.measurements_for("company-alpha")],
			[3, 4, 5],
		)
		self.assertEqual(isolated_recorder.denied_sort_count_for("company-alpha"), 0)
		self.assertEqual(isolated_recorder.measurements_for("company-beta"), ())
		self.assertEqual(isolated_recorder.denied_sort_count_for("company-beta"), 1)

		# 3. `query_count` dynamically counts actual `db.sql(...)` executions (never hardcoded to 1).
		sql_calls = []

		def fake_sql(statement, *_args, **_kwargs):
			sql_calls.append(statement)
			return [{"name": "R-1"}]

		fake_db = SimpleNamespace(
			db_type="sqlite",
			exists=lambda *_a, **_k: "Note",
			sql=fake_sql,
			get_value=lambda *_a, **_k: "tr-TR",
		)

		def two_query_get_list(*_args, **_kwargs):
			fake_frappe.db.sql("SELECT 1")
			return fake_frappe.db.sql("SELECT name FROM tabNote LIMIT 20")

		fake_meta = _FakeMeta("Note", [{"fieldname": "title", "fieldtype": "Data", "label": "Title"}])
		fake_frappe = SimpleNamespace(
			conf={},
			local=SimpleNamespace(site="cc-p403.localhost"),
			db=fake_db,
			get_meta=lambda _dt: fake_meta,
			get_roles=lambda *_a, **_k: ["CC P403 Reader"],
			get_hooks=lambda *_a, **_k: {},
			has_permission=lambda *_a, **_k: True,
			get_list=two_query_get_list,
			PermissionError=PermissionDeniedError,
		)
		dynamic_recorder = collection_mod.ListPageMetricsRecorder()
		masker = SimpleNamespace(
			name_exposes_masked_view_field=lambda *_a, **_k: False,
			should_mask_in_view=lambda *_a, **_k: False,
			mask_row_for_view=lambda _dt, row, *_a, **_k: row,
		)
		with (
			patch.object(collection_mod, "frappe", fake_frappe),
			patch.object(
				collection_mod,
				"get_permitted_fields",
				lambda *_a, **_k: ["name", "creation", "title"],
			),
			patch.object(list_export_mod, "list_rules_cover_record_rules", return_value=True),
		):
			reader = collection_mod.CollectionListReader(
				view_masker=masker,
				locale_resolver=lambda _u: "tr-TR",
				observer=dynamic_recorder,
			)
			reader.read(
				collection_mod.ListQuery(doctype="Note", order_by="title asc", limit_start=0),
				"cc-p403-reader@example.test",
			)
		self.assertEqual(len(dynamic_recorder.measurements), 1)
		measured_two = dynamic_recorder.measurements[0]
		self.assertEqual(measured_two.query_count, 2)
		self.assertFalse(measured_two.pre_paginated_locale_order)
		self.assertTrue(measured_two.post_pagination_fallback)

		# 4. Multi-column Turkish text sort (`department asc, title desc`) across 20-row pages.
		multi_rows = []
		departments = (
			"C\u0131haz",
			"\u00c7a\u011fr\u0131",
			"I\u011fd\u0131r",
			"\u0130zmir",
			"Samsun",
			"\u015eube",
		)
		names_pool = ("Cem", "\u00c7a\u011fla", "I\u015f\u0131k", "\u0130pek", "Selim", "\u015eahin")
		for idx in range(36):
			multi_rows.append(
				{
					"name": f"CCP403-M-{idx:02d}",
					"department": departments[idx % len(departments)],
					"title": f"{names_pool[(idx // 6) % len(names_pool)]} {idx:02d}",
					"access_scope": "public",
				}
			)
		multi_sandbox = _make_sandbox(self, multi_rows)
		multi_combined: list[dict] = []
		for start in (0, 20):
			multi_combined.extend(
				multi_sandbox.call_list_records(
					fields=json.dumps(["name", "department", "title"]),
					order_by="department asc, title desc",
					limit_start=start,
					limit_page_length=20,
				)
			)
		self.assertEqual(len(multi_combined), 36)
		expected_multi = sorted(multi_rows, key=lambda record: record["name"])
		expected_multi.sort(key=lambda record: independent_turkish_key(record["title"]), reverse=True)
		expected_multi.sort(key=lambda record: independent_turkish_key(record["department"]))
		self.assertEqual(
			[(r["name"], r["department"], r["title"]) for r in multi_combined],
			[(r["name"], r["department"], r["title"]) for r in expected_multi],
		)


if __name__ == "__main__":
	unittest.main()
