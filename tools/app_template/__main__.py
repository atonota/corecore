# SPDX-License-Identifier: MIT
"""Command-line entry point for `python3 -m tools.app_template`."""

from .scaffold import main

if __name__ == "__main__":
    raise SystemExit(main())
