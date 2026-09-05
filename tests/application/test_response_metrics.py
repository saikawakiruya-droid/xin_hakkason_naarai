"""応答の記録のテスト（タスク 7.1 / 要件 10.1）。

完了条件: 回答および後回しの操作が、対応する配信の記録に反映される。

この記録は要件2 の戦略（タイミング決定方法を運用データで決める）が全面的に
依存する土台である。応答種別が正しく取れなければ、指標は記録されるだけで
誰も消費せず、フィードバックループが閉じない。
"""
from datetime import UTC, datetime, timedelta

import pytest
from tests.support.wiring import timing_registry

from thought_recall.adapters.persistence.repositories import (
    SqlAnswerStore,
    SqlDeliveryLogStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
)
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.domain.values import DeliveryRecord

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"


@pytest.fixture()
def deliveries(database) -> SqlDeliveryLogStore:
    return SqlDeliveryLogStore(database)


@pytest.fixture()
def metrics(database, deliveries) -> ResponseMetricsService:
    return ResponseMetricsService(deliveries=deliveries)


@pytest.fixture()
def registration(database, fixed_clock) -> TopicRegistrationService:
    fixed_clock.set(NOW)
    return TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=SqlReminderScheduleStore(database),
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )


@pytest.fixture()
def answers(database, metrics) -> AnswerRecordingService:
    return AnswerRecordingService(
        answers=SqlAnswerStore(database),
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
        responses=metrics,
    )


def deliver(deliveries, topic_ids, *, delivery_id="d1", at=NOW, sources=("user_registered",)):
    return deliveries.add(
        DeliveryRecord(
            id=delivery_id, user_id=USER, delivered_at=at, result="delivered",
            item_sources=tuple(sources), topic_ids=tuple(topic_ids),
        )
    )


# --- 記録の単位（要件 10.1） -----------------------------------------------


def test_配信時刻が記録される(deliveries):
    deliver(deliveries, ["t1"])

    assert deliveries.get("d1").delivered_at == NOW


def test_通知に含まれた項目の出所が記録される(deliveries):
    # 自動検出分の応答傾向を後から評価するための前提
    deliver(deliveries, ["t1"], sources=("user_registered", "recurring_detected"))

    assert deliveries.get("d1").item_sources == ("user_registered", "recurring_detected")


# --- 応答種別の3区分 -------------------------------------------------------


def test_回答が対応する配信の記録に反映される(metrics, deliveries):
    deliver(deliveries, ["t1"])

    metrics.record_response(USER, "t1", kind="answered", at=NOW + timedelta(minutes=10))

    record = deliveries.get("d1")
    assert record.response_kind == "answered"
    assert record.responded_at == NOW + timedelta(minutes=10)


def test_後回しが対応する配信の記録に反映される(metrics, deliveries):
    deliver(deliveries, ["t1"])

    metrics.record_response(USER, "t1", kind="deferred", at=NOW + timedelta(minutes=3))

    assert deliveries.get("d1").response_kind == "deferred"


def test_無応答も応答種別として記録できる(metrics, deliveries):
    deliver(deliveries, ["t1"])

    metrics.record_response(
        USER, "t1", kind="no_response", at=None, evaluated_at=NOW + timedelta(hours=3)
    )

    record = deliveries.get("d1")
    assert record.response_kind == "no_response"
    assert record.responded_at is None
    assert record.evaluated_at == NOW + timedelta(hours=3)


def test_応答までの経過時間が算出できる(metrics, deliveries):
    deliver(deliveries, ["t1"])
    metrics.record_response(USER, "t1", kind="answered", at=NOW + timedelta(minutes=25))

    from thought_recall.domain.values import ResponseRecord

    record = deliveries.get("d1")
    elapsed = ResponseRecord(
        delivery_id=record.id, delivered_at=record.delivered_at,
        kind=record.response_kind, responded_at=record.responded_at,
    ).latency

    assert elapsed == timedelta(minutes=25)


def test_無応答では経過時間が確定しない(metrics, deliveries):
    from thought_recall.domain.values import ResponseRecord

    deliver(deliveries, ["t1"])
    metrics.record_response(USER, "t1", kind="no_response", at=None, evaluated_at=NOW)

    record = deliveries.get("d1")
    assert ResponseRecord(
        delivery_id=record.id, delivered_at=record.delivered_at,
        kind=record.response_kind, responded_at=record.responded_at,
    ).latency is None


# --- 対応づけ --------------------------------------------------------------


def test_複数トピックを含む配信はどのトピックからでも辿れる(metrics, deliveries):
    deliver(deliveries, ["t1", "t2"])

    metrics.record_response(USER, "t2", kind="answered", at=NOW + timedelta(minutes=5))

    assert deliveries.get("d1").response_kind == "answered"


def test_応答済みの配信は上書きされない(metrics, deliveries):
    # 同じ通知に複数のトピックが載っている場合、最初の応答がその通知の応答である
    deliver(deliveries, ["t1", "t2"])
    metrics.record_response(USER, "t1", kind="answered", at=NOW + timedelta(minutes=5))

    metrics.record_response(USER, "t2", kind="deferred", at=NOW + timedelta(minutes=9))

    assert deliveries.get("d1").response_kind == "answered"


def test_配信に含まれないトピックへの応答は記録されない(metrics, deliveries):
    deliver(deliveries, ["t1"])

    assert metrics.record_response(USER, "別のトピック", kind="answered", at=NOW) is None


def test_最も新しい未応答の配信に対応づける(metrics, deliveries):
    deliver(deliveries, ["t1"], delivery_id="old", at=NOW - timedelta(days=1))
    deliver(deliveries, ["t1"], delivery_id="new", at=NOW)

    metrics.record_response(USER, "t1", kind="answered", at=NOW + timedelta(minutes=5))

    assert deliveries.get("new").response_kind == "answered"
    assert deliveries.get("old").response_kind is None


def test_失敗した配信には応答を対応づけない(metrics, deliveries):
    deliveries.add(
        DeliveryRecord(
            id="failed", user_id=USER, delivered_at=NOW, result="failed",
            item_sources=(), topic_ids=("t1",),
        )
    )

    assert metrics.record_response(USER, "t1", kind="answered", at=NOW) is None


# --- 回答・後回しの操作からの反映（完了条件） ------------------------------


def test_回答の記録が配信の記録へ反映される(answers, registration, deliveries):
    topic = registration.register(user_id=USER, body="夕食の献立").topic
    deliver(deliveries, [topic.id])

    answers.submit(topic_id=topic.id, body="和食にする", at=NOW + timedelta(minutes=10))

    assert deliveries.get("d1").response_kind == "answered"


def test_記録されなかった回答は配信の記録へ反映されない(answers, registration, deliveries):
    topic = registration.register(user_id=USER, body="夕食の献立").topic
    deliver(deliveries, [topic.id])

    answers.submit(topic_id=topic.id, body="   ", at=NOW + timedelta(minutes=10))

    assert deliveries.get("d1").response_kind is None
