# SPDX-License-Identifier: MIT
"""Add the few Frappe 17 parts that Suite needs to a Frappe 16 source tree.

Usage: add_frappe_parts.py <frappe 16 repo> <frappe 17 repo>. Whole files come from Frappe unchanged.
Every edit must match exactly once. The build stops if Frappe 16 changes at that place.
If the tree already has `frappe/storage`, Frappe ships it itself and this script does nothing.
"""

import json
import re
import shutil
import sys
from pathlib import Path

old, new = (Path(p) / "frappe" for p in sys.argv[1:3])
if (old / "storage").exists():
	print("not needed: Frappe ships frappe.storage")
	sys.exit(0)


def between(path: str, start: str) -> str:
	"""Return one top-level function of the new tree with its decorators."""
	text = (new / path).read_text()
	begin = text.index(start)
	rest = re.search(r"\n(?=(?:def |class |@|[A-Za-z_]+ ?=))", text[begin + 1 :])
	body = text[begin : begin + 1 + rest.start()].rstrip() + "\n" if rest else text[begin:]
	above = re.search(r"(?:^@.*\n)+\Z", text[:begin], re.MULTILINE)
	return (above.group() if above else "") + body


def edit(path: str, before: str, after: str) -> None:
	text = (old / path).read_text()
	if text.count(before) != 1:
		sys.exit(f"{path}: expected exactly one match for {before[:60]!r}, found {text.count(before)}")
	(old / path).write_text(text.replace(before, after))


def append(path: str, code: str) -> None:
	name = re.search(r"^def (\w+)", code, re.MULTILINE).group(1)
	text = (old / path).read_text()
	if re.search(rf"^def {name}\b", text, re.MULTILINE):
		sys.exit(f"{path}: {name} already exists")
	(old / path).write_text(text.rstrip() + "\n\n\n" + code)


for folder in ("storage", "core/doctype/file_blob"):
	shutil.copytree(new / folder, old / folder, ignore=shutil.ignore_patterns("tests", "test_*", "__pycache__"))

# The File row points at its blob. File permissions and the clean-up job read this column.
source = json.loads((new / "core/doctype/file/file.json").read_text())
target_path = old / "core/doctype/file/file.json"
target = json.loads(target_path.read_text())
target["fields"].append(next(field for field in source["fields"] if field["fieldname"] == "blob"))
target["field_order"].insert(target["field_order"].index("content_hash") + 1, "blob")
target["modified"] = source["modified"]
target_path.write_text(json.dumps(target, indent=1) + "\n")

append("core/doctype/file/file.py", between("core/doctype/file/file.py", "def _without_unreadable_attachments"))
edit("core/doctype/file/file.py", "\nimport frappe\n", "\nfrom collections.abc import Iterator\n\nimport frappe\n")
append("utils/response.py", between("utils/response.py", "def x_accel_response"))
append("utils/password.py", between("utils/password.py", "def is_password_reused"))
append("translate.py", between("translate.py", "def get_boot_translations"))
edit("translate.py", "from frappe.utils import cstr,", "from frappe.utils.caching import http_cache\nfrom frappe.utils import cstr,")
edit("utils/password.py", 'Auth = Table("__Auth")\n', 'Auth = Table("__Auth")\n\nMAX_PASSWORD_SIZE = 512\n')
if "def verify_password" not in (old / "utils/password.py").read_text():
	append("utils/password.py", between("utils/password.py", "def verify_password"))

# Private and public blob addresses, and uploads that a route reads as a stream.
edit("app.py", "import frappe.recorder\n", "import frappe.recorder\nimport frappe.storage.serve\n")
edit(
	"app.py",
	"			response = frappe.utils.response.download_private_file(request.path)\n",
	"			response = frappe.storage.serve.serve_private_file(request.path)\n\n"
	'		elif request.path.startswith("/files/"):\n'
	"			response = frappe.storage.serve.serve_public_file(request.path)\n",
)
edit("app.py", "\ndef init_request(request):\n", "\n" + between("app.py", "def is_streaming_request") + "\n\ndef init_request(request):\n")
edit(
	"app.py",
	'	if request.path.startswith("/api/method/upload_file"):\n',
	"	streaming_request = is_streaming_request(request)\n"
	"	if streaming_request:\n"
	"		request.max_content_length = None\n"
	"		frappe.local.form_dict = frappe._dict(request.args)\n"
	'		frappe.local.form_dict.pop("_", None)\n'
	'	elif request.path.startswith("/api/method/upload_file"):\n',
)
edit(
	"app.py",
	"* 1024 * 1024\n	make_form_dict(request)\n",
	"* 1024 * 1024\n	if not streaming_request:\n		make_form_dict(request)\n",
)
edit("hooks.py", '			"frappe.email.doctype.email_account.email_account.pull",\n', '			"frappe.email.doctype.email_account.email_account.pull",\n			"frappe.storage.cache.sweep_cache",\n')
edit("hooks.py", '		"frappe.desk.form.document_follow.send_daily_updates",\n', '		"frappe.desk.form.document_follow.send_daily_updates",\n		"frappe.storage.gc.collect_garbage",\n')
(old / "hooks.py").write_text((old / "hooks.py").read_text().rstrip() + "\n\nstreaming_request_paths = []\n")

# Frappe 17 keeps log tables in their own database. Frappe 16 keeps them in the site database.
(old / "utils/logging.py").write_text(
	'"""Frappe 16 keeps log tables in the site database."""\n\nimport frappe\n\n\n'
	"def connection_for(doctype: str):\n	return frappe.db\n\n\n"
	"def log_table(doctype: str):\n	return frappe.qb, frappe.qb.DocType(doctype)\n"
)
# Frappe 17 moved these two. Frappe 16 has them in the main package.
append(
	"utils/__init__.py",
	'def get_attr(method_string: str):\n	import frappe\n\n	return frappe.get_attr(method_string)\n',
)
append(
	"utils/response.py",
	"def respond_as_web_page(*args, **kwargs):\n	return frappe.respond_as_web_page(*args, **kwargs)\n",
)
print("added: frappe.storage")
