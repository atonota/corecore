"""Checks against the open live-like environment (AJA-6574, decision of AJA-6558).

Run with "deploy/parity/parity.py test" after "parity.py up". The command takes the shared
heavy-test lock. Each class proves one condition of the decision; the file checks of the same
conditions are in deploy/tests/test_parity_environment.py.
"""

import json
import os
import sys
import unittest
import uuid
from pathlib import Path

PARITY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(PARITY))

import parity  # noqa: E402
import settings  # noqa: E402  (parity puts deploy/remote on the path)

LIVE = os.environ.get("PARITY_LIVE") == "1"
TENANT_SERVICES = ("tenant-web", "tenant-socket", "tenant-worker", "tenant-frontend")
# Keys Frappe writes itself when it opens a site (settings/tenant-site.production.env.example).
FRAPPE_KEYS = {"db_name", "db_password", "db_type", "db_user", "encryption_key", "installed_apps",
               "user_type_doctype_limit"}

HTTPS_PROBE = r"""
import http.client, json, ssl, sys, urllib.error, urllib.request
site, authority = sys.argv[1], sys.stdin.read()
context = ssl.create_default_context(cadata=authority)
def ask(path):
    connection = http.client.HTTPSConnection(site, context=context, timeout=20)
    connection.request("GET", path)
    reply = connection.getresponse()
    answer = {"status": reply.status, "size": len(reply.read()), "location": reply.getheader("Location"),
              "hsts": reply.getheader("Strict-Transport-Security"),
              "cookies": reply.headers.get_all("Set-Cookie") or [],
              "peer": connection.sock.getpeercert()["subjectAltName"]}
    connection.close()
    return answer
secure = {"panel": ask("/panel"), "probe": ask("/api/method/ping")}
class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments, **keywords):
        return None
try:
    urllib.request.build_opener(Stay).open(f"http://{site}/api/method/ping", timeout=20)
    plain = {"status": 200}
except urllib.error.HTTPError as error:
    plain = {"status": error.code, "location": error.headers.get("Location")}
try:
    urllib.request.urlopen(f"https://{site}/api/method/ping", timeout=20)
    untrusted = "accepted"
except urllib.error.URLError as error:
    untrusted = type(error.reason).__name__
print(json.dumps({"secure": secure, "plain": plain, "untrusted": untrusted}))
"""

MAIL_PROBE = r"""
import smtplib, sys
from email.message import EmailMessage
subject = sys.argv[1]
message = EmailMessage()
message["From"], message["To"], message["Subject"] = "noreply@example.test", "okur@example.test", subject
message.set_content("Deneme iletisi.")
with smtplib.SMTP("mailpit", 1025, timeout=20) as server:
    server.send_message(message)
"""

MAIL_RESULT = r"""
import json, sys, time, urllib.parse, urllib.request
subject = sys.argv[1]
query = urllib.parse.urlencode({"query": f'subject:"{subject}"'})
for _ in range(20):
    with urllib.request.urlopen(f"http://mailpit:8025/api/v1/search?{query}", timeout=20) as reply:
        found = json.load(reply)
    if found["messages"]:
        break
    time.sleep(0.5)
print(json.dumps([[item["Subject"], item["To"][0]["Address"]] for item in found["messages"]]))
"""

RECOGNITION_PROBE = r"""
import json, subprocess, sys, tempfile
from PIL import Image, ImageDraw, ImageFont
text = sys.argv[1]
font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 48) if __import__("os").path.exists(
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") else ImageFont.load_default(size=48)
image = Image.new("L", (900, 140), 255)
ImageDraw.Draw(image).text((20, 40), text, fill=0, font=font)
with tempfile.NamedTemporaryFile(suffix=".png") as page:
    image.save(page.name)
    read = subprocess.run(["tesseract", page.name, "stdout", "-l", "tur"], capture_output=True, text=True, check=True)
languages = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, check=True)
version = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, check=True)
print(json.dumps({"read": read.stdout.strip(), "languages": languages.stdout.split()[-3:],
                  "version": (version.stdout or version.stderr).splitlines()[0]}))
"""

SITE_PROBE = r"""
import json, os, sys
import frappe, erpnext, hrms
site = sys.argv[1]
os.chdir("/home/frappe/frappe-bench/sites")
frappe.init(site)
frappe.connect()
print(json.dumps({
    "frappe": frappe.__version__, "erpnext": erpnext.__version__, "hrms": hrms.__version__,
    "installed": frappe.get_installed_apps(),
    "apps_txt": open("/home/frappe/frappe-bench/sites/apps.txt").read().split(),
    "site_keys": sorted(json.load(open(f"/home/frappe/frappe-bench/sites/{site}/site_config.json"))),
    "developer_mode": bool(frappe.conf.developer_mode),
}))
frappe.destroy()
"""


