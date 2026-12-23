from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Configuration read from environment variables."""

    model_config = SettingsConfigDict(env_ignore_empty=True)

    output_dir: Path = REPO_ROOT / "output"
    # When set, the library lives in Postgres; otherwise in the DuckDB file.
    postgres_url: str | None = None
    llm_base_url: str = Field(
        "http://localhost:11434",
        validation_alias=AliasChoices("LLM_BASE_URL", "BASE_URL"),
    )
    book_path: Path | None = None
