from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from autopost.scheduler import ScheduleSettings, apply_schedule, day_targets, parse_user_time, plan_times
from autopost.project import Video

TZ = "Asia/Manila"
NOW = datetime(2026, 12, 1, 6, 0, tzinfo=ZoneInfo(TZ))  # a Tuesday morning


def settings(**kw):
    base = dict(timezone=TZ, window_start="09:00", window_end="21:00", min_gap_minutes=30, lead_minutes=20)
    base.update(kw)
    return ScheduleSettings(**base)


def test_fewer_than_ten_all_on_one_day():
    times = plan_times(9, settings(per_day=3), now=NOW)
    assert len({t.date() for t in times}) == 1
    assert all(9 <= t.hour < 21 for t in times)


def test_ten_or_more_auto_spaces_balanced():
    times = plan_times(23, settings(per_day=10), now=NOW)
    per_day = Counter(t.date() for t in times)
    assert sorted(per_day.values()) == [7, 8, 8]
    assert day_targets(23, settings(per_day=10)) == 8


def test_per_day_hard_cap_100():
    s = settings(per_day=500, min_gap_minutes=5, window_start="00:00", window_end="23:59")
    times = plan_times(250, s, now=NOW)
    assert max(Counter(t.date() for t in times).values()) <= 100


def test_weekday_presets_and_custom():
    times = plan_times(30, settings(days="mwf", per_day=10), now=NOW)
    assert {t.weekday() for t in times} <= {0, 2, 4}
    times = plan_times(12, settings(days="custom", custom_days=[5], per_day=6), now=NOW)
    assert {t.weekday() for t in times} == {5}


def test_times_ordered_gapped_on_grid_and_in_future():
    times = plan_times(40, settings(per_day=20, jitter_minutes=7, seed=1), now=NOW)
    assert times == sorted(times)
    for a, b in zip(times, times[1:]):
        if a.date() == b.date():
            assert b - a >= timedelta(minutes=30)
    assert all(t.minute % 5 == 0 for t in times)
    assert times[0] >= NOW + timedelta(minutes=20)


def test_late_in_day_rolls_to_tomorrow():
    late = datetime(2026, 12, 1, 20, 50, tzinfo=ZoneInfo(TZ))
    times = plan_times(3, settings(), now=late)
    assert all(t.date() == late.date() + timedelta(days=1) for t in times)


def test_start_date_respected():
    times = plan_times(2, settings(start_date="2026-12-10"), now=NOW)
    assert all(t.date().isoformat() == "2026-12-10" for t in times)


def test_manual_times_kept_and_avoided():
    vids = [Video(id=f"v{i}", file=f"{i}.mp4") for i in range(4)]
    vids[1].scheduled_at, vids[1].manual_time = "2026-12-01T12:00+08:00", True
    apply_schedule(vids, settings(), now=NOW)
    assert vids[1].scheduled_at == "2026-12-01T12:00+08:00"
    manual = vids[1].when
    for v in vids:
        if v is not vids[1]:
            assert abs(v.when - manual) >= timedelta(minutes=30)


def test_bad_inputs():
    with pytest.raises(ValueError):
        plan_times(1, settings(days="custom", custom_days=[]), now=NOW)
    with pytest.raises(ValueError):
        plan_times(1, settings(window_start="21:00", window_end="09:00"), now=NOW)
    with pytest.raises(ValueError):
        settings(timezone="Mars/Base").tz


def test_parse_user_time():
    dt = parse_user_time("2026-12-01 18:30", ZoneInfo(TZ))
    assert dt.isoformat() == "2026-12-01T18:30:00+08:00"
    dt = parse_user_time("2026-12-01T10:30:00+00:00", ZoneInfo(TZ))
    assert dt.hour == 18 and dt.astimezone(timezone.utc).hour == 10
