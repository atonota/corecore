# SPDX-License-Identifier: MIT
"""CC-P196: one request id per request, carried from the edge to every service.

The edge writes a fresh `X-Request-Id` on every incoming request and drops the value the client
sent (`deploy/compose/site.caddy.template`). This module carries that value inside the tenant site:

- `remember_request_id` runs in `before_request`. It keeps the id for this request only.
- Every log record written during the request ends with `x-request-id=<id>`.
- Error tracking gets the id as the shared tag of `deploy/monitoring/error-tracking.json`.
- An "Error Log" record keeps the id in its metadata.
- `outbound_headers` gives the header for calls to identity-sync and Press.

A value is accepted only when it has letters, digits and hyphens. Any other value is ignored, so
a log line or a header can never carry a control character, a space or a separator.
"""

import json
import logging
import re

import frappe

HEADER = "X-Request-Id"
# The tag name in deploy/monitoring/error-tracking.json, "shared_tags".
ERROR_TRACKING_TAG = HEADER
LOG_KEY = "x-request-id"
MAX_LENGTH = 128
_FORMAT = re.compile(rf"[A-Za-z0-9-]{{1,{MAX_LENGTH}}}")
_LOCAL_KEY = "edge_request_id"


def valid_request_id(header_value: object) -> str | None:
	"""Return the value when it has only letters, digits and hyphens. Otherwise return None."""
	if isinstance(header_value, str) and _FORMAT.fullmatch(header_value):
		return header_value
	return None


def current_request_id() -> str | None:
	"""The id of the request this code runs in, or None outside a request."""
	local = getattr(frappe, "local", None)
	return valid_request_id(getattr(local, _LOCAL_KEY, None))


def outbound_headers() -> dict[str, str]:
	"""The header for a call to another service. Empty when this request has no id."""
	request_id = current_request_id()
	return {HEADER: request_id} if request_id else {}


def remember_request_id(request=None) -> None:
	"""`before_request` hook. Keep the edge's id for this request only."""
	request = request if request is not None else getattr(frappe, "request", None)
	headers = getattr(request, "headers", None)
	request_id = valid_request_id(headers.get(HEADER)) if headers is not None else None
	setattr(frappe.local, _LOCAL_KEY, request_id)
	install_log_records()
	install_error_tracking()


def tag_error_event(event, hint=None):
	"""Error tracking event processor. Tag the event with the id of the request that sends it.

	The id is read when the event is sent, not stored on the tracker's scope. The scope lives as
	long as the worker thread, so a stored tag could reach the error of a later request.
	"""
	request_id = current_request_id()
	if request_id and isinstance(event, dict):
		tags = event.get("tags")
		if not isinstance(tags, dict):
			tags = event["tags"] = {}
		tags[ERROR_TRACKING_TAG] = request_id
	return event


_error_tracking_installed = False


def install_error_tracking(add_processor=None) -> None:
	"""Register `tag_error_event` once per process. Without the tracker library nothing happens."""
	global _error_tracking_installed
	if _error_tracking_installed:
		return
	if add_processor is None:
		try:
			from sentry_sdk.scope import add_global_event_processor as add_processor
		except ImportError:
			return
	add_processor(tag_error_event)
	_error_tracking_installed = True


def add_to_error_log(doc) -> None:
	"""Keep the id of the current request in the metadata of a new "Error Log" record."""
	request_id = current_request_id()
	if not request_id:
		return
	try:
		metadata = json.loads(doc.metadata) if doc.metadata else {}
	except (TypeError, ValueError):
		metadata = {}
	if not isinstance(metadata, dict):
		metadata = {}
	metadata[LOG_KEY] = request_id
	doc.metadata = json.dumps(metadata, default=str)


class RequestIdErrorLog:
	"""`extend_doctype_class` for "Error Log". The id is added when the record is built.

	A request that fails with a server error writes its record later, from a background job
	(`log_error(..., defer_insert=True)`). The job has no request id, so an insert hook would miss
	it. The record is built inside the request, so the id is already in the stored metadata.
	A record read from the database has a creation time and is not changed.
	"""

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		if not self.get("creation"):
			add_to_error_log(self)


class RequestIdRecordFactory:
	"""A log record factory that ends each message with the id of the current request.

	Frappe gives each module its own logger and handler, so one filter cannot reach them all.
	The record factory runs for every logger in the process. The id has no "%", so the message
	still formats its arguments as before.
	"""

	def __init__(self, previous, read_request_id=current_request_id) -> None:
		self._previous = previous
		self._read_request_id = read_request_id

	def __call__(self, *args, **kwargs) -> logging.LogRecord:
		record = self._previous(*args, **kwargs)
		request_id = self._read_request_id()
		if request_id and getattr(record, _LOCAL_KEY, None) is None:
			setattr(record, _LOCAL_KEY, request_id)
			record.msg = f"{record.msg} {LOG_KEY}={request_id}"
		return record


def install_log_records() -> None:
	"""Install the record factory once per process."""
	if not isinstance(logging.getLogRecordFactory(), RequestIdRecordFactory):
		logging.setLogRecordFactory(RequestIdRecordFactory(logging.getLogRecordFactory()))
