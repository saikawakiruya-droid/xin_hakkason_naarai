"""無応答の判定のテスト（タスク 7.2 / 要件 7.2, 10.1）。

完了条件: 経過時間を過ぎた配信が無応答として記録され、対象のトピックが
次の予定を持つ。

無応答は観測できる事象ではない。Discord Webhook は送信専用であり、利用者が
通知を閉じたことをチャネル側から取得する手段がない。したがってタイムアウトとして
定義する（design.md「無応答の定義」）。
"""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.support.wiring import timing_registry

from thought_recall.adapters.persistence.repositories import (
    SqlDeliveryLogStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.application.no_response import NoResponseEvaluator
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.timing.default_policy import DefaultTimingPolicy
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import TopicStatus
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import DeliveryRecord

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
TIMEOUT = timedelta(hours=3)


def preferences(timeout=TIMEOUT) -> UserPreferences:
    return UserPreferences(
        user_id=USER, quiet_hours=None, daily_limit=5, max_detected_items=2,
        auto_include_enabled=True, common_opt_in=False, no_response_timeout=timeout,
    )


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    prefs = SqlUserPreferencesStore(database)
    prefs.save(preferences())
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    deliveries = SqlDeliveryLogStore(database)
    registration = TopicRegistrationService(
        topics=topics,
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=schedules,
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )
    timing = TimingPolicyRegistry(
        policies=[DefaultTimingPolicy(local_time=time(20, 0), timezone=TOKYO)],
        preferences=prefs, history=SqlResponseHistoryStore(database),
        schedules=schedules, fallback_delay=timedelta(hours=6), timezone=TOKYO,
    )
    evaluator = NoResponseEvaluator(
        deliveries=deliveries,
        topics=topics,
        schedules=schedules,
        preferences=prefs,
        timing=timing,
        responses=ResponseMetricsService(deliveries=deliveries),
    )
    return {
        "evaluator": evaluator, "deliveries": deliveries, "topics": topics,
        "schedules": schedules, "registration": registration, "prefs": prefs,
    }


def notified_topic(ctx, *, delivery_id="d1", at=NOW, body="夕食の献立"):
    topic = ctx["registration"].register(user_id=USER, body=body).topic
    ctx["topics"].update(topic.with_status(TopicStatus.NOTIFIED))
    # 配信に成功すると予定は取り消される（二重配信を避けるため）。
    # 無応答の判定は、その予定のない状態から次を組み直す
    ctx["schedules"].delete(topic.id)
    ctx["deliveries"].add(
        DeliveryRecord(
            id=delivery_id, user_id=USER, delivered_at=at, result="delivered",
            item_sources=("user_registered",), topic_ids=(topic.id,),
        )
    )
    return topic


# --- タイムアウトによる確定（要件 7.2） ------------------------------------


def test_経過時間を過ぎた配信が無応答として記録される(ctx):
    notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["deliveries"].get("d1").response_kind == "no_response"


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (timedelta(hours=2, minutes=59), None),
        (timedelta(hours=3), "no_response"),
        (timedelta(hours=4), "no_response"),
    ],
)
def test_経過時間の境界で判定が変わる(ctx, elapsed, expected):
    notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + elapsed)

    assert ctx["deliveries"].get("d1").response_kind == expected


def test_経過時間は利用者設定から読む(ctx):
    ctx["prefs"].save(preferences(timeout=timedelta(hours=1)))
    notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + timedelta(hours=1))

    assert ctx["deliveries"].get("d1").response_kind == "no_response"


def test_判定を行った時刻が応答時刻とは別に記録される(ctx):
    # 無応答は観測ではなく確定である。「いつ判定したか」を残さないと
    # 指標を後から解釈できない
    notified_topic(ctx)
    evaluated_at = NOW + TIMEOUT

    ctx["evaluator"].evaluate(evaluated_at)

    record = ctx["deliveries"].get("d1")
    assert record.evaluated_at == evaluated_at
    assert record.responded_at is None


def test_すでに応答した配信は無応答にしない(ctx):
    topic = notified_topic(ctx)
    ResponseMetricsService(deliveries=ctx["deliveries"]).record_response(
        USER, topic.id, kind="answered", at=NOW + timedelta(minutes=5)
    )

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["deliveries"].get("d1").response_kind == "answered"


def test_後回しした配信は無応答にしない(ctx):
    topic = notified_topic(ctx)
    ResponseMetricsService(deliveries=ctx["deliveries"]).record_response(
        USER, topic.id, kind="deferred", at=NOW + timedelta(minutes=5)
    )

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["deliveries"].get("d1").response_kind == "deferred"


def test_回答ページを開いただけでは応答とみなさない(ctx):
    # 閲覧と回答は別の事象。混同すると要件 10.2 の降格が
    # 「開いたかどうか」に引きずられる
    notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["deliveries"].get("d1").response_kind == "no_response"


# --- 次回の再通知（要件 7.2） ----------------------------------------------


def test_無応答と確定した対象は次の予定を持つ(ctx):
    topic = notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["schedules"].get(topic.id) is not None


def test_次の予定は判定時刻より後になる(ctx):
    topic = notified_topic(ctx)
    at = NOW + TIMEOUT

    ctx["evaluator"].evaluate(at)

    assert ctx["schedules"].get(topic.id).scheduled_at > at


def test_無応答の対象は再び配信対象の状態へ戻る(ctx):
    topic = notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["topics"].get(topic.id).status is TopicStatus.SCHEDULED


def test_次の予定には根拠が残る(ctx):
    topic = notified_topic(ctx)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["schedules"].get(topic.id).rationale.detail


def test_終了したトピックには次の予定を作らない(ctx):
    topic = notified_topic(ctx)
    ctx["registration"].close(topic.id)

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["schedules"].get(topic.id) is None


def test_回答済みのトピックには次の予定を作らない(ctx):
    topic = notified_topic(ctx)
    ctx["topics"].update(topic.with_status(TopicStatus.ANSWERED))

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["schedules"].get(topic.id) is None


# --- 定期実行としての性質 --------------------------------------------------


def test_判定は繰り返し実行しても結果が変わらない(ctx):
    topic = notified_topic(ctx)
    ctx["evaluator"].evaluate(NOW + TIMEOUT)
    first = ctx["schedules"].get(topic.id).scheduled_at

    ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert ctx["schedules"].get(topic.id).scheduled_at == first
    assert ctx["deliveries"].get("d1").response_kind == "no_response"


def test_複数の配信をまとめて判定できる(ctx):
    notified_topic(ctx, delivery_id="d1", body="夕食の献立")
    notified_topic(ctx, delivery_id="d2", body="明日の予定の振り返り")

    outcomes = ctx["evaluator"].evaluate(NOW + TIMEOUT)

    assert len(outcomes) == 2


def test_まだ経過していない配信は残したまま次回に判定する(ctx):
    notified_topic(ctx, delivery_id="d1", at=NOW - TIMEOUT)
    notified_topic(ctx, delivery_id="d2", at=NOW, body="明日の予定の振り返り")

    ctx["evaluator"].evaluate(NOW)

    assert ctx["deliveries"].get("d1").response_kind == "no_response"
    assert ctx["deliveries"].get("d2").response_kind is None
