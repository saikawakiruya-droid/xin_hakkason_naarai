"""ローカル Web サーバーと回答ページのテスト（タスク 5.2 / 要件 3.2, 7.1, 7.5, 9.1）。

完了条件: 同一ネットワークの別端末からリンクを開いて回答でき、その回答が記録される。

自動テストで別端末は用意できないため、ここでは (a) 到達制御が
トークンだけに依存すること、(b) 待ち受けが LAN へ開かれること、
(c) 回答が記録されることの3点に分けて検証する。

HTTP 層のテストはテストクライアントで行い、業務判断のテストは
アプリケーション層に置く（steering: tech.md）。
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
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.adapters.web.app import WebDependencies, create_app
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.domain.entities import ReminderSchedule
from thought_recall.domain.values import (
    DetectionEvidence,
    DetectionRecord,
    Suggestion,
    SuggestionBasis,
    TimingRationale,
)

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
CONSOLE_TOKEN = "console-secret"
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")


class StubSuggestions:
    def __init__(self, by_question=None) -> None:
        self._by_question = by_question or {}

    def generate(self, question_id, min_history):
        return self._by_question.get(question_id)


class StubDeferrer:
    """後回しの受け口。Web 層が業務判断を持たないことを確かめるための記録役。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def defer(self, topic_id, *, now):
        self.calls.append((topic_id, now))


@pytest.fixture()
def ctx(database, fixed_clock):
    fixed_clock.set(NOW)
    topics = SqlThoughtTopicStore(database)
    schedules = SqlReminderScheduleStore(database)
    answer_store = SqlAnswerStore(database)
    detections = SqlDetectionStore(database)
    links = AnswerLinkIssuer(
        tokens=SqlAnswerLinkTokenStore(database),
        base_url="http://192.168.1.20:8000",
        ttl=timedelta(hours=12),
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
    SqlUserPreferencesStore(database)
    deferrer = StubDeferrer()
    suggestions = StubSuggestions()
    deps = WebDependencies(
        links=links,
        answers=AnswerRecordingService(
            answers=answer_store, topics=topics, schedules=schedules
        ),
        answer_store=answer_store,
        questions=SqlQuestionStore(database),
        topics=topics,
        registration=registration,
        detections=detections,
        suggestions=suggestions,
        dispatch=deferrer,
        deliveries=SqlDeliveryLogStore(database),
        clock=fixed_clock,
        console_token=CONSOLE_TOKEN,
        min_suggestion_history=3,
    )
    return {
        "client": TestClient(create_app(deps)), "links": links, "topics": topics,
        "schedules": schedules, "registration": registration, "answers": answer_store,
        "detections": detections, "suggestions": suggestions, "deferrer": deferrer,
        "database": database, "deps": deps,
    }


def make_topic(ctx, body="夕食の献立"):
    topic = ctx["registration"].register(user_id=USER, body=body).topic
    ctx["schedules"].save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=NOW + timedelta(hours=1), rationale=RATIONALE,
        )
    )
    return topic


def issue(ctx, topic, delivery_id="d1"):
    return ctx["links"].issue(
        delivery_id=delivery_id, user_id=USER, topic_ids=[topic.id], now=NOW
    )


# --- 到達制御（要件 9.1） --------------------------------------------------


def test_有効なトークンで回答ページに到達できる(ctx):
    link = issue(ctx, make_topic(ctx))

    response = ctx["client"].get(f"/answer/{link.token}")

    assert response.status_code == 200


def test_未知のトークンは拒否される(ctx):
    response = ctx["client"].get("/answer/存在しないトークン")

    assert response.status_code == 404


def test_失効したトークンは拒否される(ctx):
    link = issue(ctx, make_topic(ctx))
    ctx["links"].consume(link.token, now=NOW)

    response = ctx["client"].get(f"/answer/{link.token}")

    assert response.status_code == 410


def test_有効期限を過ぎたトークンは拒否される(ctx, fixed_clock):
    link = issue(ctx, make_topic(ctx))
    fixed_clock.set(NOW + timedelta(hours=13))

    response = ctx["client"].get(f"/answer/{link.token}")

    assert response.status_code == 410


def test_トークンのない入口は存在しない(ctx):
    # LAN 内の他者が到達しうる以上、素通りできる画面を作らない
    assert ctx["client"].get("/answer/").status_code in (404, 405)
    assert ctx["client"].get("/answer").status_code in (404, 405)


def test_コンソール画面はトークンなしでは到達できない(ctx):
    assert ctx["client"].get("/topics").status_code == 401


def test_誤ったコンソールトークンでは到達できない(ctx):
    assert ctx["client"].get("/topics", params={"t": "違う"}).status_code == 401


def test_正しいコンソールトークンで到達できる(ctx):
    assert ctx["client"].get("/topics", params={"t": CONSOLE_TOKEN}).status_code == 200


# --- 回答ページの表示（要件 7.1, 4.4, 8.2） --------------------------------


def test_対象の問いが表示される(ctx):
    link = issue(ctx, make_topic(ctx, "夕食の献立"))

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert "夕食の献立" in body


def test_回答フォームが表示される(ctx):
    link = issue(ctx, make_topic(ctx))

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert "<form" in body
    assert f"/answer/{link.token}" in body


