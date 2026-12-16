# SPDX-License-Identifier: MIT
"""Neutral Frappe 16 backend application template package."""

from .format_check import check_app_format
from .scaffold import AppTemplateConfig, scaffold_app

__all__ = ["AppTemplateConfig", "check_app_format", "scaffold_app"]
