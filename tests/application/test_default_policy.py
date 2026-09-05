"""既定ポリシーの実装のテスト（タスク 3.2 / 要件 2.1, 2.2, 2.3）。

完了条件: 明示指定の有無、抑止時間帯への該当、日付境界の各場合について、
期待した時刻と根拠が返る。

しきい値と時刻の既定値はすべてテストから注入する。実装内に固定すると、
運用データで調整するという前提が崩れる（steering: testing.md）。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from thought_recall.adapters.persistence.repositories import (
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.timing.default_policy import (
    DefaultTimingPolicy,
    PeriodRule,
    UserSpecifiedPeriodPolicy,
)
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import QuietHours, UserPreferences

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京の 9/5 12:00
USER = "u1"

PERIOD_RULES = {
    "今晩": PeriodRule(days_ahead=0, at=time(19, 0)),
    "明日の朝": PeriodRule(days_ahead=1, at=time(8, 0)),
    "来週": PeriodRule(days_ahead=7, at=time(9, 0)),
    "深夜": PeriodRule(days_ahead=0, at=time(23, 30)),
}
DEFAULT_LOCAL_TIME = time(20, 0)
FALLBACK_DELAY = timedelta(hours=6)


def topic(**overrides) -> ThoughtTopic:
    base = {
        "id": "t1",
        "user_id": USER,
        "body": "夕食の献立",
        "question_id": "q1",
        "status": TopicStatus.PENDING,
        "created_at": NOW,
        "desired_period": None,
    }
    return ThoughtTopic(**{**base, **overrides})


def preferences(quiet_hours=None) -> UserPreferences:
    return UserPreferences(
        user_id=USER,
        quiet_hours=quiet_hours,
        daily_limit=5,
        max_detected_items=2,
        auto_include_enabled=True,
        common_opt_in=False,
        no_response_timeout=timedelta(hours=3),
    )


def registry_for(database, quiet_hours=None, policies=None) -> TimingPolicyRegistry:
    SqlUserPreferencesStore(database).save(preferences(quiet_hours))
    if policies is None:
        policies = [
            UserSpecifiedPeriodPolicy(rules=PERIOD_RULES, timezone=TOKYO),
            DefaultTimingPolicy(local_time=DEFAULT_LOCAL_TIME, timezone=TOKYO),
        ]
    return TimingPolicyRegistry(
        policies=policies,
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=FALLBACK_DELAY,
        timezone=TOKYO,
    )


def local(year, month, day, hour, minute=0) -> datetime:
    """利用者ローカル時刻を UTC で表す。期待値を読める形で書くため。"""
    return datetime(year, month, day, hour, minute, tzinfo=TOKYO).astimezone(UTC)


# --- 明示指定の優先（要件 2.2） --------------------------------------------


def test_明示指定を他の推定条件より優先する(database):
    decision = registry_for(database).decide(topic(desired_period="明日の朝"), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 8)
    assert decision.rationale.kind == "user_specified"


def test_明示指定がなければ既定ルールが決める(database):
    decision = registry_for(database).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)
    assert decision.rationale.kind == "default_rule"


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("今晩", local(2026, 9, 5, 19)),
        ("明日の朝", local(2026, 9, 6, 8)),
        ("来週", local(2026, 9, 12, 9)),
    ],
)
def test_希望時期は注入された規則どおりに解決される(database, period, expected):
    decision = registry_for(database).decide(topic(desired_period=period), NOW)

    assert decision.scheduled_at == expected


def test_未知の希望時期は既定ルールへ委ねる(database):
    # 利用者が想定外の語を書いても登録が無に帰さない。決定できないことは失敗ではない
    decision = registry_for(database).decide(topic(desired_period="そのうち"), NOW)

    assert decision.rationale.kind == "default_rule"


def test_希望時期の時刻を過ぎていれば翌日へ送る(database):
    # 東京の 20:00 に「今晩（19:00）」を希望された場合。過去へは予定できない
    evening = datetime(2026, 9, 5, 11, 0, tzinfo=UTC)  # 東京 20:00

    decision = registry_for(database).decide(topic(desired_period="今晩"), evening)

    assert decision.scheduled_at == local(2026, 9, 6, 19)


def test_明示指定の根拠には指定された語が含まれる(database):
    rationale = registry_for(database).decide(topic(desired_period="来週"), NOW).rationale

    assert "来週" in rationale.detail


# --- 既定ルール ------------------------------------------------------------


def test_既定ルールは当日の該当時刻をまだ過ぎていなければ当日に決める(database):
    decision = registry_for(database).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)


def test_既定ルールは該当時刻を過ぎていれば翌日に決める(database):
    after = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)  # 東京 21:00

    decision = registry_for(database).decide(topic(), after)

    assert decision.scheduled_at == local(2026, 9, 6, 20)


def test_既定ルールの時刻は注入された値に従う(database):
    policies = [DefaultTimingPolicy(local_time=time(6, 30), timezone=TOKYO)]

    decision = registry_for(database, policies=policies).decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 6, 30)


# --- 抑止時間帯への繰り延べ（要件 2.3） ------------------------------------


def test_抑止時間帯に該当したら通知可能となる直近の時刻へ繰り延べる(database):
    # 東京 23:30 の希望は 23:00-07:00 の抑止に該当し、翌 07:00 へ送られる
    registry = registry_for(database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))

    decision = registry.decide(topic(desired_period="深夜"), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 7)


def test_日付境界の向こう側に落ちた時刻も同じ日の解除時刻へ繰り延べる(database):
    # 東京 02:00 は前日から続く抑止の中。同じ日の 07:00 が直近の通知可能時刻
    policies = [DefaultTimingPolicy(local_time=time(2, 0), timezone=TOKYO)]
    registry = registry_for(
        database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)), policies=policies
    )

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 6, 7)


def test_日付境界をまたがない抑止時間帯も繰り延べる(database):
    policies = [DefaultTimingPolicy(local_time=time(14, 0), timezone=TOKYO)]
    registry = registry_for(
        database, quiet_hours=QuietHours(start=time(13, 0), end=time(15, 0)), policies=policies
    )

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 15)


def test_繰り延べた事実が根拠に追記される(database):
    registry = registry_for(database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))

    rationale = registry.decide(topic(desired_period="深夜"), NOW).rationale

    assert rationale.kind == "quiet_hours_shift"
    assert "深夜" in rationale.detail, "元の決定理由が失われている"


def test_繰り延べても決定したポリシーの識別は保たれる(database):
    # 要件 10.4: どのポリシーが決めたかを後から辿れること
    registry = registry_for(database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))

    rationale = registry.decide(topic(desired_period="深夜"), NOW).rationale

    assert rationale.policy_name == "user_specified_period"


def test_抑止時間帯の外なら繰り延べない(database):
    registry = registry_for(database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 20)
    assert decision.rationale.kind == "default_rule"


def test_抑止時間帯が未設定なら繰り延べない(database):
    registry = registry_for(database, quiet_hours=None)

    decision = registry.decide(topic(desired_period="深夜"), NOW)

    assert decision.scheduled_at == local(2026, 9, 5, 23, 30)


def test_代替時刻も抑止時間帯を避ける(database):
    # フォールバックだけが抑止を素通りすると、要件 2.3 に穴が開く
    late = datetime(2026, 9, 5, 15, 0, tzinfo=UTC)  # 東京 9/6 00:00。+6h の 06:00 は抑止内
    registry = registry_for(
        database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)), policies=[]
    )

    decision = registry.decide(topic(), late)

    assert decision.scheduled_at == local(2026, 9, 6, 7)
    assert decision.rationale.kind == "quiet_hours_shift"
    assert "fallback" in decision.rationale.policy_name


def test_繰り延べ先の判定は利用者ローカル時刻で行う(database):
    # UTC で判定すると東京の深夜が抑止時間帯として扱われない
    registry = registry_for(database, quiet_hours=QuietHours(start=time(23, 0), end=time(7, 0)))

    decision = registry.decide(topic(desired_period="深夜"), NOW)

    assert decision.scheduled_at.astimezone(TOKYO).hour == 7
