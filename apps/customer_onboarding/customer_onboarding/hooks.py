# SPDX-License-Identifier: MIT
app_name = "customer_onboarding"
app_title = "Customer Onboarding"
app_publisher = "Platform"
app_description = "Tracks the onboarding steps of a new customer company from real records"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["frappe", "platform_core"]

# CC-P446: the core reads this hook in platform_core.sdk.Registry.current().
# The product owner defines the steps in the site config key `customer_onboarding_steps`.
sdk_modules = [
	{
		"name": "steps",
		"version": "1.0.0",
		"actions": ["company_steps", "waiting_steps"],
		"module_class": "customer_onboarding.tracker.OnboardingModule",
	}
]
