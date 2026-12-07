"""G-97 part 1 (AJA-2551) and G-63: PLT Tenant Branding single DocType controller.

Validates hex color tokens and public same-site raster logo paths server-side so
CSS injection, script URLs, path traversal and private file references are rejected,
and retires cached shell bootstrap responses when branding changes.
"""

import posixpath
import re

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core.shell.branding import safe_color, safe_logo
from platform_core.shell.cache import invalidate_permissions

HEX_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}")
# Brand logos are shared across all tenant users, so only public /files/ paths with strict ASCII characters are accepted.
LOGO_PATH_PATTERN = re.compile(r"/files/[A-Za-z0-9._/-]+")
ALLOWED_LOGO_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})


def validate_hex_color(color: object, label: str, *, required: bool = False) -> None:
	if color is None or color == "":
		if required:
			frappe.throw(
				_("{0} must be a six-digit hex color such as #12ab34.").format(label),
				frappe.ValidationError,
			)
		return
	if not isinstance(color, str) or not HEX_COLOR_PATTERN.fullmatch(color) or safe_color(color) is None:
		frappe.throw(
			_("{0} must be a six-digit hex color such as #12ab34.").format(label),
			frappe.ValidationError,
		)


def validate_logo_path(logo_path: object) -> None:
	if logo_path is None or logo_path == "":
		return
	if not isinstance(logo_path, str) or not LOGO_PATH_PATTERN.fullmatch(logo_path) or safe_logo(logo_path) is None:
		frappe.throw(_("Logo must be a public uploaded raster image path."), frappe.ValidationError)
	normalized = posixpath.normpath(logo_path)
	if normalized != logo_path or not normalized.startswith("/files/") or ".." in logo_path.split("/"):
		frappe.throw(_("Logo must be a public uploaded raster image path."), frappe.ValidationError)
	_root, ext = posixpath.splitext(normalized.lower())
	if ext not in ALLOWED_LOGO_EXTENSIONS:
		frappe.throw(
			_("Logo must be a PNG, JPEG, WebP or GIF image."),
			frappe.ValidationError,
		)
	# Public brand logos must reference an existing public File record on this site (exception to G-3).
	if not frappe.db.exists("File", {"file_url": normalized, "is_private": 0, "is_folder": 0}):
		frappe.throw(_("Logo file does not exist on this site."), frappe.ValidationError)


class PLTTenantBranding(Document):
	def validate(self):
		validate_hex_color(self.primary_color, _("Primary Color"), required=False)
		if self.primary_color:
			self.primary_color = safe_color(self.primary_color)
		validate_hex_color(self.accent_color, _("Accent Color"), required=False)
		validate_logo_path(self.logo)

	def on_update(self):
		# Cached bootstrap responses carry the old brand. A committed change retires them.
		invalidate_permissions()
