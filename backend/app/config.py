"""Runtime settings, read from environment variables prefixed with SARA_ (or a .env file)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SARA_",
        env_file=(".env", "../.env"),
        extra="ignore",
    )

    # Everything SARA stores lives under this folder:
    #   database/sara.db     operational data
    #   database/context.db  compact context for prompts (built in a later step)
    #   dataset/             training archive: photos and confirmed labels
    data_dir: Path = Path("data")

    @property
    def database_dir(self) -> Path:
        return self.data_dir / "database"

    @property
    def sara_db_path(self) -> Path:
        return self.database_dir / "sara.db"

    @property
    def context_db_path(self) -> Path:
        return self.database_dir / "context.db"

    @property
    def dataset_dir(self) -> Path:
        return self.data_dir / "dataset"

    def ensure_dirs(self) -> None:
        for folder in (
            self.database_dir,
            self.dataset_dir / "images",
            self.dataset_dir / "receipts",
        ):
            folder.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
