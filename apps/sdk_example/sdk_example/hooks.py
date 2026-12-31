app_name = "sdk_example"
app_title = "SDK Example"
app_publisher = "Platform"
app_description = "Small team notebook that shows one complete SDK module"
app_email = "noreply@example.test"
app_license = "MIT"

# Apps
# ------------------

required_apps = ["platform_core"]

# Installation
# ------------

# Every step checks the site first, so running it again changes nothing.
after_install = "sdk_example.install.after_install"

# CC-P408: one SDK module with two actions. platform_core.sdk.Registry.current() reads this hook.
# The site opens it with `sdk_enabled_apps` and closes it with `closed_app_modules`; notes stay.
sdk_modules = [
	{
		"name": "team_notes",
		"version": "1.0.0",
		"actions": ["add_note", "list_notes"],
		"module_class": "sdk_example.module.TeamNotes",
	}
]

# CC-P404 versioned screen. Change `sha256` whenever public/screens/team_notes.js changes.
app_module_screens = [
	{
		"id": "team_notes",
		"title": "Team Notes",
		"route": "/panel/sdk-example/team-notes",
		"file": "/assets/sdk_example/screens/team_notes.js",
		"version": "1.0.0",
		"sha256": "7330137064edba3168adcd837b3ce7ff2de7ff64eecb85eac5ffbf86feb5cb62",
	}
]

ai_tools = ["sdk_example.ai_tools.declarations"]
