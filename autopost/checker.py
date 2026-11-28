"""Pre-flight checks before anything is handed off for posting."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from .config import PLATFORM_NAMES
from .scheduler import AUTO_MAX_PER_DAY, MANUAL_MAX_PER_DAY

LIMITS = {
    "tiktok_caption": 4000,
    "instagram_caption": 2200,
    "instagram_hashtags": 30,
    "youtube_title": 100,
    "youtube_description": 5000,
}
TIKTOK_MAX_DAYS_AHEAD = 10


@dataclass
class Issue:
    level: str        # error | warning
    video_id: str
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


def _valid_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in {"http", "https"} and bool(p.netloc)


def check(project, platforms: list[str], schedule: dict, now: datetime | None = None,
          rules: dict | None = None) -> list[Issue]:
    from .handoff import compose  # avoid import cycle

    now = now or datetime.now(timezone.utc)
    gap = timedelta(minutes=int(schedule.get("min_gap_minutes", 30)))
    lead = timedelta(minutes=int(schedule.get("lead_minutes", 20)))
    issues: list[Issue] = []
    add = lambda level, v, msg: issues.append(Issue(level, v.id if v else "", msg))  # noqa: E731

    if not project.videos:
        add("error", None, "The queue is empty. Add some videos first.")
        return issues

    timed = []
    for v in project.videos:
        plats = v.platforms or platforms
        if not project.file_path(v.file).exists():
            add("error", v, f"Video file is missing: {v.file}")
        if not plats:
            add("error", v, "No platforms selected")
        if not v.caption.strip():
            add("error", v, "No caption yet (run captions)")
        elif v.caption_source == "offline":
            add("warning", v, "Caption is an offline placeholder; add a Groq key for real SEO captions")
        if v.edit_stale:
            add("warning", v, "Subtitles or hook text changed since the video was edited (redo the edit)")
        if v.orientation == "landscape":
            add("warning", v, "Landscape video: it will show small with bars as a Reel/Short/TikTok "
                              "(make it vertical with `autopost reel`)")
        if not v.thumbnail or not project.file_path(v.thumbnail).exists():
            add("warning", v, "No cover thumbnail")
        if not v.scheduled_at:
            add("error", v, "No posting time (run schedule or set a time)")
        else:
            when = v.when
            if when <= now:
                add("error", v, f"Posting time {when:%Y-%m-%d %H:%M} is in the past")
            elif when - now < lead:
                add("warning", v, f"Posting time is less than {int(lead.total_seconds() // 60)} minutes away")
            if "tiktok" in plats and when - now > timedelta(days=TIKTOK_MAX_DAYS_AHEAD):
                add("warning", v, f"TikTok only lets you schedule up to {TIKTOK_MAX_DAYS_AHEAD} days ahead")
            timed.append((when.astimezone(timezone.utc), v))

        for p in plats:
            text = compose(v, p, rules or {})
            if p == "tiktok" and len(text["caption"]) > LIMITS["tiktok_caption"]:
                add("error", v, f"TikTok caption is over {LIMITS['tiktok_caption']} characters")
            if p == "instagram":
                if len(text["caption"]) > LIMITS["instagram_caption"]:
                    add("error", v, f"Instagram caption is over {LIMITS['instagram_caption']} characters")
                if len(v.hashtags) > LIMITS["instagram_hashtags"]:
                    add("error", v, "Instagram allows at most 30 hashtags")
            if p == "youtube":
                if not v.title.strip():
                    add("warning", v, "No YouTube title (the caption's first line will be used)")
                elif len(v.title) > LIMITS["youtube_title"]:
                    add("error", v, "YouTube title is over 100 characters")
                if len(text["caption"]) > LIMITS["youtube_description"]:
                    add("error", v, "YouTube description is over 5000 characters")

        if v.tiktok_shop_url:
            if not _valid_url(v.tiktok_shop_url):
                add("error", v, "TikTok Shop link is not a valid URL")
            if "tiktok" not in plats:
                add("warning", v, "TikTok Shop link set but TikTok is not selected")
        if v.shopee_url:
            if not _valid_url(v.shopee_url):
                add("error", v, "Shopee link is not a valid URL")
            if "facebook" not in plats:
                add("warning", v, "Shopee link set but Facebook is not selected")

    # time collisions
    counts = Counter(t for t, _ in timed)
    for t, v in timed:
        if counts[t] > 1:
            add("error", v, f"Another video is scheduled at the exact same time ({t.astimezone(v.when.tzinfo):%Y-%m-%d %H:%M})")
    ordered = sorted(timed, key=lambda x: x[0])
    for (t1, v1), (t2, v2) in zip(ordered, ordered[1:]):
        if t1 != t2 and t2 - t1 < gap:
            mins = int((t2 - t1).total_seconds() // 60)
            add("warning", v2, f"Only {mins} min after {v1.id}; posts this close can look spammy")

    # per-day caps
    per_day: dict = defaultdict(list)
    for t, v in timed:
        per_day[v.when.date()].append(v)
    for day, vids in per_day.items():
        manual = [v for v in vids if v.manual_time]
        if len(vids) > AUTO_MAX_PER_DAY:
            add("error", vids[0], f"{len(vids)} posts on {day}; the limit is {AUTO_MAX_PER_DAY} per day")
        if len(manual) > MANUAL_MAX_PER_DAY:
            add("error", manual[0], f"{len(manual)} hand-picked times on {day}; the limit is "
                                    f"{MANUAL_MAX_PER_DAY} per day (use auto-space for more)")
    return issues


def summarize(issues: list[Issue]) -> str:
    errors = sum(1 for i in issues if i.level == "error")
    warnings = len(issues) - errors
    if not issues:
        return "All checks passed."
    return f"{errors} error(s), {warnings} warning(s)."


def platform_label(p: str) -> str:
    return PLATFORM_NAMES.get(p, p)
