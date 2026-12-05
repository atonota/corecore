"""Check the requirement line in a pull request description."""

import os
import re
import sys


REQUIREMENT = re.compile(r"Gereksinim:[ \t]+(?:G-[0-9]+|yok,[ \t]+\S.*)")


def main():
    body = os.environ.get("PR_BODY", "")
    if any(REQUIREMENT.fullmatch(line.strip()) for line in body.splitlines()):
        return 0

    print('PR açıklamasına şu örneklerden birine uygun bir satır ekleyin.', file=sys.stderr)
    print('Gereksinim: G-178', file=sys.stderr)
    print('Gereksinim: yok, bağımlılık güncellemesi', file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
