"""Settings from environment variables (12-factor). Safe defaults for local development."""
from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Settings:
    def __init__(self):
        self.data_dir = Path(os.environ.get("TRACEHOLD_DATA_DIR", ROOT / "data" / "server"))
        self.database_url = os.environ.get("DATABASE_URL", f"sqlite:///{self.data_dir / 'tracehold.db'}")
        self.storage_dir = Path(os.environ.get("TRACEHOLD_STORAGE_DIR", self.data_dir / "files"))
        # A fixed secret must be set in production; a random one means tokens die on restart.
        self.secret_key = os.environ.get("TRACEHOLD_SECRET_KEY") or secrets.token_urlsafe(48)
        self.token_minutes = int(os.environ.get("TRACEHOLD_TOKEN_MINUTES", "480"))
        self.demo_mode = os.environ.get("TRACEHOLD_DEMO_MODE", "1") == "1"
        self.admin_user = os.environ.get("TRACEHOLD_ADMIN_USER")
        self.admin_password = os.environ.get("TRACEHOLD_ADMIN_PASSWORD")
        self.max_upload_mb = int(os.environ.get("TRACEHOLD_MAX_UPLOAD_MB", "50"))
        self.cors_origins = [o for o in os.environ.get("TRACEHOLD_CORS_ORIGINS",
                                                       "http://localhost:5173,http://127.0.0.1:5173").split(",") if o]
        self.demo_data_dir = ROOT / "data"


@lru_cache
def get_settings() -> Settings:
    return Settings()
