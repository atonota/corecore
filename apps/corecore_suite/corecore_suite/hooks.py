# SPDX-License-Identifier: MIT
app_name = "corecore_suite"
app_title = "Corecore Suite"
app_publisher = "Platform"
app_description = "Optional connector between corecore modules and an installed Frappe Suite"
app_email = "noreply@example.test"
app_license = "MIT"
# SU-03: the connector needs only the core. Without Frappe Suite it installs and reports itself unavailable.
required_apps = ["frappe", "platform_core"]

# The core reads this hook in platform_core.sdk.Registry.current().
sdk_modules = [
	{
		"name": "suite_connector",
		"version": "0.1.0",
		"actions": ["suite_status"],
		"module_class": "corecore_suite.connector.SuiteConnectorModule",
	}
]
