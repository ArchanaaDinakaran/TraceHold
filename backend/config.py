"""Settings from environment variables (12-factor). Safe defaults: production unless told otherwise."""
from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConfigError(RuntimeError):
    pass


class Settings:
    def __init__(self):
        self.data_dir = Path(os.environ.get("TRACEHOLD_DATA_DIR", ROOT / "data" / "server"))
        self.database_url = os.environ.get("DATABASE_URL", f"sqlite:///{self.data_dir / 'tracehold.db'}")
        self.storage_dir = Path(os.environ.get("TRACEHOLD_STORAGE_DIR", self.data_dir / "files"))
        # Demo mode creates accounts with a PUBLIC password. It must be switched on explicitly.
        self.demo_mode = os.environ.get("TRACEHOLD_DEMO_MODE", "0") == "1"
        key = os.environ.get("TRACEHOLD_SECRET_KEY")
        if not key and not self.demo_mode:
            raise ConfigError("TRACEHOLD_SECRET_KEY is not set. Set it to a long random value "
                              "(python -c \"import secrets; print(secrets.token_urlsafe(48))\"), "
                              "or set TRACEHOLD_DEMO_MODE=1 for a local demo.")
        if key and len(key) < 32:
            raise ConfigError("TRACEHOLD_SECRET_KEY must be at least 32 characters.")
        # Demo only: a random key means every restart signs everyone out, and several workers disagree.
        self.secret_key = key or secrets.token_urlsafe(48)
        self.token_minutes = int(os.environ.get("TRACEHOLD_TOKEN_MINUTES", "480"))
        self.admin_user = os.environ.get("TRACEHOLD_ADMIN_USER")
        self.admin_password = os.environ.get("TRACEHOLD_ADMIN_PASSWORD")
        self.max_upload_mb = int(os.environ.get("TRACEHOLD_MAX_UPLOAD_MB", "50"))
        # An .xlsx is a zip: refuse files that expand to more than this (zip bombs).
        self.max_unzipped_mb = int(os.environ.get("TRACEHOLD_MAX_UNZIPPED_MB", "300"))
        self.login_max_failures = int(os.environ.get("TRACEHOLD_LOGIN_MAX_FAILURES", "5"))
        self.login_lock_minutes = int(os.environ.get("TRACEHOLD_LOGIN_LOCK_MINUTES", "15"))
        # Roles that must sign in with a second factor (authenticator app). Recommended in production:
        # supervisor,admin (accounts that see a whole station or manage users). Empty = optional for all.
        self.require_2fa_roles = {r.strip() for r in os.environ.get("TRACEHOLD_REQUIRE_2FA", "").split(",") if r.strip()}
        self.cors_origins = [o for o in os.environ.get("TRACEHOLD_CORS_ORIGINS",
                                                       "http://localhost:5173,http://127.0.0.1:5173").split(",") if o]
        self.demo_data_dir = ROOT / "data"


@lru_cache
def get_settings() -> Settings:
    return Settings()
