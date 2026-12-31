#!/usr/bin/env python3
"""Production setting lists and their check on the server (blocker E-4).

Each secret file on the server has one list in deploy/settings/<name>.production.env.example.
A list line is KEY=<form of the value>. A comment line just above a key may carry a tag:
  # [isteğe bağlı] ...   the key may be absent (optional)
  # [sabit] or [fixed]   the server value must equal the listed value
remote/apply runs "check-files" before it changes anything and "check-sites" before it stops the
running release. The check prints file paths and key names, never a value.
Design: docs/dagitim/ortamlar.md. Python 3.9+, standard library only.

Usage:
  settings.py check-files <env> <lists folder> --etc <folder> --press 0|1 --offsite 0|1
                          [--tenantless 0|1 --sites "<site> ..."]
  settings.py site-upstream <env> --etc <folder> [--sites "<site> ..."]   prints the Press host name
  settings.py check-sites <lists folder> <probe json> --env <env> [--first-install 0|1] <site>...
  settings.py site-fixed <lists folder> --env <env>   prints the fixed site values as JSON for site-probe.py
  settings.py edge-trust loopback|subnet|frontend <address>...   prints the address a proxy may trust
"""

import argparse
import ipaddress
import json
import re
import stat
import sys
from collections import namedtuple
from pathlib import Path

Target = namedtuple("Target", "list_file kind path when")
Entry = namedtuple("Entry", "key value optional fixed")

# kind "env": a file read by docker compose (env_file). kind "site": site_config.json of a site,
# merged with common_site_config.json. when: "always", "tenantless" (the environment file says
# ATONOTA_TENANTLESS=1), "press" (Press is on: the release has a Press image
# and ATONOTA_PRESS_ENABLED=1, see press_on in common.sh),
# "offsite" (environment rule ATONOTA_REQUIRE_OFFSITE_BACKUP=1; a present file is checked anyway),
# "public-edge" (the edge holds ports 80 and 443 and gets the certificates; ATONOTA_EDGE_MODE=public) or
# "press-image" (checked once a Press site is open in an environment, blocker E-2; not checked today).
LISTS = {
    "tenant": Target("tenant.production.env.example", "env", "{etc}/{env}/tenant.env", "always"),
    "tenant-db": Target("tenant-db.production.env.example", "env", "{etc}/{env}/tenant-db.env", "always"),
    "tenant-site": Target("tenant-site.production.env.example", "site", "sites/<site>/site_config.json", "always"),
    "keycloak": Target("keycloak.production.env.example", "env", "{etc}/{env}/keycloak.env", "always"),
    "keycloak-db-replica": Target("keycloak-db-replica.production.env.example", "env",
                                  "{etc}/{env}/keycloak-db-replica.env", "always"),
    "keycloak-db": Target("keycloak-db.production.env.example", "env", "{etc}/{env}/keycloak-db.env", "always"),
    "identity-sync": Target(
        "identity-sync.production.env.example", "env", "{etc}/{env}/identity-sync.env", "always"),
    "press": Target("press.production.env.example", "env", "{etc}/{env}/press.env", "press"),
    # CC-P176: the key and the Agent database path of the Press backup (remote/backup).
    "press-backup": Target("press-backup.production.env.example", "env", "{etc}/{env}/press-backup.env", "press"),
    "press-site": Target("press-site.production.env.example", "site", "sites/<site>/site_config.json", "press-image"),
    "offsite": Target("offsite.production.env.example", "env", "{etc}/{env}/offsite.env", "offsite"),
    "edge": Target("edge.production.env.example", "env", "{etc}/edge.env", "public-edge"),
    "site-upstream": Target(
        "site-upstream.production.env.example", "env", "{etc}/{env}/site-upstream.env", "tenantless"),
}
# Files a tenantless environment does not have (ATONOTA_TENANTLESS=1): its site runs on Press.
TENANT_ONLY = ("tenant", "tenant-db")
# A DNS host name with at least two labels, in lower case. The value goes into the Caddy file.
HOST_NAME = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,63}")
# The mail sender of the sign-in product (AJA-7096): one address. release.py has the same rule.
MAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                          r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
SECURITY_HTTPS_CONTACT = re.compile(
    r"https://(?=.{1,253}(?:/|$))[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.[a-z]{2,63}"
    r"(?:/[A-Za-z0-9._~:/?\[\]@!$&'()*+,;=%-]*)?"
)
SECURITY_CONTACT_PLACEHOLDER = "__SECURITY_CONTACT__"
# The tenant of the one site of every environment before the last (plan AJA-6767, H-9).
DEMO_TENANT = "demo"
# Lists the deployment does not check yet, with the reason in docs/dagitim/ortamlar.md.
NOT_CHECKED = ("press-site",)
ENVIRONMENTS = ("alpha", "beta", "rc", "prod")
# Site values an environment requires on top of the list (G-163, AJA-422). The list keeps the key
# optional; rc and prod accept only Keycloak sign-in. Like ATONOTA_REQUIRE_OFFSITE_BACKUP, the rule
# lives here and not in the list. The probe compares the value inside the container.
ENV_SITE_FIXED = {
    "rc": {"identity_keycloak_only": "1"},
    "prod": {"identity_keycloak_only": "1"},
}
LIST_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLACEHOLDER = re.compile(r"<[^<>]*>")


