"""Environment name, domains and mail sender come from settings (AJA-7096, plan AJA-6767 section 21).

Plan sections 4 (names of the sites) and 17 (domain records):
  - platform names live under BRAND_DOMAIN, sign-in names under IDENTITY_DOMAIN (H-10).
  - every environment before the last has one site, the demo tenant (H-9).
  - each environment reads the mail sender address from a setting; no deploy file writes it out.
  - the deploy files do not write the environment names out, except the environment lists.

The example values live only in deploy/environments/examples/. This file reads them from there,
so it never writes a domain or the sender address itself.

Run from the repository root:
    python3 -I -m unittest discover -s deploy/tests
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "remote"))

import release  # noqa: E402
import settings  # noqa: E402
from brand import load_brand  # noqa: E402

EXAMPLES = DEPLOY / "environments" / "examples"
EXAMPLE_ENVIRONMENTS = ("beta", "rc", "prod")
EXCEPTIONS = DEPLOY / "env-name-exceptions.txt"
EXCEPTIONS_REL = "deploy/env-name-exceptions.txt"
SCANNED_NAMES = ("alpha", "beta", "rc")
# A name stands alone: no letter, digit, "_" or "." touches it. "alpha-web" counts, "rclone" does not.
NAME = re.compile(r"(?<![A-Za-z0-9_.])(?:" + "|".join(SCANNED_NAMES) + r")(?![A-Za-z0-9_])")
# Folders and files the scan leaves out by rule: the tests, the documents (another item of plan AJA-6767 updates them) and
# the environment files themselves, which are the environment list.
SKIPPED_PREFIXES = ("deploy/tests/", "deploy/parity/tests/", "deploy/environments/")
IDENTITY_HOST_KEYS = ("ATONOTA_ID_BASE_HOST", "ATONOTA_ID_HOST", "ATONOTA_ID_API_HOST")
PLATFORM_HOST_KEYS = ("ATONOTA_BASE_HOST", "ATONOTA_PRESS_HOST", "ATONOTA_TENANT_ZONE", "ATONOTA_TENANT_SITES")


def example(name):
    return EXAMPLES / f"{name}.env.example"


def write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def deploy_files():
    """Files under deploy/, as paths relative to the repository root. Byte code is left out."""
    return sorted(str(path.relative_to(REPO)) for path in DEPLOY.rglob("*")
                  if path.is_file() and "__pycache__" not in path.parts)


def read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def read_exceptions(path=EXCEPTIONS):
    """Entries "path  # reason" (a file, or a folder ending in /) or "path::line  # reason"."""
    entries = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.startswith("#"):
            continue
        entry, separator, reason = raw.partition("  # ")
        if not separator or not reason.strip():
            raise ValueError(f"{path}:{number}: no reason written")
        where, _, line = entry.strip().partition("::")
        entries.append((where, line.strip(), reason.strip()))
    return entries


def is_comment(line):
    stripped = line.strip()
    return stripped.startswith("#") or stripped.startswith("//")


def name_hits(root, files, entries):
    """Lines that write an environment name, with the exceptions that matched."""
    hits, used = [], set()
    for rel in files:
        if rel.startswith(SKIPPED_PREFIXES) or rel.endswith(".md") or rel == EXCEPTIONS_REL:
            continue
        whole = [entry for entry in entries if not entry[1] and (
            rel == entry[0] or (entry[0].endswith("/") and rel.startswith(entry[0])))]
        text = read_text(Path(root) / rel)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if is_comment(line) or not NAME.search(line):
                continue
            if whole:
                used.update(whole)
                continue
            matched = [entry for entry in entries if entry[0] == rel and entry[1] == line.strip()]
            if matched:
                used.update(matched)
                continue
            hits.append(f"{rel}:{number}: {line.strip()}")
    return hits, used


def value_hits(root, files, needle, skipped=()):
    hits = []
    for rel in files:
        if rel.startswith(skipped):
            continue
        text = read_text(Path(root) / rel)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if needle.lower() in line.lower():
                hits.append(f"{rel}:{number}")
    return hits


class Examples(unittest.TestCase):
    """beta, rc and prod each have one settings example (AJA-7096, item 3)."""

    def test_one_example_per_environment(self):
        self.assertEqual(sorted(path.name for path in EXAMPLES.iterdir()),
                         sorted(f"{name}.env.example" for name in EXAMPLE_ENVIRONMENTS))

    def test_example_holds_the_environment_both_domains_and_the_sender(self):
        for name in EXAMPLE_ENVIRONMENTS:
            values = release.read_environment_example(example(name))
            self.assertEqual(set(values), set(release.EXAMPLE_KEYS), name)
            self.assertEqual(values["ATONOTA_ENV"], name)
            self.assertIn(name, release.ORDER)

    def test_example_domains_equal_the_brand_setting(self):
        brand = load_brand()
        for name in EXAMPLE_ENVIRONMENTS:
            values = release.read_environment_example(example(name))
            self.assertEqual(values["BRAND_DOMAIN"], brand["BRAND_DOMAIN"], name)
            self.assertEqual(values["IDENTITY_DOMAIN"], brand["IDENTITY_DOMAIN"], name)

    def test_example_holds_no_secret(self):
        # Item 8: the example carries no secret key and no secret value.
        for name in EXAMPLE_ENVIRONMENTS:
            text = example(name).read_text(encoding="utf-8")
            for line in text.splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                key = line.partition("=")[0]
                self.assertIsNone(release.SECRET_KEY.search(key), f"{name}: {key}")
                self.assertNotRegex(line, r"(?i)password|secret|token|ENC\[", name)

    def test_unknown_or_secret_key_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            values = release.read_environment_example(example("beta"))
            body = "".join(f"{key}={setting}\n" for key, setting in values.items())
            for extra in ("ATONOTA_SMTP_PASSWORD=x\n", "OTHER=x\n"):
                path = write(Path(folder) / "beta.env.example", body + extra)
                with self.assertRaises(release.ReleaseError):
                    release.read_environment_example(path)

    def test_example_must_name_its_own_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            text = example("beta").read_text(encoding="utf-8").replace("ATONOTA_ENV=beta", "ATONOTA_ENV=rc")
            path = write(Path(folder) / "beta.env.example", text)
            with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_ENV"):
                release.read_environment_example(path)


class Names(unittest.TestCase):
    """Items 1, 2, 3 and 6: every name is built from the settings."""

    def test_platform_names_live_under_brand_domain(self):
        # Item 1. Plan: demo.app.beta.<BRAND_DOMAIN>.
        brand = load_brand()
        site = f"{brand['PLATFORM_SAMPLE_TENANT']}.{brand['PLATFORM_TENANT_PREFIX']}"
        names = release.example_names(example("beta"))
        self.assertEqual(names["ATONOTA_TENANT_SITES"], f"{site}.beta.{brand['BRAND_DOMAIN']}")
        self.assertEqual(names["ATONOTA_BASE_HOST"], f"beta.{brand['BRAND_DOMAIN']}")
        prod = release.example_names(example("prod"))
        self.assertEqual(prod["ATONOTA_TENANT_SITES"], f"{site}.{brand['BRAND_DOMAIN']}")

    def test_identity_names_live_under_identity_domain(self):
        # Item 2. Plan: api.rc.<IDENTITY_DOMAIN>.
        brand = load_brand()
        names = release.example_names(example("rc"))
        api = brand["IDENTITY_API_PREFIX"]
        self.assertEqual(names["ATONOTA_ID_API_HOST"], f"{api}.rc.{brand['IDENTITY_DOMAIN']}")
        prod = release.example_names(example("prod"))
        self.assertEqual(prod["ATONOTA_ID_API_HOST"], f"{api}.{brand['IDENTITY_DOMAIN']}")

    def test_no_identity_name_under_brand_domain(self):
        # Item 3, H-10: the number of sign-in names under BRAND_DOMAIN is 0.
        brand = load_brand()
        built = [release.example_names(example(name)) for name in EXAMPLE_ENVIRONMENTS]
        built += list(release.load_environments().values())
        under_brand = [settings_[key] for settings_ in built for key in IDENTITY_HOST_KEYS
                       if settings_[key].lower().endswith(brand["BRAND_DOMAIN"].lower())]
        self.assertEqual(len(under_brand), 0, under_brand)
        for settings_ in built:
            for key in PLATFORM_HOST_KEYS:
                for host in settings_[key].split():
                    # The last environment carries no label, so its base host is the domain itself.
                    self.assertTrue(host == brand["BRAND_DOMAIN"] or host.endswith("." + brand["BRAND_DOMAIN"]), host)

    def test_names_follow_another_domain(self):
        # Item 6: change the settings and every name and the sender change with them.
        with tempfile.TemporaryDirectory() as folder:
            path = write(Path(folder) / "beta.env.example", "\n".join([
                "ATONOTA_ENV=beta",
                "BRAND_DOMAIN=ornek.test",
                "IDENTITY_DOMAIN=kimlik-ornek.test",
                "ATONOTA_SMTP_FROM=gonderen@mg.ornek.test",
                ""]))
            names = release.example_names(path)
        brand = load_brand()
        site = f"{brand['PLATFORM_SAMPLE_TENANT']}.{brand['PLATFORM_TENANT_PREFIX']}"
        self.assertEqual(names["ATONOTA_TENANT_SITES"], f"{site}.beta.ornek.test")
        self.assertEqual(names["ATONOTA_PRESS_HOST"], f"{brand['PLATFORM_PRESS_PREFIX']}.beta.ornek.test")
        self.assertEqual(names["ATONOTA_ID_API_HOST"], f"{brand['IDENTITY_API_PREFIX']}.beta.kimlik-ornek.test")
        self.assertEqual(names["ATONOTA_SMTP_FROM"], "gonderen@mg.ornek.test")

    def test_environment_files_follow_another_brand_file(self):
        with tempfile.TemporaryDirectory() as folder:
            brand = write(Path(folder) / "brand.env",
                          "PRODUCT_NAME=Ornek\nBRAND_DOMAIN=ornek.test\nIDENTITY_DOMAIN=kimlik-ornek.test\n")
            environments = release.load_environments(brand_file=brand)
        self.assertEqual(environments["beta"]["ATONOTA_TENANT_SITES"], "demo.app.beta.ornek.test")
        self.assertEqual(environments["rc"]["ATONOTA_ID_API_HOST"], "api.rc.kimlik-ornek.test")
        self.assertEqual(environments[release.LAST]["ATONOTA_BASE_HOST"], "ornek.test")


class TenantSites(unittest.TestCase):
    """Item 4, H-9: alpha, beta and rc have one site, the demo tenant."""

    def test_every_environment_before_the_last_has_one_sample_site(self):
        environments = release.load_environments()
        sample = load_brand()["PLATFORM_SAMPLE_TENANT"]
        for name in release.ORDER[:-1]:
            zone = environments[name]["ATONOTA_TENANT_ZONE"]
            self.assertEqual(environments[name]["ATONOTA_TENANT_SITES"].split(), [f"{sample}.{zone}"], name)

    def test_second_tenant_is_refused(self):
        for name in release.ORDER[:-1]:
            zone = f"bolge.{name}.ornek.test"
            with self.assertRaisesRegex(release.ReleaseError, "ornek"):
                release.check_tenant_sites(name, [f"ornek.{zone}", f"musteri.{zone}"], zone, "ornek")
            with self.assertRaisesRegex(release.ReleaseError, "ornek"):
                release.check_tenant_sites(name, [f"musteri.{zone}"], zone, "ornek")
            release.check_tenant_sites(name, [f"ornek.{zone}"], zone, "ornek")

    def test_last_environment_takes_customer_sites(self):
        zone = "bolge.ornek.test"
        release.check_tenant_sites(release.LAST, [f"ornek.{zone}", f"musteri.{zone}"], zone, "ornek")
        with self.assertRaises(release.ReleaseError):
            release.check_tenant_sites(release.LAST, ["musteri.baska.test"], zone, "ornek")

    def test_server_check_refuses_a_second_tenant(self):
        # remote/apply passes the site names to check-files; the server refuses them too.
        with tempfile.TemporaryDirectory() as folder:
            zone = "bolge.beta.ornek.test"
            problems = settings.check_files("beta", DEPLOY / "settings", folder,
                                            sites=[f"ornek.{zone}", f"musteri.{zone}"])
            self.assertTrue(any("sample tenant" in problem for problem in problems), problems)
            problems = settings.check_files("beta", DEPLOY / "settings", folder, sites=[f"ornek.{zone}"])
            self.assertFalse(any("sample tenant" in problem for problem in problems), problems)
            problems = settings.check_files(settings.ENVIRONMENTS[-1], DEPLOY / "settings", folder,
                                            sites=["ornek.bolge.ornek.test", "musteri.bolge.ornek.test"])
            self.assertFalse(any("sample tenant" in problem for problem in problems), problems)


class Sender(unittest.TestCase):
    """Item 5: an empty or broken sender setting stops the deployment."""

    def sender_problems(self, sender):
        with tempfile.TemporaryDirectory() as folder:
            write(Path(folder) / "beta" / "keycloak.env", f"ATONOTA_SMTP_FROM={sender}\n")
            problems = settings.check_files("beta", DEPLOY / "settings", folder)
        return [problem for problem in problems if "ATONOTA_SMTP_FROM" in problem]

    def test_empty_sender_stops_the_server_check(self):
        self.assertEqual(len(self.sender_problems("")), 1)

    def test_broken_sender_stops_the_server_check(self):
        for sender in ("gonderen", "gonderen@", "@mg.ornek.test", "a b@mg.ornek.test",
                      "gonderen@mg.ornek.test,diger@mg.ornek.test", "<gönderen adresi>"):
            self.assertEqual(len(self.sender_problems(sender)), 1, sender)

    def test_good_sender_passes_the_server_check(self):
        self.assertEqual(self.sender_problems("gonderen@mg.ornek.test"), [])

    def test_empty_sender_in_example_is_refused(self):
        text = example("beta").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            for broken in ("ATONOTA_SMTP_FROM=", "ATONOTA_SMTP_FROM=gonderen"):
                path = write(Path(folder) / "beta.env.example",
                             re.sub(r"(?m)^ATONOTA_SMTP_FROM=.*$", broken, text))
                with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_SMTP_FROM"):
                    release.read_environment_example(path)


class NameScan(unittest.TestCase):
    """Item 7: the scan of deploy/ looks for the sender address and the environment names."""

    def test_sender_address_is_written_only_in_the_examples(self):
        senders = {release.read_environment_example(example(name))["ATONOTA_SMTP_FROM"]
                   for name in EXAMPLE_ENVIRONMENTS}
        for sender in senders:
            hits = value_hits(REPO, deploy_files(), sender, skipped=("deploy/environments/examples/",))
            self.assertEqual(hits, [], f"sender address written out in {hits}")

    def test_deploy_files_do_not_write_environment_names(self):
        hits, _ = name_hits(REPO, deploy_files(), read_exceptions())
        self.assertEqual(hits, [], "read the name from the settings or add a reasoned exception")

    def test_every_exception_has_a_reason_and_is_used(self):
        entries = read_exceptions()
        _, used = name_hits(REPO, deploy_files(), entries)
        self.assertEqual([entry for entry in entries if entry not in used], [])
        for where, _, reason in entries:
            self.assertTrue((REPO / where).exists(), where)
            self.assertTrue(reason)

    def test_scan_finds_a_planted_name_and_sender(self):
        with tempfile.TemporaryDirectory() as folder:
            write(Path(folder) / "deploy" / "bin" / "planted", 'target="beta"\n# alpha in a comment\n')
            write(Path(folder) / "deploy" / "bin" / "mail", "FROM=gonderen@mg.ornek.test\n")
            files = ["deploy/bin/planted", "deploy/bin/mail"]
            hits, _ = name_hits(folder, files, [])
            self.assertEqual(hits, ['deploy/bin/planted:1: target="beta"'])
            self.assertEqual(value_hits(folder, files, "gonderen@mg.ornek.test"), ["deploy/bin/mail:1"])

    def test_exception_without_reason_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = write(Path(folder) / "exceptions.txt", "deploy/release.py::ORDER = ()\n")
            with self.assertRaises(ValueError):
                read_exceptions(path)


if __name__ == "__main__":
    unittest.main()
