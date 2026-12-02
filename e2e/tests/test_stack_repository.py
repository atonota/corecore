"""Check that e2e/stack finds the Git root of the checkout it runs from (AJA-3610)."""

import runpy
import shutil
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[1] / "stack"
SOURCE = STACK.parents[1]


def copy_backend(backend):
    """Copy the files that e2e/stack reads at import time."""
    (backend / "e2e").mkdir(parents=True)
    (backend / "deploy").mkdir()
    shutil.copy2(STACK, backend / "e2e/stack")
    shutil.copy2(SOURCE / "deploy/brand.py", backend / "deploy/brand.py")
    shutil.copy2(SOURCE / "brand.env", backend / "brand.env")
    return backend / "e2e/stack"


class StackRepositoryTest(unittest.TestCase):
    def repository(self, stack):
        return Path(runpy.run_path(str(stack))["REPOSITORY"])

    def test_standalone_backend_repository_is_its_own_root(self):
        self.fail("AJA-5641: deliberately broken test, reverted in the next commit")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "backend"
            stack = copy_backend(root)
            (root / ".git").mkdir()
            self.assertEqual(self.repository(stack), root)

    def test_worktree_git_file_marks_the_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "wt"
            stack = copy_backend(root)
            (root / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n")
            self.assertEqual(self.repository(stack), root)

    def test_backend_folder_inside_a_monorepo_keeps_the_outer_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "monorepo"
            stack = copy_backend(root / "backend")
            (root / ".git").mkdir()
            self.assertEqual(self.repository(stack), root)

    def test_this_checkout_root_is_found(self):
        self.assertEqual(self.repository(STACK), SOURCE)


if __name__ == "__main__":
    unittest.main()
