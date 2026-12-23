"""Brand values for the tests, read from brand.env (AJA-1059 plan, section 1).

The tests never write the product name, the domain or a prefix. A new brand then needs no test
change. The values come from the one brand reader, deploy/brand.py, so this file accepts the same
keys with the same rules (decision 0024, section 3.1, rule 7).
"""

import importlib.util
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3]
BRAND_ENV = BACKEND / "brand.env"


def _reader():
    name = "deploy_brand_reader"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, BACKEND / "deploy" / "brand.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def read_brand(path=BRAND_ENV):
    """Read brand.env with the rules of deploy/brand.py. A prefix left out gets its default."""
    return _reader().load_brand(path)


VALUES = read_brand()
PRODUCT_NAME = VALUES["PRODUCT_NAME"]
BRAND_DOMAIN = VALUES["BRAND_DOMAIN"]
IDENTITY_DOMAIN = VALUES["IDENTITY_DOMAIN"]
LOGIN_PREFIX = VALUES["IDENTITY_LOGIN_PREFIX"]
# The prod login host. The identity product has its own domain (AJA-4396).
LOGIN_HOST = f"{LOGIN_PREFIX}.{IDENTITY_DOMAIN}"
