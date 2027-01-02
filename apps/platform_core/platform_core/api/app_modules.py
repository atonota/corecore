"""HTTP entry point for the application module manifest."""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import sbool

from platform_core.ai.registry import app_tool_references
from platform_core.identity.site_membership import membership_ended
from platform_core.idempotency.write_guard import (
	WriteIdempotencyService,
	has_idempotency_header,
	merged_request_payload,
	read_idempotency_header,
	site_write_idempotency_service,
)
from platform_core.marketplace import FrappeMarketplaceController, marketplace_controller
from platform_core.market_gate import ModuleMarketGate, module_market_gate
from platform_core.sdk import Registry
from platform_core.shell.app_modules import (
	AppManifestService,
	InstalledModule,
	LocalModuleDispatcher,
	ModuleCommand,
	ModuleFields,
	ModuleRemovalPreview,
	ModuleSettings,
	ModuleSetup,
	ModuleUpgrade,
	MonotonicClock,
	SetupLedger,
	SiteModuleRecords,
	SystemClock,
	UpgradeLedger,
	closed_modules,
	preview_market_closures as market_closure_preview,
	set_state,
)
from platform_core.shell.approved_extensions import ApprovedExtensions, approved_extensions
from platform_core.shell.core_compatibility import CoreCompatibility, core_compatibility
from platform_core.shell.extension_slots import action_part, add_slot_parts
from platform_core.shell.http import require_session
from platform_core.shell.manifest_version import required_manifest_version
from platform_core.shell.module_data_deletion import approve_data_deletion, data_loss_notice
from platform_core.shell.module_requirements import dependent_capabilities, require_capabilities
from platform_core.shell.module_titles import ModuleTitleService
from platform_core.subscription import module_endpoints_open


def compatibility_service() -> CoreCompatibility:
	"""Build the production core compatibility service."""
	return core_compatibility()


def module_dispatcher() -> LocalModuleDispatcher:
	"""Build the production dispatcher. It runs module handlers in this process with a time budget."""
	return LocalModuleDispatcher(MonotonicClock())


def market_gate() -> ModuleMarketGate:
	"""Build the production market gate. It reads the tenant's billing country and market (CC-P271)."""
	return module_market_gate()


def manifest_service() -> AppManifestService:
	"""Build the production manifest service with the real system clock and market gate."""
	return AppManifestService(SystemClock(), market_gate())


def title_service() -> ModuleTitleService:
	"""Build the production title service. It reads the module translation files (CC-P417)."""
	return ModuleTitleService()


def write_idempotency_service() -> WriteIdempotencyService:
	"""Build the production write idempotency service for module action calls."""
	return site_write_idempotency_service()


def _active_account(session_user: object) -> str:
	if isinstance(session_user, str) and session_user:
		return session_user
	current_session = getattr(frappe, "session", None)
	fallback_user = getattr(current_session, "user", None)
	return fallback_user if isinstance(fallback_user, str) else ""


# require_session authenticates the site's session cookie. No record selector is accepted.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_manifest(version: str | int | None = None) -> dict:
	"""Return public module metadata for the current site and user's visible tools.

	`version` is the manifest version the client requires. Without it the current version is built.
	An unsupported version is refused before any app data is read (CC-P464).
	"""
	require_session()
	required_manifest_version(version)
	# CC-P778: the server adds the slot parts the session user may see. The panel sends no access data.
	manifest = title_service().localize(add_slot_parts(manifest_service().read(app_tool_references())))
	generated_at = manifest.pop("generated_at")
	headers = getattr(frappe.local, "response_headers", None)
	if headers is not None:
		headers["X-Manifest-Generated-At"] = generated_at
	return manifest


# require_session authenticates the session. The module class checks user and record permissions.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def call_action(module: str, action: str):
	"""Run one public action of an enabled module on the current site."""
	session_user = require_session()
	if not isinstance(module, str) or not isinstance(action, str):
		raise frappe.PermissionError
	try:
		app = module.partition(".")[0]
		if app in closed_modules() or not module_endpoints_open(app, action):
			raise frappe.PermissionError
		registry = Registry.current()
		method = registry.check_permission(module, action)
		if not has_idempotency_header():
			# CC-66: an SDK module action gets its own time budget too.
			return module_dispatcher().within_budget(app, action, method)
		return write_idempotency_service().execute(
			organization=frappe.local.site,
			account=_active_account(session_user),
			operation=f"platform_core.api.app_modules.call_action:{module}.{action}",
			key=read_idempotency_header(),
			payload=merged_request_payload({"module": module, "action": action}),
			action=lambda: module_dispatcher().within_budget(app, action, method),
		)
	except PermissionError as error:
		raise frappe.PermissionError from error


