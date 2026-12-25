# SPDX-License-Identifier: MIT
"""The version of a DocType's field definition (CC-85).

The shared schema carries this version. The form sends it back with a save. The server compares
it with the current definition before it saves anything. The version is the same for every user:
it covers the stored definition, not one user's visible fields. Labels and descriptions are left
out, because a new label or a new translation changes no stored value.
"""

from platform_core.shell.serialization import digest

STRUCTURE_PROPERTIES = (
	"fieldname",
	"fieldtype",
	"options",
	"reqd",
	"read_only",
	"hidden",
	"permlevel",
	"set_only_once",
	"unique",
	"length",
	"precision",
	"non_negative",
)


def schema_version(meta) -> str:
	"""Return a SHA-256 token of the field structure in DocType order."""
	fields = [[field.get(key) for key in STRUCTURE_PROPERTIES] for field in meta.fields]
	return digest({"doctype": meta.name, "fields": fields})
