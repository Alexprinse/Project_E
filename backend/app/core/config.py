import os
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Project E - Knowledge Intelligence Platform"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    LOG_LEVEL: Literal["debug", "info", "warning", "error"] = "info"
    PUBLIC_DEMO_MODE: bool = False

    # Database
    NEO4J_URI: str = Field(default="bolt://localhost:7687")
    NEO4J_USERNAME: str = Field(default="neo4j")
    NEO4J_PASSWORD: str = Field(default="password123")

    # API Keys (required in production, fallback to mock mode for local tests)
    GEMINI_API_KEY: str = Field(default="mock-key-for-skeleton")
    VOYAGE_API_KEY: str = Field(default="mock-key-for-skeleton")

    # Model parameters
    VOYAGE_EMBED_MODEL: str = "voyage-4"
    GEMINI_REASONING_MODEL: str = "gemini-3.1-flash-lite"
    GEMINI_LIGHTWEIGHT_MODEL: str = "gemini-3.1-flash-lite"
    GEMINI_EXTRACTION_MODEL: str = "gemini-3.5-flash-lite"
    GOOGLE_CLOUD_PROJECT: str = ""
    GOOGLE_CLOUD_LOCATION: str = "us-central1"
    GEMINI_LIVE_MODEL: str = "gemini-3.8-live"
    GEMINI_CAPTION_LOCATION: str = "us"

    # Worker Settings
    INGESTION_CONCURRENCY: int = 4
    MAX_DOCUMENT_SIZE_MB: int = 50
    UPLOAD_DIR: str = "/tmp/marg/uploads"

    @property
    def is_dev(self) -> bool:
        return self.ENVIRONMENT == "development"

    @property
    def is_gemini_mock(self) -> bool:
        return (
            not self.GEMINI_API_KEY
            or self.GEMINI_API_KEY == "mock-key-for-skeleton"
            or self.GEMINI_API_KEY.startswith("your-")
        )

    @property
    def is_voyage_mock(self) -> bool:
        return (
            not self.VOYAGE_API_KEY
            or self.VOYAGE_API_KEY == "mock-key-for-skeleton"
            or self.VOYAGE_API_KEY.startswith("your-")
        )


# Instantiate settings singleton
settings = Settings()

# Ensure directories exist
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
