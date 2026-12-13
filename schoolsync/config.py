"""Settings come from the environment (see .env.example). Nothing secret lives in code."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Read .env if present, without overriding variables already set."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    api_keys: dict[str, str]  # API key -> tenant
    build_workers: int
    pool_size: int


def load_settings() -> Settings:
    _load_dotenv()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Set DATABASE_URL, for example postgresql://schoolsync:schoolsync@localhost:5432/schoolsync")
    keys_file = Path(os.environ.get("TENANTS_FILE", ROOT / "seed" / "tenants.json"))
    return Settings(
        database_url=url,
        api_keys=json.loads(keys_file.read_text()),
        build_workers=int(os.environ.get("BUILD_WORKERS", "2")),
        pool_size=int(os.environ.get("DB_POOL_SIZE", "10")),
    )
