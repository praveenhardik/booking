"""Application configuration for the Travel Booking & Comparison Hub."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DB_PATH = DATA_DIR / "travel_hub.db"
CONFIG_FILE_PATH = BASE_DIR / "config.json"


@dataclass
class ExternalAPIConfig:
    """Optional authorized partner API credentials.

    By default ``enabled`` is False and the app uses the local SQLite dataset.
    To connect an authorized partner API (e.g. RapidAPI / Amadeus / Travelpayouts),
    set ``enabled = True`` and supply your API keys via ``config.json`` or
    environment variables.
    """

    enabled: bool = False
    flight_api_url: str = ""
    flight_api_key: str = ""
    train_api_url: str = ""
    train_api_key: str = ""
    bus_api_url: str = ""
    bus_api_key: str = ""
    redbus_api_url: str = ""
    redbus_api_key: str = ""
    zingbus_api_url: str = ""
    zingbus_api_key: str = ""
    abhibus_api_url: str = ""
    abhibus_api_key: str = ""


@dataclass
class SMTPConfig:
    """Optional SMTP settings for sending Password Reset OTP emails."""

    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    from_email: str = ""
    use_tls: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.host and self.user and self.password)


@dataclass
class AppConfig:
    """Top-level server and storage settings."""

    host: str = "127.0.0.1"
    port: int = 8080
    db_path: Path = DEFAULT_DB_PATH
    external_api: ExternalAPIConfig = field(default_factory=ExternalAPIConfig)
    smtp: SMTPConfig = field(default_factory=SMTPConfig)


def load_config() -> AppConfig:
    """Load configuration from defaults, optional config.json, and env vars."""
    cfg = AppConfig()

    if CONFIG_FILE_PATH.exists():
        try:
            raw = json.loads(CONFIG_FILE_PATH.read_text(encoding="utf-8"))
            cfg.host = str(raw.get("host", cfg.host))
            cfg.port = int(raw.get("port", cfg.port))
            if raw.get("db_path"):
                cfg.db_path = Path(raw["db_path"])
            ext = raw.get("external_api", {})
            if isinstance(ext, dict):
                cfg.external_api = ExternalAPIConfig(
                    enabled=bool(ext.get("enabled", False)),
                    flight_api_url=str(ext.get("flight_api_url", "")),
                    flight_api_key=str(ext.get("flight_api_key", "")),
                    train_api_url=str(ext.get("train_api_url", "")),
                    train_api_key=str(ext.get("train_api_key", "")),
                    bus_api_url=str(ext.get("bus_api_url", "")),
                    bus_api_key=str(ext.get("bus_api_key", "")),
                    redbus_api_url=str(ext.get("redbus_api_url", "")),
                    redbus_api_key=str(ext.get("redbus_api_key", "")),
                    zingbus_api_url=str(ext.get("zingbus_api_url", "")),
                    zingbus_api_key=str(ext.get("zingbus_api_key", "")),
                    abhibus_api_url=str(ext.get("abhibus_api_url", "")),
                    abhibus_api_key=str(ext.get("abhibus_api_key", "")),
                )
            smtp_raw = raw.get("smtp", {})
            if isinstance(smtp_raw, dict):
                cfg.smtp = SMTPConfig(
                    host=str(smtp_raw.get("host", "")),
                    port=int(smtp_raw.get("port", 587)),
                    user=str(smtp_raw.get("user", "")),
                    password=str(smtp_raw.get("password", "")),
                    from_email=str(smtp_raw.get("from_email", "")),
                    use_tls=bool(smtp_raw.get("use_tls", True)),
                )
        except (OSError, ValueError, TypeError):
            pass

    if os.environ.get("TRAVEL_HUB_HOST"):
        cfg.host = os.environ["TRAVEL_HUB_HOST"]
    if os.environ.get("TRAVEL_HUB_PORT"):
        try:
            cfg.port = int(os.environ["TRAVEL_HUB_PORT"])
        except ValueError:
            pass
    if os.environ.get("TRAVEL_HUB_DB"):
        cfg.db_path = Path(os.environ["TRAVEL_HUB_DB"])
    if os.environ.get("TRAVEL_HUB_API_ENABLED"):
        cfg.external_api.enabled = os.environ["TRAVEL_HUB_API_ENABLED"].lower() in {"1", "true", "yes"}
    if os.environ.get("FLIGHT_API_KEY"):
        cfg.external_api.flight_api_key = os.environ["FLIGHT_API_KEY"]
    if os.environ.get("TRAIN_API_KEY"):
        cfg.external_api.train_api_key = os.environ["TRAIN_API_KEY"]
    if os.environ.get("BUS_API_KEY"):
        cfg.external_api.bus_api_key = os.environ["BUS_API_KEY"]
    if os.environ.get("REDBUS_API_URL"):
        cfg.external_api.redbus_api_url = os.environ["REDBUS_API_URL"]
    if os.environ.get("REDBUS_API_KEY"):
        cfg.external_api.redbus_api_key = os.environ["REDBUS_API_KEY"]
    if os.environ.get("ZINGBUS_API_URL"):
        cfg.external_api.zingbus_api_url = os.environ["ZINGBUS_API_URL"]
    if os.environ.get("ZINGBUS_API_KEY"):
        cfg.external_api.zingbus_api_key = os.environ["ZINGBUS_API_KEY"]
    if os.environ.get("ABHIBUS_API_URL"):
        cfg.external_api.abhibus_api_url = os.environ["ABHIBUS_API_URL"]
    if os.environ.get("ABHIBUS_API_KEY"):
        cfg.external_api.abhibus_api_key = os.environ["ABHIBUS_API_KEY"]
    if os.environ.get("SMTP_HOST"):
        cfg.smtp.host = os.environ["SMTP_HOST"]
    if os.environ.get("SMTP_PORT"):
        try:
            cfg.smtp.port = int(os.environ["SMTP_PORT"])
        except ValueError:
            pass
    if os.environ.get("SMTP_USER"):
        cfg.smtp.user = os.environ["SMTP_USER"]
    if os.environ.get("SMTP_PASSWORD"):
        cfg.smtp.password = os.environ["SMTP_PASSWORD"]
    if os.environ.get("SMTP_FROM"):
        cfg.smtp.from_email = os.environ["SMTP_FROM"]
    if os.environ.get("SMTP_USE_TLS"):
        cfg.smtp.use_tls = os.environ["SMTP_USE_TLS"].lower() in {"1", "true", "yes"}

    return cfg