def test_検出根拠が表示される(ctx):
    # 通知本文には載せず、ここで提示する（要件 4.4）
    topic = make_topic(ctx)
    ctx["detections"].save(
        DetectionRecord(
            id="det1", user_id=USER, question_id=topic.question_id,
            evidence=DetectionEvidence(
                occurrence_count=7, representative_local_hour=19,
                period_start=NOW - timedelta(days=30), period_end=NOW,
            ),
            suppressed=False, created_at=NOW,
        )
    )
    link = issue(ctx, topic)

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert "7" in body and "19" in body


def test_提案とその根拠が表示される(ctx):
    topic = make_topic(ctx)
    ctx["suggestions"]._by_question[topic.question_id] = Suggestion(
        id="s1", question_id=topic.question_id, text="前回と同じ和食はどうか",
        answer_body="和食にする",
        basis=SuggestionBasis(answer_ids=("a1",), summary="過去3件の回答から"),
    )
    link = issue(ctx, topic)

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert "前回と同じ和食はどうか" in body
    assert "過去3件の回答から" in body


def test_提案がなければ問いのみを提示する(ctx):
    # 要件 8.3: 履歴が不足する場合。これは失敗ではない
    link = issue(ctx, make_topic(ctx, "夕食の献立"))

    response = ctx["client"].get(f"/answer/{link.token}")

    assert response.status_code == 200
    assert "夕食の献立" in response.text


# --- 回答の記録（要件 7.1, 7.5） -------------------------------------------


def test_回答を送信すると記録される(ctx):
    topic = make_topic(ctx)
    link = issue(ctx, topic)

    response = ctx["client"].post(f"/answer/{link.token}", data={"body": "和食にする"})

    assert response.status_code == 200
    assert [a.body for a in ctx["answers"].list_for_user(USER)] == ["和食にする"]


def test_回答するとトークンが失効する(ctx):
    link = issue(ctx, make_topic(ctx))
    ctx["client"].post(f"/answer/{link.token}", data={"body": "和食にする"})

    assert ctx["client"].get(f"/answer/{link.token}").status_code == 410


def test_同一トークンへの二重送信は上書きせず回答済みを返す(ctx):
    link = issue(ctx, make_topic(ctx))
    ctx["client"].post(f"/answer/{link.token}", data={"body": "和食にする"})

    response = ctx["client"].post(f"/answer/{link.token}", data={"body": "やっぱり洋食"})

    assert response.status_code == 410
    assert [a.body for a in ctx["answers"].list_for_user(USER)] == ["和食にする"]


def test_空の回答は記録されず入力欄が再表示される(ctx):
    link = issue(ctx, make_topic(ctx))

    response = ctx["client"].post(f"/answer/{link.token}", data={"body": "   "})

    assert response.status_code == 400
    assert "<form" in response.text
    assert ctx["answers"].list_for_user(USER) == []


def test_空の回答ではトークンが失効しない(ctx):
    link = issue(ctx, make_topic(ctx))
    ctx["client"].post(f"/answer/{link.token}", data={"body": "   "})

    assert ctx["client"].get(f"/answer/{link.token}").status_code == 200


def test_保存に失敗したら入力内容をフォームに再表示する(database, fixed_clock, ctx):
    # 要件 7.5: 保存されていないことを伝え、入力を保持したまま再試行できる
    class FailingAnswerStore:
        def __init__(self, delegate):
            self._delegate = delegate

        def add(self, answer):
            raise RuntimeError("書き込みに失敗した")

        def __getattr__(self, name):
            return getattr(self._delegate, name)

    deps = ctx["deps"]
    deps.answers = AnswerRecordingService(
        answers=FailingAnswerStore(SqlAnswerStore(database)),
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
    )
    client = TestClient(create_app(deps))
    link = issue(ctx, make_topic(ctx))

    response = client.post(f"/answer/{link.token}", data={"body": "和食にする"})

    assert response.status_code == 500
    assert "和食にする" in response.text, "入力が失われている"


def test_失効したトークンへの回答は記録されない(ctx):
    link = issue(ctx, make_topic(ctx))
    ctx["links"].consume(link.token, now=NOW)

    response = ctx["client"].post(f"/answer/{link.token}", data={"body": "和食にする"})

    assert response.status_code == 410
    assert ctx["answers"].list_for_user(USER) == []


# --- 後回し（要件 3.2） ----------------------------------------------------


def test_ページ上から後回しにできる(ctx):
    topic = make_topic(ctx)
    link = issue(ctx, topic)

    response = ctx["client"].post(f"/answer/{link.token}/defer")

    assert response.status_code == 200
    assert ctx["deferrer"].calls == [(topic.id, NOW)]


def test_後回しの操作もトークンの到達制御を受ける(ctx):
    assert ctx["client"].post("/answer/未知のトークン/defer").status_code == 404


def test_後回しの導線が回答ページに現れる(ctx):
    link = issue(ctx, make_topic(ctx))

    body = ctx["client"].get(f"/answer/{link.token}").text

    assert f"/answer/{link.token}/defer" in body


# --- 待ち受け --------------------------------------------------------------


def test_既定の待ち受けは自分以外の端末へ開かれる():
    # 通知を見る端末と回答する端末が一致しないことが、Web を選んだ理由である
    from thought_recall.config import DEFAULT_BIND_HOST

    assert DEFAULT_BIND_HOST == "0.0.0.0"
