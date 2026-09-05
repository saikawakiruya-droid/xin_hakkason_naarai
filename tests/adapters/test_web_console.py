"""回答履歴とトピック一覧の閲覧のテスト（タスク 5.4 / 要件 1.4, 7.3, 7.4）。

完了条件: 回答を削除すると履歴から消え、その回答を根拠とする提案が
生成されなくなる。
"""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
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
    SqlThoughtTopicStore,
)
from thought_recall.adapters.web.app import WebDependencies, create_app
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.registration import TopicRegistrationService

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
TOKEN = {"t": "console-secret"}


class StubSuggestions:
    def generate(self, question_id, min_history):
        return None


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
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
    answers = AnswerRecordingService(
        answers=answer_store, topics=topics, schedules=schedules
    )
    deps = WebDependencies(
        links=AnswerLinkIssuer(
            tokens=SqlAnswerLinkTokenStore(database),
            base_url="http://host:8000", ttl=timedelta(hours=12),
        ),
        answers=answers,
        answer_store=answer_store,
        questions=SqlQuestionStore(database),
        topics=topics,
        registration=registration,
        detections=SqlDetectionStore(database),
        suggestions=StubSuggestions(),
        dispatch=None,
        deliveries=SqlDeliveryLogStore(database),
        clock=fixed_clock,
        console_token="console-secret",
        min_suggestion_history=3,
    )
    return {
        "client": TestClient(create_app(deps)), "registration": registration,
        "answers": answers, "answer_store": answer_store, "topics": topics,
        "clock": fixed_clock,
    }


def answered_topic(ctx, body="夕食の献立", answer="和食にする", at=NOW):
    topic = ctx["registration"].register(user_id=USER, body=body).topic
    ctx["answers"].submit(topic_id=topic.id, body=answer, at=at)
    return topic


# --- トピックの一覧・編集・削除（要件 1.4） --------------------------------


def test_登録済みトピックが一覧に現れる(ctx):
    ctx["registration"].register(user_id=USER, body="夕食の献立")

    body = ctx["client"].get("/topics", params=TOKEN).text

    assert "夕食の献立" in body


def test_ページから登録できる(ctx):
    response = ctx["client"].post(
        "/topics", params=TOKEN, data={"body": "明日の予定の振り返り", "desired_period": "今晩"}
    )

    assert response.status_code == 200
    bodies = [t.body for t in ctx["registration"].list_topics(USER)]
    assert "明日の予定の振り返り" in bodies


def test_空の内容の登録は入力を保持して差し戻される(ctx):
    # 要件 1.3: 入力内容を破棄せずに再試行できる状態を維持する
    response = ctx["client"].post("/topics", params=TOKEN, data={"body": "   "})

    assert response.status_code == 400
    assert ctx["registration"].list_topics(USER) == []


def test_ページから編集できる(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    ctx["client"].post(
        f"/topics/{topic.id}/edit", params=TOKEN, data={"body": "夕食の献立を決める"}
    )

    assert [t.body for t in ctx["registration"].list_topics(USER)] == ["夕食の献立を決める"]


def test_空の内容への編集は差し戻される(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    response = ctx["client"].post(
        f"/topics/{topic.id}/edit", params=TOKEN, data={"body": "  "}
    )

    assert response.status_code == 400
    assert [t.body for t in ctx["registration"].list_topics(USER)] == ["夕食の献立"]


def test_ページから削除できる(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    ctx["client"].post(f"/topics/{topic.id}/delete", params=TOKEN)

    assert ctx["registration"].list_topics(USER) == []


def test_トピックの操作もコンソールの到達制御を受ける(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    assert ctx["client"].post(f"/topics/{topic.id}/delete").status_code == 401
    assert ctx["registration"].list_topics(USER) != []


# --- 回答履歴の閲覧（要件 7.3） --------------------------------------------


def test_過去の回答を問いごとに閲覧できる(ctx):
    topic = answered_topic(ctx)

    body = ctx["client"].get(f"/history/{topic.question_id}", params=TOKEN).text

    assert "和食にする" in body


def test_同じ問いへの回答が時系列で並ぶ(ctx):
    first = answered_topic(ctx, answer="さきの回答", at=NOW)
    answered_topic(ctx, answer="あとの回答", at=NOW + timedelta(days=1))

    body = ctx["client"].get(f"/history/{first.question_id}", params=TOKEN).text

    assert body.index("さきの回答") < body.index("あとの回答")


def test_別の問いの回答は混ざらない(ctx):
    dinner = answered_topic(ctx, body="夕食の献立", answer="和食にする")
    answered_topic(ctx, body="明日の予定の振り返り", answer="午前は移動")

    body = ctx["client"].get(f"/history/{dinner.question_id}", params=TOKEN).text

    assert "和食にする" in body
    assert "午前は移動" not in body


def test_存在しない問いの履歴は見つからない(ctx):
    assert ctx["client"].get("/history/存在しない", params=TOKEN).status_code == 404


def test_履歴の閲覧もコンソールの到達制御を受ける(ctx):
    topic = answered_topic(ctx)

    assert ctx["client"].get(f"/history/{topic.question_id}").status_code == 401


# --- 回答の削除（要件 7.4） ------------------------------------------------


def test_指定した回答を削除できる(ctx):
    answered_topic(ctx)
    [answer] = ctx["answer_store"].list_for_user(USER)

    response = ctx["client"].post(f"/answers/{answer.id}/delete", params=TOKEN)

    assert response.status_code == 200
    assert ctx["answer_store"].list_for_user(USER) == []


def test_削除した回答は履歴から消える(ctx):
    topic = answered_topic(ctx)
    [answer] = ctx["answer_store"].list_for_user(USER)

    ctx["client"].post(f"/answers/{answer.id}/delete", params=TOKEN)

    body = ctx["client"].get(f"/history/{topic.question_id}", params=TOKEN).text
    assert "和食にする" not in body


def test_削除した回答は以後の提案生成に使われない(ctx):
    # 提案生成は問い単位の回答履歴を数える（要件 8.1）。
    # 削除がそこへ届かなければ、要件 7.4 は形だけのものになる
    topic = answered_topic(ctx)
    [answer] = ctx["answer_store"].list_for_user(USER)
    assert ctx["answer_store"].count_for_question(topic.question_id) == 1

    ctx["client"].post(f"/answers/{answer.id}/delete", params=TOKEN)

    assert ctx["answer_store"].count_for_question(topic.question_id) == 0
    assert ctx["answer_store"].list_for_question(topic.question_id) == []


def test_存在しない回答の削除は見つからない(ctx):
    assert ctx["client"].post("/answers/存在しない/delete", params=TOKEN).status_code == 404


def test_回答の削除もコンソールの到達制御を受ける(ctx):
    answered_topic(ctx)
    [answer] = ctx["answer_store"].list_for_user(USER)

    assert ctx["client"].post(f"/answers/{answer.id}/delete").status_code == 401
    assert ctx["answer_store"].list_for_user(USER) != []
