"""Application configuration loaded from environment variables or .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for CricWAR backend and ETL."""

    model_config = SettingsConfigDict(
        env_prefix="CRICWAR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "development"
    data_dir: Path = Path("data")
    duckdb_path: Path = Path("data/cricwar.duckdb")
    metadata_db_url: str = "sqlite:///data/metadata.sqlite"
    api_host: str = "127.0.0.1"
    api_port: int = 8000

    def ensure_data_dirs(self) -> None:
        """Ensure local data directories exist for file-backed databases."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if str(self.duckdb_path) != ":memory:":
            self.duckdb_path.parent.mkdir(parents=True, exist_ok=True)
        if self.metadata_db_url.startswith("sqlite:///") and ":memory:" not in self.metadata_db_url:
            sqlite_path = Path(self.metadata_db_url.removeprefix("sqlite:///"))
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
