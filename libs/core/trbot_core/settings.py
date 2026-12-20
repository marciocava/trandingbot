from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida das variáveis de ambiente (Coolify) ou de um .env local."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://trbot:trbot@localhost:5432/trbot"
    redis_url: str = "redis://localhost:6379/0"
    log_level: str = "INFO"

    instruments_file: str = "config/instruments.yaml"
    mt5_bridge_url: str = ""
    mt5_bridge_token: str = ""
    binance_base_url: str = "https://api.binance.com"


@lru_cache
def get_settings() -> Settings:
    return Settings()
