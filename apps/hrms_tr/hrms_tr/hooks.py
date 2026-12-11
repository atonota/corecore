app_name = "hrms_tr"
app_title = "HRMS TR"
app_publisher = "HRMS TR"
app_description = "Leave application workflow"
app_email = "dev@example.test"
app_license = "GPL-3.0-only"

required_apps = ["hrms", "platform_core"]

before_request = ["hrms_tr.users.require_tenant_portal"]
website_user_allowed_methods = [
	"hrms_tr.api.approve_leave",
	"hrms_tr.api.cancel_leave",
	"hrms_tr.api.get_leave_approver",
	"hrms_tr.api.get_leave_request_context",
	"hrms_tr.api.reject_leave",
	"hrms_tr.api.get_home_summary",
]

before_install = "hrms_tr.setup.check_install"
before_migrate = "hrms_tr.setup.before_migrate"
# The Role Profiles are not fixtures: a profile write leaves a lock (AJA-934). The setup step opens
# only the missing ones. `after_sync` runs on install after the fixtures, so the roles exist.
# The Module Profile follows the same rule (G-104, AJA-7177).
after_sync = [
	"hrms_tr.role_profiles.ensure",
	"hrms_tr.module_profiles.ensure",
	"platform_core.setup.audited_doctypes.ensure",
]
after_migrate = [
	"hrms_tr.role_profiles.ensure",
	"hrms_tr.module_profiles.ensure",
	"hrms_tr.setup.after_migrate",
]
before_uninstall = "hrms_tr.setup.before_uninstall"
after_uninstall = "hrms_tr.setup.after_uninstall"

# G-107: `bench export-fixtures` writes these records to `fixtures/`. Every entry carries a filter:
# an export without one would copy the customizations of the tenant site into the app. `prefix`
# gives the file its place in the import order. The sidebar and the notification are module files
# under `hrms_tr/hrms_tr/`, and `hrms_tr.role_profiles` opens the Role Profiles (AJA-934).
fixtures = [
	{"dt": "Role", "filters": [["name", "like", "HRT %"]], "prefix": "01"},
	{
		"dt": "PLT Access Rule",
		"or_filters": [["name", "like", "HRT %"], ["name", "like", "HRMS TR %"]],
		"prefix": "03",
	},
	{
		"dt": "Property Setter",
		# The Property Setter names of Frappe carry no app prefix. The app owns exactly these.
		"filters": [
			[
				"name",
				"in",
				[
					"Leave Application-leave_balance-permlevel",
					"Leave Application-leave_balance-description",
					"Employee-personal_email-permlevel",
					"Employee-cell_number-permlevel",
					"Employee-date_of_birth-permlevel",
					"Employee-date_of_retirement-permlevel",
					"Employee-image-permlevel",
					"Employee-current_address-permlevel",
					"Employee-current_accommodation_type-permlevel",
					"Employee-permanent_address-permlevel",
					"Employee-permanent_accommodation_type-permlevel",
					"Employee-person_to_be_contacted-permlevel",
					"Employee-emergency_phone_number-permlevel",
					"Employee-relation-permlevel",
					"Employee-ctc-permlevel",
					"Employee-salary_currency-permlevel",
					"Employee-salary_mode-permlevel",
					"Employee-bank_name-permlevel",
					"Employee-bank_ac_no-permlevel",
					"Employee-iban-permlevel",
					"Employee-marital_status-permlevel",
					"Employee-family_background-permlevel",
					"Employee-blood_group-permlevel",
					"Employee-health_details-permlevel",
					"Employee-health_insurance_provider-permlevel",
					"Employee-health_insurance_no-permlevel",
					"Employee-passport_number-permlevel",
					"Employee-valid_upto-permlevel",
					"Employee-date_of_issue-permlevel",
					"Employee-place_of_issue-permlevel",
					"Employee-bio-permlevel",
					"Employee-education-permlevel",
					"Employee-external_work_history-permlevel",
					"Employee-reason_for_leaving-permlevel",
					"Employee-feedback-permlevel",
					"Employee-prefered_email-permlevel",
					"Employee-new_workplace-permlevel",
					"Employee-held_on-permlevel",
					"Employee-resignation_letter_date-permlevel",
					"Employee-leave_encashed-permlevel",
					"Employee-encashment_date-permlevel",
					"Employee Education-school_univ-permlevel",
					"Employee Education-qualification-permlevel",
					"Employee Education-level-permlevel",
					"Employee Education-year_of_passing-permlevel",
					"Employee Education-class_per-permlevel",
					"Employee Education-maj_opt_subj-permlevel",
					"Employee External Work History-company_name-permlevel",
					"Employee External Work History-designation-permlevel",
					"Employee External Work History-salary-permlevel",
					"Employee External Work History-address-permlevel",
					"Employee External Work History-contact-permlevel",
					"Employee External Work History-total_experience-permlevel",
				],
			]
		],
		"prefix": "04",
	},
	{"dt": "Custom DocPerm", "filters": [["name", "like", "hrms_tr-%"]], "prefix": "05"},
]

# G-64: platform_core turns on change tracking for these sold types after migrate (AJA-3164).
audited_doctypes = ["Leave Application", "Employee", "Leave Type", "Leave Allocation", "Attendance Request"]

