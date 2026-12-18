"""库日计算。数据库的无偏移时间均为 UTC，外部捕捉必须标明偏移。"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.errors import Problem, require


def day_key(instant: datetime, timezone: str) -> date:
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(ZoneInfo(timezone)).date()


@dataclass(frozen=True)
class CaptureTime:
    capture_id: str
    captured_at: datetime
    timezone: str
    day_key: date

    def verified(self, trusted_timezone: str | None) -> dict:
        """调用方先核实原库区凭据。没有依据时不能退回同步时的时区。"""
        require(
            self.captured_at.utcoffset() is not None
            and trusted_timezone
            and self.timezone == trusted_timezone,
            "CAPTURE_TIME_UNVERIFIED",
            "Check the original library timezone and capture time",
        )
        try:
            original = day_key(self.captured_at, trusted_timezone)
            utc = self.captured_at.astimezone(UTC).replace(tzinfo=None)
        except (OverflowError, ValueError, ZoneInfoNotFoundError) as exc:
            raise Problem("CAPTURE_TIME_UNVERIFIED", "Check the capture time") from exc
        require(
            original == self.day_key,
            "CAPTURE_TIME_UNVERIFIED",
            "Check the original library day",
        )
        return dict(
            capture_id=self.capture_id,
            captured_at=utc,
            timezone=self.timezone,
            day_key=original,
        )
