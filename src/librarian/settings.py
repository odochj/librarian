import subprocess
import sys
from pathlib import Path
from typing import Literal

from psycopg2.extensions import make_dsn
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
KEYCHAIN_ACCOUNT = "librarian"
KEYCHAIN_SERVICE = "homelab-postgres"


class ConfigurationError(Exception):
    pass


def keychain_password() -> str:
    if sys.platform != "darwin":
        raise ConfigurationError(
            "LIBRARIAN_PG_HOST reads the password from the macOS Keychain; "
            "on this system set POSTGRES_URL instead."
        )
    command = ["security", "find-generic-password", "-w"]
    command += ["-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise ConfigurationError(
            f"no Keychain password for account {KEYCHAIN_ACCOUNT}, "
            f"service {KEYCHAIN_SERVICE}."
        )
    return result.stdout.removesuffix("\n")


class Settings(BaseSettings):
    """Configuration read from environment variables."""

    model_config = SettingsConfigDict(env_ignore_empty=True)

    output_dir: Path = REPO_ROOT / "output"
    # When set, the library lives in Postgres; otherwise in a DuckDB file.
    postgres_url: str | None = None
    # Used when postgres_url is unset; the password comes from the Keychain
    librarian_pg_host: str | None = None
    librarian_pg_port: int | None = None
    librarian_pg_user: str = "librarian"
    librarian_pg_database: str = "home"
    # Unset: library.duckdb beside the database code. Created if missing.
    duckdb_path: Path | None = None
    llm_base_url: str = Field(
        "http://localhost:11434",
        validation_alias=AliasChoices("LLM_BASE_URL", "BASE_URL"),
    )
    book_path: Path | None = None
    # This machine's cache of book hashes; it names books, so keep it private
    hash_cache_path: Path = REPO_ROOT / ".sha256-cache.json"
    # "jobs" queues each LLM call in core.jobs (needs Postgres)
    llm_mode: Literal["direct", "jobs"] = "direct"
    llm_wait: float = 300  # seconds a jobs-mode run waits for results

    def database_url(self) -> str | None:
        """The Postgres connection string, or None for DuckDB.

        It can hold the password: never print or log it.
        """
        if self.postgres_url or not self.librarian_pg_host:
            return self.postgres_url
        return make_dsn(
            host=self.librarian_pg_host,
            port=self.librarian_pg_port,
            user=self.librarian_pg_user,
            dbname=self.librarian_pg_database,
            password=keychain_password(),
        )