ai_tools = ["hrms_tr.ai_tools.declarations"]
permission_query_conditions = {"Leave Application": "hrms_tr.access.query_condition"}
has_permission = {
	"Leave Application": "hrms_tr.access.has_permission",
	"File": "hrms_tr.employee_privacy.file_has_permission",
}
doc_events = {
	"Leave Application": {
		"autoname": "hrms_tr.leave.name_portal_leave",
		"before_validate": "hrms_tr.leave.validate_manager_fields",
		"before_update_after_submit": "hrms_tr.leave.validate_manager_fields",
		"validate": "hrms_tr.leave.validate_approval",
		"before_cancel": "hrms_tr.leave.validate_cancellation",
	},
	"DocShare": {"validate": "hrms_tr.access.deny_sharing"},
	"User": {"before_save": "hrms_tr.users.keep_portal_user"},
}
extend_doctype_class = {
	"Leave Application": "hrms_tr.leave_application.LeaveApplication",
	"Report": "hrms_tr.hrms_endpoints.ReportAccess",
	"Prepared Report": "hrms_tr.hrms_endpoints.PreparedReportAccess",
	"File": "hrms_tr.hrms_endpoints.PreparedReportFileAccess",
	"Attendance Request": "hrms_tr.hrms_endpoints.AttendanceRequestAccess",
}

override_whitelisted_methods = {
	"hrms.www.hrms.get_context_for_dev": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.hr.doctype.leave_application.leave_application.get_leave_details": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.hr.doctype.leave_application.leave_application.get_leave_balance_on": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.api.get_leave_balance_map": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.api.get_leave_types": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.payroll.doctype.salary_slip.salary_slip.make_salary_slip_from_timesheet": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.payroll.doctype.salary_structure.salary_structure.make_salary_slip": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
	"hrms.hr.doctype.leave_application.leave_application.get_events": "hrms_tr.hrms_endpoints.deny_legacy_leave_query",
}


user_data_fields = [
	{
		"doctype": "Employee",
		"filter_by": "user_id",
		"clear_fields": ["blood_group", "marital_status", "attendance_device_id"],
		"redact_fields": [
			"first_name",
			"middle_name",
			"last_name",
			"employee_name",
			"personal_email",
			"prefered_email",
			"cell_number",
			"date_of_birth",
			"company_email",
			"emergency_phone_number",
			"person_to_be_contacted",
			"relation",
			"passport_number",
			"date_of_issue",
			"valid_upto",
			"place_of_issue",
			"iban",
			"bank_name",
			"bank_ac_no",
			"health_details",
			"blood_group",
			"marital_status",
			"family_background",
			"current_address",
			"permanent_address",
			"bio",
			"image",
			"attendance_device_id",
			"health_insurance_no",
		],
		# O-80: the person's education and earlier jobs. Rows stay; internal_work_history is company data.
		"child_tables": {
			"education": ["school_univ", "qualification", "level", "year_of_passing", "class_per", "maj_opt_subj"],
			"external_work_history": [
				"company_name",
				"designation",
				"salary",
				"address",
				"contact",
				"total_experience",
			],
		},
		# O-80: work records keep dates, amounts and states. Only the copied employee name changes.
		# The list holds every record type of ERPNext 16 and HRMS 16 that copies the employee name through
		# a Link to Employee. `test_hook_covers_every_installed_employee_name_copy` compares it with the site.
		"linked_name_copies": [
			# ERPNext writes "<employee name> for <activity type>" into the title.
			# `composed_fields` gives the separator between the name and the rest (AJA-6587).
			{
				"doctype": "Activity Cost",
				"link_field": "employee",
				"fields": ["employee_name", "title"],
				"composed_fields": {"title": " for "},
			},
			{"doctype": "Additional Salary", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Appraisal", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Arrear", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Attendance", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Attendance Request", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Compensatory Leave Request", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Advance", "link_field": "employee", "fields": ["employee_name"]},
			{
				"doctype": "Employee Benefit Application",
				"link_field": "employee",
				"fields": ["employee_name"],
			},
			{"doctype": "Employee Benefit Claim", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Benefit Ledger", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Checkin", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Incentive", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Onboarding", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Other Income", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Promotion", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Separation", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Skill Map", "link_field": "employee", "fields": ["employee_name"]},
			{
				"doctype": "Employee Tax Exemption Declaration",
				"link_field": "employee",
				"fields": ["employee_name"],
			},
			{
				"doctype": "Employee Tax Exemption Proof Submission",
				"link_field": "employee",
				"fields": ["employee_name"],
			},
			{"doctype": "Employee Transfer", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Exit Interview", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Expense Claim", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Full and Final Statement", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Goal", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Gratuity", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Adjustment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Allocation", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Application", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Encashment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Ledger Entry", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Leave Policy Assignment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Overtime Slip", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Payroll Correction", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Retention Bonus", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Salary Slip", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Salary Structure Assignment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Salary Withholding", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Shift Assignment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Shift Request", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Shift Schedule Assignment", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Timesheet", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Training Feedback", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Travel Request", "link_field": "employee", "fields": ["employee_name"]},
			# The link or the name field has another name in these record types.
			{"doctype": "Employee Grievance", "link_field": "raised_by", "fields": ["employee_name"]},
			{
				"doctype": "Employee Performance Feedback",
				"link_field": "employee",
				"fields": ["employee_name"],
			},
			{
				"doctype": "Employee Performance Feedback",
				"link_field": "reviewer",
				"fields": ["reviewer_name"],
			},
			{"doctype": "Employee Referral", "link_field": "referrer", "fields": ["referrer_name"]},
			{"doctype": "Job Requisition", "link_field": "requested_by", "fields": ["requested_by_name"]},
			# Child tables. The rows are found by the link, not by the parent record.
			{"doctype": "Appraisee", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Employee Group Table", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Payroll Employee Detail", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Training Event Employee", "link_field": "employee", "fields": ["employee_name"]},
			{"doctype": "Training Result Employee", "link_field": "employee", "fields": ["employee_name"]},
		],
	},
]
