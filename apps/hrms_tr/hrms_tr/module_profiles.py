"""Setup step of the HRMS TR Module Profile (G-104, AJA-7177).

"HRT Modules" lists the ERPNext modules that HRMS TR does not sell. A user who gets the profile
has these modules hidden. "Setup" stays open: it holds Employee, Company and Department.

The profile is not a fixture, for the reason the Role Profiles are not (`role_profiles.py`).
Frappe loads every file of `fixtures/` on each migrate and rewrites the record. A Module Profile
write runs `on_update`, which locks the profile and queues a job
(`frappe/core/doctype/module_profile/module_profile.py`). Without a worker the lock stays.

`module_profile.json` next to this file is the only source. The step inserts a missing profile
and leaves an existing one alone: no write, no lock, no job. An administrator may change the
profile on the site, and the next migrate keeps that change.

The insert borrows the install flag of Frappe. `ModuleProfile.on_update` passes
`now=frappe.flags.in_install` to `queue_action`, so the job runs at once and removes its lock.
A new profile has no users, so the job has nothing to update.

The step does not give the profile to any user. The user form of Frappe does that.
"""

import json
from pathlib import Path

import frappe

PROFILE_FILE = Path(__file__).with_name("module_profile.json")


def load_profiles():
	return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))


def ensure():
	"""Inserts every missing Module Profile. Runs after install and after migrate."""
	for record in load_profiles():
		if not frappe.db.exists("Module Profile", record["name"]):
			insert_profile_now(record)


def insert_profile_now(record):
	doc = frappe.get_doc(
		{
			"doctype": "Module Profile",
			"module_profile_name": record["module_profile_name"],
			"block_modules": [{"module": row["module"]} for row in record.get("block_modules", [])],
		}
	)
	flags = frappe.local.flags
	before = flags.in_install
	if not before:
		flags.in_install = "hrms_tr"
	try:
		# Install and migrate run as Administrator, so the normal permission check passes.
		doc.insert()
	finally:
		flags.in_install = before
