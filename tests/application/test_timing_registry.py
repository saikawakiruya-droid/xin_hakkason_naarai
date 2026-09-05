"""タイミング決定ポリシーの契約とレジストリのテスト（タスク 3.1 / 要件 2.1, 2.4, 2.5, 10.4）。

完了条件: 決定された予定時刻とその根拠が保存され、どのポリシーが決めたかを
後から辿れる。

根拠までアサートするのは要件である（steering: testing.md「根拠もアサートする」）。
予定時刻が正しくても、なぜその時刻になったかを返していなければ要件 2.4 と 10.4 を
満たしていない。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from thought_recall.adapters.persistence.repositories import (
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.timing.policy import (
    NoPolicyDecided,
    TimingPolicyRegistry,
)
from thought_recall.domain.entities import ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import PreferencesNotConfigured, UserPreferences
from thought_recall.domain.values import TimingDecision, TimingRationale

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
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


def preferences(**overrides) -> UserPreferences:
    base = {
        "user_id": USER,
        "quiet_hours": None,
        "daily_limit": 5,
        "max_detected_items": 2,
        "auto_include_enabled": True,
        "common_opt_in": False,
        "no_response_timeout": timedelta(hours=3),
    }
    return UserPreferences(**{**base, **overrides})


class DecidingPolicy:
    """常に決定するポリシー。決定時刻を固定して評価順を観測する。"""

    def __init__(self, name: str, at: datetime) -> None:
        self.name = name
        self._at = at
        self.calls: list[tuple] = []

    def decide(self, topic, now, preferences, history):
        self.calls.append((topic, now, preferences, tuple(history)))
        return TimingDecision(
            scheduled_at=self._at,
            rationale=TimingRationale(
                kind="default_rule", policy_name=self.name, detail=f"{self.name} が決定した"
            ),
        )


class AbstainingPolicy:
    """決定しないポリシー。決定できないことは失敗ではない。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[tuple] = []

    def decide(self, topic, now, preferences, history):
        self.calls.append((topic, now, preferences, tuple(history)))


@pytest.fixture()
def stores(database):
    prefs = SqlUserPreferencesStore(database)
    prefs.save(preferences())
    return {
        "preferences": prefs,
        "history": SqlResponseHistoryStore(database),
        "schedules": SqlReminderScheduleStore(database),
    }


def registry_with(stores, policies, fallback_delay=FALLBACK_DELAY) -> TimingPolicyRegistry:
    """代替時刻の待ち時間は呼び出し側が与える。実装内に既定値を持たせない。"""
    return TimingPolicyRegistry(
        policies=policies,
        preferences=stores["preferences"],
        history=stores["history"],
        schedules=stores["schedules"],
        fallback_delay=fallback_delay,
        timezone=TOKYO,
    )


# --- 登録順の評価（要件 2.1） ----------------------------------------------


def test_登録順に評価し最初に決定したポリシーを採用する(stores):
    first = DecidingPolicy("first", NOW + timedelta(hours=1))
    second = DecidingPolicy("second", NOW + timedelta(hours=2))
    registry = registry_with(stores, [first, second])

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == NOW + timedelta(hours=1)
    assert decision.rationale.policy_name == "first"


def test_採用されたポリシーより後ろは評価されない(stores):
    first = DecidingPolicy("first", NOW + timedelta(hours=1))
    second = DecidingPolicy("second", NOW + timedelta(hours=2))
    registry_with(stores, [first, second]).decide(topic(), NOW)

    assert second.calls == []


def test_決定しないポリシーは飛ばして次を評価する(stores):
    abstaining = AbstainingPolicy("abstain")
    deciding = DecidingPolicy("deciding", NOW + timedelta(hours=3))
    registry = registry_with(stores, [abstaining, deciding])

    decision = registry.decide(topic(), NOW)

    assert abstaining.calls != []
    assert decision.rationale.policy_name == "deciding"


# --- 根拠の不変条件（要件 2.4, 10.4） --------------------------------------


def test_根拠にはポリシー識別と機械可読な種別と人間可読な説明が含まれる(stores):
    registry = registry_with(stores, [DecidingPolicy("nightly", NOW + timedelta(hours=1))])

    rationale = registry.decide(topic(), NOW).rationale

    assert rationale.policy_name == "nightly"
    assert rationale.kind == "default_rule"
    assert rationale.detail


def test_根拠のない決定は受け付けない(stores):
    class RationaleLessPolicy:
        name = "broken"

        def decide(self, topic, now, preferences, history):
            return TimingDecision(scheduled_at=NOW + timedelta(hours=1), rationale=None)

    registry = registry_with(stores, [RationaleLessPolicy()])

    with pytest.raises(NoPolicyDecided):
        registry.decide(topic(), NOW)


