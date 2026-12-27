"""Application settings loaded from environment / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for Dellivery NDR Rescue."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    enable_eval_hooks: bool = True
    database_path: str = "./data/dellivery.db"

    llm_provider: str = "none"  # none | openai | gemini
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"

    whatsapp_template_cost_inr: float = 0.35
    whatsapp_session_cost_inr: float = 0.12
    llm_cost_per_1k_tokens_inr: float = 0.05

    pilot_pack_dir: str = str(
        Path(__file__).resolve().parent.parent / "data" / "pilot_pack"
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
