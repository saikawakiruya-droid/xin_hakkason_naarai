"""時刻源のテスト。

structure.md: ドメイン層は現在時刻を自ら取得せず、注入された時刻源から得る。
保存は UTC、判断は利用者ローカル時刻。
"""
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from thought_recall.adapters.clock import SystemClock
from thought_recall.domain.ports import Clock


def test_システム時刻はタイムゾーン付きのUTCを返す():
    clock: Clock = SystemClock()

    now = clock.now()

    assert now.tzinfo is not None, "naive な datetime を返してはならない"
    assert now.utcoffset() == UTC.utcoffset(None)


def test_UTCの時刻を利用者ローカル時刻へ変換できる():
    clock: Clock = SystemClock()
    tokyo = ZoneInfo("Asia/Tokyo")

    # 日付境界をまたぐ判断が正しく行えること
    utc_moment = datetime(2026, 9, 5, 15, 30, tzinfo=UTC)
    local = clock.to_local(utc_moment, tokyo)

    assert (local.year, local.month, local.day) == (2026, 9, 6)
    assert (local.hour, local.minute) == (0, 30)
