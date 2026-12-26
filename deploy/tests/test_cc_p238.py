# SPDX-License-Identifier: MIT
"""CC-P238: the personal data breach runbook carries its required parts (G-116).

`deploy/runbooks/data-breach.md` must:
- have the common runbook sections (test_runbooks.py) and these step groups, in order:
  record, preserve evidence, restrict access, tell the legal officer, find affected companies,
  record the notification decision, prevent recurrence;
- name a role and a deadline in every numbered step, never a person;
- keep the decision steps inside the 72 hour KVKK window;
- carry a tabletop run with made-up data that lists every step with the same owner and
  deadline, and finishes every step on time.

CC-P238-A: the tabletop run shows the owner and deadline of every step.
CC-P238-B: a required section is deleted -> the check reports it and the test fails.
"""

import re
import unittest
from pathlib import Path

RUNBOOK = Path(__file__).resolve().parents[2] / "deploy" / "runbooks" / "data-breach.md"

SECTIONS = ("Amaç", "Görev sahibi", "Ön koşullar", "Adımlar", "Doğrulama", "Masa başı denemesi")
STEP_GROUPS = (
    "Olayı kaydetme",
    "Kanıtı koruma",
    "Erişimi kısıtlama",
    "Hukuk sorumlusuna haber verme",
    "Etkilenen şirketleri bulma",
    "Bildirim kararını kaydetme",
    "Tekrarı önleme",
)
ROLES = ("DevOps sorumlusu", "Güvenlik sorumlusu", "Hukuk sorumlusu")
# Groups whose steps must end inside the 72 hour notification window.
WINDOW_GROUPS = STEP_GROUPS[:-1]
WINDOW_HOURS = 72
DEADLINE = re.compile(r"Son süre, ihlal öğrenildikten sonraki (\d+)\. (saat|gün)")
STEP = re.compile(r"(?m)^(\d+)\. (.+)$")
TABLE_ROW = re.compile(r"(?m)^\| (\d+) \| ([^|]+?) \| (\d+)\. (saat|gün) \| (\d+)\. (saat|gün) \|$")


def hours(number, unit):
    return int(number) * (24 if unit == "gün" else 1)


def split(text, level):
    """Return [(heading, body)] for headings of the given level."""
    parts = re.split(rf"(?m)^{'#' * level} +(.+?)\s*$", text)
    return [(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]


def parse_steps(text):
    """Return [(number, group, role, deadline hours)] for the numbered steps in the steps section."""
    body = dict(split(text, 2)).get("Adımlar", "")
    steps = []
    for group, group_body in split(body, 3):
        for number, line in STEP.findall(group_body):
            role = next((r for r in ROLES if line.startswith(r) or f" {r} " in f" {line}"), None)
            match = DEADLINE.search(line)
            deadline = hours(*match.groups()) if match else None
            steps.append((int(number), group, role, deadline))
    return steps


def problems(text):
    """Return every rule the runbook text breaks. An empty list means the runbook is complete."""
    found = []
    headings = [h for h, _ in split(text, 2)]
    present = [h for h in headings if h in SECTIONS]
    if present != list(SECTIONS):
        found.append(f"sections {present}, expected {list(SECTIONS)}")
    body = dict(split(text, 2))
    groups = [g for g, _ in split(body.get("Adımlar", ""), 3)]
    if groups != list(STEP_GROUPS):
        found.append(f"step groups {groups}, expected {list(STEP_GROUPS)}")
    if "DevOps sorumlusu" not in body.get("Görev sahibi", ""):
        found.append("owner section does not name DevOps sorumlusu")
    if "72 saat" not in body.get("Amaç", ""):
        found.append("purpose does not state the 72 hour window")

    steps = parse_steps(text)
    numbers = [n for n, *_ in steps]
    if numbers != list(range(1, len(steps) + 1)):
        found.append(f"steps are not numbered 1..n: {numbers}")
    previous = 0
    for number, group, role, deadline in steps:
        if role is None:
            found.append(f"step {number} names no role")
        if deadline is None:
            found.append(f"step {number} has no deadline")
            continue
        if deadline < previous:
            found.append(f"step {number} ends before step {number - 1}")
        previous = deadline
        if group in WINDOW_GROUPS and deadline > WINDOW_HOURS:
            found.append(f"step {number} ends after {WINDOW_HOURS} hours")
    for group in STEP_GROUPS:
        if not any(g == group for _, g, *_ in steps):
            found.append(f"group {group} has no step")

    rows = {int(r[0]): r for r in TABLE_ROW.findall(body.get("Masa başı denemesi", ""))}
    for number, _group, role, deadline in steps:
        row = rows.get(number)
        if row is None:
            found.append(f"tabletop run misses step {number}")
            continue
        if row[1].strip() != role:
            found.append(f"tabletop step {number}: owner {row[1]!r}, runbook {role!r}")
        if hours(row[2], row[3]) != deadline:
            found.append(f"tabletop step {number}: deadline differs from the runbook")
        if hours(row[4], row[5]) > hours(row[2], row[3]):
            found.append(f"tabletop step {number} finished late")
    if set(rows) - set(numbers):
        found.append(f"tabletop run has unknown steps {sorted(set(rows) - set(numbers))}")
    return found


class DataBreachRunbookTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNBOOK.is_file(), f"missing {RUNBOOK.name}")
        self.text = RUNBOOK.read_text(encoding="utf-8")

    def test_runbook_has_every_required_part(self):
        self.assertEqual(problems(self.text), [])

    def test_cc_p238_a_tabletop_run_shows_owner_and_deadline_of_every_step(self):
        steps = parse_steps(self.text)
        self.assertGreaterEqual(len(steps), len(STEP_GROUPS))
        rows = TABLE_ROW.findall(dict(split(self.text, 2))["Masa başı denemesi"])
        self.assertEqual(len(rows), len(steps))
        for (number, _group, role, deadline), row in zip(steps, rows):
            with self.subTest(step=number):
                self.assertIn(role, ROLES)
                self.assertIsNotNone(deadline)
                self.assertEqual(int(row[0]), number)
                self.assertEqual(row[1].strip(), role)
                self.assertLessEqual(hours(row[4], row[5]), hours(row[2], row[3]))
        self.assertIn("uydurma", dict(split(self.text, 2))["Masa başı denemesi"])

    def test_cc_p238_b_deleting_a_required_section_fails_the_check(self):
        for heading in (*STEP_GROUPS, "Masa başı denemesi", "Doğrulama"):
            level = "###" if heading in STEP_GROUPS else "##"
            pattern = rf"(?ms)^{level} {re.escape(heading)}\s*$.*?(?=^#{{2,3}} |\Z)"
            with self.subTest(deleted=heading):
                broken = re.sub(pattern, "", self.text, count=1)
                self.assertNotEqual(broken, self.text)
                self.assertNotEqual(problems(broken), [], f"deleting {heading} went unnoticed")

    def test_step_without_role_or_deadline_fails_the_check(self):
        broken = self.text.replace("1. DevOps sorumlusu olay kaydını açar.", "1. Olay kaydı açılır.", 1)
        self.assertIn("step 1 names no role", problems(broken))
        broken = DEADLINE.sub("", self.text, count=1)
        self.assertIn("step 1 has no deadline", problems(broken))

    def test_decision_after_72_hours_fails_the_check(self):
        broken = self.text.replace("sonraki 72. saattir", "sonraki 96. saattir", 1)
        self.assertTrue(any("after 72 hours" in p for p in problems(broken)))


if __name__ == "__main__":
    unittest.main()
