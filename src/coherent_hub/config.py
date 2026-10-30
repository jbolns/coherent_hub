"""Application configuration management for Coherent Hub.

Loads and validates environment-based settings using Pydantic Settings.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration settings loaded from environment variables or defaults.

    Attributes:
        database_url (str): Connection string for the PostgreSQL database.
        research_schema (str): Database schema name for research metrics.
        valid_reseearch_stages (list[str]): Permitted refactoring stages tracked by the hub.
        participating_projects (list[str]): Whitelist of project names tracked by telemetry.

    """

    database_url: str = "postgresql://postgres:postgres@localhost:5432/litellm"
    research_schema: str = "ai_research"
    valid_reseearch_stages: list[str] = [
        "admin",
        "baseline",
        "docs",
        "readability",
        "testing",
        "ontology",
    ]
    participating_projects: list[str] = ["coherent_hub"]

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
