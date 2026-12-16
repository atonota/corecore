# SPDX-License-Identifier: MIT
"""Neutral Frappe 16 backend application template generator (G-102, UY1)."""

from __future__ import annotations

import argparse
import asyncio
import csv
import importlib.util
import io
import json
import keyword
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from string import Template

TEMPLATE_ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = TEMPLATE_ROOT / "templates"
LICENSES_DIR = TEMPLATE_ROOT / "licenses"
REPO_ROOT = TEMPLATE_ROOT.parents[1]

RUFF_LINE_LENGTH = 110
MAX_INDENTED_LITERAL_LENGTH = RUFF_LINE_LENGTH - 4

SUPPORTED_LICENSES = ("MIT", "GPL-3.0", "AGPL-3.0", "Apache-2.0")

APP_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
APP_TITLE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?: [A-Za-z0-9]+)*$")
APP_PREFIX_PATTERN = re.compile(r"^[A-Z][A-Z0-9]{1,5}$")
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
RESERVED_APP_NAMES = frozenset(
    {
        "builder",
        "crm",
        "drive",
        "education",
        "erpnext",
        "frappe",
        "gameplan",
        "helpdesk",
        "insights",
        "lending",
        "lms",
        "payments",
        "press",
        "raven",
        "webshop",
        "wiki",
    }
)
RESERVED_MODULE_SLUGS = frozenset(
    {
        "format_check",
        "hooks",
        "install",
        "locale",
        "patches",
        "public",
        "tests",
        "translations",
    }
)
TURKISH_ROOT_WORDS = frozenset(
    {
        "acik",
        "alan",
        "baslik",
        "belge",
        "cihaz",
        "degisiklik",
        "durum",
        "esitleme",
        "gecerli",
        "getir",
        "giris",
        "hesap",
        "islem",
        "izin",
        "kapali",
        "kaydi",
        "kayit",
        "kimlik",
        "kullanici",
        "onay",
        "parola",
        "saglayici",
        "secenek",
        "tanim",
        "uygulama",
        "uygulamasi",
        "yetki",
        "yok",
    }
)


@dataclass(frozen=True)
class AppTemplateConfig:
    """Validated parameters used to render a neutral Frappe 16 application."""

    app_name: str
    app_title: str
    app_prefix: str
    app_description: str = "Neutral platform application."
    app_publisher: str = "Platform"
    app_email: str = "noreply@example.test"
    app_title_tr: str = ""
    app_version: str = "0.0.1"
    app_license: str = "MIT"
    required_apps: tuple[str, ...] = ("platform_core",)


def scrub_name(title: str) -> str:
    """Convert a module title into Frappe's snake_case directory name."""
    return title.replace(" ", "_").replace("-", "_").lower()


def _has_control_characters(text: str) -> bool:
    return any(ord(char) < 32 for char in text)


def _check_literal_length(
    field_name: str, text: str, *, ensure_ascii: bool = True
) -> None:
    encoded = json.dumps(text, ensure_ascii=ensure_ascii)
    if len(encoded) > MAX_INDENTED_LITERAL_LENGTH:
        raise ValueError(
            f"{field_name} is too long ({len(text)} characters) for the {RUFF_LINE_LENGTH}-column limit."
        )


