# Runs inside the tenant container: parity.py pipes this file into "python -I -".
# Usage: python -I - <site> <app>...
# It opens the site, installs the apps in the given order and writes the made-up settings.
# Passwords and settings come from the environment, so no secret is a process argument.
import json
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path("/home/frappe/frappe-bench")
site, apps = sys.argv[1], sys.argv[2:]
os.chdir(BENCH / "sites")

from frappe.commands.site import new_site  # noqa: E402

new_site.main(
    [
        site,
        "--db-type", "mariadb",
        "--mariadb-user-host-login-scope", "%",
        "--db-root-password", os.environ["MARIADB_ROOT_PASSWORD"],
        "--admin-password", os.environ["ADMIN_PASSWORD"],
    ],
    standalone_mode=False,
)
os.chdir(BENCH)
for app in apps:
    subprocess.run(["bench", "--site", site, "install-app", app], check=True)

path = BENCH / "sites" / site / "site_config.json"
config = json.loads(path.read_text())
# Frappe writes every schema statement of a new site into database.log, and "CREATE USER ...
# IDENTIFIED BY" carries the database password (G-112, AJA-6575). The password stays only in
# site_config.json; the statement keeps its place in the log without it.
for log in [*(BENCH / "logs").glob("database.log*"), *(BENCH / "sites" / site / "logs").glob("database.log*")]:
    text = log.read_text(errors="surrogateescape")
    if config["db_password"] in text:
        log.write_text(text.replace(config["db_password"], "<removed by site_setup.py>"), errors="surrogateescape")
config.update(json.loads(os.environ["PARITY_SITE_SETTINGS"]))
path.write_text(json.dumps(config, indent=1) + "\n")
path.chmod(0o600)
print(f"site {site} is ready with {len(apps) + 1} apps")