class SettingsError(ValueError):
    """A list file is malformed."""


def is_placeholder(value):
    return bool(PLACEHOLDER.fullmatch(value.strip()))


def parse_list(path):
    entries, optional, fixed = [], False, False
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            optional = fixed = False
            continue
        if line.startswith("#"):
            optional = optional or "[optional]" in line or "[isteğe bağlı]" in line
            fixed = fixed or "[sabit]" in line or "[fixed]" in line
            continue
        key, separator, value = line.partition("=")
        if not separator or not LIST_KEY.fullmatch(key):
            raise SettingsError(f"{path}:{number}: expected KEY=<value>")
        entries.append(Entry(key, value, optional, fixed))
        optional = fixed = False
    return entries


class EnvValue(str):
    """A value of an env file. `expands` is true when docker compose would replace a $ in it."""

    expands = False


def parse_env(path):
    """Keys and values of a docker compose env file, read as compose reads it.

    Single quotes keep the value as written. In an unquoted value " #" starts a comment. In an
    unquoted or double quoted value compose replaces $NAME, so such a value is marked `expands`.
    """
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, separator, value = line.partition("=")
        if not separator:
            continue
        value = value.strip()
        quote = value[:1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else ""
        if quote:
            value = value[1:-1]
        else:
            value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip()
        parsed = EnvValue(value)
        parsed.expands = quote != "'" and "$" in value
        values[key.strip()] = parsed
    return values


def compare(entries, present):
    """Problems of one file or site. present maps a key to its value, or to None (value unknown)."""
    problems = []
    for entry in entries:
        value = present.get(entry.key)
        if entry.key not in present or value == "":
            if not entry.optional:
                problems.append(f"{entry.key} (missing)")
        elif getattr(value, "expands", False):
            problems.append(f"{entry.key} (has $; write the value in single quotes)")
        elif value is not None and is_placeholder(value):
            problems.append(f"{entry.key} (placeholder left)")
        elif value is not None and entry.fixed and value != entry.value:
            problems.append(f"{entry.key} (must be {entry.value})")
    return problems


def check_security_contact_uri(contact):
    """Validate an RFC 9116 Contact URI (mailto: or https://) without spaces or person names."""
    if not contact or any(ch.isspace() for ch in contact) or "<" in contact or ">" in contact:
        raise SettingsError("ATONOTA_SECURITY_CONTACT must be one mailto: or https:// URI")
    if contact.startswith("mailto:") and MAIL_ADDRESS.fullmatch(contact[len("mailto:") :]):
        return str(contact)
    if "#" not in contact and SECURITY_HTTPS_CONTACT.fullmatch(contact):
        return str(contact)
    raise SettingsError("ATONOTA_SECURITY_CONTACT must be one mailto: or https:// URI")


def resolve_security_contact(edge_env_path, fallback_contact):
    """Return the validated security.txt Contact URI from edge.env when set, else fallback_contact."""
    chosen = fallback_contact
    edge_path = Path(edge_env_path)
    if edge_path.is_file():
        configured = parse_env(edge_path).get("ATONOTA_SECURITY_CONTACT", "")
        if configured:
            if getattr(configured, "expands", False):
                raise SettingsError(f"{edge_path}: ATONOTA_SECURITY_CONTACT (has $; write the value in single quotes)")
            chosen = configured
    return check_security_contact_uri(chosen)


def render_security_txt(template_path, contact):
    """Render deploy/compose/security.txt with the validated Contact URI from settings."""
    validated = check_security_contact_uri(contact)
    template_text = Path(template_path).read_text(encoding="utf-8")
    if f"Contact: {SECURITY_CONTACT_PLACEHOLDER}" not in template_text.splitlines():
        raise SettingsError(f"{template_path}: expected Contact: {SECURITY_CONTACT_PLACEHOLDER}")
    rendered = template_text.replace(SECURITY_CONTACT_PLACEHOLDER, validated)
    if not rendered.endswith("\n"):
        rendered += "\n"
    if not any(line.startswith("Expires: ") for line in rendered.splitlines()):
        raise SettingsError(f"{template_path}: missing Expires field")
    return rendered


def site_upstream(etc, env, sites=()):
    """The Press name of the site in a tenantless environment, checked as a plain host name."""
    known_environment(env)
    path = Path(LISTS["site-upstream"].path.format(etc=etc, env=env))
    try:
        host = parse_env(path).get("ATONOTA_SITE_UPSTREAM_HOST", "")
    except (OSError, UnicodeDecodeError) as error:
        raise SettingsError(f"{path}: cannot read ({error.__class__.__name__})") from error
    # A name this edge serves itself would send every request back to the edge.
    if getattr(host, "expands", False) or not HOST_NAME.fullmatch(host) or host in sites:
        raise SettingsError(f"{path}: ATONOTA_SITE_UPSTREAM_HOST must be the Press host name of the site, "
                            "without scheme, port or path")
    return str(host)


def edge_trust(mode, words):
    """The one source whose forwarded address is believed, for an edge behind the proxy of the server.

    The words come from the environment file and from "docker network inspect" on the server
    (remote/apply). The answer must stay narrow, so every form but the expected one is refused:
      loopback  the proxy of the server reaches the published port from the server itself. The edge
                sees the gateway address of its network. Exactly one single address passes.
      frontend  for nginx: one small IPv4 subnet of the edge network.
      subnet    for the identity service: the subnet of the edge network of the environment, whose
                only other member is the edge. The edge has no fixed address there. A wide subnet
                does not pass: at most 65536 addresses (IPv4 /16) or one IPv6 /64.
    """
    def single(word):
        try:
            address = ipaddress.ip_address(word)
        except ValueError:
            address = None
        if address is None or address.is_unspecified or address.is_loopback or address.is_multicast:
            raise SettingsError(f"{word!r} is not a single address a proxy can have")
        return address

    def small(word):
        try:
            network = ipaddress.ip_network(word, strict=True)
        except ValueError:
            network = None
        if network is None or "/" not in word or network.prefixlen < (16 if network.version == 4 else 64):
            raise SettingsError(f"{word!r} is not a small subnet")
        return network

    words = " ".join(words).split()
    if mode == "loopback":
        gateways = sorted({str(single(word)) for word in words})
        if len(gateways) != 1:
            raise SettingsError(f"the edge needs exactly one gateway address to trust, found {len(gateways)}")
        return gateways[0]
    if mode == "frontend":
        networks = [small(word) for word in words]
        if len(networks) != 1 or networks[0].version != 4:
            raise SettingsError("the edge network needs one IPv4 subnet for nginx")
        return str(networks[0])
    if mode == "subnet":
        subnets = list(dict.fromkeys(str(small(word)) for word in words))
        if not subnets:
            raise SettingsError("the edge network has no subnet")
        return ",".join(subnets)
    raise SettingsError(f"the edge mode {mode} trusts no address")


def sync_target_problem(present, allowed):
    """identity-sync reaches a tenantless site over the internet: HTTPS and a known name only.

    urllib checks the certificate of an https address against the name. The address must be
    "https://<name>" with a name from `allowed`, without user, port or path."""
    try:
        rows = json.loads(present.get("IDENTITY_SYNC_TENANTS", ""))
        addresses = [row["base_url"] for row in rows]
    except (ValueError, TypeError, KeyError):
        return "IDENTITY_SYNC_TENANTS (must be a JSON list with a base_url per tenant)"
    if not addresses or any(address not in {f"https://{name}" for name in allowed} for address in addresses):
        return "IDENTITY_SYNC_TENANTS (every base_url must be https:// and the tenant site name, nothing else)"
    return None


def check_files(env, lists, etc, press=False, offsite_required=False, tenantless=False, sites=(),
                edge_mode="public"):
    known_environment(env)
    problems = []
    # Only the last environment serves customers. The others have one site, the demo tenant.
    if env != ENVIRONMENTS[-1] and (len(sites) > 1 or any(not site.startswith(f"{DEMO_TENANT}.") for site in sites)):
        problems.append(f"{env} has one site, the {DEMO_TENANT} tenant; found {len(sites)} site names")
    for name, target in LISTS.items():
        if target.kind != "env":
            continue
        # The edge behind the proxy of the server gets no certificate and reads no mail address.
        if target.when == "public-edge" and edge_mode != "public":
            continue
        if (target.when == "tenantless" and not tenantless) or (name in TENANT_ONLY and tenantless):
            continue
        path = Path(target.path.format(etc=etc, env=env))
        if target.when == "press" and not press:
            continue
        if target.when == "offsite" and not offsite_required and not path.exists():
            continue
        if not path.is_file():
            problems.append(f"{path}: file is missing (list: {target.list_file})")
            continue
        # Files of one environment belong to its deploy user only. edge.env is shared by the server.
        if "{env}" in target.path and stat.S_IMODE(path.stat().st_mode) & 0o077:
            problems.append(f"{path}: permissions must be 0600")
        try:
            present = parse_env(path)
        except (OSError, UnicodeDecodeError) as error:
            problems.append(f"{path}: cannot read ({error.__class__.__name__})")
            continue
        for problem in compare(parse_list(Path(lists) / target.list_file), present):
            problems.append(f"{path}: {problem}")
        if name == "edge":
            contact = present.get("ATONOTA_SECURITY_CONTACT", "")
            if contact and not getattr(contact, "expands", False) and not is_placeholder(contact):
                try:
                    check_security_contact_uri(contact)
                except SettingsError:
                    problems.append(f"{path}: ATONOTA_SECURITY_CONTACT (must be one mailto: or https:// URI)")
        sender = present.get("ATONOTA_SMTP_FROM", "")
        if name == "keycloak" and sender and not is_placeholder(sender) and not MAIL_ADDRESS.fullmatch(sender):
            problems.append(f"{path}: ATONOTA_SMTP_FROM (must be one mail address)")
        if name == "keycloak" and "IDENTITY_BRAND_NAME" in present and not any(
                entry.key == "IDENTITY_BRAND_NAME"
                for entry in parse_list(Path(lists) / target.list_file)):
            problems.append(f"{path}: remove IDENTITY_BRAND_NAME; the release supplies it")
        if name == "identity-sync" and tenantless:
            problem = sync_target_problem(present, sites)
            if problem:
                problems.append(f"{path}: {problem}")
        if name == "site-upstream":
            try:
                site_upstream(etc, env, sites)
            except SettingsError as error:
                if not any(problem.startswith(f"{path}: ATONOTA_SITE_UPSTREAM_HOST") for problem in problems):
                    problems.append(str(error))
    return problems


def known_environment(env):
    if env not in ENVIRONMENTS:
        raise SettingsError(f"unknown environment: {env}")


def site_fixed_values(lists, env):
    """[sabit] keys of the tenant site list and the rules of the environment, with their values.
    site-probe.py compares them inside the container, so no site value leaves it. The values are
    in the repository."""
    known_environment(env)
    fixed = {entry.key: entry.value for entry in parse_list(Path(lists) / LISTS["tenant-site"].list_file)
             if entry.fixed}
    return {**fixed, **ENV_SITE_FIXED.get(env, {})}


# G-119: no Frappe site grants cross-origin access or turns CSRF off. allow_cors would reflect an
# origin with credentials; ignore_csrf would accept writes without the session token.
SITE_FORBIDDEN = ("allow_cors", "ignore_csrf")


def check_sites(lists, probe, sites, env, first_install=False):
    """probe: {site: {"set": [non-empty keys], "differs": [fixed keys with another value]}}."""
    entries = parse_list(Path(lists) / LISTS["tenant-site"].list_file)
    fixed = site_fixed_values(lists, env)
    required = ENV_SITE_FIXED.get(env, {})
    problems = []
    for site in sites:
        if site not in probe:
            if not first_install:
                problems.append(f"site {site} does not exist; create it with the first install steps")
            continue
        report = probe[site]
        if not (isinstance(report, dict) and all(
                isinstance(report.get(part), list) and all(isinstance(key, str) for key in report[part])
                for part in ("set", "differs"))):
            raise SettingsError(f"the site probe gave no set and differs lists for {site}")
        present = {key: None for key in report["set"]}
        for problem in compare(entries, present):
            problems.append(f"site {site}, site_config.json: {problem}")
        for key in sorted(required.keys() - present.keys()):
            problems.append(f"site {site}, site_config.json: {key} is missing (must be {required[key]} in {env})")
        for key in sorted(set(report["differs"]) & fixed.keys()):
            problems.append(f"site {site}, site_config.json: {key} (must be {fixed[key]})")
        for key in SITE_FORBIDDEN:
            if key in present:
                problems.append(f"site {site}, site_config.json: {key} is not allowed (G-119)")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    files = commands.add_parser("check-files", help="check the secret files of one environment")
    files.add_argument("env", choices=ENVIRONMENTS)
    files.add_argument("lists")
    files.add_argument("--etc", default="/etc/atonota")
    files.add_argument("--press", choices=("0", "1"), required=True)
    files.add_argument("--offsite", choices=("0", "1"), required=True)
    files.add_argument("--tenantless", choices=("0", "1"), default="0")
    files.add_argument("--sites", default="", help="tenant site names, separated by spaces")
    files.add_argument("--edge-mode", choices=("public", "loopback"), default="public")
    upstream = commands.add_parser("site-upstream", help="print the Press host name of a tenantless site")
    upstream.add_argument("env", choices=ENVIRONMENTS)
    upstream.add_argument("--etc", default="/etc/atonota")
    upstream.add_argument("--sites", default="")
    sites = commands.add_parser("check-sites", help="check the site settings of the tenant sites")
    sites.add_argument("lists")
    sites.add_argument("probe")
    sites.add_argument("--env", choices=ENVIRONMENTS, required=True)
    sites.add_argument("--first-install", choices=("0", "1"), default="0")
    sites.add_argument("sites", nargs="+")
    fixed = commands.add_parser("site-fixed", help="print the fixed site values for site-probe.py")
    fixed.add_argument("lists")
    fixed.add_argument("--env", choices=ENVIRONMENTS, required=True)
    trust = commands.add_parser("edge-trust", help="print the addresses the edge may trust")
    trust.add_argument("mode", choices=("loopback", "subnet", "frontend"))
    trust.add_argument("words", nargs="*")
    host = commands.add_parser("host-env", help="read generated host values without shell evaluation")
    host.add_argument("path")
    sec_contact = commands.add_parser("security-contact", help="resolve security.txt contact URI")
    sec_contact.add_argument("edge_env")
    sec_contact.add_argument("fallback")
    sec_render = commands.add_parser("render-security-txt", help="render security.txt from settings")
    sec_render.add_argument("template")
    sec_render.add_argument("contact")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "security-contact":
            print(resolve_security_contact(arguments.edge_env, arguments.fallback))
            return 0
        if arguments.command == "render-security-txt":
            sys.stdout.write(render_security_txt(arguments.template, arguments.contact))
            return 0
        if arguments.command == "host-env":
            for key, value in parse_env(arguments.path).items():
                if key == "PRODUCT_NAME":
                    # release.py emits a JSON-quoted Compose value. $$ prevents interpolation.
                    value = json.loads('"' + value + '"').replace("$$", "$")
                    print(f"{key}={value}")
                    continue
                if not re.fullmatch(r"ATONOTA_[A-Z0-9_]+|RCLONE_CONFIG_OFFSITE_[A-Z0-9_]+", key) or value.expands:
                    raise SettingsError("unexpected or interpolated host setting")
                print(f"{key}={value}")
            return 0
        if arguments.command == "site-upstream":
            print(site_upstream(arguments.etc, arguments.env, arguments.sites.split()))
            return 0
        if arguments.command == "edge-trust":
            print(edge_trust(arguments.mode, arguments.words))
            return 0
        if arguments.command == "site-fixed":
            print(json.dumps(site_fixed_values(arguments.lists, arguments.env), sort_keys=True))
            return 0
        if arguments.command == "check-files":
            problems = check_files(arguments.env, arguments.lists, arguments.etc,
                                   press=arguments.press == "1", offsite_required=arguments.offsite == "1",
                                   tenantless=arguments.tenantless == "1", sites=arguments.sites.split(),
                                   edge_mode=arguments.edge_mode)
        else:
            probe = json.loads(Path(arguments.probe).read_text(encoding="utf-8"))
            if not isinstance(probe, dict):
                raise SettingsError("the site probe did not print a JSON object")
            problems = check_sites(arguments.lists, probe, arguments.sites, arguments.env,
                                   first_install=arguments.first_install == "1")
    except (SettingsError, OSError, json.JSONDecodeError) as error:
        print(f"settings: {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"settings: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