def validate_config(config: AppTemplateConfig) -> None:
    """Reject invalid, colliding, overlong, unknown-license or Turkish code identifiers."""
    if not APP_NAME_PATTERN.fullmatch(config.app_name):
        raise ValueError(
            f"Invalid app_name {config.app_name!r}: expected snake_case ASCII."
        )
    if keyword.iskeyword(config.app_name) or config.app_name in RESERVED_APP_NAMES:
        raise ValueError(f"Reserved app_name {config.app_name!r}.")
    if set(config.app_name.split("_")) & TURKISH_ROOT_WORDS:
        raise ValueError(
            f"Use an English ASCII app_name instead of {config.app_name!r}."
        )
    if not APP_TITLE_PATTERN.fullmatch(config.app_title) or len(config.app_title) > 61:
        raise ValueError(
            f"Invalid app_title {config.app_title!r}: expected ASCII words."
        )
    if set(config.app_title.lower().split()) & TURKISH_ROOT_WORDS:
        raise ValueError(
            f"Use an English ASCII app_title instead of {config.app_title!r}."
        )
    module_slug = scrub_name(config.app_title)
    if (
        not module_slug.isidentifier()
        or keyword.iskeyword(module_slug)
        or module_slug in RESERVED_MODULE_SLUGS
    ):
        raise ValueError(
            f"Module name {module_slug!r} derived from app_title {config.app_title!r} "
            "collides with generated Python modules."
        )
    if not APP_PREFIX_PATTERN.fullmatch(config.app_prefix):
        raise ValueError(
            f"Invalid app_prefix {config.app_prefix!r}: expected 2-6 uppercase ASCII characters."
        )
    if (
        not config.app_description.strip()
        or not config.app_description.isascii()
        or _has_control_characters(config.app_description)
    ):
        raise ValueError("app_description must be single-line non-empty ASCII text.")
    _check_literal_length("app_description", config.app_description)
    if (
        not config.app_publisher.strip()
        or not config.app_publisher.isascii()
        or _has_control_characters(config.app_publisher)
    ):
        raise ValueError("app_publisher must be single-line non-empty ASCII text.")
    _check_literal_length("app_publisher", config.app_publisher)
    if not EMAIL_PATTERN.fullmatch(config.app_email):
        raise ValueError(f"Invalid app_email {config.app_email!r}.")
    _check_literal_length("app_email", config.app_email)
    if _has_control_characters(config.app_title_tr):
        raise ValueError("app_title_tr must not contain control characters.")
    _check_literal_length("app_title_tr", config.app_title_tr, ensure_ascii=False)
    if (
        not re.fullmatch(r"\d+\.\d+\.\d+", config.app_version)
        or len(config.app_version) > 32
    ):
        raise ValueError(f"Invalid app_version {config.app_version!r}: expected X.Y.Z.")
    if config.app_license not in SUPPORTED_LICENSES:
        allowed = ", ".join(SUPPORTED_LICENSES)
        raise ValueError(
            f"Unsupported app_license {config.app_license!r}: expected one of {allowed}."
        )
    for dependency_app in config.required_apps:
        if not APP_NAME_PATTERN.fullmatch(dependency_app):
            raise ValueError(f"Invalid required app name {dependency_app!r}.")


def format_py_assignment(target_name: str, literal_text: str) -> str:
    """Format a top-level Python assignment within the 110-column Ruff budget."""
    single_line = f"{target_name} = {literal_text}"
    if len(single_line) <= RUFF_LINE_LENGTH:
        return single_line
    return f"{target_name} = (\n    {literal_text}\n)"


def format_py_list_assignment(target_name: str, literals: list[str]) -> str:
    """Format a top-level Python list assignment within the 110-column Ruff budget."""
    single_line = f"{target_name} = [" + ", ".join(literals) + "]"
    if len(single_line) <= RUFF_LINE_LENGTH:
        return single_line
    indented_items = "\n".join(f"    {entry}," for entry in literals)
    return f"{target_name} = [\n{indented_items}\n]"


def render_template(template_name: str, substitutions: dict[str, str]) -> str:
    """Substitute `$key` placeholders in a `.tmpl` file."""
    raw_template = (TEMPLATES_DIR / template_name).read_text(encoding="utf-8")
    return Template(raw_template).substitute(substitutions)


