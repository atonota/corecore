# SPDX-License-Identifier: MIT
"""Complete Frappe app skeleton for a new tenant app (CC-P249).

`scaffold_files` returns every file of the skeleton as {relative path: content}. The MCP `app.scaffold` proposal uses
the visible files; hidden files (.gitignore, .pre-commit-config.yaml, .github/) cannot be written through a proposal.
`write_scaffold` is the hand-started `press-ai scaffold-app` command: it validates the same parameters and writes all
files into a new directory. It never overwrites an existing directory, starts nothing and contacts no service.
"""
from __future__ import annotations

import json
import keyword
import os

from .app_static import is_official, scrub
from .errors import ValidationError, WorkspaceError
from .schema import validate

# Versions match the repository's own hooks and workflows (apps/press_tr/.pre-commit-config.yaml, ci.yml).
RUFF_VERSION = "0.15.7"
_CHECKOUT = "actions/checkout@93cb6efe18208431cddfb8368fd83d5badbf9bfd # v5.0.1"
_SETUP_PYTHON = "actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405 # v6.2.0"
_TARGETS = {
    "v15": {"python": ">=3.10", "ruff": "py310", "ci_python": "3.10", "frappe": ">=15.0.0,<16.0.0"},
    "v16": {"python": ">=3.14", "ruff": "py314", "ci_python": "3.14", "frappe": ">=16.0.0,<17.0.0"},
}


def _lit(text: str) -> str:
    """Double-quoted string that is valid in Python and TOML (JSON string syntax is valid in both)."""
    return json.dumps(text, ensure_ascii=False)


def check_params(params: dict) -> dict:
    """Same parameters and limits as the `app.scaffold` operation (`new_app` change)."""
    from .app_changes import KIND_SCHEMAS
    sdk_module = params.get("sdk_module", False)
    if not isinstance(sdk_module, bool):
        raise ValidationError("sdk_module must be true or false")
    params = {k: v for k, v in params.items() if k != "sdk_module"}
    params = dict(params, kind="new_app")
    validate(params, KIND_SCHEMAS["new_app"], "change")
    if is_official(params["app_name"]) or keyword.iskeyword(params["app_name"]):
        raise ValidationError("App name collides with an official app or a Python keyword")
    return dict(params, sdk_module=True) if sdk_module else params


def manager_role(params: dict) -> str:
    return params["app_title"] + " Manager"


def _pyproject(c: dict, target: dict) -> str:
    return (
        "[project]\n"
        "name = {name}\n"
        "authors = [\n    {{ name = {publisher}, email = {email} }}\n]\n"
        "description = {description}\n"
        'requires-python = "{python}"\n'
        "license = {license}\n"
        'readme = "README.md"\n'
        'dynamic = ["version"]\n'
        "dependencies = []\n\n"
        "[build-system]\n"
        'requires = ["flit_core>=3.11,<4"]\n'
        'build-backend = "flit_core.buildapi"\n\n'
        "# Installed and managed by bench.\n"
        "[tool.bench.frappe-dependencies]\n"
        'frappe = "{frappe}"\n\n'
        "[tool.ruff]\n"
        "line-length = 110\n"
        'target-version = "{ruff}"\n\n'
        "[tool.ruff.lint]\n"
        'select = ["E", "F", "I", "UP", "B"]\n\n'
        "[tool.ruff.format]\n"
        'quote-style = "double"\n'
        'indent-style = "space"\n'
    ).format(name=_lit(c["app_name"]), publisher=_lit(c["publisher"]), email=_lit(c["email"]),
             description=_lit(c["description"]), license=_lit(c["license"]), **target)


def _hooks(c: dict) -> str:
    return (
        "app_name = {name}\n"
        "app_title = {title}\n"
        "app_publisher = {publisher}\n"
        "app_description = {description}\n"
        "app_email = {email}\n"
        "app_license = {license}\n\n"
        "# Apps\n"
        "# ------------------\n\n"
        "# required_apps = []\n\n"
        "# Installation\n"
        "# ------------\n\n"
        "# Every step checks the site first, so running it again changes nothing.\n"
        "after_install = {after_install}\n"
    ).format(name=_lit(c["app_name"]), title=_lit(c["app_title"]), publisher=_lit(c["publisher"]),
             description=_lit(c["description"]), email=_lit(c["email"]), license=_lit(c["license"]),
             after_install=_lit(c["app_name"] + ".install.after_install"))


