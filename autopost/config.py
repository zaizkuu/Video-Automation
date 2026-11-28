"""Settings stored on the user's own computer (~/.autopost/config.json)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

PLATFORMS = ["tiktok", "facebook", "instagram", "youtube"]

PLATFORM_NAMES = {
    "tiktok": "TikTok",
    "facebook": "Facebook",
    "instagram": "Instagram",
    "youtube": "YouTube",
}


def app_dir() -> Path:
    return Path(os.environ.get("AUTOPOST_HOME", Path.home() / ".autopost"))


DEFAULTS: dict[str, Any] = {
    "groq_api_key": "",
    "transcribe_model": "whisper-large-v3-turbo",
    "caption_model": "openai/gpt-oss-120b",
    "queue_dir": str(Path.home() / "AutoPost" / "to-post"),
    "platforms": list(PLATFORMS),
    "rules": {
        "keywords": 10,          # keyword phrases woven into each caption
        "hashtags": False,       # add hashtags?
        "hashtag_count": 5,
        "language": "English",
        "max_caption_chars": 600,
        "affiliate_label": "Shop here (affiliate link)",
    },
    "reels": {
        "auto": True,            # turn landscape videos into vertical 9:16 reels during 'run'
        "mode": "blur",          # blur | crop | smart | fit
        "position": "center",    # crop/blur position: left | center | right | 0..1
        "zoom": 1.0,             # blur mode: >1 zooms the middle video in (trims its sides)
        "size": "1080x1920",
        "include_square": False,  # also convert square videos
        "crf": 20,               # quality: lower = better and bigger (18-28)
        "preset": "fast",        # x264 speed: ultrafast ... slow
        "bar_color": "black",    # fit mode
    },
    "edit": {
        "auto": True,             # auto-edit during 'run'
        "subtitles": True,        # burn in word-timed subtitles (needs a Groq key)
        "words_per_caption": 3,
        "max_chars": 18,
        "uppercase": True,
        "font": "Arial",
        "font_size": 0.045,       # fraction of the video height
        "text_color": "#FFFFFF",
        "highlight": True,        # colour the word being spoken
        "highlight_color": "#FFE135",
        "outline_color": "#000000",
        "position": "lower",      # lower | middle | top
        "cut_silences": True,
        "silence_db": -35,        # quieter than this counts as silence
        "min_silence": 0.6,       # only cut pauses at least this long (seconds)
        "silence_padding": 0.15,  # keep this much of each pause so speech isn't clipped
        "hook": False,            # big title at the start
        "hook_from_title": True,  # use the AI-written hook (or title) when a video has no hook text
        "hook_seconds": 3.0,
        "hook_text_color": "#000000",
        "hook_box_color": "#FFFFFF",
        "normalize_audio": True,
        "loudness": -14.0,        # LUFS target used by TikTok/Reels/Shorts
        "music_file": "",         # your own background track
        "music_volume": 0.15,
        "duck_music": True,       # music gets quieter while someone talks
        "watermark_file": "",     # PNG logo (transparent background works best)
        "watermark_position": "top-right",
        "watermark_size": 0.16,
        "watermark_opacity": 0.85,
        "crf": 20,
        "preset": "fast",
    },
    "schedule": {
        "days": "everyday",      # everyday | weekdays | mwf | weekends | custom
        "custom_days": [],       # 0=Mon ... 6=Sun, used when days == custom
        "start_date": "",        # YYYY-MM-DD, blank = today
        "window_start": "09:00",
        "window_end": "21:00",
        "per_day": 10,           # target posts per day in auto-space mode (max 100)
        "one_day_threshold": 10,  # fewer videos than this -> all on one day
        "timezone": "",          # blank = this computer's time zone
        "min_gap_minutes": 30,
        "lead_minutes": 20,      # first post at least this far in the future
        "jitter_minutes": 0,     # random +/- offset so times look less robotic
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or app_dir() / "config.json"
        data: dict[str, Any] = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
        self.data = _merge(DEFAULTS, data)

    # --- convenience -------------------------------------------------
    @property
    def groq_api_key(self) -> str:
        return os.environ.get("GROQ_API_KEY") or self.data.get("groq_api_key", "")

    @property
    def queue_dir(self) -> Path:
        return Path(self.data["queue_dir"]).expanduser()

    @property
    def rules(self) -> dict:
        return self.data["rules"]

    @property
    def edit(self) -> dict:
        return self.data["edit"]

    @property
    def reels(self) -> dict:
        return self.data["reels"]

    @property
    def schedule(self) -> dict:
        return self.data["schedule"]

    @property
    def platforms(self) -> list[str]:
        return [p for p in self.data.get("platforms", PLATFORMS) if p in PLATFORMS]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)  # the API key lives here
        except OSError:
            pass

    def update(self, changes: dict) -> None:
        self.data = _merge(self.data, changes)

    def set_dotted(self, key: str, raw: str) -> None:
        """Set e.g. 'rules.keywords' from a CLI string, keeping the existing type."""
        parts = key.split(".")
        node = self.data
        for part in parts[:-1]:
            if part not in node or not isinstance(node[part], dict):
                raise KeyError(f"Unknown setting: {key}")
            node = node[part]
        leaf = parts[-1]
        if leaf not in node:
            raise KeyError(f"Unknown setting: {key}")
        node[leaf] = coerce(raw, node[leaf])

    def public(self) -> dict:
        """Config safe to show in the UI (API key masked)."""
        out = copy.deepcopy(self.data)
        key = self.groq_api_key
        out["groq_api_key"] = ""
        out["groq_api_key_set"] = bool(key)
        out["groq_api_key_hint"] = f"…{key[-4:]}" if len(key) > 8 else ""
        return out


def coerce(raw: Any, current: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    if isinstance(current, bool):
        return raw.strip().lower() in {"1", "true", "yes", "on", "y"}
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        items = [x.strip() for x in raw.split(",") if x.strip()]
        if current and isinstance(current[0], int) or key_is_int_list(items):
            return [int(x) for x in items]
        return items
    return raw


def key_is_int_list(items: list[str]) -> bool:
    return bool(items) and all(x.lstrip("-").isdigit() for x in items)