IDENTITY_PROBE = r"""
import json, os, sys
from unittest.mock import patch
import frappe
from frappe.model import get_permitted_fields
site = sys.argv[1]
os.chdir("/home/frappe/frappe-bench/sites")
frappe.init(site)
frappe.connect()
meta = frappe.get_meta("Address")
levels = {field.fieldname: field.permlevel for field in meta.fields if field.permlevel}
access = {}
for role in ("Accounts Manager", "System Manager", "Sales User", "Accounts User"):
    # A person with this single role; no user record is written to the site.
    with patch.object(frappe, "get_roles", return_value=[role, "All"]):
        # A level above zero counts only when the role holds the same right at level zero.
        access[role] = [kind for kind in ("read", "write") if "custom_trl_identity_number" in
                        get_permitted_fields("Address", user="okur@example.test", permission_type=kind)
                        and 0 in meta.get_permlevel_access(kind, user="okur@example.test")]
print(json.dumps({"levels": levels, "access": access}))
frappe.destroy()
"""


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class LiveCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = parity.pins()
        cls.site = parity.sites()[0]

    def docker_json(self, *arguments):
        return json.loads(parity.docker(*arguments, "--format", "{{json .}}").stdout)


class ImageTest(LiveCase):
    """Condition 1: the containers run the image that release.env pins."""

    def test_tenant_containers_run_the_pinned_image(self):
        for service in TENANT_SERVICES:
            identifier = parity.container(service)
            self.assertTrue(identifier, f"{service} is not running")
            running = parity.docker("inspect", "--format", "{{.Image}}", identifier).stdout.strip()
            self.assertEqual(running, self.pins["ATONOTA_IMAGE_TENANT"], service)

    def test_pinned_image_stands_on_the_production_base(self):
        base = self.docker_json("image", "inspect", self.pins["PARITY_BASE_IMAGE"])["RootFS"]["Layers"]
        image = self.docker_json("image", "inspect", self.pins["ATONOTA_IMAGE_TENANT"])
        self.assertEqual(image["RootFS"]["Layers"][:len(base)], base)
        self.assertEqual(f"{image['Os']}/{image['Architecture']}", self.pins["PARITY_IMAGE_PLATFORM"])

    def test_edge_and_stack_images_are_pinned_by_digest(self):
        config = json.loads(parity.compose("config", "--format", "json", capture=True).stdout)
        for name in (*parity.STACK_SERVICES, *parity.EXTRA_SERVICES):
            self.assertRegex(config["services"][name]["image"], r"sha256:[0-9a-f]{64}$", name)


