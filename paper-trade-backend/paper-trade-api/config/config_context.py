"""Global config singleton loaded from APP_PROFILE environment variable.

Mirrors `samco-team/llm-gateway-api/config/config_context.py`. Import the
`config` symbol anywhere to access the loaded settings:

    from config.config_context import config
    print(config.server.port, config.trading.max_concurrent_positions)
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

# Load .env / .env.<profile> BEFORE constructing the config singleton so
# that env-var overrides in config_loader pick up the values.
_PROFILE = os.getenv("APP_PROFILE", "dev")
load_dotenv(".env", override=False)
load_dotenv(f".env.{_PROFILE}", override=False)

from .config_loader import load_config  # noqa: E402

env = _PROFILE
config = load_config(env)
