"""
Frontend settings: the `frontend` and `paths` parts of config.yaml, plus secrets from .env.

The frontend never imports backend code; it reads the same config.yaml on its own.
"""

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE_PATH = PROJECT_ROOT / "config.yaml"
ENV_FILE_PATH = PROJECT_ROOT / ".env"

REQUIRED_FRONTEND_KEYS = [
    "customer_port", "manager_port", "backend_url", "poll_interval_seconds", "request_timeout_seconds",
]


@lru_cache(maxsize=1)
def load_frontend_settings() -> dict:
    """Return the `frontend` section of config.yaml plus the absolute chainlit_db path."""
    with open(CONFIG_FILE_PATH, "r", encoding="utf-8") as config_file:
        raw_settings = yaml.safe_load(config_file)
    frontend_settings = dict(raw_settings["frontend"])
    missing_keys = [key_name for key_name in REQUIRED_FRONTEND_KEYS if key_name not in frontend_settings]
    if missing_keys:
        raise RuntimeError(f"config.yaml 'frontend' section is missing: {', '.join(missing_keys)}")
    chainlit_db_path = Path(raw_settings["paths"]["chainlit_db"])
    if not chainlit_db_path.is_absolute():
        chainlit_db_path = PROJECT_ROOT / chainlit_db_path
    frontend_settings["chainlit_db_path"] = chainlit_db_path
    return frontend_settings


def load_frontend_secrets(required_names: list[str]) -> dict[str, str]:
    """Load .env and return the secrets this app needs; stop with a clear error if any is missing."""
    load_dotenv(ENV_FILE_PATH)
    missing_names = [secret_name for secret_name in required_names if not os.environ.get(secret_name)]
    if missing_names:
        raise RuntimeError(
            "Missing secrets in .env: " + ", ".join(missing_names)
            + ". Copy .env.example to .env and fill them in."
        )
    return {secret_name: os.environ[secret_name] for secret_name in required_names}
