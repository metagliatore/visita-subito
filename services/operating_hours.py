"""Daily time window for automatic activities."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class OperatingHours:
    start: time
    end: time
    timezone: ZoneInfo

    @classmethod
    def from_env(cls) -> OperatingHours | None:
        start = os.environ.get("BOT_ACTIVE_START", "").strip()
        end = os.environ.get("BOT_ACTIVE_END", "").strip()
        if not start and not end:
            return None
        if not start or not end:
            raise ValueError("BOT_ACTIVE_START e BOT_ACTIVE_END devono essere entrambi impostati")

        def parse(value: str, name: str) -> time:
            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValueError(f"{name} deve essere nel formato HH:MM (00:00–23:59)")
            return time.fromisoformat(value)

        start_time = parse(start, "BOT_ACTIVE_START")
        end_time = parse(end, "BOT_ACTIVE_END")
        if start_time == end_time:
            raise ValueError("BOT_ACTIVE_START e BOT_ACTIVE_END devono essere diversi")
        timezone = os.environ.get("BOT_TIMEZONE", "").strip() or "Europe/Rome"
        try:
            zone = ZoneInfo(timezone)
        # OSError: a region such as "Europe" resolves to a directory
        except (OSError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"BOT_TIMEZONE non valido: {timezone!r}") from exc
        return cls(start_time, end_time, zone)

    def is_active(self, now: datetime | None = None) -> bool:
        if now is None:
            now = datetime.now(self.timezone)
        current = now.astimezone(self.timezone).time()
        if self.start < self.end:
            return self.start <= current < self.end
        return current >= self.start or current < self.end
