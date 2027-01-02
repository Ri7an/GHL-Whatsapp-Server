from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings for the dedicated GHL WhatsApp Server."""

    app_name: str = "GHL WhatsApp Server"
    app_base_url: str = "http://localhost:8000"
    webhook_secret: str = "dev-secret"
    require_ghl_webhook_secret: bool = False
    data_encryption_key: str = ""
    admin_username: str = "admin"
    admin_api_key: str = "dev-admin-secret"

    database_url: str = "sqlite:///./ghl_whatsapp.db"

    evolution_api_url: str = ""
    evolution_api_key: str = ""
    instance_prefix: str = "ghl_"
    redis_url: str = ""
    evolution_redis_url: str = ""

    ghl_client_id: str = ""
    ghl_client_secret: str = ""
    ghl_conversation_provider_id: str = ""
    ghl_conversation_provider_type: str = "SMS"
    ghl_api_base_url: str = "https://services.leadconnectorhq.com"
    ghl_api_version: str = "2021-07-28"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def normalized_base_url(self) -> str:
        return self.app_base_url.rstrip("/")

    @property
    def normalized_evolution_url(self) -> str:
        return self.evolution_api_url.rstrip("/")

    @property
    def effective_redis_url(self) -> str:
        return (self.evolution_redis_url or self.redis_url).strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
