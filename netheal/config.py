"""Configuration. Every secret comes from environment variables (report 3.11)."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


class Config:
    def __init__(self):
        e = os.environ.get
        # --- mode -----------------------------------------------------------
        self.SIMULATE = _bool("NETHEAL_SIMULATE", False)  # no GNS3 needed
        self.INVENTORY = e("NETHEAL_INVENTORY", str(BASE_DIR / "inventory.yaml"))

        # --- database -------------------------------------------------------
        self.DB_BACKEND = e("NETHEAL_DB", "sqlite").lower()  # sqlite | mysql
        self.SQLITE_PATH = e("NETHEAL_SQLITE_PATH", str(BASE_DIR / "netheal.db"))
        self.MYSQL_HOST = e("MYSQL_HOST", "127.0.0.1")
        self.MYSQL_PORT = _int("MYSQL_PORT", 3306)
        self.MYSQL_USER = e("MYSQL_USER", "netheal")
        self.MYSQL_PASSWORD = e("MYSQL_PASSWORD", "")
        self.MYSQL_DATABASE = e("MYSQL_DATABASE", "netheal")

        # --- device access (Netmiko / SSH) ---------------------------------
        self.NET_USER = e("NET_USER", "")
        self.NET_PASS = e("NET_PASS", "")
        self.NET_SECRET = e("NET_SECRET", "")
        self.SSH_TIMEOUT = _int("NET_SSH_TIMEOUT", 15)

        # --- monitoring / healing ------------------------------------------
        self.INTERVAL = _int("NETHEAL_INTERVAL", 30)          # seconds
        self.WORKERS = _int("NETHEAL_WORKERS", 6)
        self.HIGH_LATENCY_MS = _int("NETHEAL_HIGH_LATENCY_MS", 250)
        self.RECOVERY_WAIT = _int("NETHEAL_RECOVERY_WAIT", 3)  # seconds between attempts
        self.SAVE_AFTER_HEAL = _bool("NETHEAL_SAVE_AFTER_HEAL", False)
        self.RETENTION_DAYS = _int("NETHEAL_RETENTION_DAYS", 14)

        # --- email ----------------------------------------------------------
        self.SMTP_HOST = e("SMTP_HOST", "")
        self.SMTP_PORT = _int("SMTP_PORT", 587)
        self.SMTP_USER = e("SMTP_USER", "")
        self.SMTP_PASSWORD = e("SMTP_PASSWORD", "")
        self.SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)
        self.MAIL_FROM = e("MAIL_FROM", self.SMTP_USER or "netheal@localhost")
        self.MAIL_TO = e("ADMIN_EMAIL", "")

        # --- web ------------------------------------------------------------
        self.HOST = e("NETHEAL_HOST", "127.0.0.1")
        self.PORT = _int("NETHEAL_PORT", 5000)
        self.SECRET_KEY = e("NETHEAL_SECRET_KEY") or secrets.token_hex(32)
        self.SECRET_KEY_IS_RANDOM = not e("NETHEAL_SECRET_KEY")
        self.COOKIE_SECURE = _bool("NETHEAL_COOKIE_SECURE", False)  # True behind HTTPS
        self.SESSION_HOURS = _int("NETHEAL_SESSION_HOURS", 8)