def _install(c: dict) -> str:
    return '''"""Install hook. Every step checks the site first, so a second run changes nothing."""

from __future__ import annotations

MANAGER_ROLE = {role}


class RoleStore:
    """Reads and creates Role records on the current site."""

    def exists(self, role_name: str) -> bool:
        import frappe

        return bool(frappe.db.exists("Role", role_name))

    def create(self, role_name: str) -> None:
        import frappe

        frappe.get_doc({{"doctype": "Role", "role_name": role_name, "desk_access": 1}}).insert()


class AppInstaller:
    """Prepares a site for the app. The role store is passed in, so tests need no site."""

    def __init__(self, roles: RoleStore | None = None) -> None:
        self._roles = roles or RoleStore()

    def after_install(self) -> None:
        self.ensure_role(MANAGER_ROLE)

    def ensure_role(self, role_name: str) -> None:
        if not self._roles.exists(role_name):
            self._roles.create(role_name)


def after_install() -> None:
    AppInstaller().after_install()
'''.format(role=_lit(manager_role(c)))


def _install_test(c: dict) -> str:
    return '''"""The install hook can run more than once on the same site."""

import unittest

from {name}.install import MANAGER_ROLE, AppInstaller


class MemoryRoles:
    def __init__(self) -> None:
        self.names: list[str] = []

    def exists(self, role_name: str) -> bool:
        return role_name in self.names

    def create(self, role_name: str) -> None:
        if role_name in self.names:
            raise AssertionError("duplicate role " + role_name)
        self.names.append(role_name)


class TestInstall(unittest.TestCase):
    def test_after_install_creates_the_manager_role(self) -> None:
        roles = MemoryRoles()
        AppInstaller(roles).after_install()
        self.assertEqual(roles.names, [MANAGER_ROLE])

    def test_second_run_changes_nothing(self) -> None:
        roles = MemoryRoles()
        AppInstaller(roles).after_install()
        AppInstaller(roles).after_install()
        self.assertEqual(roles.names, [MANAGER_ROLE])
'''.format(name=c["app_name"])


def _po_quote(text: str) -> str:
    escapes = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r"}
    return '"' + "".join(escapes.get(char, char) for char in text) + '"'


def _translations(c: dict) -> str:
    """Turkish PO catalog, in the layout of platform_core.translation_catalog (CC-P425)."""
    header = ("Language: tr\n", "MIME-Version: 1.0\n", "Content-Type: text/plain; charset=UTF-8\n",
              "Content-Transfer-Encoding: 8bit\n")
    lines = ['msgid ""', 'msgstr ""', *(_po_quote(line) for line in header), ""]
    lines += [f"msgid {_po_quote(manager_role(c))}", f"msgstr {_po_quote(c['app_title'] + ' Yöneticisi')}"]
    return "\n".join(lines) + "\n"


def _changelog(c: dict) -> str:
    return ("# Changelog\n\nAll notable changes to {} are written here. The format follows Keep a Changelog and the "
            "version follows Semantic Versioning.\n\n## [Unreleased]\n\n### Added\n\n- App skeleton.\n").format(
                c["app_title"])


def _gitignore() -> str:
    return "\n".join(("__pycache__/", "*.pyc", "*.egg-info/", ".ruff_cache/", "dist/", "node_modules/",
                      ".env", ".env.*", "!.env.example", ".DS_Store")) + "\n"


