"""Named exceptions to the scheduler rule (AJA-4232).

Each entry names one file. A scheduled record name is allowed only in the file and under the
name listed here. There are no wildcards and no folder entries.
A PR that changes a file in this list needs SecOps review (see README).
"""

PLATFORM = "apps/platform_core/platform_core"

# File -> {scheduled name: reason}
ALLOWED_NAMES = {
    f"{PLATFORM}/access/reports.py": {
        "Auto Email Report": "Guard class that limits who can save this record.",
    },
    f"{PLATFORM}/hooks.py": {
        "Auto Email Report": "doc_events entry that registers the guard class.",
    },
    f"{PLATFORM}/ai/policy.py": {
        "Scheduled Job Log": "Deny list: AI tools cannot read this record.",
        "Scheduled Job Type": "Deny list: AI tools cannot write this record.",
        "Auto Repeat": "Deny list: AI tools cannot write this record.",
        "Auto Email Report": "Deny list: AI tools cannot write this record.",
    },
    f"{PLATFORM}/access/tests/test_auto_email_report.py": {
        "Auto Email Report": "Test that the guard refuses this record.",
    },
    f"{PLATFORM}/access/tests/test_report_rules.py": {
        "Auto Email Report": "Test that the guard refuses this record.",
    },
}

# Files that may replace frappe.get_hooks inside a test and restore it.
ALLOWED_HOOK_WRITES = {
    f"{PLATFORM}/access/test_link_search.py": "Test copies the hook result and adds a query hook to the copy.",
    f"{PLATFORM}/identity/tests/mobile_stub.py": "Test stub adds one method to the allow list and restores the original.",
}
