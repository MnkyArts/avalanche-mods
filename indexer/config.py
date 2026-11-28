"""Settings, all from the environment (Coolify's environment variables)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


def _str(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name, "").strip()
    return v or default


@dataclass(frozen=True)
class Config:
    state: Path
    checker: Path
    game_data: Path
    github_token: str | None
    signing_key: str | None
    topic: str
    removed_url: str
    blocklist_url: str
    interval: int
    removed_interval: int
    deploy_url: str | None
    deploy_token: str | None
    deploy_min_gap: int
    deploy_downloads_gap: int
    port: int
    min_account_days: int
    max_per_owner: int
    wave_limit: int
    check_timeout: int
    check_budget: int


def load() -> Config:
    return Config(
        state=Path(_str("STATE_DIR", "/state")),
        checker=Path(_str("CHECKER", "/checker/ssx-assets")),
        game_data=Path(_str("GAME_DATA", "/game-data")),
        github_token=_str("GITHUB_TOKEN"),
        signing_key=_str("SIGNING_KEY"),
        topic=_str("TOPIC", "project-avalanche-mod"),
        removed_url=_str("REMOVED_URL", "https://raw.githubusercontent.com/MnkyArts/avalanche-mods/main/removed.toml"),
        blocklist_url=_str("BLOCKLIST_URL", "https://masterlist.liamrbsn.com/v1/blocklist"),
        interval=_int("INTERVAL", 1800),
        removed_interval=_int("REMOVED_INTERVAL", 300),
        deploy_url=_str("COOLIFY_DEPLOY_URL"),
        deploy_token=_str("COOLIFY_TOKEN"),
        deploy_min_gap=_int("DEPLOY_MIN_GAP", 900),
        deploy_downloads_gap=_int("DEPLOY_DOWNLOADS_GAP", 6 * 3600),
        port=_int("PORT", 8080),
        min_account_days=_int("MIN_ACCOUNT_DAYS", 7),
        max_per_owner=_int("MAX_PER_OWNER", 10),
        wave_limit=_int("WAVE_LIMIT", 25),
        # A shader hook's check composes it with its family's every variant: 22 minutes on the server (2026-11-28).
        check_timeout=_int("CHECK_TIMEOUT", 3600),
        # Checking time a run spends before it leaves further new releases to the next one.
        check_budget=_int("CHECK_BUDGET", 900),
    )
