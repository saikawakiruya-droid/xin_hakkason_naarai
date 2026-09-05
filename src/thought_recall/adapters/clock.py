"""システム時刻を供給するアダプタ。"""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo


class SystemClock:
    """OS のシステム時刻を UTC で返す `Clock` 実装。"""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def to_local(self, moment: datetime, timezone: tzinfo) -> datetime:
        if moment.tzinfo is None:
            raise ValueError("naive な datetime は変換できない。UTC 付きで渡すこと")
        return moment.astimezone(timezone)
