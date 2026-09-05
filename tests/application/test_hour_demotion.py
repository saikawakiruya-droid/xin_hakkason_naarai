"""無応答率に基づく時間帯の降格のテスト（タスク 7.4 / 要件 10.2）。

完了条件: 特定の時間帯に無応答が偏った履歴を与えると、以後その時間帯が
選ばれなくなる。

これが要件10 のフィードバックループを閉じる最後の一片である。指標を記録
するだけで誰も消費しなければ、要件2 の「運用データで決める」という戦略は
成立しない。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.support.history import build_delivery_history

from thought_recall.adapters.persistence.repositories import (
    SqlDeliveryLogStore,
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.application.timing.default_policy import DefaultTimingPolicy
from thought_recall.application.timing.demotion import NoResponseAwarePolicy
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import UserPreferences

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京 12:00
USER = "u1"
# 候補として与える時間帯。どれが選ばれるかを応答履歴が決める
CANDIDATE_HOURS = (20, 8)
DEMOTION_THRESHOLD = 0.5
MIN_SAMPLES = 3


def topic() -> ThoughtTopic:
    return ThoughtTopic(
        id="t1", user_id=USER, body="夕食の献立", question_id="q1",
        status=TopicStatus.PENDING, created_at=NOW,
    )


def preferences() -> UserPreferences:
    return UserPreferences(
        user_id=USER, quiet_hours=None, daily_limit=5, max_detected_items=2,
        auto_include_enabled=True, common_opt_in=False,
        no_response_timeout=timedelta(hours=3),
    )


def local(year, month, day, hour) -> datetime:
    return datetime(year, month, day, hour, tzinfo=TOKYO).astimezone(UTC)


@pytest.fixture()
def registry_factory(database):
    SqlUserPreferencesStore(database).save(preferences())

    def build():
        return TimingPolicyRegistry(
            policies=[
                NoResponseAwarePolicy(
                    metrics=ResponseMetricsService(
                        deliveries=SqlDeliveryLogStore(database)
                    ),
                    candidate_local_hours=CANDIDATE_HOURS,
                    timezone=TOKYO,
                    no_response_threshold=DEMOTION_THRESHOLD,
                    min_samples=MIN_SAMPLES,
                ),
                DefaultTimingPolicy(local_time=time(20, 0), timezone=TOKYO),
            ],
            preferences=SqlUserPreferencesStore(database),
            history=SqlResponseHistoryStore(database),
            schedules=SqlReminderScheduleStore(database),
            fallback_delay=timedelta(hours=6),
            timezone=TOKYO,
        )

    return build


def seed_history(database, *, local_hour, kinds, anchor=NOW):
    logs = build_delivery_history(
        user_id=USER, local_hour=local_hour, timezone=TOKYO,
        days=len(kinds), anchor=anchor, response_kinds=kinds,
    )
    for index, log in enumerate(logs):
        log.id = f"{USER}-{local_hour}-{index}"
        log.item_sources = "user_registered"
        log.topic_ids = ""
    with database.session() as session:
        session.add_all(logs)
        session.commit()


# --- 降格（要件 10.2） -----------------------------------------------------


def test_無応答が偏った時間帯は選ばれなくなる(database, registry_factory):
    seed_history(database, local_hour=20, kinds=["no_response"] * 4)
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    decision = registry_factory().decide(topic(), NOW)

    assert decision.scheduled_at.astimezone(TOKYO).hour == 8


def test_降格の判断が根拠に残る(database, registry_factory):
    seed_history(database, local_hour=20, kinds=["no_response"] * 4)
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    rationale = registry_factory().decide(topic(), NOW).rationale

    assert rationale.kind == "response_history"
    assert "20" in rationale.detail, "降格した時間帯が根拠に現れていない"


def test_履歴がなければ降格せず既定ルールに委ねる(database, registry_factory):
    decision = registry_factory().decide(topic(), NOW)

    assert decision.rationale.kind == "default_rule"
    assert decision.scheduled_at.astimezone(TOKYO).hour == 20


@pytest.mark.parametrize(
    ("kinds", "demoted"),
    [
        (["no_response", "answered", "answered", "answered"], False),  # 0.25
        (["no_response", "no_response", "answered", "answered"], True),  # 0.50
        (["no_response", "no_response", "no_response", "answered"], True),  # 0.75
    ],
)
def test_無応答率のしきい値の境界で降格が決まる(database, registry_factory, kinds, demoted):
    seed_history(database, local_hour=20, kinds=kinds)
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    hour = registry_factory().decide(topic(), NOW).scheduled_at.astimezone(TOKYO).hour

    assert (hour == 8) is demoted


def test_しきい値は注入された値に従う(database):
    seed_history(database, local_hour=20, kinds=["no_response", "answered", "answered", "answered"])
    seed_history(database, local_hour=8, kinds=["answered"] * 4)
    SqlUserPreferencesStore(database).save(preferences())

    def registry(threshold):
        return TimingPolicyRegistry(
            policies=[
                NoResponseAwarePolicy(
                    metrics=ResponseMetricsService(deliveries=SqlDeliveryLogStore(database)),
                    candidate_local_hours=CANDIDATE_HOURS, timezone=TOKYO,
                    no_response_threshold=threshold, min_samples=MIN_SAMPLES,
                ),
                DefaultTimingPolicy(local_time=time(20, 0), timezone=TOKYO),
            ],
            preferences=SqlUserPreferencesStore(database),
            history=SqlResponseHistoryStore(database),
            schedules=SqlReminderScheduleStore(database),
            fallback_delay=timedelta(hours=6), timezone=TOKYO,
        )

    assert registry(0.5).decide(topic(), NOW).scheduled_at.astimezone(TOKYO).hour == 20
    assert registry(0.2).decide(topic(), NOW).scheduled_at.astimezone(TOKYO).hour == 8


def test_標本が少ない時間帯は降格しない(database, registry_factory):
    # 1件の無応答で時間帯を捨てると、たまたま席を外しただけで枠が消える
    seed_history(database, local_hour=20, kinds=["no_response", "no_response"])
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    hour = registry_factory().decide(topic(), NOW).scheduled_at.astimezone(TOKYO).hour

    assert hour == 20


def test_他に選択肢がなければ降格した時間帯でも選ぶ(database):
    # 通知そのものを止めるよりは、無応答が多い時間帯でも出したほうがよい
    SqlUserPreferencesStore(database).save(preferences())
    seed_history(database, local_hour=20, kinds=["no_response"] * 4)
    registry = TimingPolicyRegistry(
        policies=[
            NoResponseAwarePolicy(
                metrics=ResponseMetricsService(deliveries=SqlDeliveryLogStore(database)),
                candidate_local_hours=(20,), timezone=TOKYO,
                no_response_threshold=DEMOTION_THRESHOLD, min_samples=MIN_SAMPLES,
            ),
            DefaultTimingPolicy(local_time=time(20, 0), timezone=TOKYO),
        ],
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=timedelta(hours=6), timezone=TOKYO,
    )

    decision = registry.decide(topic(), NOW)

    assert decision.scheduled_at.astimezone(TOKYO).hour == 20


def test_どの時間帯もしきい値を超えなければ既定ルールに委ねる(database, registry_factory):
    # 要件 10.2 が求めるのは「しきい値を超えた時間帯の降格」であって、
    # 常に最良の時間帯を選ぶことではない。降格の必要がないときに介入すると、
    # 根拠のない選択が「応答履歴による決定」として記録される
    seed_history(database, local_hour=20, kinds=["answered", "answered", "no_response", "answered"])
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    decision = registry_factory().decide(topic(), NOW)

    assert decision.rationale.kind == "default_rule"
    assert decision.scheduled_at.astimezone(TOKYO).hour == 20


def test_降格したうえで候補が複数あれば無応答率の最も低いものを選ぶ(database):
    SqlUserPreferencesStore(database).save(preferences())
    seed_history(database, local_hour=20, kinds=["no_response"] * 4)          # 1.00
    seed_history(database, local_hour=8, kinds=["answered", "no_response", "answered", "answered"])  # 0.25
    seed_history(database, local_hour=12, kinds=["answered"] * 4)             # 0.00

    registry = TimingPolicyRegistry(
        policies=[
            NoResponseAwarePolicy(
                metrics=ResponseMetricsService(deliveries=SqlDeliveryLogStore(database)),
                candidate_local_hours=(20, 8, 12), timezone=TOKYO,
                no_response_threshold=DEMOTION_THRESHOLD, min_samples=MIN_SAMPLES,
            ),
            DefaultTimingPolicy(local_time=time(20, 0), timezone=TOKYO),
        ],
        preferences=SqlUserPreferencesStore(database),
        history=SqlResponseHistoryStore(database),
        schedules=SqlReminderScheduleStore(database),
        fallback_delay=timedelta(hours=6), timezone=TOKYO,
    )

    hour = registry.decide(topic(), NOW).scheduled_at.astimezone(TOKYO).hour

    assert hour == 12


def test_決定時刻は現在時刻より後になる(database, registry_factory):
    seed_history(database, local_hour=20, kinds=["no_response"] * 4)
    seed_history(database, local_hour=8, kinds=["answered"] * 4)

    decision = registry_factory().decide(topic(), NOW)

    assert decision.scheduled_at > NOW
