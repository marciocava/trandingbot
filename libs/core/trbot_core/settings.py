from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida das variáveis de ambiente (Coolify) ou de um .env local."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Ou uma URL completa em DATABASE_URL, ou as partes abaixo. As partes são
    # preferíveis no Coolify: a senha pode ter qualquer caractere (@, :, /, #...)
    # sem precisar de escape.
    database_url: str = ""
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "trbot"
    postgres_password: str = "trbot"
    postgres_db: str = "trbot"
    redis_url: str = "redis://localhost:6379/0"
    log_level: str = "INFO"

    instruments_file: str = "config/instruments.yaml"
    calendar_file: str = "config/calendar.yaml"
    mt5_bridge_url: str = ""
    mt5_bridge_token: str = ""
    # Robô automático na demo: off, aprovadas (no backtest) ou todas
    trader_auto: str = "off"
    trader_daily_loss: float = 300.0
    # Filtro de tendência (médias de 21 e 50 no M5) e stop móvel em todas as posições: true ou false
    trader_regras_m5: bool = True
    binance_base_url: str = "https://api.binance.com"

    @property
    def db_dsn(self) -> str:
        if self.database_url:
            return self.database_url
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            user=self.postgres_user,
            password=self.postgres_password,
            dbname=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
