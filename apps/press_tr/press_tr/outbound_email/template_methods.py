"""Jinja method for the G-17 e-mail templates. Frappe adds it through the `jinja` hook.

Press sends six of the seven kinds itself with `frappe.sendmail(template=..., args=...)`. No press_tr code
runs before that call. So each template starts with `ptr_email_args`, and the data and link checks run in
the real send path. A failed check raises `ValueError`: Frappe stops rendering and queues no e-mail.

Frappe exports every function that this module defines. Keep `ptr_email_args` the only one.
"""

import frappe
from jinja2 import pass_context

from press_tr.outbound_email import messages


@pass_context
def ptr_email_args(context, template):
	"""Return the checked arguments of one G-17 kind. Templates write links only from this value."""
	required, links = messages.KINDS[template][1:]
	args = {name: context.get(name) for name in (*required, *links)}
	return messages.prepare(template, args, translate=frappe._)["args"]