def _params(params: dict | str | None) -> dict:
	if params in (None, ""):
		return {}
	parsed = frappe.parse_json(params) if isinstance(params, str) else params
	if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
		frappe.throw(_("Module parameters must be an object."), frappe.ValidationError)
	return parsed


def _flag(enabled: bool | int | str) -> bool:
	if isinstance(enabled, str) and enabled.lower() in {"0", "1", "true", "false"}:
		enabled = sbool(enabled)
	if isinstance(enabled, int) and enabled in (0, 1):
		return bool(enabled)
	frappe.throw(_("The enabled value must be true or false."), frappe.ValidationError)


# CC-180: the response names the handler version that ran, so a client can see which form it got.
VERSION_HEADER = "X-Module-Action-Version"


# CC-53: every module call passes this entry. A closed module is refused before its code runs.
# CC-58: the request becomes a typed command. The registered handler runs in this process.
# The module's own handler checks the session user against its records.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def call(module: str, action: str, params: dict | str | None = None, version: str | None = None):
	"""Run an action of an open module on the current site.

	With `version`, the handler the module declares for exactly that version runs (CC-180).
	With an `Idempotency-Key` header, a repeated identical write runs once (CC-179).
	"""
	session_user = require_session()
	command = ModuleCommand(module, action, _params(params), version)
	dispatcher = module_dispatcher()
	module_action = dispatcher.check_permission(command)
	if has_idempotency_header():
		payload = {"module": command.module, "action": command.action, "params": dict(command.params)}
		if command.version is not None:
			payload["version"] = command.version
		reply = write_idempotency_service().execute(
			organization=frappe.local.site,
			account=_active_account(session_user),
			operation=f"platform_core.api.app_modules.call:{command.module}.{command.action}",
			key=read_idempotency_header(),
			payload=merged_request_payload(payload),
			action=lambda: dispatcher.run(module_action, command),
		)
	else:
		reply = dispatcher.run(module_action, command)
	headers = getattr(frappe.local, "response_headers", None)
	if command.version is not None and headers is not None:
		headers[VERSION_HEADER] = command.version
	return reply


# CC-P779: an action menu part runs on one record. The server reads the part from the module's hooks
# and checks the company membership, the roles and the record again. Access data from the panel is ignored.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def run_extension_action(module: str, extension: str, name: str, params: dict | str | None = None):
	"""Run the action of an action menu part on one record of the current site."""
	session_user = require_session()
	if membership_ended(session_user, frappe.session.data):
		raise frappe.PermissionError
	part = action_part(module, extension, name)
	# The record type and name come from the server, so the params cannot point the action elsewhere.
	arguments = {**_params(params), "doctype": part["doctype"], "name": name}
	command = ModuleCommand(module, part["action"], arguments)
	dispatcher = module_dispatcher()
	return dispatcher.run(dispatcher.check_permission(command), command)


# frappe.only_for limits this to the System Manager. It changes site config, not a document.
@frappe.whitelist(methods=["POST"])
def set_module_state(module: str, enabled: bool | int | str) -> dict:
	"""Close or open a module on the current site. The module's records stay. System Manager only."""
	require_session()
	target = InstalledModule(module)
	target.check_permission("configure")
	opening = _flag(enabled)
	if opening:
		# MOD-04: a required capability without a provider keeps the module closed.
		require_capabilities(module)
	return set_state(module, opening, market_gate())


# CC-P271: check_permission limits this to the System Manager. It reads only and closes nothing.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def preview_market_closures() -> dict:
	"""List the open modules whose market rule no longer allows the tenant. Read only. System Manager only."""
	require_session()
	gate = market_gate()
	gate.check_permission()
	return market_closure_preview(gate)


# CC-55: check_permission limits this to the System Manager and to apps on the bench. It writes nothing.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def check_module_install(module: str) -> dict:
	"""Compare a module's supported core range with this site's core before install. Writes nothing."""
	require_session()
	service = compatibility_service()
	service.check_permission(module)
	return service.check(module)


def approval_service() -> ApprovedExtensions:
	"""Build the production approved list service."""
	return approved_extensions()


# CC-67: check_permission limits this to the System Manager and to apps on the bench. It writes nothing.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def check_module_approval(module: str) -> dict:
	"""Compare a module's code version with the organisation's approved list. Writes nothing."""
	require_session()
	service = approval_service()
	service.check_permission(module)
	return service.check(module)


def module_setup() -> ModuleSetup:
	"""Build the production setup service with the site database ledger."""
	return ModuleSetup(SetupLedger())


# CC-56: frappe.only_for limits this to the System Manager. A step that already succeeded is skipped.
@frappe.whitelist(methods=["POST"])
def run_module_setup(module: str) -> dict:
	"""Run the setup steps of a module on the current site. Each step runs once. System Manager only."""
	require_session()
	InstalledModule(module).check_permission("configure")
	return module_setup().run(module)


