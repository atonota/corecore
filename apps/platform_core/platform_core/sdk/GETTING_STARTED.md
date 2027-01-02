# Getting started: your first module

This guide builds a small `hello_notes` module and installs it on a blank trial site. Run every command from your bench folder. The guide assumes Frappe 16, an installed `platform_core` app and a trial site called `trial.localhost`. The full reference is [README.md](README.md).

## 1. Create the app

The app declares the SDK range it supports and one module with one action.

```bash
mkdir -p apps/hello_notes/hello_notes/translations apps/hello_notes/hello_notes/hello_notes
cat > apps/hello_notes/pyproject.toml <<'EOF'
[project]
name = "hello_notes"
version = "0.1.0"
dependencies = []

[build-system]
requires = ["flit_core >=3.4,<4"]
build-backend = "flit_core.buildapi"

[tool.platform_core]
sdk = ">=1.0.0,<2.0.0"
EOF
printf '__version__ = "0.1.0"\n' > apps/hello_notes/hello_notes/__init__.py
: > apps/hello_notes/hello_notes/hello_notes/__init__.py
printf 'Hello Notes\n' > apps/hello_notes/hello_notes/modules.txt
: > apps/hello_notes/hello_notes/patches.txt
printf 'Notes,Notlar,\n' > apps/hello_notes/hello_notes/translations/tr.csv
cat > apps/hello_notes/hello_notes/hooks.py <<'EOF'
app_name = "hello_notes"
app_title = "Hello Notes"
app_publisher = "Example Publisher"
app_description = "First Corecore SDK module"
app_license = "MIT"
required_apps = ["platform_core"]

sdk_modules = [{"name": "notes", "version": "1.0.0", "actions": ["list_notes"], "module_class": "hello_notes.notes.Notes"}]
EOF
```

## 2. Write the module class

The class takes its services through the constructor. A request uses the site services. The module check passes a test context instead.

```bash
cat > apps/hello_notes/hello_notes/notes.py <<'EOF'
from platform_core.sdk import Module


class SiteContext:
	"""Permission and records of the signed-in user on a real site."""

	company = None

	def has_permission(self, action):
		import frappe

		return bool(frappe.has_permission("ToDo", "read"))

	def records(self):
		import frappe

		return frappe.get_list("ToDo", fields=["name", "description"])


class Notes(Module):
	actions = ("list_notes",)

	def __init__(self, context=None):
		self._context = context or SiteContext()

	@classmethod
	def for_check(cls, context):
		return cls(context)

	def permitted(self, action):
		return self._context.has_permission(action) is True

	def list_notes(self):
		company = self._context.company
		return [row for row in self._context.records() if row.get("company", company) == company]
EOF
```

## 3. Check the module

The check runs with the network closed. Each check in the report must say `pass`. The line `real adapters: not_run` is expected, because no real provider runs. Fix each reported problem and run the check again.

```bash
(cd apps/hello_notes && ../../env/bin/python -m platform_core.sdk.module_check hello_notes)
```

## 4. Install and enable the module

Installation checks the SDK range first. The module opens only when the site lists the app in `sdk_enabled_apps`.

```bash
bench pip install -e apps/hello_notes
bench --site trial.localhost install-app hello_notes
bench --site trial.localhost set-config sdk_enabled_apps '["hello_notes"]' --parse
bench --site trial.localhost list-apps | grep hello_notes
```

## 5. Call the action

Sign in as a user who can read ToDo records. Then send a POST request to `platform_core.api.app_modules.call_action` with the body `{"module": "hello_notes.notes", "action": "list_notes"}`. A user without the permission gets a 403 error. To disable the module, remove `hello_notes` from `sdk_enabled_apps`. Its data stays on the site.
