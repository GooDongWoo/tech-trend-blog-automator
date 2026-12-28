from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    obsidian_vault_path: Path = Field(
        default_factory=lambda: Path.home() / "Documents" / "Obsidian",
        alias="OBSIDIAN_VAULT_PATH",
    )
    blog_repo_path: Path = Field(
        default_factory=lambda: Path.home() / "blog",
        alias="BLOG_REPO_PATH",
    )
    blog_base_url: str = Field(
        default="https://yourusername.github.io",
        alias="BLOG_BASE_URL",
    )
    history_state_path: Path = Field(
        default=Path("state/cloud_history.json"),
        alias="HISTORY_STATE_PATH",
    )
    github_username: str = Field(
        default="GooDongWoo",
        alias="GITHUB_USERNAME",
    )
    schedule_time: str = Field(
        default="08:30",
        alias="SCHEDULE_TIME",
    )


settings = Settings()
