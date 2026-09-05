"""予定の提示・変更と提案の採否のテスト（要件 2.1, 2.4, 2.6, 8.4, 8.5）。

いずれもアプリケーション層には実装があるのに、利用者から到達する経路が
なかったものである。実装があっても呼べなければ、要件は満たされていない。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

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
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.suggestion import SuggestionGenerator
from thought_recall.domain.values import Answer

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京 12:00
USER = "u1"
TOKEN = {"t": "console-secret"}


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
    overrides = SqlScheduleOverrideStore(database)
    feedback = SqlSuggestionFeedbackStore(database)
    suggestions = SuggestionGenerator(answers=answer_store, feedback=feedback)
    registration = TopicRegistrationService(
        topics=topics,
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=schedules, overrides=overrides,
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
        suggestions=suggestions,
        dispatch=None,
        deliveries=SqlDeliveryLogStore(database),
        clock=fixed_clock,
        console_token="console-secret",
        min_suggestion_history=3,
        schedules=schedules,
        timezone=TOKYO,
        overrides=overrides,
        feedback=feedback,
    )
    return {
        "client": TestClient(create_app(deps)), "registration": registration,
        "schedules": schedules, "overrides": overrides, "answers": answer_store,
        "feedback": feedback, "suggestions": suggestions,
    }


# --- 予定時刻の提示（要件 2.1, 2.4） ---------------------------------------


def test_一覧に再通知予定時刻が表示される(ctx):
    ctx["registration"].register(user_id=USER, body="夕食の献立")

    body = ctx["client"].get("/topics", params=TOKEN).text

    assert "2026-09-05 20:00" in body, "予定時刻が利用者ローカル時刻で示されていない"


def test_一覧に予定時刻の根拠が表示される(ctx):
    ctx["registration"].register(user_id=USER, body="夕食の献立")

    body = ctx["client"].get("/topics", params=TOKEN).text

    assert "既定ルール" in body


# --- 予定時刻の変更（要件 2.6） --------------------------------------------


def test_ページから予定時刻を変更できる(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    response = ctx["client"].post(
        f"/topics/{topic.id}/reschedule", params=TOKEN,
        data={"scheduled_at": "2026-09-07T21:30"},
    )

    assert response.status_code == 200
    changed = ctx["schedules"].get(topic.id).scheduled_at.astimezone(TOKYO)
    assert (changed.year, changed.month, changed.day, changed.hour, changed.minute) == (
        2026, 9, 7, 21, 30
    )


def test_変更した時刻は利用者ローカル時刻として解釈される(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    ctx["client"].post(
        f"/topics/{topic.id}/reschedule", params=TOKEN,
        data={"scheduled_at": "2026-09-07T21:30"},
    )

    assert ctx["schedules"].get(topic.id).scheduled_at == datetime(
        2026, 9, 7, 12, 30, tzinfo=UTC
    )


def test_変更が履歴として記録される(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    ctx["client"].post(
        f"/topics/{topic.id}/reschedule", params=TOKEN,
        data={"scheduled_at": "2026-09-07T21:30"},
    )

    [record] = ctx["overrides"].list_for_topic(topic.id)
    assert record.at == NOW


def test_過去の時刻への変更は差し戻される(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    before = ctx["schedules"].get(topic.id).scheduled_at

    response = ctx["client"].post(
        f"/topics/{topic.id}/reschedule", params=TOKEN,
        data={"scheduled_at": "2020-01-01T09:00"},
    )

    assert response.status_code == 400
    assert ctx["schedules"].get(topic.id).scheduled_at == before


def test_解釈できない時刻は差し戻される(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    response = ctx["client"].post(
        f"/topics/{topic.id}/reschedule", params=TOKEN, data={"scheduled_at": "あした"}
    )

    assert response.status_code == 400


def test_予定の変更もコンソールの到達制御を受ける(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    before = ctx["schedules"].get(topic.id).scheduled_at

    response = ctx["client"].post(
        f"/topics/{topic.id}/reschedule", data={"scheduled_at": "2026-09-07T21:30"}
    )

    assert response.status_code == 401
    assert ctx["schedules"].get(topic.id).scheduled_at == before


def test_変更の導線が一覧に現れる(ctx):
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic

    body = ctx["client"].get("/topics", params=TOKEN).text

    assert f"/topics/{topic.id}/reschedule" in body


# --- 提案の採否（要件 8.4, 8.5） -------------------------------------------


def seed_suggestion(ctx, question_id="q1"):
    for index in range(3):
        ctx["answers"].add(
            Answer(
                id=f"a{index}", user_id=USER, topic_id=f"t{index}",
                question_id=question_id, body="和食にする",
                answered_at=NOW + timedelta(days=index),
            )
        )
    return ctx["suggestions"].generate(question_id, min_history=3)


def test_提案を採用した結果が記録される(ctx):
    suggestion = seed_suggestion(ctx)

    response = ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params=TOKEN,
        data={"question_id": "q1", "accepted": "true"},
    )

    assert response.status_code == 200
    [record] = ctx["feedback"].list_for_user(USER)
    assert record.accepted is True
    assert record.suggestion_id == suggestion.id


def test_提案を却下した結果が記録される(ctx):
    suggestion = seed_suggestion(ctx)

    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params=TOKEN,
        data={"question_id": "q1", "accepted": "false"},
    )

    assert ctx["feedback"].list_for_user(USER)[0].accepted is False


def test_却下した提案は以後の生成に使われない(ctx):
    # 要件 8.5: 採否を以後の提案生成における入力として用いる
    suggestion = seed_suggestion(ctx)

    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params=TOKEN,
        data={"question_id": "q1", "accepted": "false"},
    )

    assert ctx["suggestions"].generate("q1", min_history=3) is None


def test_採否の記録もコンソールの到達制御を受ける(ctx):
    suggestion = seed_suggestion(ctx)

    response = ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback",
        data={"question_id": "q1", "accepted": "true"},
    )

    assert response.status_code == 401
    assert ctx["feedback"].list_for_user(USER) == []


def test_採否の導線が回答ページに現れる(ctx, database):
    # 要件 8.4: 採用しない選択を取れる形で提示する
    from thought_recall.adapters.link_issuer import AnswerLinkIssuer

    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    for index in range(3):
        ctx["answers"].add(
            Answer(
                id=f"h{index}", user_id=USER, topic_id=topic.id,
                question_id=topic.question_id, body="和食にする",
                answered_at=NOW + timedelta(days=index),
            )
        )
    issuer = AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database),
        base_url="http://host:8000", ttl=timedelta(hours=12),
    )
    link = issuer.issue(delivery_id="d1", user_id=USER, topic_ids=[topic.id], now=NOW)

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert "/feedback" in body
    # 文言ではなく、採用と却下の双方が取れることを見る。要件 8.4 が求めるのは
    # 「採用しない選択を取れること」であって、特定の言い回しではない
    assert 'name="accepted" value="true"' in body
    assert 'name="accepted" value="false"' in body
    # 採用はその対象への回答になるため、どの対象かが画面から届く必要がある
    assert 'name="topic_id"' in body


# --- 採用はその本文で答えること（要件 8.1, 8.4, 8.5） ----------------------


def link_for(ctx, database, topic_id):
    issuer = AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database),
        base_url="http://host:8000", ttl=timedelta(hours=12),
    )
    return issuer.issue(delivery_id="d1", user_id=USER, topic_ids=[topic_id], now=NOW)


def seed_answerable(ctx, database):
    """答えられる対象と、候補が出るだけの履歴を用意する。"""
    topic = ctx["registration"].register(user_id=USER, body="夕食の献立").topic
    for index in range(3):
        ctx["answers"].add(
            Answer(
                id=f"h{index}", user_id=USER, topic_id=f"past{index}",
                question_id=topic.question_id, body="和食にする",
                answered_at=NOW + timedelta(days=index),
            )
        )
    suggestion = ctx["suggestions"].generate(topic.question_id, min_history=3)
    return topic, suggestion, link_for(ctx, database, topic.id)


def test_採用すると候補が回答として記録される(ctx, database):
    # 採否だけを記録して回答を残さないと、候補に同意した直後に同じ内容を
    # 書き写すことになる。それは要件8 が減らそうとした手間そのものである
    topic, suggestion, link = seed_answerable(ctx, database)

    response = ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert response.status_code == 200
    recorded = [a for a in ctx["answers"].list_for_question(topic.question_id)
                if a.topic_id == topic.id]
    # 記録されるのは候補の言い回しではなく、それが提案している回答である。
    # 言い回しを残すと、次回の候補がそれを元に作られて入れ子になる
    assert [a.body for a in recorded] == [suggestion.answer_body]
    assert suggestion.answer_body == "和食にする"


def test_採用した対象は回答済みになる(ctx, database):
    topic, suggestion, link = seed_answerable(ctx, database)

    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert str(ctx["registration"].list_topics(USER)[0].status) == "answered"


def test_採用の採否も併せて記録される(ctx, database):
    topic, suggestion, link = seed_answerable(ctx, database)

    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert ctx["feedback"].list_for_user(USER)[0].accepted is True


def test_採用のあと同じリンクでは回答できない(ctx, database):
    # 記録できた後に入口を閉じる。二重に答えを積ませない
    topic, suggestion, link = seed_answerable(ctx, database)
    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert ctx["client"].get(f"/answer/{link.token}").status_code == 410


def test_却下では回答を記録しない(ctx, database):
    # 却下しても自分の言葉で答える余地は残さなければならない
    topic, suggestion, link = seed_answerable(ctx, database)

    response = ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "false"},
    )

    assert response.status_code == 200
    assert [a for a in ctx["answers"].list_for_question(topic.question_id)
            if a.topic_id == topic.id] == []


def test_却下したあとも回答フォームへ戻れる(ctx, database):
    topic, suggestion, link = seed_answerable(ctx, database)

    body = ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "false"},
    ).text

    assert f"/answer/{link.token}" in body


def test_回答リンクを持たない採用は回答を作らない(ctx, database):
    # コンソールからの採否は記録だけを行う。対象が定まらないため
    topic, suggestion, _ = seed_answerable(ctx, database)

    ctx["client"].post(
        f"/suggestions/{suggestion.id}/feedback", params=TOKEN,
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert [a for a in ctx["answers"].list_for_question(topic.question_id)
            if a.topic_id == topic.id] == []


def test_候補が入れ替わっていれば記録しない(ctx, database):
    # 送られてきた識別子と、いま生成される候補が食い違うなら、利用者が
    # 見たものと記録されるものが別になる
    topic, _, link = seed_answerable(ctx, database)

    response = ctx["client"].post(
        "/suggestions/stale-id/feedback", params={"a": link.token},
        data={"question_id": topic.question_id, "topic_id": topic.id, "accepted": "true"},
    )

    assert response.status_code == 409
    assert [a for a in ctx["answers"].list_for_question(topic.question_id)
            if a.topic_id == topic.id] == []
