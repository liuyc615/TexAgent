from datetime import datetime
from zoneinfo import ZoneInfo

TIME_ZONE = "Asia/Shanghai"
SHANGHAI = ZoneInfo(TIME_ZONE)


def shanghai_time(value: datetime) -> datetime:
    """Interpret timestamps without an offset as Shanghai wall time."""
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI)
    return value.astimezone(SHANGHAI)


def parse_time(value: str) -> datetime:
    return shanghai_time(datetime.fromisoformat(value))
