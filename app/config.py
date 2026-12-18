"""Application configuration backed by environment variables and SQLite overrides."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "instakgram.db"

load_dotenv(BASE_DIR / ".env")


class AppConfig(BaseModel):
    """Runtime settings persisted in SQLite with .env defaults."""

    folder_path: str = ""
    include_subfolders: bool = False
    gemini_api_key: str = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    gemini_model: str = Field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    ig_user_id: str = Field(default_factory=lambda: os.getenv("IG_USER_ID", ""))
    ig_access_token: str = Field(default_factory=lambda: os.getenv("IG_ACCESS_TOKEN", ""))
    meta_graph_version: str = Field(default_factory=lambda: os.getenv("META_GRAPH_VERSION", "v22.0"))
    ig_api_host: str = Field(default_factory=lambda: os.getenv("IG_API_HOST", "graph.facebook.com"))
    max_uploads_per_24h: int = Field(
        default_factory=lambda: int(os.getenv("DEFAULT_MAX_UPLOADS_PER_24H", "9")),
        ge=1,
        le=90,
    )
    safety_ratio: float = 0.85
    delay_minutes: int = Field(
        default_factory=lambda: int(os.getenv("DEFAULT_DELAY_MINUTES", "25")),
        ge=1,
        le=1440,
    )
    hashtag_count: int = Field(
        default_factory=lambda: int(os.getenv("DEFAULT_HASHTAG_COUNT", "8")),
        ge=1,
        le=30,
    )
    niche_hint: str = ""
    caption_tone: str = "engaging, concise, creator-friendly"
    share_to_feed: bool = Field(
        default_factory=lambda: os.getenv("SHARE_REELS_TO_FEED", "true").lower() == "true"
    )
    auto_run: bool = False

    def safe_daily_limit(self, meta_quota_total: int | None) -> int:
        """Compute the safer daily upload cap (<= 85% of Meta's limit and user's max)."""
        if meta_quota_total is None or meta_quota_total <= 0:
            return self.max_uploads_per_24h
        # e.g., if Meta allows 10 -> floor(10 * 0.85) = 8; if 100 -> 85; always >= 1
        meta_safe_cap = max(1, int(meta_quota_total * self.safety_ratio))
        if meta_safe_cap >= meta_quota_total and meta_quota_total > 1:
            meta_safe_cap = meta_quota_total - 1
        return min(self.max_uploads_per_24h, meta_safe_cap)
