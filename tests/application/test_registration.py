"""思考トピックの登録・一覧・編集・削除のテスト（タスク 2.3 / 要件 1.1-1.5, 3.3）。

完了条件: 登録したトピックが一覧に現れ、編集・削除・終了が反映され、
保存失敗時に入力が失われない。
"""
from datetime import UTC, datetime, timedelta

import pytest
from tests.support.wiring import timing_registry

from thought_recall.adapters.persistence.repositories import (
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
)
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.registration import (
    RegistrationAccepted,
    RegistrationRejected,
    TopicRegistrationService,
)
from thought_recall.domain.entities import TopicStatus

USER = "u1"


@pytest.fixture()
def service(database, fixed_clock) -> TopicRegistrationService:
    return TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database),
            normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(),
            clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=SqlReminderScheduleStore(database),
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )


def accepted(result) -> RegistrationAccepted:
    assert isinstance(result, RegistrationAccepted), f"登録が拒否された: {result}"
    return result


# --- 登録（要件 1.1, 1.2） -------------------------------------------------


def test_内容と登録日時と登録者を保存する(service, fixed_clock):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    assert topic.body == "夕食の献立"
    assert topic.user_id == USER
    assert topic.created_at == fixed_clock.now()
    assert topic.status is TopicStatus.PENDING


def test_登録日時は注入された時刻源から取る(service, fixed_clock):
    # 実行時刻に依存する登録日時を許さない（steering: testing.md）
    fixed_clock.set(datetime(2027, 1, 15, 22, 30, tzinfo=UTC))

    topic = accepted(service.register(user_id=USER, body="明日の予定の振り返り")).topic

    assert topic.created_at == datetime(2027, 1, 15, 22, 30, tzinfo=UTC)


def test_正規化された問いと紐づける(service, database):
    first = accepted(service.register(user_id=USER, body="夕食の献立")).topic
    second = accepted(service.register(user_id=USER, body="夕食の　献立？")).topic

    assert first.question_id == second.question_id
    assert len(SqlQuestionStore(database).list_all()) == 1


def test_異なる問いは異なるまとまりに紐づく(service):
    dinner = accepted(service.register(user_id=USER, body="夕食の献立")).topic
    plan = accepted(service.register(user_id=USER, body="明日の予定の振り返り")).topic

    assert dinner.question_id != plan.question_id


def test_希望する再通知時期を優先条件として保持する(service):
    # 要件 1.2: 以後の時刻決定における優先条件（要件 2.2 が参照する）
    topic = accepted(
        service.register(user_id=USER, body="旅行の計画", desired_period="来週")
    ).topic

    assert topic.desired_period == "来週"


