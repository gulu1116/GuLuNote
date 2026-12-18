from dataclasses import replace
from datetime import date, datetime

import pytest
from app.core.errors import Problem
from app.core.types import uid
from app.modules.captures.calendar import CaptureTime, day_key


def test_library_day_utc_boundary_and_fallback_hour():
    assert day_key(datetime(2026, 1, 1, 16), "Asia/Shanghai") == date(2026, 1, 2)
    for offset in ("-04:00", "-05:00"):
        instant = datetime.fromisoformat("2026-11-01T01:30:00" + offset)
        assert day_key(instant, "America/New_York") == date(2026, 11, 1)


def test_capture_stays_on_original_day_or_needs_review():
    at = datetime.fromisoformat("2026-12-17T23:59:59-08:00")
    capture = CaptureTime(uid(), at, "America/Los_Angeles", date(2026, 12, 17))
    stored = capture.verified("America/Los_Angeles")
    assert stored["captured_at"] == datetime(2026, 12, 18, 7, 59, 59)
    assert stored["day_key"] == date(2026, 12, 17)
    assert day_key(stored["captured_at"], "Asia/Shanghai") != stored["day_key"]
    for candidate, zone in (
        (capture, None),
        (capture, "Asia/Shanghai"),
        (replace(capture, captured_at=at.replace(tzinfo=None)), capture.timezone),
        (replace(capture, day_key=date(2026, 12, 18)), capture.timezone),
    ):
        with pytest.raises(Problem, match="Check"):
            candidate.verified(zone)
