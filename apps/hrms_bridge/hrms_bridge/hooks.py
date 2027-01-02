# SPDX-License-Identifier: MIT
app_name = "hrms_bridge"
app_title = "HRMS Bridge"
app_publisher = "Platform"
app_description = "Lists Frappe HR capabilities for corecore modules on sites that install HRMS"
app_email = "noreply@example.test"
app_license = "MIT"
# Frappe HR and HRMS are one app, technical name `hrms`. Only this optional app needs it.
required_apps = ["frappe", "erpnext", "hrms", "platform_core"]

# CC-P660: refuse the install when the HRMS or ERPNext version is outside the supported range.
before_install = "hrms_bridge.profile.refuse_incompatible_profile"

# The core reads this hook in platform_core.sdk.Registry.current().
sdk_modules = [
	{
		"name": "hr_profile",
		"version": "1.0.0",
		"actions": [
			"hr_capabilities",
			"payroll_summary",
			"employee_onboarding_steps",
			"start_employee_onboarding",
			"employee_department",
			"assign_shift",
		],
		"module_class": "hrms_bridge.profile.HrProfileModule",
	},
	# CC-P670: check-ins become Attendance through the HRMS Auto Attendance of a Shift Type.
	{
		"name": "attendance",
		"version": "1.0.0",
		"actions": ["record_checkin", "mark_shift_attendance"],
		"module_class": "hrms_bridge.attendance.AttendanceModule",
	},
	# CC-P673: approved separations list idpass revocation requests of the site's organisation.
	{
		"name": "separation",
		"version": "1.0.0",
		"actions": ["separation_revocations"],
		"module_class": "hrms_bridge.separation.SeparationModule",
	},
]

# CC-P674: payroll records change only in HRMS, never through a generic AI write.
ai_write_closed_doctypes = ["Salary Slip", "Payroll Entry", "Salary Structure", "Salary Structure Assignment"]

# CC-P672: an Employee record never creates a User or grants sign-in access without IDPass.
doc_events = {
	"Employee": {
		"before_insert": "hrms_bridge.onboarding_frappe.guard_employee_sign_in",
		"validate": "hrms_bridge.onboarding_frappe.guard_employee_sign_in",
	}
}
