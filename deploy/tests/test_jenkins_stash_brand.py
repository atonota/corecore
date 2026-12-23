"""Every Jenkinsfile that stashes the deploy files must also stash brand.env.

deploy/brand.py reads brand.env from the repository root. Later stages run
release.py check and promote-check after unstash 'deploy'. Without brand.env
these commands fail.
"""

import re
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
ROOT = DEPLOY.parent
JENKINS = DEPLOY / "jenkins"
STASH = re.compile(r"stash\s+name:\s*'deploy'\s*,\s*includes:\s*'([^']*)'")


class DeployStashIncludesBrandEnv(unittest.TestCase):
    def test_brand_env_is_at_repository_root(self):
        self.assertTrue((ROOT / "brand.env").is_file())

    def test_every_deploy_stash_includes_brand_env(self):
        found = set()
        for path in sorted(JENKINS.glob("*.Jenkinsfile")):
            text = path.read_text(encoding="utf-8")
            if "stash name: 'deploy'" not in text:
                continue
            matches = STASH.findall(text)
            self.assertTrue(matches, f"{path.name}: deploy stash has no includes")
            for includes in matches:
                found.add(path.name)
                patterns = [p.strip() for p in includes.split(",")]
                with self.subTest(file=path.name):
                    self.assertIn("brand.env", patterns)
                    self.assertIn("deploy/**", patterns)
        self.assertTrue({"backend.Jenkinsfile", "promote.Jenkinsfile"} <= found)


if __name__ == "__main__":
    unittest.main()
