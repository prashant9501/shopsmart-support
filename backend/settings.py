"""
Backend settings: loads config.yaml (project settings) and .env (secrets).

- config.yaml lives in the project root and is committed to git.
- .env lives in the project root and is git-ignored; it holds secrets only.

Both are validated when the backend starts. A missing key stops the
process with a clear error instead of failing later in the middle of a chat.
"""

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE_PATH = PROJECT_ROOT / "config.yaml"
ENV_FILE_PATH = PROJECT_ROOT / ".env"

BACKEND_SECRET_NAMES = ("OPENAI_API_KEY", "MANAGER_TOKEN")


# ------------------------------------------------------------
# Shape of config.yaml (plain data holders, validated by Pydantic)
# ------------------------------------------------------------
class ModelSettings(BaseModel):
    primary: str
    secondary: str
    embedding: str
    check_models_on_start: bool = True


class ChunkingSettings(BaseModel):
    chunk_size: int
    chunk_overlap: int
    separators: list[str]


class RetrievalSettings(BaseModel):
    top_k: int
    collection_name: str
    chroma_path: str


class EscalationSettings(BaseModel):
    confidence_threshold: float
    platinum_priorities: list[str]


class RoutingSettings(BaseModel):
    order_id_pattern: str


class ConversationSettings(BaseModel):
    history_turns: int


class DataFileSettings(BaseModel):
    customers: str
    orders: str
    products: str
    tickets: str
    policies: str


class PathSettings(BaseModel):
    checkpoints_db: str
    support_db: str
    chainlit_db: str


class BackendServerSettings(BaseModel):
    host: str
    port: int
    api_prefix: str


class FrontendSettings(BaseModel):
    customer_port: int
    manager_port: int
    backend_url: str
    poll_interval_seconds: int
    request_timeout_seconds: int


class ProjectSettings(BaseModel):
    models: ModelSettings
    chunking: ChunkingSettings
    retrieval: RetrievalSettings
    escalation: EscalationSettings
    routing: RoutingSettings
    conversation: ConversationSettings
    data_files: DataFileSettings
    paths: PathSettings
    backend: BackendServerSettings
    frontend: FrontendSettings


# ------------------------------------------------------------
# Loading helpers
# ------------------------------------------------------------
def resolve_project_path(relative_path: str) -> Path:
    """Turn a path from config.yaml (relative to the project root) into an absolute path."""
    candidate_path = Path(relative_path)
    if candidate_path.is_absolute():
        return candidate_path
    return PROJECT_ROOT / candidate_path


def load_project_settings(config_path: Path = CONFIG_FILE_PATH) -> ProjectSettings:
    """Read and validate config.yaml."""
    if not config_path.exists():
        raise FileNotFoundError(f"config.yaml not found at {config_path}")
    with open(config_path, "r", encoding="utf-8") as config_file:
        raw_settings = yaml.safe_load(config_file)
    return ProjectSettings.model_validate(raw_settings)


def load_secrets(required_names: tuple[str, ...]) -> dict[str, str]:
    """Load .env into the environment and return the required secrets.

    Raises a clear error listing every missing secret.
    """
    load_dotenv(ENV_FILE_PATH)
    missing_names = [name for name in required_names if not os.environ.get(name)]
    if missing_names:
        raise RuntimeError(
            "Missing secrets in .env: "
            + ", ".join(missing_names)
            + ". Copy .env.example to .env and fill them in."
        )
    return {name: os.environ[name] for name in required_names}


@lru_cache(maxsize=1)
def get_settings() -> ProjectSettings:
    """Cached project settings for the backend process."""
    return load_project_settings()


@lru_cache(maxsize=1)
def get_backend_secrets() -> dict[str, str]:
    """Cached backend secrets (OPENAI_API_KEY, MANAGER_TOKEN)."""
    return load_secrets(BACKEND_SECRET_NAMES)
