# SPDX-License-Identifier: MIT
"""Site adapters and endpoints of the Suite Writer link (CC-P399).

The service is `platform_core.ai.writer_assistant`. Suite is optional: this module reads the
Writer DocType only when Suite is installed on the site. No Suite file changes and no Suite code
is copied here. Rights come from Frappe: the linked record's read right and the document's write
right of the session user.
"""

from contextlib import contextmanager
from uuid import uuid4

import frappe
from frappe import _

from platform_core.ai import access
from platform_core.ai import writer_assistant as assistant
from platform_core.ai.errors import CONTEXT

WRITER_DOCTYPE = "Writer Document"
# Writer fields that name the linked Corecore record.
RECORD_DOCTYPE_FIELD = "reference_doctype"
RECORD_NAME_FIELD = "reference_name"
# Site setting that names the PLT AI Route of the Writer assistant. Without it only the AI step waits.
ROUTE_SETTING = "writer_assistant_route"
DRAFT_CACHE_KEY = "platform_core:writer_draft:{user}:{draft}"
DRAFT_LIFETIME_SECONDS = 3600


@contextmanager
def _without_messages():
	# Frappe adds a denial message to the response. The message would show that the record exists.
	previous = frappe.flags.mute_messages
	frappe.flags.mute_messages = True
	try:
		yield
	finally:
		frappe.flags.mute_messages = previous


class SiteDocuments:
	"""Writer documents of Suite. Saving checks the caller's own write right in Frappe."""

	def get(self, name):
		with _without_messages():
			try:
				# Without Suite the DocType is missing and Frappe raises DoesNotExistError too.
				document = frappe.get_doc(WRITER_DOCTYPE, name)
			except frappe.DoesNotExistError:
				return None
			# Suite's own read right on the document applies too.
			if not document.has_permission("read", user=frappe.session.user):
				return None
		return assistant.WriterDocument(
			name=document.name,
			title=document.get("title") or "",
			content=document.get("content") or "",
			record_doctype=document.get(RECORD_DOCTYPE_FIELD),
			record_name=document.get(RECORD_NAME_FIELD),
			version=str(document.get("modified") or ""),
		)

	def save_content(self, name, content, version):
		# The row lock holds until the transaction ends, so no edit lands between check and save.
		document = frappe.get_doc(WRITER_DOCTYPE, name, for_update=True)
		if not version or str(document.get("modified") or "") != version:
			raise assistant.DocumentChangedError()
		document.content = content
		document.save()


class SiteRecords:
	"""Corecore record rights of the session user, checked on the server for every call."""

	def can_read(self, doctype, name):
		with _without_messages():
			try:
				record = frappe.get_doc(doctype, name)
			except (frappe.DoesNotExistError, ImportError):
				return False
			return bool(record.has_permission("read", user=frappe.session.user))

	def can_edit_document(self, name):
		with _without_messages():
			return bool(frappe.has_permission(WRITER_DOCTYPE, "write", doc=name, user=frappe.session.user))


class SiteDrafts:
	"""Drafts stay in the site cache under the user's own key. Another user cannot take them."""

	def put(self, user, draft):
		draft_id = uuid4().hex
		key = DRAFT_CACHE_KEY.format(user=user, draft=draft_id)
		frappe.cache.set_value(key, draft, expires_in_sec=DRAFT_LIFETIME_SECONDS)
		return draft_id

	def take(self, user, draft_id):
		key = DRAFT_CACHE_KEY.format(user=user, draft=draft_id)
		draft = frappe.cache.get_value(key, use_local_cache=False)
		frappe.cache.delete_value(key)
		return draft


def gateway_model(route):
	if not route:
		return None
	from platform_core.model_gateway import api

	def complete(messages, schema):
		return api.complete(route, messages, schema=schema, limit=4096)

	return complete


def service():
	return assistant.WriterAssistant(
		documents=SiteDocuments(),
		records=SiteRecords(),
		model=gateway_model(frappe.conf.get(ROUTE_SETTING)),
		drafts=SiteDrafts(),
	)


def _unavailable():
	frappe.throw(_("The document is not available.", context=CONTEXT), frappe.DoesNotExistError)


def draft(document, instruction):
	"""Draft through the service and turn its errors into Frappe errors. The AI tool uses it too."""
	try:
		return service().draft_document(document, instruction, session_user=frappe.session.user)
	except assistant.DocumentUnavailableError:
		_unavailable()
	except assistant.EditDeniedError:
		frappe.throw(_("You cannot change this document.", context=CONTEXT), frappe.PermissionError)
	except assistant.AssistantWaitingError:
		frappe.throw(
			_("The Writer assistant waits for a model on this site. Edit the document by hand.", context=CONTEXT),
			frappe.PermissionError,
		)
	except assistant.InvalidDraftError:
		frappe.throw(_("The document draft is not valid.", context=CONTEXT), frappe.ValidationError)


@frappe.whitelist(methods=["GET"])
def open_document(document):
	"""Open a record-linked Writer document in the same session. A hidden record shows nothing."""
	access.require_human("writer_open")
	if not frappe.has_permission(WRITER_DOCTYPE, "read"):
		# A user without Writer access gets the same answer as for a hidden record.
		frappe.throw(_("The document is not available.", context=CONTEXT), frappe.DoesNotExistError)
	try:
		return service().open_document(
			document, session_user=frappe.session.user, human_session=access.principal() == access.HUMAN
		)
	except assistant.DocumentUnavailableError:
		_unavailable()


@frappe.whitelist(methods=["POST"])
def draft_document(document, instruction):
	"""Draft new document text through the model gateway. The document stays unchanged."""
	access.require_human("writer_draft")
	if not frappe.has_permission(WRITER_DOCTYPE, "write"):
		frappe.throw(_("You cannot change this document.", context=CONTEXT), frappe.PermissionError)
	return draft(document, instruction)


@frappe.whitelist(methods=["POST"])
def apply_draft(draft):
	"""Save a draft after the human approves it. A revoked right saves nothing."""
	access.require_human("writer_apply")
	if not frappe.has_permission(WRITER_DOCTYPE, "write"):
		frappe.throw(_("You cannot change this document.", context=CONTEXT), frappe.PermissionError)
	try:
		return service().apply_draft(
			draft, session_user=frappe.session.user, human_session=access.principal() == access.HUMAN
		)
	except assistant.DocumentUnavailableError:
		_unavailable()
	except assistant.EditDeniedError:
		frappe.throw(_("You cannot change this document.", context=CONTEXT), frappe.PermissionError)
	except assistant.DocumentChangedError:
		frappe.throw(
			_(
				"The document changed after the draft was made. Nothing was saved. Open the latest version and ask for a new draft.",
				context=CONTEXT,
			),
			frappe.TimestampMismatchError,
		)
