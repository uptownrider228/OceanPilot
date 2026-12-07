"""Deployment feature flags; the absence of an explicit opt-in always disables Feishu."""

import os
from pathlib import Path

from dotenv import dotenv_values


def feishu_integration_enabled(env_file=None):
    name = "ENABLE_FEISHU_INTEGRATION"
    value = os.environ.get(name)
    if value is None:
        value = dotenv_values(env_file or Path(__file__).with_name(".env"), interpolate=False).get(name)
    return isinstance(value, str) and value.strip().casefold() == "true"
