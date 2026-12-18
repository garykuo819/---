"""Runtime settings. All secrets come from environment variables only."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", "./data")))
    secret_key: str = field(default_factory=lambda: os.environ.get("SECRET_KEY", ""))
    admin_username: str = field(default_factory=lambda: os.environ.get("ADMIN_USERNAME", "admin"))
    admin_password: str = field(default_factory=lambda: os.environ.get("ADMIN_PASSWORD", ""))
    max_concurrent_tasks: int = field(default_factory=lambda: _int("MAX_CONCURRENT_TASKS", 2))
    max_task_size: int = field(default_factory=lambda: min(_int("MAX_TASK_SIZE", 100), 100))
    # Upper bound of candidates examined per task (protects public sources).
    max_candidates_per_task: int = field(default_factory=lambda: _int("MAX_CANDIDATES_PER_TASK", 600))
    user_agent: str = field(default_factory=lambda: os.environ.get(
        "HTTP_USER_AGENT", "GaryCRM-TeamSearch/1.0 (internal research; low-rate)"))
    gcis_api_key: str = field(default_factory=lambda: os.environ.get("GCIS_API_KEY", ""))
    crm_spreadsheet_id: str = field(default_factory=lambda: os.environ.get("CRM_SPREADSHEET_ID", ""))
    crm_sheet_name: str = field(default_factory=lambda: os.environ.get("CRM_SHEET_NAME", "建檔用"))
    crm_write_enabled: bool = field(default_factory=lambda: _bool("CRM_WRITE_ENABLED", False))
    google_sa_file: str = field(default_factory=lambda: os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", ""))
    search_provider: str = field(default_factory=lambda: os.environ.get("SEARCH_PROVIDER", "none"))
    search_api_key: str = field(default_factory=lambda: os.environ.get("SEARCH_API_KEY", ""))
    search_monthly_cap: int = field(default_factory=lambda: _int("SEARCH_MONTHLY_CAP", 900))
    google_cse_key: str = field(default_factory=lambda: os.environ.get("GOOGLE_CSE_KEY", ""))
    google_cse_cx: str = field(default_factory=lambda: os.environ.get("GOOGLE_CSE_CX", ""))
    # 內部建檔備用值（非客戶真實資料），以逗號分隔，只放環境變數不寫入原始碼
    placeholder_emails: str = field(default_factory=lambda: os.environ.get("PLACEHOLDER_EMAILS", ""))
    placeholder_phones: str = field(default_factory=lambda: os.environ.get("PLACEHOLDER_PHONES", ""))
    offline: bool = field(default_factory=lambda: _bool("OFFLINE_MODE", False))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "team_search.db"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(s: Settings) -> None:
    global _settings
    _settings = s
