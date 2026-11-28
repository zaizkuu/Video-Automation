"""Posting-time planner.

Rules:
* Day presets: every day, weekdays, Mon/Wed/Fri, weekends, or custom days.
* Fewer than `one_day_threshold` (10) videos -> they all go on one day.
* Otherwise "auto-space": spread evenly over as many allowed days as needed,
  `per_day` posts per day (hard cap 100/day).
* Videos with a manually chosen time keep it (manual cap: 20/day, see checker).
* Times are inside the daily window, at least `min_gap_minutes` apart,
  on a 5-minute grid, and never sooner than `lead_minutes` from now.
"""

from __future__ import annotations

import math
import os
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

AUTO_MAX_PER_DAY = 100
MANUAL_MAX_PER_DAY = 20
GRID_MINUTES = 5

DAY_PRESETS = {
    "everyday": [0, 1, 2, 3, 4, 5, 6],
    "weekdays": [0, 1, 2, 3, 4],
    "mwf": [0, 2, 4],
    "weekends": [5, 6],
}
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def local_zone() -> tzinfo:
    """This computer's time zone, as a DST-aware zone when we can find its name."""
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        import tzlocal  # optional, best on Windows

        return tzlocal.get_localzone()
    except Exception:
        pass
    try:
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            return ZoneInfo(target.split("zoneinfo/", 1)[1])
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    return datetime.now().astimezone().tzinfo or timezone.utc


def get_zone(name: str | None) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown time zone '{name}' (use names like Asia/Manila or America/New_York)") from exc
    return local_zone()


def zone_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or str(tz)


def parse_hhmm(value: str) -> time:
    hh, mm = value.strip().split(":")
    return time(int(hh), int(mm))


@dataclass
class ScheduleSettings:
    days: str = "everyday"
    custom_days: list[int] = field(default_factory=list)
    start_date: str = ""
    window_start: str = "09:00"
    window_end: str = "21:00"
    per_day: int = 10
    one_day_threshold: int = 10
    timezone: str = ""
    min_gap_minutes: int = 30
    lead_minutes: int = 20
    jitter_minutes: int = 0
    seed: int | None = None

    @classmethod
    def from_config(cls, data: dict) -> "ScheduleSettings":
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in data.items() if k in known})

    @property
    def weekdays(self) -> list[int]:
        if self.days == "custom":
            days = sorted({int(d) for d in self.custom_days if 0 <= int(d) <= 6})
            if not days:
                raise ValueError("Custom days selected but no days chosen")
            return days
        if self.days not in DAY_PRESETS:
            raise ValueError(f"Unknown day preset '{self.days}' (everyday, weekdays, mwf, weekends, custom)")
        return DAY_PRESETS[self.days]

    @property
    def tz(self) -> tzinfo:
        return get_zone(self.timezone)


def _ceil_grid(dt: datetime) -> datetime:
    dt = dt.replace(second=0, microsecond=0)
    extra = (-dt.minute) % GRID_MINUTES
    return dt + timedelta(minutes=extra)


def _round_grid(dt: datetime) -> datetime:
    base = dt.replace(second=0, microsecond=0)
    minutes = base.minute + dt.second / 60
    rounded = round(minutes / GRID_MINUTES) * GRID_MINUTES
    return base.replace(minute=0) + timedelta(minutes=rounded)


def day_targets(n: int, s: ScheduleSettings) -> int:
    """How many posts we aim to put on each day."""
    per_day = max(1, min(int(s.per_day), AUTO_MAX_PER_DAY))
    threshold = max(1, min(int(s.one_day_threshold), AUTO_MAX_PER_DAY))
    if n < threshold:
        return n  # all on one day
    days = math.ceil(n / per_day)
    return math.ceil(n / days)  # balanced, e.g. 23 @10/day -> 8, 8, 7


def plan_times(n: int, s: ScheduleSettings, now: datetime | None = None,
               busy: list[datetime] | None = None) -> list[datetime]:
    """Return n timezone-aware posting times in the chosen zone, in order."""
    if n <= 0:
        return []
    tz = s.tz
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    earliest = _ceil_grid(now + timedelta(minutes=max(0, int(s.lead_minutes))))
    gap = timedelta(minutes=max(0, int(s.min_gap_minutes)))
    w_start, w_end = parse_hhmm(s.window_start), parse_hhmm(s.window_end)
    if w_end <= w_start:
        raise ValueError("Daily window end must be after its start")
    rng = random.Random(s.seed)
    jitter = max(0, int(s.jitter_minutes))
    target = day_targets(n, s)
    allowed = set(s.weekdays)
    busy_utc = sorted(b.astimezone(timezone.utc) for b in (busy or []))

    day = date.fromisoformat(s.start_date) if s.start_date else now.date()
    if day < now.date():
        day = now.date()
    out: list[datetime] = []
    for _ in range(3660):
        if len(out) >= n:
            break
        if day.weekday() in allowed:
            start = datetime.combine(day, w_start, tz).astimezone(timezone.utc)
            end = datetime.combine(day, w_end, tz).astimezone(timezone.utc)
            start = max(start, earliest.astimezone(timezone.utc))
            if start < end:
                span = end - start
                fit = max(1, int(span / gap)) if gap else AUTO_MAX_PER_DAY
                k = min(target, n - len(out), fit, AUTO_MAX_PER_DAY)
                step = span / k
                prev: datetime | None = None
                for i in range(k):
                    t = start + step * (i + 0.5) if k > 1 else start + span / 2
                    if jitter:
                        t += timedelta(minutes=rng.randint(-jitter, jitter))
                    t = _round_grid(t)
                    if t < start:
                        t = _ceil_grid(start)
                    if prev and t - prev < gap:
                        t = _ceil_grid(prev + gap)
                    # step around manually-timed posts
                    for b in busy_utc:
                        if abs(t - b) < max(gap, timedelta(minutes=GRID_MINUTES)):
                            t = _ceil_grid(b + max(gap, timedelta(minutes=GRID_MINUTES)))
                    out.append(t.astimezone(tz))
                    prev = t
        day += timedelta(days=1)
    if len(out) < n:
        raise ValueError("Could not fit all videos; widen the daily window or allow more days")
    return out


def apply_schedule(videos: list, s: ScheduleSettings, now: datetime | None = None, reset_manual: bool = False) -> int:
    """Fill scheduled_at for every video that does not have a manual time. Returns count planned."""
    if reset_manual:
        for v in videos:
            v.manual_time = False
    auto = [v for v in videos if not v.manual_time]
    busy = [v.when for v in videos if v.manual_time and v.scheduled_at]
    times = plan_times(len(auto), s, now=now, busy=busy)
    for v, t in zip(auto, times):
        v.scheduled_at = t.isoformat(timespec="minutes")
    return len(auto)


def parse_user_time(value: str, tz: tzinfo) -> datetime:
    """'2026-12-01 18:30' or '2026-12-01T18:30' (in tz) or a full ISO time with offset."""
    value = value.strip().replace(" ", "T", 1)
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)
