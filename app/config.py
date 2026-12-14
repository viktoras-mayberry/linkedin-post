"""Settings, read once from environment variables (and a local .env file)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

MIN_ADMIN_KEY_LENGTH = 16
VISIBILITIES = ("PUBLIC", "CONNECTIONS")
MEDIA_KINDS = ("image", "video")


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    linkedin_client_id: str
    linkedin_client_secret: str
    public_base_url: str
    admin_key: str
    timezone: ZoneInfo
    post_times: tuple[time, ...]
    posting_enabled: bool
    post_visibility: str
    linkedin_api_version: str
    aws_region: str
    bedrock_model_id: str
    pexels_api_key: str
    media_kinds: tuple[str, ...]
    paper_every_days: int
    data_dir: Path
    profile_path: Path

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_base_url}/auth/callback"

    @property
    def media_enabled(self) -> bool:
        return bool(self.pexels_api_key and self.media_kinds)


def parse_media_kinds(raw: str) -> tuple[str, ...]:
    """Turn "image,video" into the kinds of media to rotate through; "" means none."""
    kinds = tuple(dict.fromkeys(part.strip().lower() for part in raw.split(",") if part.strip()))
    unknown = [kind for kind in kinds if kind not in MEDIA_KINDS]
    if unknown:
        raise ConfigError(f"MEDIA_KINDS entry {unknown[0]!r} is not one of: " + ", ".join(MEDIA_KINDS))
    return kinds


def parse_post_times(raw: str) -> tuple[time, ...]:
    """Turn "07:00,14:00" into sorted times of day."""
    times = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hour, minute = part.split(":")
            times.add(time(int(hour), int(minute)))
        except ValueError:
            raise ConfigError(f"POST_TIMES entry {part!r} is not a 24-hour HH:MM time") from None
    if not times:
        raise ConfigError("POST_TIMES must list at least one HH:MM time")
    return tuple(sorted(times))


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    if env is None:
        load_dotenv()
        env = os.environ

    # AWS_BEARER_TOKEN_BEDROCK is read by the Anthropic SDK itself; it is listed
    # here so a missing key stops the service at startup, not at the first post.
    required = (
        "LINKEDIN_CLIENT_ID",
        "LINKEDIN_CLIENT_SECRET",
        "PUBLIC_BASE_URL",
        "ADMIN_KEY",
        "TIMEZONE",
        "AWS_REGION",
        "AWS_BEARER_TOKEN_BEDROCK",
    )
    missing = [name for name in required if not env.get(name, "").strip()]
    if missing:
        raise ConfigError("Missing environment variables: " + ", ".join(missing))

    admin_key = env["ADMIN_KEY"].strip()
    if len(admin_key) < MIN_ADMIN_KEY_LENGTH:
        raise ConfigError(f"ADMIN_KEY must be at least {MIN_ADMIN_KEY_LENGTH} characters")

    try:
        timezone = ZoneInfo(env["TIMEZONE"].strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(
            f"TIMEZONE {env['TIMEZONE']!r} is not an IANA timezone name such as Africa/Lagos"
        ) from None

    try:
        paper_every_days = int(env.get("PAPER_EVERY_DAYS", "1"))
    except ValueError:
        paper_every_days = -1
    if paper_every_days < 0:
        raise ConfigError("PAPER_EVERY_DAYS must be a whole number of days, or 0 for no paper posts")

    visibility = env.get("POST_VISIBILITY", "PUBLIC").strip().upper()
    if visibility not in VISIBILITIES:
        raise ConfigError("POST_VISIBILITY must be one of: " + ", ".join(VISIBILITIES))

    return Settings(
        linkedin_client_id=env["LINKEDIN_CLIENT_ID"].strip(),
        linkedin_client_secret=env["LINKEDIN_CLIENT_SECRET"].strip(),
        public_base_url=env["PUBLIC_BASE_URL"].strip().rstrip("/"),
        admin_key=admin_key,
        timezone=timezone,
        post_times=parse_post_times(env.get("POST_TIMES", "07:00,14:00")),
        posting_enabled=env.get("POSTING_ENABLED", "true").strip().lower() != "false",
        post_visibility=visibility,
        linkedin_api_version=env.get("LINKEDIN_API_VERSION", "202611").strip(),
        aws_region=env["AWS_REGION"].strip(),
        bedrock_model_id=env.get("BEDROCK_MODEL_ID", "anthropic.claude-opus-5-5").strip(),
        pexels_api_key=env.get("PEXELS_API_KEY", "").strip(),
        media_kinds=parse_media_kinds(env.get("MEDIA_KINDS", "image,video")),
        paper_every_days=paper_every_days,
        data_dir=Path(env.get("DATA_DIR", "data")),
        profile_path=Path(env.get("PROFILE_PATH", "profile.md")),
    )
