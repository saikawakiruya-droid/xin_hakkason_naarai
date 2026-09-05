"""テスト用の時刻源。

実行時刻に依存するテストを書けなくするための土台。深夜に実行すると落ちる
テストは、実装かテストのどちらかが誤っている（steering: testing.md）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo


class FixedClock:
    """明示的に進めたときだけ進む時刻源。"""

    def __init__(self, moment: datetime) -> None:
        if moment.tzinfo is None:
            raise ValueError("固定時刻はタイムゾーン付きで与えること")
        self._moment = moment

    def now(self) -> datetime:
        return self._moment

    def to_local(self, moment: datetime, timezone: tzinfo) -> datetime:
        if moment.tzinfo is None:
            raise ValueError("naive な datetime は変換できない")
        return moment.astimezone(timezone)

    def advance(self, delta: timedelta) -> None:
        self._moment = self._moment + delta

    def set(self, moment: datetime) -> None:
        if moment.tzinfo is None:
            raise ValueError("固定時刻はタイムゾーン付きで与えること")
        self._moment = moment
