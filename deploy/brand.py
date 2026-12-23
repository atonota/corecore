"""Read the public brand contract. Python 3.9+, standard library only."""

import re
from pathlib import Path

BRAND_FILE = Path(__file__).resolve().parents[1] / "brand.env"
REQUIRED_KEYS = ("PRODUCT_NAME", "BRAND_DOMAIN", "IDENTITY_DOMAIN")
# The address prefixes and their defaults (decision 0024, section 3.1). The defaults are written
# here and nowhere else. A prefix is one DNS label: "login" appears in the address as "login.".
PREFIX_DEFAULTS = {
    "IDENTITY_LOGIN_PREFIX": "login",
    "IDENTITY_API_PREFIX": "api",
    "PLATFORM_PRESS_PREFIX": "press",
    "PLATFORM_TENANT_PREFIX": "app",
    "PLATFORM_SAMPLE_TENANT": "demo",
    "PLATFORM_CI_PREFIX": "ci",
}
KEYS = set(REQUIRED_KEYS) | set(PREFIX_DEFAULTS)
# The environment names. alpha.<domain> is the base of an environment, so no prefix may take a name.
ENVIRONMENTS = ("alpha", "beta", "rc", "prod")
LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def load_brand(path=BRAND_FILE):
    """Read the unquoted UTF-8 values, without expanding shell expressions.

    The three names and domains are required. A prefix left out gets its default."""
    values = {}
    for number, raw in enumerate(
        Path(path).read_text(encoding="utf-8").splitlines(), 1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or key not in KEYS or key in values or not value:
            raise ValueError(
                f"{path}:{number}: expected one nonempty value per brand key"
            )
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(f"{path}:{number}: control characters are not allowed")
        values[key] = value
    if not set(REQUIRED_KEYS) <= set(values):
        raise ValueError(
            f"{path}: PRODUCT_NAME, BRAND_DOMAIN and IDENTITY_DOMAIN are required"
        )
    for key in ("BRAND_DOMAIN", "IDENTITY_DOMAIN"):
        check_domain(path, key, values[key])
    # The identity product has its own domain (AJA-4396). It may equal BRAND_DOMAIN, but a name
    # under it would collide with the environment names, e.g. alpha.<BRAND_DOMAIN>.
    if values["IDENTITY_DOMAIN"].lower().endswith("." + values["BRAND_DOMAIN"].lower()):
        raise ValueError(f"{path}: IDENTITY_DOMAIN must not be a name under BRAND_DOMAIN")
    # The other way round, a platform name such as the base host could equal a sign-in name.
    if values["BRAND_DOMAIN"].lower().endswith("." + values["IDENTITY_DOMAIN"].lower()):
        raise ValueError(f"{path}: BRAND_DOMAIN must not be a name under IDENTITY_DOMAIN")
    for key, default in PREFIX_DEFAULTS.items():
        values.setdefault(key, default)
        check_prefix(path, key, values[key])
    return values


def check_prefix(path, key, prefix):
    """A prefix is one nonempty DNS label and no environment name (section 3.1, rules 2 and 3)."""
    if not prefix.isascii() or not LABEL.fullmatch(prefix):
        raise ValueError(f"{path}: {key} must be one DNS label without a dot")
    if prefix.lower() in ENVIRONMENTS:
        raise ValueError(f"{path}: {key} must not be an environment name")


def check_domain(path, key, domain):
    labels = domain.split(".")
    # Leave room for the longest generated host, demo.app.<environment>.<domain>.
    if (
        len(domain) > 238
        or len(labels) < 2
        or not all(LABEL.fullmatch(part) for part in labels)
    ):
        raise ValueError(f"{path}: {key} must be a root DNS name without a scheme or path")
