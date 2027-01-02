"""Environment-driven application configuration."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 8088
    data_dir: Path = Path("./data")
    timezone: str = "America/Denver"

    # Adjustment rules
    adjustment_window_days: int = Field(default=30, ge=1, le=365)
    min_savings_amount: float = Field(default=0.01, ge=0.0)
    expiring_soon_days: int = Field(default=5, ge=1, le=30)

    # Raw uploaded receipt file retention (0 = delete immediately after save, -1 = keep forever)
    raw_file_retention_days: int = Field(default=45, ge=-1, le=3650)

    # Optional Vision AI OCR fallback
    vision_provider: str = "none"  # none | gemini | openai
    vision_api_key: str = ""
    vision_model: str = ""

    # Optional authentication (recommended when reachable outside home LAN)
    app_password: str = ""
    api_key: str = ""

    # Notification targets (env defaults; editable non-secret targets live in DB settings)
    ntfy_url: str = ""
    ntfy_topic: str = ""
    ntfy_token: str = ""
    webhook_url: str = ""
    webhook_token: str = ""
    send_summary_webhooks: bool = True

    # Scheduler
    sync_interval_minutes: int = Field(default=360, ge=0, le=10080)
    enable_coupon_feed_sync: bool = True
    coupon_feed_urls: str = "https://www.costcoinsider.com/feed/"

    # Optional read-only update check against GitHub Releases (never downloads/executes code)
    check_for_updates: bool = True
    github_repo: str = "rmcf1/costco-adjust"

    # Upload limits
    max_upload_bytes: int = 15 * 1024 * 1024  # 15 MB

    @property
    def db_path(self) -> Path:
        return self.data_dir / "costco_adjust.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def feed_url_list(self) -> list[str]:
        return [u.strip() for u in self.coupon_feed_urls.split(",") if u.strip()]

    def today(self) -> date:
        try:
            tz = ZoneInfo(self.timezone)
        except Exception:
            tz = ZoneInfo("UTC")
        return datetime.now(tz).date()

    def now_iso(self) -> str:
        try:
            tz = ZoneInfo(self.timezone)
        except Exception:
            tz = ZoneInfo("UTC")
        return datetime.now(tz).isoformat(timespec="seconds")


def get_settings() -> Settings:
    return Settings()