def _pre_commit(c: dict) -> str:
    return (
        "exclude: 'node_modules|.git'\n"
        "default_stages: [pre-commit]\n"
        "fail_fast: false\n\n"
        "repos:\n"
        "  - repo: https://github.com/gitleaks/gitleaks\n"
        "    rev: v8.30.1\n"
        "    hooks:\n"
        "      - id: gitleaks\n\n"
        "  - repo: https://github.com/pre-commit/pre-commit-hooks\n"
        "    rev: v5.0.0\n"
        "    hooks:\n"
        "      - id: trailing-whitespace\n"
        "        files: \"{name}.*\"\n"
        "        exclude: \".*json$|.*txt$|.*csv|.*md|.*svg\"\n"
        "      - id: check-merge-conflict\n"
        "      - id: check-ast\n"
        "      - id: check-json\n"
        "      - id: check-toml\n"
        "      - id: check-yaml\n"
        "      - id: debug-statements\n\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        "    rev: v{ruff}\n"
        "    hooks:\n"
        "      - id: ruff\n"
        "      - id: ruff-format\n"
    ).format(name=c["app_name"], ruff=RUFF_VERSION)


def _ci(c: dict, target: dict) -> str:
    return (
        "name: CI\n\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        "    branches: [main]\n\n"
        "permissions:\n"
        "  contents: read\n\n"
        "jobs:\n"
        "  checks:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: {checkout}\n"
        "      - uses: {setup_python}\n"
        "        with:\n"
        "          python-version: \"{python}\"\n"
        "      - name: Install ruff\n"
        "        run: python -m pip install ruff=={ruff}\n"
        "      - name: Lint\n"
        "        run: ruff check .\n"
        "      - name: Format\n"
        "        run: ruff format --check .\n"
        "      - name: Unit tests\n"
        "        run: python -m unittest discover -s {name}/tests -t .\n"
    ).format(checkout=_CHECKOUT, setup_python=_SETUP_PYTHON, python=target["ci_python"], ruff=RUFF_VERSION,
             name=c["app_name"])


def scaffold_files(params: dict) -> dict:
    """Every skeleton file, keyed by its path relative to the app directory. Parameters must be validated."""
    c = params
    name = c["app_name"]
    target = _TARGETS[c["target_frappe"]]
    module = scrub(c["app_title"])
    files = {
        "pyproject.toml": _pyproject(c, target),
        "README.md": "### {}\n\n{}\n\n#### License\n\n{}\n".format(c["app_title"], c["description"], c["license"]),
        "license.txt": "SPDX-License-Identifier: {}\n".format(c["license"]),
        "CHANGELOG.md": _changelog(c),
        ".gitignore": _gitignore(),
        ".pre-commit-config.yaml": _pre_commit(c),
        ".github/workflows/ci.yml": _ci(c, target),
        name + "/__init__.py": '__version__ = "0.0.1"\n',
        name + "/hooks.py": _hooks(c),
        name + "/install.py": _install(c),
        name + "/modules.txt": c["app_title"] + "\n",
        name + "/patches.txt": ("[pre_model_sync]\n# Patches added in this section will be executed before doctypes "
                                "are migrated\n\n[post_model_sync]\n# Patches added in this section will be executed "
                                "after doctypes are migrated\n"),
        name + "/locale/tr.po": _translations(c),
        name + "/tests/__init__.py": "",
        name + "/tests/test_install.py": _install_test(c),
        name + "/public/.gitkeep": "",
    }
    for sub in (module, "config", "templates", "templates/pages", "patches"):
        files[name + "/" + sub + "/__init__.py"] = ""
    if c.get("sdk_module"):
        from .app_sdk_module import add_sdk_module
        add_sdk_module(files, c, module)
    return files


def is_hidden(rel: str) -> bool:
    return any(part.startswith(".") and part != ".gitkeep" for part in rel.split("/"))


def write_scaffold(dest: str, params: dict) -> dict:
    """Write the skeleton into dest/<app_name>. The app directory must not exist yet."""
    c = check_params(params)
    if not os.path.isdir(dest):
        raise WorkspaceError("Destination directory does not exist: " + dest, code="not_found")
    app_dir = os.path.join(os.path.realpath(dest), c["app_name"])
    files = scaffold_files(c)
    try:
        os.mkdir(app_dir)
    except FileExistsError:
        raise WorkspaceError(app_dir + " already exists; nothing was written", code="conflict") from None
    for rel, content in files.items():
        path = os.path.join(app_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    return {"app": c["app_name"], "path": app_dir, "files": sorted(files),
            "next": ["bench get-app " + app_dir, "bench --site <site> install-app " + c["app_name"],
                     "bench --site <site> run-tests --app " + c["app_name"]]}