def module_upgrade() -> ModuleUpgrade:
	"""Build the production upgrade service with its own site database ledger."""
	return ModuleUpgrade(UpgradeLedger())


# CC-64: frappe.only_for limits this to the System Manager. An upgrade with a record is skipped.
@frappe.whitelist(methods=["POST"])
def run_module_upgrade(module: str) -> dict:
	"""Run the version upgrades of a module on the current site. Each runs once. System Manager only."""
	require_session()
	InstalledModule(module).check_permission("configure")
	return module_upgrade().run(module)


def removal_preview() -> ModuleRemovalPreview:
	"""Build the production removal preview with the site database as record source."""
	return ModuleRemovalPreview(SiteModuleRecords())


# CC-63: check_permission limits this to the System Manager and to installed modules. It writes nothing.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def preview_module_removal(module: str) -> dict:
	"""Count the doctypes and records a module keeps on the current site. Read only. System Manager only.

	CC-P475: `data_loss` names the records a removal deletes and whether their deletion is approved.
	"""
	require_session()
	InstalledModule(module).check_permission("configure")
	preview = removal_preview().preview(module)
	# MOD-07: the capabilities that open modules lose when this provider closes. Read only.
	open_apps = set(frappe.get_installed_apps(_ensure_on_bench=True)) - closed_modules()
	preview["dependent_capabilities"] = dependent_capabilities(module, open_apps)
	return data_loss_notice(preview)


# CC-P475: frappe.only_for limits this to the System Manager. It changes site config, not a document.
@frappe.whitelist(methods=["POST"])
def approve_module_data_deletion(module: str, confirm_records: int | str) -> dict:
	"""Approve that one removal of the module deletes the previewed records. System Manager only.

	Without this approval the `before_app_uninstall` hook refuses the removal and every record stays.
	"""
	require_session()
	InstalledModule(module).check_permission("configure")
	return approve_data_deletion(removal_preview().preview(module), confirm_records)


# CC-57: frappe.only_for limits this to the System Manager. It changes site config, not a document.
# setting_value has no default. A request without it fails before anything is stored. An explicit null is a value.
@frappe.whitelist(methods=["POST"])
def set_module_setting(module: str, key: str, setting_value: str | int | float | bool | None) -> dict:
	"""Store one declared setting of a module on the current site. System Manager only."""
	require_session()
	target = InstalledModule(module)
	target.check_permission("configure")
	return ModuleSettings(module, frappe.local.site).set(key, setting_value)


# CC-62: frappe.only_for limits this to the System Manager. It writes only the module's own fields.
@frappe.whitelist(methods=["POST"])
def register_module_fields(module: str) -> dict:
	"""Merge the fields a module declares into the record types of the current site. System Manager only."""
	require_session()
	InstalledModule(module).check_permission("configure")
	return ModuleFields(module).register()


def _marketplace(session_user: object) -> FrappeMarketplaceController:
	resolved_user = _active_account(session_user)
	return marketplace_controller(user_reader=lambda: resolved_user)


# CC-P360: the panel's application store reads Press's published catalog through platform_core (SZ-7).
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_marketplace_apps(limit: int = 20) -> list[dict]:
	"""List published Press Marketplace applications for the current company site. Read only."""
	session_user = require_session()
	controller = _marketplace(session_user)
	controller.check_permission()
	return controller.list_apps(limit=limit)


# CC-P360: lists enabled plans of one Press Marketplace application so the company admin can select one.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_marketplace_app_plans(app: str = "", limit: int = 20) -> list[dict]:
	"""List the enabled plans of one Press Marketplace application. Read only."""
	session_user = require_session()
	controller = _marketplace(session_user)
	controller.check_permission()
	return controller.get_app_plans(app=app, limit=limit)


# CC-P360: without confirm=True this returns a preview and installs nothing. Target site is server-pinned.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def install_marketplace_app(app: str = "", plan: str | None = None, confirm: object = False) -> dict:
	"""Preview or run the installation of a Press Marketplace application on the current company site."""
	session_user = require_session()
	controller = _marketplace(session_user)
	controller.check_permission()
	if confirm is True and has_idempotency_header():
		return write_idempotency_service().execute(
			organization=frappe.local.site,
			account=_active_account(session_user),
			operation="platform_core.api.app_modules.install_marketplace_app",
			key=read_idempotency_header(),
			payload=merged_request_payload({"app": app, "plan": plan, "confirm": True}),
			action=lambda: controller.install_app(app=app, plan=plan, confirm=True),
		)
	return controller.install_app(app=app, plan=plan, confirm=confirm)
