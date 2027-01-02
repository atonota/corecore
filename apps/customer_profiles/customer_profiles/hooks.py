# SPDX-License-Identifier: MIT
app_name = "customer_profiles"
app_title = "Customer Profiles"
app_publisher = "Platform"
app_description = "Joins the consented events of one customer into one company profile"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["frappe", "platform_core"]

# The core reads this hook in platform_core.sdk.Registry.current().
sdk_modules = [
	{
		"name": "profiles",
		"version": "1.0.0",
		"actions": ["record_event", "customer_profile", "merge_profiles", "split_profile", "erase_profile"],
		"module_class": "customer_profiles.profiles.ProfilesModule",
	}
]
