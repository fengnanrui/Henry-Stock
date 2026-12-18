import json
from bisect import bisect_left
from datetime import UTC, datetime
from pathlib import Path


class Session(datetime):
    def tz_convert(self, tz):
        return self.astimezone(tz)


class Sessions:
    def __init__(self, m):
        self.times = json.loads(Path("sessions.json").read_text())[m]
        self.days = list(self.times)
        self.last_session = Session.fromisoformat(self.days[-1])

    def is_session(self, d):
        return str(d)[:10] in self.times

    def date_to_session(self, d, direction="next"):
        index = bisect_left(self.days, str(d)[:10])
        if index == len(self.days):
            raise ValueError("超出交易日历")
        return Session.fromisoformat(self.days[index])

    def shift(self, d, n):
        i = self.days.index(str(d)[:10]) + n
        if not 0 <= i < len(self.days):
            raise ValueError("超出交易日历")
        return Session.fromisoformat(self.days[i])

    def next_session(self, d):
        return self.shift(d, 1)

    def previous_session(self, d):
        return self.shift(d, -1)

    def session_close(self, d):
        return Session.fromtimestamp(self.times[str(d)[:10]][-1], UTC)

    def is_open_on_minute(self, t):
        a, _, _, b = self.times.get(str(t.date()), (0, 0, 0, 0))
        return a <= t.timestamp() < b

    def is_break_minute(self, t):
        _, a, b, _ = self.times.get(str(t.date()), (0, 0, 0, 0))
        return a <= t.timestamp() < b
