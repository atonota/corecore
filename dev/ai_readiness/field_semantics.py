# SPDX-License-Identifier: MIT
"""AI-02: every data field carries a semantic description that an AI client can read.

DocType fields, child table fields and custom fields are checked the same way. A field without a
description is reported with its file and field name.
"""

import json
import re

LAYOUT_FIELDS = {"Section Break", "Column Break", "Tab Break"}


def has_text(text):
    """Return whether the value is a non-blank string."""
    return isinstance(text, str) and bool(text.strip())


def needs_description(field):
    """Return whether a data field lacks its semantic description."""
    return field.get("fieldtype") not in LAYOUT_FIELDS and not has_text(field.get("description"))


def custom_fields(document):
    """Return the Custom Field records of a fixture list or a `custom/*.json` export."""
    if isinstance(document, dict):
        records = document.get("custom_fields")
    else:
        records = document
    if not isinstance(records, list):
        return []
    return [
        record for record in records if isinstance(record, dict) and record.get("doctype") == "Custom Field"
    ]


def field_line(source, fieldname):
    """Return the line of the field's `fieldname` key, or 1 when it cannot be found."""
    key = re.search(r'"fieldname"\s*:\s*' + re.escape(json.dumps(fieldname)), source)
    return source.count("\n", 0, key.start()) + 1 if key else 1


def doctype_field_checks(path, source, fields, emit):
    """Report DocType fields, including child table fields, that have no description."""
    for field in fields:
        if not isinstance(field, dict):
            emit(path, 1, "input", "DocType field must be an object.")
        elif needs_description(field):
            fieldname = field.get("fieldname", "")
            emit(path, field_line(source, fieldname), "doctype", f"Field {fieldname!r} needs a description.")


def custom_field_checks(path, source, document, emit):
    """Report custom fields, including fields added to child tables, that have no description."""
    for field in custom_fields(document):
        if needs_description(field):
            fieldname, parent = field.get("fieldname", ""), field.get("dt", "")
            message = f"Custom field {fieldname!r} on {parent!r} needs a description."
            emit(path, field_line(source, fieldname), "doctype", message)
