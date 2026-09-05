"""指標の算出と提示のテスト（タスク 7.3 / 要件 10.3, 10.4）。

完了条件: 蓄積された配信履歴から各指標が算出され、表示される。

どのポリシーが各予定時刻を決めたかを辿れることも併せて確かめる（要件 10.4）。
タイミング決定方法が未確定のまま運用を始める以上、根拠を追えることが
唯一の改善手段である。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from tests.support.history import build_delivery_history
from tests.support.wiring import timing_registry

from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.adapters.persistence.repositories import (
    SqlAnswerLinkTokenStore,
    SqlAnswerStore,
    SqlDeliveryLogStore,
    SqlDetectionStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlSuggestionFeedbackStore,
    SqlThoughtTopicStore,
)
from thought_recall.adapters.web.app import WebDependencies, create_app
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.metrics import ResponseMetricsService
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.domain.entities import ReminderSchedule
from thought_recall.domain.values import TimingRationale

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
TOKEN = {"t": "console-secret"}


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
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
    deps = WebDependencies(
        links=AnswerLinkIssuer(
            tokens=SqlAnswerLinkTokenStore(database),
            base_url="http://host:8000", ttl=timedelta(hours=12),
        ),
        answers=AnswerRecordingService(
            answers=answer_store, topics=topics, schedules=schedules
        ),
        answer_store=answer_store,
        questions=SqlQuestionStore(database),
        topics=topics,
        registration=registration,
        detections=SqlDetectionStore(database),
        suggestions=SuggestionGenerator(
            answers=answer_store, feedback=SqlSuggestionFeedbackStore(database)
        ),
        dispatch=None,
        deliveries=deliveries,
        clock=fixed_clock,
        console_token="console-secret",
        min_suggestion_history=3,
        metrics=ResponseMetricsService(deliveries=deliveries),
        schedules=schedules,
        timezone=TOKYO,
    )
    return {
        "client": TestClient(create_app(deps)), "deliveries": deliveries,
        "schedules": schedules, "registration": registration, "database": database,
    }


def seed(database, *, local_hour, kinds, anchor=NOW):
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


# --- 指標の算出と提示（要件 10.3） -----------------------------------------


def test_回答率と後回し率と無応答率が表示される(ctx):
    seed(ctx["database"], local_hour=20,
         kinds=["answered", "answered", "deferred", "no_response"])

    body = ctx["client"].get("/metrics", params=TOKEN).text

    assert "回答" in body and "後回し" in body and "無応答" in body
    assert "50" in body, "回答率が算出されていない"


def test_配信履歴がなくても指標の画面は開ける(ctx):
    assert ctx["client"].get("/metrics", params=TOKEN).status_code == 200


def test_時間帯ごとの内訳が確認できる(ctx):
    seed(ctx["database"], local_hour=20, kinds=["no_response"] * 3)
    seed(ctx["database"], local_hour=8, kinds=["answered"] * 3)

    body = ctx["client"].get("/metrics", params=TOKEN).text

    assert "20" in body and "8" in body


def test_応答が未確定の配信は率の母数に入らない(ctx):
    # 配信直後は必ず無応答率が高く見え、時間帯の比較が成り立たなくなる
    from thought_recall.domain.values import DeliveryRecord

    seed(ctx["database"], local_hour=20, kinds=["answered", "answered"])
    ctx["deliveries"].add(
        DeliveryRecord(
            id="pending", user_id=USER, delivered_at=NOW, result="delivered",
            item_sources=("user_registered",), topic_ids=(),
        )
    )

    body = ctx["client"].get("/metrics", params=TOKEN).text

    assert "100" in body, "未確定の配信が母数に含まれている"


def test_項目の出所ごとの内訳が確認できる(ctx):
    # 自動検出分の応答傾向を後から評価するため（要件 10.1）
    from thought_recall.domain.values import DeliveryRecord

    ctx["deliveries"].add(
        DeliveryRecord(
            id="d1", user_id=USER, delivered_at=NOW, result="delivered",
            item_sources=("user_registered", "recurring_detected"), topic_ids=(),
            response_kind="answered", responded_at=NOW + timedelta(minutes=5),
        )
    )

    body = ctx["client"].get("/metrics", params=TOKEN).text

    assert "recurring_detected" in body or "検出" in body


def test_指標の画面もコンソールの到達制御を受ける(ctx):
    assert ctx["client"].get("/metrics").status_code == 401


# --- 決定したポリシーの追跡（要件 10.4） -----------------------------------


def test_どのポリシーが予定時刻を決めたかを辿れる(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    ctx["schedules"].save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER, scheduled_at=NOW + timedelta(hours=8),
            rationale=TimingRationale(
                kind="response_history", policy_name="no_response_aware",
                detail="20 時は無応答が多いため 8 時を選んだ",
            ),
        )
    )

    body = ctx["client"].get("/metrics", params=TOKEN).text

    assert "no_response_aware" in body
    assert "20 時は無応答が多いため 8 時を選んだ" in body


def test_予定がなくても画面は開ける(ctx):
    assert ctx["client"].get("/metrics", params=TOKEN).status_code == 200