def render_csv_catalogue(entries: list[tuple[str, str, str]]) -> str:
    """Render Frappe 16 3-column CSV translation rows without a header."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for source_text, translated_text, context_name in entries:
        writer.writerow([source_text, translated_text, context_name])
    return buffer.getvalue()


def render_po_catalogue(language: str, entries: list[tuple[str, str, str]]) -> str:
    """Render a gettext `.po` catalogue matching the CSV rows."""
    blocks = [
        'msgid ""\n'
        'msgstr ""\n'
        f'"Language: {language}\\n"\n'
        '"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n'
    ]
    for source_text, translated_text, context_name in entries:
        lines: list[str] = []
        if context_name:
            lines.append(f"msgctxt {json.dumps(context_name, ensure_ascii=False)}")
        lines.append(f"msgid {json.dumps(source_text, ensure_ascii=False)}")
        lines.append(f"msgstr {json.dumps(translated_text, ensure_ascii=False)}")
        blocks.append("\n".join(lines) + "\n")
    return "\n".join(blocks)


def read_license_body(app_license: str) -> str:
    """Read the full license text matching `app_license`."""
    license_path = LICENSES_DIR / f"{app_license}.txt"
    return license_path.read_text(encoding="utf-8")


def render_content_license(app_name: str, app_license: str) -> str:
    """Build the CC BY 4.0 content license file required for apps with Markdown docs."""
    header = (
        f"{app_name} içerik lisansı: Creative Commons Attribution 4.0 International (CC BY 4.0)\n\n"
        "Bu klasördeki Markdown belgeleri CC BY 4.0 ile lisanslıdır.\n"
        f"Kaynak kod bu klasördeki license.txt dosyasındaki {app_license} lisansına tabidir.\n"
        "Özet: https://creativecommons.org/licenses/by/4.0/ adresindedir.\n\n"
    )
    reference_file = REPO_ROOT / "apps" / "platform_core" / "LICENSE-CONTENT"
    if reference_file.is_file():
        reference_text = reference_file.read_text(encoding="utf-8")
        marker = "Attribution 4.0 International"
        marker_pos = reference_text.find(marker)
        if marker_pos != -1:
            return header + reference_text[marker_pos:]
    return (
        header
        + "Attribution 4.0 International\n\n"
        + "Full text: https://creativecommons.org/licenses/by/4.0/legalcode.txt\n"
    )


def write_utf8(file_path: Path, content: str) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")


def _find_ruff_command() -> tuple[str, ...] | None:
    ruff_on_path = shutil.which("ruff")
    if ruff_on_path:
        return (ruff_on_path,)
    sibling_ruff = Path(sys.executable).with_name("ruff")
    if sibling_ruff.is_file():
        return (str(sibling_ruff),)
    if importlib.util.find_spec("ruff") is not None:
        return (sys.executable, "-m", "ruff")
    return None


async def _exec_ruff_format(
    ruff_cmd: tuple[str, ...], app_root: Path
) -> tuple[int, str]:
    child = await asyncio.create_subprocess_exec(
        *ruff_cmd,
        "format",
        "--no-cache",
        "--quiet",
        ".",
        cwd=app_root,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _stdout_bytes, stderr_bytes = await child.communicate()
    exit_code = 0 if child.returncode is None else child.returncode
    return exit_code, stderr_bytes.decode("utf-8")


def format_generated_tree(app_root: Path) -> None:
    """Format generated Python sources with Ruff when Ruff is installed."""
    ruff_cmd = _find_ruff_command()
    if ruff_cmd is None:
        return
    exit_code, stderr_text = asyncio.run(_exec_ruff_format(ruff_cmd, app_root))
    if exit_code != 0:
        raise RuntimeError(f"ruff format failed on {app_root}: {stderr_text.strip()}")


def scaffold_app(
    target_dir: Path | str,
    app_name: str,
    app_title: str,
    app_prefix: str,
    app_description: str = "Neutral platform application.",
    app_publisher: str = "Platform",
    app_email: str = "noreply@example.test",
    app_title_tr: str = "",
    app_version: str = "0.0.1",
    app_license: str = "MIT",
    required_apps: tuple[str, ...] | list[str] = ("platform_core",),
) -> Path:
    """Render a complete Frappe 16 backend application under `target_dir / app_name`."""
    translated_title = app_title_tr.strip() or app_title
    config = AppTemplateConfig(
        app_name=app_name,
        app_title=app_title,
        app_prefix=app_prefix,
        app_description=app_description,
        app_publisher=app_publisher,
        app_email=app_email,
        app_title_tr=translated_title,
        app_version=app_version,
        app_license=app_license,
        required_apps=tuple(required_apps),
    )
    validate_config(config)

    destination_parent = Path(target_dir).resolve()
    app_root = destination_parent / config.app_name
    if app_root.exists():
        raise FileExistsError(
            f"Target application directory already exists: {app_root}"
        )

    module_slug = scrub_name(config.app_title)
    default_role = f"{config.app_prefix} Member"
    app_name_json = json.dumps(config.app_name)
    app_title_json = json.dumps(config.app_title)
    app_title_tr_json = json.dumps(config.app_title_tr, ensure_ascii=False)
    module_term_tr_json = json.dumps(
        f"{config.app_title_tr} modülü", ensure_ascii=False
    )
    app_description_json = json.dumps(config.app_description)
    app_publisher_json = json.dumps(config.app_publisher)
    app_email_json = json.dumps(config.app_email)
    app_license_json = json.dumps(config.app_license)
    required_literals = [json.dumps(dep) for dep in config.required_apps]

    substitutions = {
        "app_name": config.app_name,
        "app_name_json": app_name_json,
        "app_name_assignment": format_py_assignment("app_name", app_name_json),
        "app_title": config.app_title,
        "app_title_json": app_title_json,
        "app_title_assignment": format_py_assignment("app_title", app_title_json),
        "app_title_tr": config.app_title_tr,
        "app_title_tr_json": app_title_tr_json,
        "app_title_tr_assignment": format_py_assignment(
            "APP_TITLE_TR", app_title_tr_json
        ),
        "module_term_tr_json": module_term_tr_json,
        "app_prefix": config.app_prefix,
        "app_description": config.app_description,
        "app_description_json": app_description_json,
        "app_description_assignment": format_py_assignment(
            "app_description", app_description_json
        ),
        "app_publisher_json": app_publisher_json,
        "app_publisher_assignment": format_py_assignment(
            "app_publisher", app_publisher_json
        ),
        "app_email_json": app_email_json,
        "app_email_assignment": format_py_assignment("app_email", app_email_json),
        "app_license": config.app_license,
        "app_license_json": app_license_json,
        "app_license_assignment": format_py_assignment("app_license", app_license_json),
        "app_version": config.app_version,
        "default_role_json": json.dumps(default_role),
        "module_slug": module_slug,
        "required_apps_assignment": format_py_list_assignment(
            "required_apps", required_literals
        ),
    }

    package_dir = app_root / config.app_name
    translation_entries = [
        (config.app_title, config.app_title_tr, ""),
        (config.app_title, config.app_title_tr, config.app_name),
    ]
    spdx_header = f"# SPDX-License-Identifier: {config.app_license}\n"

    write_utf8(
        app_root / "pyproject.toml",
        render_template("pyproject.toml.tmpl", substitutions),
    )
    write_utf8(
        app_root / "CHANGELOG.md", render_template("CHANGELOG.md.tmpl", substitutions)
    )
    write_utf8(app_root / "README.md", render_template("README.md.tmpl", substitutions))
    write_utf8(app_root / "license.txt", read_license_body(config.app_license))
    write_utf8(
        app_root / "LICENSE-CONTENT",
        render_content_license(config.app_name, config.app_license),
    )
    write_utf8(
        app_root / "docs" / "glossary.yaml",
        render_template("glossary.yaml.tmpl", substitutions),
    )

    write_utf8(
        package_dir / "__init__.py",
        f"{spdx_header}__version__ = {json.dumps(config.app_version)}\n",
    )
    write_utf8(
        package_dir / "hooks.py", render_template("hooks.py.tmpl", substitutions)
    )
    write_utf8(
        package_dir / "install.py", render_template("install.py.tmpl", substitutions)
    )
    write_utf8(package_dir / "modules.txt", f"{config.app_title}\n")
    write_utf8(
        package_dir / "patches.txt", render_template("patches.txt.tmpl", substitutions)
    )

    for subpackage in (module_slug, "patches", "tests"):
        write_utf8(package_dir / subpackage / "__init__.py", spdx_header)
    write_utf8(package_dir / "public" / ".gitkeep", "")

    write_utf8(
        package_dir / "translations" / "tr.csv",
        render_csv_catalogue(translation_entries),
    )
    write_utf8(
        package_dir / "locale" / "tr.po",
        render_po_catalogue("tr", translation_entries),
    )
    write_utf8(
        package_dir / "tests" / "test_scaffold.py",
        render_template("test_scaffold.py.tmpl", substitutions),
    )
    format_generated_tree(app_root)
    return app_root


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for generating a new Frappe 16 application from the template."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target-dir", type=Path, required=True, help="Parent folder (e.g. apps)."
    )
    parser.add_argument(
        "--app-name", required=True, help="Snake_case ASCII package name."
    )
    parser.add_argument(
        "--app-title", required=True, help="English ASCII application title."
    )
    parser.add_argument(
        "--app-prefix", required=True, help="2-6 letter uppercase record prefix."
    )
    parser.add_argument(
        "--app-description",
        default="Neutral platform application.",
        help="Short ASCII description.",
    )
    parser.add_argument(
        "--app-title-tr", default="", help="Turkish translation of the app title."
    )
    parser.add_argument(
        "--app-license",
        "--license",
        dest="app_license",
        default="MIT",
        help="SPDX code license identifier (defaults to MIT).",
    )
    parser.add_argument(
        "--required-app",
        action="append",
        dest="required_apps",
        help="Required Frappe app (repeatable; defaults to platform_core).",
    )
    args = parser.parse_args(argv)
    required = (
        tuple(args.required_apps)
        if args.required_apps is not None
        else ("platform_core",)
    )
    try:
        created = scaffold_app(
            target_dir=args.target_dir,
            app_name=args.app_name,
            app_title=args.app_title,
            app_prefix=args.app_prefix,
            app_description=args.app_description,
            app_title_tr=args.app_title_tr,
            app_license=args.app_license,
            required_apps=required,
        )
    except (FileExistsError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(created)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
