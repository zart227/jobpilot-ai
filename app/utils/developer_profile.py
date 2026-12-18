"""Resolve the developer profile for a platform with per-platform overrides."""

from __future__ import annotations

from typing import Any


def resolve_developer_profile(settings: Any, platform: str | None) -> dict[str, Any]:
    base = {
        "name": settings.developer_name,
        "skills": settings.developer_skills,
        "hourly_rate": settings.developer_hourly_rate,
        "bio": settings.developer_bio,
        "excluded_skills": getattr(settings, "developer_excluded_skills", ""),
    }
    if platform != "upwork":
        return base

    def text_setting(name: str, fallback: str) -> str:
        value = getattr(settings, name, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
        return fallback

    upwork_rate = getattr(settings, "upwork_developer_hourly_rate", None)
    return {
        "name": text_setting("upwork_developer_name", base["name"]),
        "skills": text_setting("upwork_developer_skills", base["skills"]),
        "hourly_rate": upwork_rate if upwork_rate is not None else base["hourly_rate"],
        "bio": text_setting("upwork_developer_bio", base["bio"]),
        "excluded_skills": base["excluded_skills"],
    }
