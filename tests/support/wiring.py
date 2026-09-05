"""テスト用の結線ヘルパ。

同じ組み立てを各テストが書き写すと、依存が増えたときに全箇所を直すことになり、
結線の変更そのものが億劫になる。結線の形は1か所に置く。
"""

from __future__ import annotations

from datetime import time, timedelta
from zoneinfo import ZoneInfo

from thought_recall.adapters.persistence.repositories import (
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.timing.default_policy import DefaultTimingPolicy
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.preferences import UserPreferences

TOKYO = ZoneInfo("Asia/Tokyo")
DEFAULT_LOCAL_TIME = time(20, 0)

# しきい値はテストが明示的に与えるのが原則だが、検証の対象でない場面まで
# 毎回書くと本題が埋もれる。ここは「検証しない既定」の置き場である
DEFAULT_PREFERENCES = {
    "quiet_hours": None,
    "daily_limit": 5,
    "max_detected_items": 2,
    "auto_include_enabled": True,
    "common_opt_in": False,
    "no_response_timeout": timedelta(hours=3),
}


def seed_preferences(database, user_id: str = "u1", **overrides) -> UserPreferences:
    """利用者設定を1件置く。時刻決定は設定を要求するため、その前提を作る。"""
    preferences = UserPreferences(
        user_id=user_id, **{**DEFAULT_PREFERENCES, **overrides}
    )
    SqlUserPreferencesStore(database).save(preferences)
    return preferences


def timing_registry(
    database,
    clock=None,
    *,
    timezone=TOKYO,
    local_time=DEFAULT_LOCAL_TIME,
    seed: bool = True,
) -> TimingPolicyRegistry:
    """既定ポリシーだけを持つレジストリ。

    `seed` は利用者設定を併せて置くかどうか。時刻決定は設定が要るため、
    設定の有無そのものを検証する場面以外では置いたほうが素直になる。
    """
    if seed:
        preferences = SqlUserPreferencesStore(database)
        if preferences.get("u1") is None:
            seed_preferences(database)
    return TimingPolicyRegistry(
        policies=[DefaultTimingPolicy(local_time=local_time, timezone=timezone)],
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=timedelta(hours=6),
        timezone=timezone,
    )
