"""Runtime configuration, loaded from environment / .env with SVSUB_ prefix."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SVSUB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = f"sqlite:///{PROJECT_ROOT / 'data' / 'spiritvale.db'}"

    market_base_url: str = "https://spiritvalemarket.com"
    info_base_url: str = "https://spiritvale.info"

    http_timeout: float = 30.0
    http_retries: int = 3
    user_agent: str = "spiritvale-substat-server/0.1 (+https://github.com/you/spiritvale-substat-server)"

    default_mode: str = "display"

    # 0~5 star cuts: minimum overall/axis score required for each star count
    star1_cut: float = 0.30
    star2_cut: float = 0.50
    star3_cut: float = 0.68
    star4_cut: float = 0.84
    star5_cut: float = 0.95

    class_weights_path: Path = PROJECT_ROOT / "data" / "class_weights.yaml"

    poll_interval_seconds: int = 900
    poll_concurrency: int = 3

    @property
    def sqlite_path(self) -> Path | None:
        if self.database_url.startswith("sqlite:///"):
            return Path(self.database_url.removeprefix("sqlite:///"))
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
