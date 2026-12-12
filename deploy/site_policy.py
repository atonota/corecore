"""G-54 site update policy of the Version 16 Release Group.

A new site holds automatic updates for its first months. During that hold DevOps releases by
hand once a week. This module turns the site_policy block of
deploy/environments/release-group-v16.json into the Site settings for a given day. It only
computes values. Writing them to the Press Site is a live step. Python 3.9+, standard library only.
"""

import calendar
import json
from datetime import date
from pathlib import Path

PINS_FILE = Path(__file__).resolve().parent / "environments" / "release-group-v16.json"


def load_site_policy(pins_file=PINS_FILE):
    return json.loads(Path(pins_file).read_text(encoding="utf-8"))["site_policy"]


def add_months(start, months):
    """Return the same day `months` later, clamped to the last day of a shorter month."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def site_update_settings(site_created, today, policy=None):
    """Site settings for `today`: the update flag, the hold end and the manual release window."""
    policy = load_site_policy() if policy is None else policy
    hold_until = add_months(site_created, policy["initial_months"])
    in_hold = today < hold_until
    return {
        "skip_auto_updates": policy["skip_auto_updates"] if in_hold else 0,
        "hold_until": hold_until,
        "manual_deploy_window": policy["manual_deploy_window"] if in_hold else None,
    }