# --- フォールバック（要件 2.5） --------------------------------------------


def test_どのポリシーも決定できないとき既定の代替時刻を適用する(stores):
    registry = registry_with(stores, [AbstainingPolicy("a"), AbstainingPolicy("b")])

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == NOW + FALLBACK_DELAY


def test_既定値が使われた事実を根拠として記録する(stores):
    registry = registry_with(stores, [AbstainingPolicy("a")])

    rationale = registry.decide(topic(), NOW).rationale

    assert rationale.kind == "fallback"
    assert rationale.detail


def test_ポリシーが一つも登録されていなくても代替時刻を返す(stores):
    decision = registry_with(stores, []).decide(topic(), NOW)

    assert decision.rationale.kind == "fallback"


def test_代替時刻の待ち時間は注入された値に従う(stores):
    registry = registry_with(stores, [], fallback_delay=timedelta(minutes=30))

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at == NOW + timedelta(minutes=30)


# --- 設定と履歴の引き渡し --------------------------------------------------


def test_利用者設定をレジストリが取得してポリシーへ引き渡す(stores):
    stores["preferences"].save(preferences(daily_limit=9))
    policy = DecidingPolicy("p", NOW + timedelta(hours=1))

    registry_with(stores, [policy]).decide(topic(), NOW)

    assert policy.calls[0][2].daily_limit == 9


def test_応答履歴をレジストリが取得してポリシーへ引き渡す(stores, database):
    # 要件 10.2 の降格をポリシーへ届ける唯一の経路
    from tests.support.history import build_delivery_history

    with database.session() as session:
        session.add_all(
            build_delivery_history(
                user_id=USER, local_hour=19, timezone=TOKYO, days=3,
                anchor=NOW, response_kinds=["answered", "no_response", "deferred"],
            )
        )
        session.commit()
    policy = DecidingPolicy("p", NOW + timedelta(hours=1))

    registry_with(stores, [policy]).decide(topic(), NOW)

    assert {record.kind for record in policy.calls[0][3]} == {
        "answered", "no_response", "deferred",
    }


def test_利用者設定が未設定なら明確な失敗になる(database):
    registry = TimingPolicyRegistry(
        policies=[],
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=FALLBACK_DELAY,
        timezone=TOKYO,
    )

    with pytest.raises(PreferencesNotConfigured):
        registry.decide(topic(), NOW)


# --- 予定と根拠の保存（完了条件） ------------------------------------------


def test_決定した予定時刻と根拠が保存される(stores):
    registry = registry_with(stores, [DecidingPolicy("nightly", NOW + timedelta(hours=4))])

    registry.schedule(topic(), NOW)

    saved = stores["schedules"].get("t1")
    assert saved.scheduled_at == NOW + timedelta(hours=4)
    assert saved.rationale.detail


def test_どのポリシーが決めたかを後から辿れる(stores):
    registry = registry_with(stores, [DecidingPolicy("nightly", NOW + timedelta(hours=4))])

    registry.schedule(topic(), NOW)

    assert stores["schedules"].get("t1").rationale.policy_name == "nightly"


def test_代替時刻が使われた事実も保存される(stores):
    registry_with(stores, [AbstainingPolicy("a")]).schedule(topic(), NOW)

    assert stores["schedules"].get("t1").rationale.kind == "fallback"


def test_再決定すると予定が置き換わる(stores):
    registry = registry_with(stores, [DecidingPolicy("first", NOW + timedelta(hours=1))])
    registry.schedule(topic(), NOW)

    later = registry_with(stores, [DecidingPolicy("second", NOW + timedelta(hours=8))])
    later.schedule(topic(), NOW)

    saved = stores["schedules"].get("t1")
    assert saved.scheduled_at == NOW + timedelta(hours=8)
    assert saved.rationale.policy_name == "second"


def test_繰り延べ回数は再決定で失われない(stores):
    # 要件 3.6 の上限判定が、時刻の再決定のたびに 0 へ戻ると機能しない
    registry = registry_with(stores, [DecidingPolicy("first", NOW + timedelta(hours=1))])
    registry.schedule(topic(), NOW)
    stores["schedules"].increment_defer_count("t1")

    registry.schedule(topic(), NOW)

    assert stores["schedules"].get("t1").defer_count == 1


# --- 決定時刻の事後条件 ----------------------------------------------------


def test_決定された予定時刻は現在時刻より後である(stores):
    past = DecidingPolicy("past", NOW - timedelta(hours=1))
    registry = registry_with(stores, [past])

    with pytest.raises(NoPolicyDecided):
        registry.decide(topic(), NOW)
