# SPDX-License-Identifier: MIT
"""Neutral Frappe 16 backend application template generator (G-102, UY1)."""

from __future__ import annotations

import argparse
import csv
import io
import json
import keyword
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from string import Template

TEMPLATE_ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = TEMPLATE_ROOT / "templates"
FORMAT_CHECK_SOURCE = TEMPLATE_ROOT / "format_check.py"
REPO_ROOT = TEMPLATE_ROOT.parents[1]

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
MIT_LICENSE_BODY = (
    "MIT License\n\n"
    "Copyright (c) 2026 karacaismail\n\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
    'of this software and associated documentation files (the "Software"), to deal\n'
    "in the Software without restriction, including without limitation the rights\n"
    "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
    "copies of the Software, and to permit persons to whom the Software is\n"
    "furnished to do so, subject to the following conditions:\n\n"
    "The above copyright notice and this permission notice shall be included in all\n"
    "copies or substantial portions of the Software.\n\n"
    'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n'
    "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
    "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
    "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
    "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
    "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
    "SOFTWARE.\n"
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
    required_apps: tuple[str, ...] = ("platform_core",)


def scrub_name(title: str) -> str:
    """Convert a module title into Frappe's snake_case directory name."""
    return title.replace(" ", "_").replace("-", "_").lower()


def validate_config(config: AppTemplateConfig) -> None:
    """Reject invalid, non-ASCII, reserved or Turkish code identifiers."""
    if not APP_NAME_PATTERN.fullmatch(config.app_name):
        raise ValueError(f"Invalid app_name {config.app_name!r}: expected snake_case ASCII.")
    if keyword.iskeyword(config.app_name) or config.app_name in RESERVED_APP_NAMES:
        raise ValueError(f"Reserved app_name {config.app_name!r}.")
    if set(config.app_name.split("_")) & TURKISH_ROOT_WORDS:
        raise ValueError(f"Use an English ASCII app_name instead of {config.app_name!r}.")
    if not APP_TITLE_PATTERN.fullmatch(config.app_title) or len(config.app_title) > 61:
        raise ValueError(f"Invalid app_title {config.app_title!r}: expected ASCII words.")
    if set(config.app_title.lower().split()) & TURKISH_ROOT_WORDS:
        raise ValueError(f"Use an English ASCII app_title instead of {config.app_title!r}.")
    if not APP_PREFIX_PATTERN.fullmatch(config.app_prefix):
        raise ValueError(
            f"Invalid app_prefix {config.app_prefix!r}: expected 2-6 uppercase ASCII characters."
        )
    if not config.app_description.strip() or not config.app_description.isascii():
        raise ValueError("app_description must be non-empty ASCII text.")
    if not config.app_publisher.strip() or not config.app_publisher.isascii():
        raise ValueError("app_publisher must be non-empty ASCII text.")
    if not EMAIL_PATTERN.fullmatch(config.app_email):
        raise ValueError(f"Invalid app_email {config.app_email!r}.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", config.app_version):
        raise ValueError(f"Invalid app_version {config.app_version!r}: expected X.Y.Z.")
    for dependency_app in config.required_apps:
        if not APP_NAME_PATTERN.fullmatch(dependency_app):
            raise ValueError(f"Invalid required app name {dependency_app!r}.")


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


def render_content_license(app_name: str) -> str:
    """Build the CC BY 4.0 content license file required for apps with Markdown docs."""
    header = (
        f"{app_name} içerik lisansı: Creative Commons Attribution 4.0 International (CC BY 4.0)\n\n"
        "Bu klasördeki Markdown belgeleri CC BY 4.0 ile lisanslıdır.\n"
        "Kaynak kod bu klasördeki license.txt dosyasındaki MIT lisansına tabidir.\n"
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
        required_apps=tuple(required_apps),
    )
    validate_config(config)

    destination_parent = Path(target_dir).resolve()
    app_root = destination_parent / config.app_name
    if app_root.exists():
        raise FileExistsError(f"Target application directory already exists: {app_root}")

    module_slug = scrub_name(config.app_title)
    default_role = f"{config.app_prefix} Member"
    required_literal = "[" + ", ".join(json.dumps(dep) for dep in config.required_apps) + "]"
    substitutions = {
        "app_name": config.app_name,
        "app_name_json": json.dumps(config.app_name),
        "app_title": config.app_title,
        "app_title_json": json.dumps(config.app_title),
        "app_title_tr": config.app_title_tr,
        "app_title_tr_json": json.dumps(config.app_title_tr, ensure_ascii=False),
        "app_prefix": config.app_prefix,
        "app_description": config.app_description,
        "app_description_json": json.dumps(config.app_description),
        "app_publisher_json": json.dumps(config.app_publisher),
        "app_email_json": json.dumps(config.app_email),
        "app_version": config.app_version,
        "default_role_json": json.dumps(default_role),
        "module_slug": module_slug,
        "required_apps_literal": required_literal,
    }

    package_dir = app_root / config.app_name
    translation_entries = [(config.app_title, config.app_title_tr, config.app_name)]

    write_utf8(app_root / "pyproject.toml", render_template("pyproject.toml.tmpl", substitutions))
    write_utf8(app_root / "CHANGELOG.md", render_template("CHANGELOG.md.tmpl", substitutions))
    write_utf8(app_root / "README.md", render_template("README.md.tmpl", substitutions))
    write_utf8(app_root / "license.txt", MIT_LICENSE_BODY)
    write_utf8(app_root / "LICENSE-CONTENT", render_content_license(config.app_name))
    write_utf8(
        app_root / "docs" / "glossary.yaml",
        render_template("glossary.yaml.tmpl", substitutions),
    )

    write_utf8(
        package_dir / "__init__.py",
        f'# SPDX-License-Identifier: MIT\n__version__ = {json.dumps(config.app_version)}\n',
    )
    write_utf8(package_dir / "hooks.py", render_template("hooks.py.tmpl", substitutions))
    write_utf8(package_dir / "install.py", render_template("install.py.tmpl", substitutions))
    write_utf8(package_dir / "modules.txt", f"{config.app_title}\n")
    write_utf8(package_dir / "patches.txt", render_template("patches.txt.tmpl", substitutions))
    write_utf8(package_dir / "format_check.py", FORMAT_CHECK_SOURCE.read_text(encoding="utf-8"))

    for subpackage in (module_slug, "patches", "tests"):
        write_utf8(package_dir / subpackage / "__init__.py", "# SPDX-License-Identifier: MIT\n")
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
    return app_root


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for generating a new Frappe 16 application from the template."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-dir", type=Path, required=True, help="Parent folder (e.g. apps).")
    parser.add_argument("--app-name", required=True, help="Snake_case ASCII package name.")
    parser.add_argument("--app-title", required=True, help="English ASCII application title.")
    parser.add_argument("--app-prefix", required=True, help="2-6 letter uppercase record prefix.")
    parser.add_argument(
        "--app-description",
        default="Neutral platform application.",
        help="Short ASCII description.",
    )
    parser.add_argument("--app-title-tr", default="", help="Turkish translation of the app title.")
    parser.add_argument(
        "--required-app",
        action="append",
        dest="required_apps",
        help="Required Frappe app (repeatable; defaults to platform_core).",
    )
    args = parser.parse_args(argv)
    required = tuple(args.required_apps) if args.required_apps is not None else ("platform_core",)
    try:
        created = scaffold_app(
            target_dir=args.target_dir,
            app_name=args.app_name,
            app_title=args.app_title,
            app_prefix=args.app_prefix,
            app_description=args.app_description,
            app_title_tr=args.app_title_tr,
            required_apps=required,
        )
    except (FileExistsError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(created)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
