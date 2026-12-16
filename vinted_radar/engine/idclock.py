"""Оценка возраста объявления по его id.

Vinted больше не отдаёт дату публикации в выдаче, но id растут по мере
загрузки. Запоминаем пары (время, максимальный id) и считаем скорость
роста id → возраст ≈ (свежий_макс_id − id) / скорость.
"""
from __future__ import annotations

import json

from ..util import now

DEFAULT_RATE = 170.0  # id/с — грубая оценка по наблюдениям декабря 2026


class IdClock:
    def __init__(self, samples: list | None = None):
        self.samples: list[tuple[float, int]] = [tuple(s) for s in (samples or [])]

    def observe(self, max_id: int, ts: float | None = None) -> None:
        ts = ts or now()
        if self.samples and max_id <= self.samples[-1][1]:
            return
        if self.samples and ts - self.samples[-1][0] < 120:
            self.samples[-1] = (self.samples[-1][0], max_id)
            return
        self.samples.append((ts, max_id))
        cutoff = ts - 48 * 3600
        self.samples = [s for s in self.samples if s[0] >= cutoff][-200:]

    @property
    def rate(self) -> float:
        if len(self.samples) >= 2:
            (t1, i1), (t2, i2) = self.samples[0], self.samples[-1]
            if t2 - t1 >= 600 and i2 > i1:
                return (i2 - i1) / (t2 - t1)
        return DEFAULT_RATE

    def recent_rate(self, window: float = 3600.0) -> float:
        """Темп id за последний час: днём объявления выкладывают в разы чаще, чем ночью,
        и средний за двое суток темп завысил бы ночные оценки и занизил дневные."""
        if len(self.samples) >= 2:
            t2, i2 = self.samples[-1]
            for t1, i1 in self.samples:
                if t1 >= t2 - window:
                    if t2 - t1 >= 600 and i2 > i1:
                        return (i2 - i1) / (t2 - t1)
                    break
        return self.rate

    def age_seconds(self, item_id: int, ts: float | None = None) -> float | None:
        if not self.samples:
            return None
        ts = ts or now()
        t_last, id_last = self.samples[-1]
        return max(0.0, (id_last - item_id) / self.rate + (ts - t_last))

    def dump(self) -> str:
        return json.dumps(self.samples)

    @classmethod
    def load(cls, s: str | None) -> "IdClock":
        try:
            return cls(json.loads(s) if s else [])
        except ValueError:
            return cls()
