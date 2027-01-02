# SPDX-License-Identifier: MIT
"""A business measure is defined once, versioned, and read the same way in every view (CC-P713).

An app declares its measures in its own hooks.py. A released version never changes, a new
definition gets a new version:

	business_measures = {"net_sales": {"1.0.0": {"doctype": "Sales Invoice", "value_field": "net_total",
		"date_field": "posting_date", "currency_field": "currency", "filters": [["docstatus", "=", 1]]}}}

`read` turns one version, one period and one currency into one Insights v3 query. The dashboard
runs it with a `summarize` step, the detail view runs it with a `select` step. Both run through
Insights `Insights Query v3.execute` as the session user, so Insights filters the site table with
`frappe.get_list(..., user=user)` and the company rules of `access.hooks` apply. The source report
total comes from `frappe.get_list` with the same filters. The three totals must match, or the read
is refused. No second analytic database and no table is read directly.
"""

import hashlib
import json
import re

HOOK = "business_measures"
INSIGHTS_QUERY = "Insights Query v3"
SITE_DB = "Site DB"
FIELDS = ("doctype", "value_field", "date_field", "currency_field")
# Operators that Frappe filters and Insights v3.52.2 `FILTER_OPERATORS` read the same way.
OPERATORS = frozenset({"=", "!=", ">", "<", ">=", "<=", "in"})
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
MAX_DETAIL_ROWS = 1000
TOTAL = "total"


class MeasureDefinitionError(Exception):
	http_status_code = 417


class MeasureMismatchError(Exception):
	http_status_code = 409


def _one(frappe, name, version, key, declared):
	# frappe.get_hooks turns every leaf into a list. Two apps may not give one version two meanings.
	values = declared if isinstance(declared, list) else [declared]
	if len(set(map(str, values))) != 1:
		frappe.throw(frappe._("Measure {0} {1} has more than one {2}.").format(name, version, key),
			MeasureDefinitionError)
	return values[0]


def _definition(frappe, name, version, rule):
	definition = {key: _one(frappe, name, version, key, rule.get(key)) for key in FIELDS}
	filters = [list(row) for row in rule.get("filters") or []]
	if not all(definition.values()) or any(len(row) != 3 or row[1] not in OPERATORS for row in filters):
		frappe.throw(frappe._("Measure {0} {1} is not complete.").format(name, version), MeasureDefinitionError)
	definition["filters"] = sorted(filters, key=json.dumps)
	definition["fingerprint"] = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:16]
	return {"measure": name, "version": version, **definition}


def definition(frappe, name, version=None):
	"""The declared definition of `name`. Without `version` the highest version is used."""
	versions = (frappe.get_hooks(HOOK) or {}).get(name) or {}
	if any(not VERSION.match(key) for key in versions):
		frappe.throw(frappe._("Measure {0} has a version that is not major.minor.patch.").format(name),
			MeasureDefinitionError)
	if version is None and versions:
		version = max(versions, key=lambda key: tuple(map(int, key.split("."))))
	if version not in versions:
		frappe.throw(frappe._("Measure {0} has no version {1}.").format(name, version), MeasureDefinitionError)
	return _definition(frappe, name, version, versions[version])


def _filters(measure, from_date, to_date, currency):
	return measure["filters"] + [
		[measure["date_field"], "between", [from_date, to_date]], [measure["currency_field"], "=", currency]]


def insights_operations(measure, from_date, to_date, currency):
	"""One Insights v3 query for the two views. Only builder steps, no SQL and the site database only."""
	column = lambda name: {"type": "column", "column_name": name}
	base = [
		{"type": "source", "table": {"type": "table", "data_source": SITE_DB, "table_name": "tab" + measure["doctype"]}},
		{"type": "filter_group", "logical_operator": "And", "filters": [
			{"column": column(field), "operator": operator, "value": operand}
			for field, operator, operand in _filters(measure, from_date, to_date, currency)]},
	]
	amount_field = measure["value_field"]
	summary = {"type": "summarize", "dimensions": [], "measures": [
		{"measure_name": TOTAL, "column_name": amount_field, "data_type": "Decimal", "aggregation": "sum"}]}
	detail = {"type": "select", "column_names": ["name", measure["date_field"], measure["currency_field"], amount_field]}
	return {"dashboard": base + [summary], "detail": base + [detail]}


def _run_insights(frappe, measure, operations, page_size):
	query = frappe.get_doc({"doctype": INSIGHTS_QUERY, "title": measure["measure"], "use_live_connection": 1,
		"is_builder_query": 1, "operations": json.dumps(operations)})
	return query.execute(page_size=page_size, include_sql=False)["rows"]


def _amount(number):
	return round(float(number or 0), 6)


def read(name, from_date, to_date, currency, version=None):
	"""The measure total of the dashboard, the detail rows and the source report for the session user."""
	import frappe

	measure = definition(frappe, name, version)
	if "insights" not in frappe.get_installed_apps():
		frappe.throw(frappe._("Insights is not installed on this site."), MeasureDefinitionError)
	operations = insights_operations(measure, from_date, to_date, currency)
	dashboard = _run_insights(frappe, measure, operations["dashboard"], 1)
	rows = _run_insights(frappe, measure, operations["detail"], MAX_DETAIL_ROWS + 1)
	if len(rows) > MAX_DETAIL_ROWS:
		frappe.throw(frappe._("The period has more than {0} rows. Choose a shorter period.").format(MAX_DETAIL_ROWS),
			MeasureDefinitionError)
	report = frappe.get_list(measure["doctype"], filters=_filters(measure, from_date, to_date, currency),
		fields=[{"SUM": measure["value_field"], "as": TOTAL}], limit=1, user=frappe.session.user)
	totals = {
		"report": _amount(report[0].get(TOTAL) if report else 0),
		"dashboard": _amount(dashboard[0].get(TOTAL) if dashboard else 0),
		"detail": _amount(sum(float(row.get(measure["value_field"]) or 0) for row in rows)),
	}
	if len(set(totals.values())) != 1:
		frappe.throw(frappe._("Measure {0} {1} gives different totals in its views.").format(
			name, measure["version"]), MeasureMismatchError)
	return {"measure": name, "version": measure["version"], "fingerprint": measure["fingerprint"],
		"from_date": from_date, "to_date": to_date, "currency": currency, "total": totals["report"],
		"totals": totals, "rows": rows, "insights_operations": operations}