class VersionTest(LiveCase):
    """Condition 2: the framework and app versions are the recorded ones."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = json.loads(parity.run_python("tenant-web", SITE_PROBE, cls.site))

    def test_framework_versions(self):
        self.assertEqual(self.report["frappe"], self.pins["PARITY_FRAPPE_VERSION"])
        self.assertEqual(self.report["erpnext"], self.pins["PARITY_ERPNEXT_VERSION"])
        self.assertEqual("v" + self.report["hrms"], self.pins["PARITY_HRMS_TAG"])

    def test_press_is_off_as_in_alpha(self):
        self.assertEqual(self.pins["ATONOTA_PRESS_ENABLED"], "0")
        running = parity.compose("ps", "--services", capture=True).stdout.split()
        self.assertFalse([name for name in running if name.startswith("press-")])

    def test_app_list_is_the_list_of_the_image(self):
        """Condition 3, second half."""
        self.assertEqual(self.report["apps_txt"], parity.APPS)
        # parity.NOT_INSTALLED names each missing app with its issue; today the list is empty.
        self.assertEqual(self.report["installed"], parity.installable_apps())

    def test_site_holds_only_listed_keys(self):
        """Condition 3: no key outside the production list, and the developer mode is off."""
        listed = {entry.key for entry in settings.parse_list(parity.LISTS / "tenant-site.production.env.example")}
        self.assertFalse(set(self.report["site_keys"]) - listed - FRAPPE_KEYS)
        self.assertFalse(self.report["developer_mode"])


class SiteSettingsTest(LiveCase):
    """Condition 3: the site passes the check that remote/apply runs before a deployment."""

    def test_production_check_finds_no_problem(self):
        self.assertEqual(parity.check_sites(), [])


class TlsTest(LiveCase):
    """Condition 4: the site answers over HTTPS on its local name."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        authority = parity.compose(
            "exec", "-T", "caddy", "cat", "/data/caddy/pki/authorities/local/root.crt", capture=True).stdout
        # tenant-frontend sits on the edge network, as a browser sits in front of the edge.
        cls.report = json.loads(parity.compose(
            "exec", "-T", "tenant-frontend", "/home/frappe/frappe-bench/env/bin/python", "-I", "-c",
            HTTPS_PROBE, cls.site, capture=True, text_input=authority).stdout)

    def test_https_request_passes_with_the_local_authority(self):
        # deploy/bin/health asks for the same page after a deployment.
        panel = self.report["secure"]["panel"]
        self.assertEqual((panel["status"], panel["location"]), (302, "/login?redirect-to=/panel"))
        self.assertIn(["DNS", self.site], [list(name) for name in panel["peer"]])
        self.assertEqual(panel["hsts"], "max-age=31536000")

    def test_session_cookie_is_secure_behind_the_edge(self):
        """The reason for a TLS name: Frappe marks the cookie Secure only when it sees HTTPS."""
        session = [cookie for cookie in self.report["secure"]["panel"]["cookies"] if cookie.startswith("sid=")]
        self.assertEqual(len(session), 1)
        flags = {part.strip().lower() for part in session[0].split(";")[1:]}
        self.assertLessEqual({"secure", "httponly", "samesite=lax"}, flags)

    def test_guest_probe_through_the_edge_gets_an_empty_404(self):
        """platform_core.config.guest_probe (AJA-5427): the edge always adds X-Forwarded-For."""
        probe = self.report["secure"]["probe"]
        self.assertEqual((probe["status"], probe["size"], probe["cookies"]), (404, 0, []))

    def test_certificate_is_not_trusted_without_the_local_authority(self):
        self.assertEqual(self.report["untrusted"], "SSLCertVerificationError")

    def test_plain_http_goes_to_https(self):
        self.assertEqual(self.report["plain"]["status"], 308)
        self.assertEqual(self.report["plain"]["location"], f"https://{self.site}/api/method/ping")


class LocalizationTest(LiveCase):
    """AJA-6592: tr_localization lives next to ERPNext, which keeps Address level one."""

    def test_identity_number_uses_its_own_level_and_only_approved_roles_see_it(self):
        report = json.loads(parity.run_python("tenant-web", IDENTITY_PROBE, self.site))
        self.assertEqual(
            report["levels"], {"is_your_company_address": 1, "custom_trl_identity_number": 2})
        # Accounts Manager writes only its own addresses: ERPNext gives the role read at level
        # zero, the write comes from the owner rule of "All". The installer never widens level zero.
        self.assertEqual(report["access"], {
            "Accounts Manager": ["read", "write"], "System Manager": ["read", "write"],
            "Sales User": [], "Accounts User": []})

    def test_migration_passes_with_every_app_installed(self):
        """The installer checks the levels again after each migration (after_migrate)."""
        self.assertIn("tr_localization", parity.installable_apps())
        migrated = parity.compose(
            "exec", "-T", "tenant-web", "bench", "--site", self.site, "migrate", check=False, capture=True)
        self.assertEqual(migrated.returncode, 0, (migrated.stdout + migrated.stderr)[-2000:])


class MailTest(LiveCase):
    """The mail catcher takes a message from the tenant container and shows it on its API."""

    def test_message_from_the_tenant_reaches_the_catcher(self):
        subject = f"parity-{uuid.uuid4().hex}"
        parity.run_python("tenant-web", MAIL_PROBE, subject)
        found = json.loads(parity.run_python("tenant-frontend", MAIL_RESULT, subject))
        self.assertEqual(found, [[subject, "okur@example.test"]])


class TextRecognitionTest(LiveCase):
    """The pinned image carries the text recognition tool that G-156 needs."""

    def test_tool_reads_a_turkish_line_in_web_and_worker(self):
        for service in ("tenant-web", "tenant-worker"):
            report = json.loads(parity.run_python(service, RECOGNITION_PROBE, "Büyük dosya 2026"))
            self.assertIn("tur", report["languages"], service)
            self.assertIn("2026", report["read"], service)
            self.assertIn("dosya", report["read"], service)
            self.assertRegex(report["version"], r"^tesseract \d+\.", service)


if __name__ == "__main__":
    unittest.main()