def test_希望する再通知時期は任意である(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    assert topic.desired_period is None


# --- 登録の失敗と入力の保持（要件 1.3） ------------------------------------


@pytest.mark.parametrize("body", ["", "   ", "　\n\t ", "？？？"])
def test_内容が空なら登録を成立させない(service, body):
    result = service.register(user_id=USER, body=body)

    assert isinstance(result, RegistrationRejected)
    assert result.reason == "empty_body"


def test_内容が空でも入力内容を保持して再試行できる(service):
    result = service.register(user_id=USER, body="  ", desired_period="今晩")

    assert result.submitted_body == "  "
    assert result.submitted_desired_period == "今晩"


def test_内容が空なら一覧に現れない(service):
    service.register(user_id=USER, body="   ")

    assert service.list_topics(USER) == []


def test_保存に失敗したら登録を成立させず入力を保持する(database, fixed_clock):
    failing = TopicRegistrationService(
        topics=_FailingTopicStore(SqlThoughtTopicStore(database)),
        questions=QuestionResolver(
            store=SqlQuestionStore(database),
            normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(),
            clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=SqlReminderScheduleStore(database),
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )

    result = failing.register(user_id=USER, body="夕食の献立", desired_period="今晩")

    assert isinstance(result, RegistrationRejected)
    assert result.reason == "storage_failure"
    assert result.submitted_body == "夕食の献立"
    assert result.submitted_desired_period == "今晩"


def test_保存に失敗したトピックは一覧に現れない(database, fixed_clock):
    store = SqlThoughtTopicStore(database)
    failing = TopicRegistrationService(
        topics=_FailingTopicStore(store),
        questions=QuestionResolver(
            store=SqlQuestionStore(database),
            normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(),
            clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=SqlReminderScheduleStore(database),
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )

    failing.register(user_id=USER, body="夕食の献立")

    assert store.list_for_user(USER) == []


# --- 一覧・編集・削除（要件 1.4） ------------------------------------------


def test_登録したトピックが登録順に一覧へ現れる(service, fixed_clock):
    accepted(service.register(user_id=USER, body="夕食の献立"))
    fixed_clock.advance(timedelta(minutes=5))
    accepted(service.register(user_id=USER, body="明日の予定の振り返り"))

    bodies = [t.body for t in service.list_topics(USER)]

    assert bodies == ["夕食の献立", "明日の予定の振り返り"]


def test_同一時刻の登録でも一覧の順序は安定する(service):
    # 登録時刻が同一のとき順序は識別子で決まる。登録順にはならないが、
    # 読み直すたびに入れ替わることはない。一覧は利用者が繰り返し見るため、
    # 順序が揺れないことを保証する
    accepted(service.register(user_id=USER, body="夕食の献立"))
    accepted(service.register(user_id=USER, body="明日の予定の振り返り"))

    first = [t.id for t in service.list_topics(USER)]
    second = [t.id for t in service.list_topics(USER)]

    assert first == second


def test_一覧は利用者ごとに分かれる(service):
    accepted(service.register(user_id=USER, body="夕食の献立"))
    accepted(service.register(user_id="u2", body="他人の考えごと"))

    assert [t.body for t in service.list_topics(USER)] == ["夕食の献立"]


def test_編集が一覧に反映される(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    accepted(service.edit(topic.id, body="夕食の献立を決める"))

    assert [t.body for t in service.list_topics(USER)] == ["夕食の献立を決める"]


def test_編集すると紐づく問いも取り直される(service):
    # 内容が変われば同一視の結果も変わる。古い問いに紐づいたままだと検出が誤る
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    edited = accepted(service.edit(topic.id, body="明日の予定の振り返り")).topic

    assert edited.question_id != topic.question_id


def test_内容が空になる編集は成立させない(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    result = service.edit(topic.id, body="   ")

    assert isinstance(result, RegistrationRejected)
    assert result.submitted_body == "   "
    assert service.list_topics(USER)[0].body == "夕食の献立"


def test_削除が一覧に反映される(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    service.delete(topic.id)

    assert service.list_topics(USER) == []


# --- 再通知対象としての保持（要件 1.5, 3.3） -------------------------------


def test_未回答かつ終了されていないトピックは再通知対象として保持される(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    assert [t.id for t in service.list_awaiting_reminder(USER)] == [topic.id]


def test_終了したトピックは再通知対象から外れる(service):
    # 要件 3.3: 以後そのトピックの再通知を行わない
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    closed = service.close(topic.id)

    assert closed.status is TopicStatus.CLOSED
    assert service.list_awaiting_reminder(USER) == []


def test_終了したトピックも一覧には残る(service):
    # 再通知は止めるが、記録は消さない。削除（要件 1.4）とは別の操作である
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    service.close(topic.id)

    assert [t.id for t in service.list_topics(USER)] == [topic.id]


def test_回答済みのトピックは再通知対象から外れる(service):
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    service.mark_status(topic.id, TopicStatus.ANSWERED)

    assert service.list_awaiting_reminder(USER) == []


def test_配信済みのトピックは回答されるまで再通知対象に留まる(service):
    # 要件 1.5: 未回答である限り保持し続ける
    topic = accepted(service.register(user_id=USER, body="夕食の献立")).topic

    service.mark_status(topic.id, TopicStatus.NOTIFIED)

    assert [t.id for t in service.list_awaiting_reminder(USER)] == [topic.id]


class _FailingTopicStore:
    """保存だけが失敗する差し替え実装。

    保存失敗は要件 1.3 が明示する経路であり、正常系と同等に検証する
    （steering: testing.md「エラー経路」）。
    """

    def __init__(self, delegate) -> None:
        self._delegate = delegate

    def add(self, topic):
        raise RuntimeError("書き込みに失敗した")

    def __getattr__(self, name):
        return getattr(self._delegate, name)
