# SPDX-License-Identifier: MIT
"""Site adapters and endpoints of the Suite Writer link (CC-P399).

The service is `platform_core.ai.writer_assistant`. Suite is optional: this module reads the
Writer DocType only when Suite is installed on the site. No Suite file changes and no Suite code
is copied here. Rights come from Frappe: the linked record's read right and the document's write
right of the session user.

Verified against Suite commit 66a0209221d1eaee26042cdaadda8d26ff3a6f1a, the commit pinned in
deploy/images/suite-trial.Dockerfile (frappe/suite):

- suite/writer/doctype/writer_document/writer_document.json has no title and no record link. The
  title is on the Drive Node (`node` field). The record link fields are custom fields that
  `ensure_record_fields` adds.
- `content` is the Yjs state, not text. A collaborative document has a log; its readable HTML comes
  from `suite.content.html` (suite/content/logged.py:124) and its version is the log's `head_rev`.
  The editor saves through the log, so the row's `modified` does not move (writer_document.py:26).
- A generic save of a logged document is refused (writer_document.py:35). A draft goes into the log
  through `suite.content.write` (suite/content/steps.py:169), as a browser tab of the user would.
- An old document without a log keeps its HTML in `html` (suite/writer/drive.py:330). Its version is
  `modified`, which Frappe moves on every save.
"""

from contextlib import contextmanager
from uuid import uuid4

import frappe
from frappe import _

from platform_core.ai import access
from platform_core.ai import writer_assistant as assistant
from platform_core.ai.errors import CONTEXT

WRITER_DOCTYPE = "Writer Document"
DRIVE_NODE_DOCTYPE = "Drive Node"
# Custom fields on the Writer document that name the linked Corecore record.
RECORD_DOCTYPE_FIELD = "custom_reference_doctype"
RECORD_NAME_FIELD = "custom_reference_name"
RECORD_FIELDS = (
	{
		"fieldname": RECORD_DOCTYPE_FIELD,
		"label": "Record Type",
		"fieldtype": "Link",
		"options": "DocType",
		"insert_after": "node",
		"description": "Type of the Corecore record this document belongs to. Its read right guards the document.",
	},
	{
		"fieldname": RECORD_NAME_FIELD,
		"label": "Record",
		"fieldtype": "Dynamic Link",
		"options": RECORD_DOCTYPE_FIELD,
		"insert_after": RECORD_DOCTYPE_FIELD,
		"description": "Name of the Corecore record this document belongs to.",
	},
)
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


def ensure_record_fields(app_name=None):
	"""Add the record link fields to the Writer document when Suite is on the site. Runs again safely."""
	if not frappe.db.exists("DocType", WRITER_DOCTYPE):
		return
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields({WRITER_DOCTYPE: [dict(field) for field in RECORD_FIELDS]}, update=True)


def _suite():
	from suite import content
	from suite.writer.content import APP
	from suite.writer.content.files import BODY_FRAGMENT

	return content, APP, BODY_FRAGMENT


def _log_version(log):
	return f"rev:{log.head_rev}"


def _row_version(document):
	return f"row:{document.get('modified') or ''}"


class SiteDocuments:
	"""Writer documents of Suite. Writing checks the caller's own write right in Frappe."""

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
		content, app, _ = _suite()
		log = content.find(app, document.node)
		if log is None:
			text, version = document.get("html") or "", _row_version(document)
		else:
			try:
				text = content.html(app, document.node) or ""
			except content.NotReady:
				text = None
			version = _log_version(log)
		return assistant.WriterDocument(
			name=document.name,
			title=frappe.db.get_value(DRIVE_NODE_DOCTYPE, document.node, "title") or "",
			content=text,
			record_doctype=document.get(RECORD_DOCTYPE_FIELD),
			record_name=document.get(RECORD_NAME_FIELD),
			version=version,
		)

	def append_content(self, name, paragraphs, html_content, version):
		"""Add the draft after the body. The body, its tables and pictures stay as they are."""
		content, app, body = _suite()
		# The row lock holds until the transaction ends, so no edit lands between check and write.
		document = frappe.get_doc(WRITER_DOCTYPE, name, for_update=True)
		log = content.find(app, document.node, for_update=True)
		if log is None:
			if not version or _row_version(document) != version:
				raise assistant.DocumentChangedError()
			document.html = (document.get("html") or "") + html_content
			document.save()
			return
		if not version or _log_version(log) != version:
			raise assistant.DocumentChangedError()

		def add_paragraphs(ydoc):
			import pycrdt

			fragment = ydoc.get(body, type=pycrdt.XmlFragment)
			for text in paragraphs:
				paragraph = fragment.children.append(pycrdt.XmlElement("paragraph"))
				paragraph.children.append(pycrdt.XmlText(text))

		# Suite merges this update with edits from open tabs; it only adds, so no text is replaced.
		content.write(app, document.node, add_paragraphs)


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

	from platform_core.model_gateway import policy

	def complete(messages, schema):
		try:
			return api.complete(route, messages, schema=schema, limit=4096)
		except policy.Denied as refusal:
			raise assistant.ModelRefusedError(refusal.code) from None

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
	except assistant.ModelRefusedError:
		frappe.throw(
			_("The model gateway refused the draft. Edit the document by hand or try again later.", context=CONTEXT),
			frappe.PermissionError,
		)
	except assistant.DocumentTooLongError:
		frappe.throw(
			_("The document is too long for an AI draft. Nothing was sent to the model.", context=CONTEXT),
			frappe.ValidationError,
		)
	except assistant.DocumentBusyError:
		frappe.throw(_("Suite is still saving the document. Try again in a moment.", context=CONTEXT), frappe.ValidationError)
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
