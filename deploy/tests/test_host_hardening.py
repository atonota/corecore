"""Check the host policy without connecting to a server."""
import json
from pathlib import Path
import unittest

HOST = Path(__file__).resolve().parents[1] / "host"


class HostHardeningTest(unittest.TestCase):
    def setUp(self):
        # JSON is valid YAML and needs no third-party parser.
        self.play = json.loads((HOST / "hardening.yml").read_text())[0]
        self.tasks = {
            next(key for key in task if key.startswith("ansible.builtin.")) + ":" + task["name"]: task
            for task in self.play["tasks"]
        }

    def content(self, destination):
        return next(
            copy["content"] for task in self.tasks.values()
            if (copy := task.get("ansible.builtin.copy")) and copy["dest"] == destination
        )

    def test_certificate_only(self):
        config = self.content("/etc/ssh/sshd_config").splitlines()
        for directive in (
            "PasswordAuthentication no", "KbdInteractiveAuthentication no",
            "PermitRootLogin no", "AuthenticationMethods publickey",
            "AuthorizedKeysFile none", "AuthorizedKeysCommand none",
            "TrustedUserCAKeys /etc/ssh/corecore-user-ca.pub",
        ):
            self.assertIn(directive, config)

    def test_public_ports_and_private_ssh(self):
        rules = self.content("/etc/corecore-firewall.nft")
        accept_lines = [
            line.strip() for line in rules.splitlines()
            if "tcp dport" in line and line.endswith(" accept")
        ]
        self.assertEqual(accept_lines, [
            'iifname "tailscale0" ip saddr @ssh_sources tcp dport 22 accept',
            "tcp dport { 80, 443 } accept",
        ])
        self.assertIn("policy drop", rules)
        self.assertEqual(
            [line for line in rules.splitlines() if line.startswith(("add ", "delete ", "flush "))],
            ["add table inet corecore_host", "delete table inet corecore_host"],
        )
        for bypass in ('iifname "lo" accept', "ct state established,related accept"):
            self.assertLess(rules.index("tcp dport 22 drop"), rules.index(bypass))

    def test_login_ban_and_audit(self):
        jail = self.content("/etc/fail2ban/jail.d/corecore-sshd.local")
        for setting in ("enabled = true", "maxretry = 5", "bantime = 900", "backend = systemd"):
            self.assertIn(setting, jail)
        rules = self.content("/etc/audit/rules.d/50-corecore-ssh.rules")
        self.assertIn("-w /etc/ssh/sshd_config -p wa", rules)
        self.assertIn("-w /etc/ssh/corecore-user-ca.pub -p wa", rules)

    def test_empty_key_stops_before_host_changes(self):
        guard = self.play["pre_tasks"][0]
        checks = guard["ansible.builtin.assert"]["that"]
        self.assertIn("host_ssh_ca_public_key | default('') | trim | length > 0", checks)
        self.assertTrue(guard["no_log"])
        for task in self.play["pre_tasks"] + self.play["tasks"]:
            if "host_ssh_ca_public_key" in json.dumps(task):
                self.assertTrue(task["no_log"])
        inventory = json.loads((HOST / "inventory.example.yml").read_text())
        self.assertEqual(inventory["all"]["vars"]["host_ssh_ca_public_key"], "")
