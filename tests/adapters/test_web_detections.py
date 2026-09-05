"""検出結果の確認と無効化のテスト（タスク 6.3 / 要件 4.3, 4.4）。

完了条件: 無効化した問いが以後の通知に含まれなくなる。

正規化が過剰に束ねると無関係な問いが同一視される。それを利用者が解消できる
経路を必ず持たせることが、正規化ベースの判定を採用する条件だった
（research.md のリスク）。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from tests.support.history import build_recurring_registrations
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
from thought_recall.application.detection.recurring import RecurringQuestionDetector
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.domain.values import QuestionRef, RecurrenceThresholds

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)  # 東京 19:00
USER = "u1"
TOKEN = {"t": "console-secret"}
THRESHOLDS = RecurrenceThresholds(
    min_occurrences=3, window_tolerance_hours=1, max_rejections=3,
    lookback=timedelta(days=30),
)


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
    detections = SqlDetectionStore(database)
    detector = RecurringQuestionDetector(
        topics=topics, questions=SqlQuestionStore(database),
        detections=detections, timezone=TOKYO,
    )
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
        detections=detections,
        suggestions=SuggestionGenerator(
            answers=answer_store, feedback=SqlSuggestionFeedbackStore(database)
        ),
        dispatch=None,
        deliveries=SqlDeliveryLogStore(database),
        clock=fixed_clock,
        console_token="console-secret",
        min_suggestion_history=3,
        recurring=detector,
        recurrence_thresholds=THRESHOLDS,
    )
    return {
        "client": TestClient(create_app(deps)), "detector": detector,
        "detections": detections, "database": database,
    }


def seed_recurring(database, question_id="q1", text="夕食の献立", local_hour=19, days=5):
    SqlQuestionStore(database).add(
        QuestionRef(
            id=question_id, normalized_text=text, representative_text=text, created_at=NOW
        )
    )
    topics = build_recurring_registrations(
        user_id=USER, body=text, local_hour=local_hour, timezone=TOKYO,
        weeks=1, anchor=NOW, question_id=question_id,
    )[:days]
    with database.session() as session:
        session.add_all(topics)
        session.commit()


# --- 検出結果の一覧と根拠（要件 4.4） --------------------------------------


def test_検出された問いの一覧が表示される(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)

    body = ctx["client"].get("/detections", params=TOKEN).text

    assert "夕食の献立" in body


def test_検出の根拠が表示される(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)

    body = ctx["client"].get("/detections", params=TOKEN).text

    assert "5" in body, "登録回数が示されていない"
    assert "19" in body, "時間帯が示されていない"


def test_検出がなくても一覧は開ける(ctx):
    assert ctx["client"].get("/detections", params=TOKEN).status_code == 200


def test_検出結果の一覧もコンソールの到達制御を受ける(ctx):
    assert ctx["client"].get("/detections").status_code == 401


# --- 無効化（要件 4.3, 4.4） -----------------------------------------------


def test_検出結果を無効化できる(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    response = ctx["client"].post(f"/detections/{record.id}/suppress", params=TOKEN)

    assert response.status_code == 200
    assert ctx["detections"].get(record.id).suppressed is True


def test_無効化した問いは以後の通知に含まれなくなる(ctx):
    # 完了条件そのもの
    seed_recurring(ctx["database"])
    assert ctx["detector"].detect(USER, NOW, THRESHOLDS) != []
    [record] = ctx["detections"].list_for_user(USER)

    ctx["client"].post(f"/detections/{record.id}/suppress", params=TOKEN)

    assert ctx["detector"].detect(USER, NOW, THRESHOLDS) == []


def test_無効化した問いは一覧から外れる(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    ctx["client"].post(f"/detections/{record.id}/suppress", params=TOKEN)

    assert "夕食の献立" not in ctx["client"].get("/detections", params=TOKEN).text


def test_存在しない検出結果の無効化は見つからない(ctx):
    assert ctx["client"].post("/detections/存在しない/suppress", params=TOKEN).status_code == 404


def test_無効化もコンソールの到達制御を受ける(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    assert ctx["client"].post(f"/detections/{record.id}/suppress").status_code == 401
    assert ctx["detections"].get(record.id).suppressed is False


# --- 却下の蓄積（要件 4.3） ------------------------------------------------


def test_却下を重ねると自動提示が止まる(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    for _ in range(THRESHOLDS.max_rejections):
        ctx["client"].post(f"/detections/{record.id}/reject", params=TOKEN)

    assert ctx["detector"].detect(USER, NOW, THRESHOLDS) == []


def test_却下が上限に届くまでは提示され続ける(ctx):
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    ctx["client"].post(f"/detections/{record.id}/reject", params=TOKEN)

    assert ctx["detector"].detect(USER, NOW, THRESHOLDS) != []


# --- 束ね過ぎの解消（要件 4.4 / research.md のリスク） ---------------------


def test_正規化が意図と異なる場合に解消できる経路がある(ctx):
    # 無関係な問いが同一視された場合、利用者はその検出を無効化して外せる。
    # 正規化ベースの判定を採用する条件として必須の逃げ道である
    seed_recurring(ctx["database"])
    ctx["detector"].detect(USER, NOW, THRESHOLDS)
    [record] = ctx["detections"].list_for_user(USER)

    body = ctx["client"].get("/detections", params=TOKEN).text

    assert f"/detections/{record.id}/suppress" in body
