# SPDX-License-Identifier: MIT
"""The plan for the real IPv6 client address at the edge (AJA-507).

Caddy sees a public IPv6 client from the Docker gateway address (compose/site.caddy.template).
So every per-address limit is shared by all IPv6 clients. The fix touches the live servers, so
the repository holds only the plan. These checks keep the plan complete:
- every step that touches a server is marked as a live step and waits for the project owner;
- the trial server comes before prod (decision 4 of 26 November 2026);
- the plan has a check of the result and a way back.
"""

import ipaddress
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
PLAN = BACKEND / "docs" / "dagitim" / "ipv6-istemci-adresi.md"
ENVIRONMENTS = BACKEND / "docs" / "dagitim" / "ortamlar.md"
LIVE = "**CANLI ADIM.**"
APPROVAL = "Bu adım proje sahibinin yazılı onayını bekler."


def read(path):
    return path.read_text(encoding="utf-8")


def section(text, title):
    found = re.search(rf"(?ms)^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text)
    if not found:
        raise AssertionError(f"section {title!r} missing")
    return found.group(1)


def steps(text):
    """The numbered steps of a section, each with its indented lines."""
    return re.findall(r"(?ms)^\d+\. .*?(?=^\d+\. |\Z)", text)


class Ipv6ClientAddressPlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = read(PLAN)

    def test_the_plan_names_its_task_and_the_gap(self):
        self.assertIn("AJA-507", self.plan)
        self.assertIn("Docker ağ geçidi", self.plan)
        self.assertIn("compose/site.caddy.template", self.plan)

    def test_repository_steps_touch_no_server(self):
        repository = section(self.plan, "Depodaki adımlar")
        self.assertTrue(steps(repository))
        self.assertNotIn(LIVE, repository)

    def test_every_live_step_is_marked_and_waits_for_approval(self):
        live = steps(section(self.plan, "Canlı sunucudaki adımlar"))
        self.assertGreaterEqual(len(live), 5)
        for step in live:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn(LIVE, step)
                self.assertIn(APPROVAL, step)

    def test_the_trial_server_comes_before_prod(self):
        live = section(self.plan, "Canlı sunucudaki adımlar")
        self.assertLess(live.index("deneme sunucusu"), live.index("prod"))
        self.assertIn("IPv6 ağ ayarı önce deneme sunucusunda yapılır.", self.plan)

    def test_the_plan_has_a_check_and_a_way_back(self):
        for title in ("Doğrulama", "Geri dönüş"):
            with self.subTest(section=title):
                self.assertTrue(section(self.plan, title).strip())
        self.assertIn("remote_ip", section(self.plan, "Doğrulama"))

    def test_the_plan_writes_no_server_address(self):
        """Only private ranges may appear, for example Docker's own 172.16.0.0/12."""
        for word in re.findall(r"(?<![\w.:/])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)", self.plan):
            with self.subTest(address=word):
                self.assertFalse(ipaddress.ip_address(word).is_global)

    def test_the_environments_page_links_the_plan(self):
        self.assertIn("(ipv6-istemci-adresi.md)", read(ENVIRONMENTS))


if __name__ == "__main__":
    unittest.main()
