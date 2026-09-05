"""回答記録の中核のテスト（タスク 5.1 / 要件 7.1, 7.2, 7.5）。

完了条件: Web と CLI のどちらから記録しても同一の結果になる。

そのために記録の判断をこの層へ集約する。受付経路ごとに判断を持たせると、
片方だけが空入力を弾いたり、片方だけが入力を失ったりする。
"""
from datetime import UTC, datetime, timedelta

import pytest
from tests.support.wiring import timing_registry

from thought_recall.adapters.persistence.repositories import (
    SqlAnswerStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
)
from thought_recall.application.answers import (
    AnswerRecorded,
    AnswerRecordingService,
    AnswerRejected,
)
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.domain.entities import ReminderSchedule, TopicStatus
from thought_recall.domain.values import TimingRationale

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")


@pytest.fixture()
def registration(database, fixed_clock) -> TopicRegistrationService:
    fixed_clock.set(NOW)
    return TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=SqlReminderScheduleStore(database),
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )


@pytest.fixture()
def answers(database) -> SqlAnswerStore:
    return SqlAnswerStore(database)


@pytest.fixture()
def service(database, answers) -> AnswerRecordingService:
    return AnswerRecordingService(
        answers=answers,
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
    )


@pytest.fixture()
def topic(registration, database):
    result = registration.register(user_id=USER, body="夕食の献立")
    SqlReminderScheduleStore(database).save(
        ReminderSchedule(
            topic_id=result.topic.id, user_id=USER,
            scheduled_at=NOW + timedelta(hours=1), rationale=RATIONALE,
        )
    )
    return result.topic


def recorded(result) -> AnswerRecorded:
    assert isinstance(result, AnswerRecorded), f"記録されなかった: {result}"
    return result


# --- 記録（要件 7.1） ------------------------------------------------------


def test_回答内容と対象と回答日時を記録する(service, topic):
    result = recorded(service.submit(topic_id=topic.id, body="和食にする", at=NOW))

    assert result.answer.body == "和食にする"
    assert result.answer.topic_id == topic.id
    assert result.answer.answered_at == NOW


def test_回答した対象は回答済みとして扱われる(service, topic, database):
    service.submit(topic_id=topic.id, body="和食にする", at=NOW)

    assert SqlThoughtTopicStore(database).get(topic.id).status is TopicStatus.ANSWERED


def test_回答した対象は再通知の対象から外れる(service, topic, database):
    service.submit(topic_id=topic.id, body="和食にする", at=NOW)

    assert SqlThoughtTopicStore(database).list_awaiting_reminder(USER) == []


def test_回答すると保留中の予定が取り消される(service, topic, database):
    service.submit(topic_id=topic.id, body="和食にする", at=NOW)

    assert SqlReminderScheduleStore(database).get(topic.id) is None


def test_回答は問いのまとまりにも紐づく(service, topic, answers):
    # 要件 8.1 が問い単位で履歴件数を数えるための前提
    recorded(service.submit(topic_id=topic.id, body="和食にする", at=NOW))

    assert answers.list_for_question(topic.question_id)[0].body == "和食にする"


def test_同じ問いへの複数の回答が問い単位で集まる(service, registration, answers, topic):
    recorded(service.submit(topic_id=topic.id, body="和食にする", at=NOW))
    second = registration.register(user_id=USER, body="夕食の　献立？").topic
    recorded(service.submit(topic_id=second.id, body="洋食にする", at=NOW + timedelta(days=1)))

    assert len(answers.list_for_question(topic.question_id)) == 2


def test_問い単位の履歴は時系列で並ぶ(service, registration, answers, topic):
    # 要件 7.3: 対象の問いごとに時系列で閲覧できること
    second = registration.register(user_id=USER, body="夕食の献立").topic
    recorded(service.submit(topic_id=second.id, body="あとの回答", at=NOW + timedelta(days=1)))
    recorded(service.submit(topic_id=topic.id, body="さきの回答", at=NOW))

    bodies = [a.body for a in answers.list_for_question(topic.question_id)]
    assert bodies == ["さきの回答", "あとの回答"]


# --- 未回答の保持（要件 7.2） ----------------------------------------------


def test_回答しなければ対象は未回答のまま保持される(service, topic, database):
    assert SqlThoughtTopicStore(database).get(topic.id).status is not TopicStatus.ANSWERED
    assert [t.id for t in SqlThoughtTopicStore(database).list_awaiting_reminder(USER)] == [
        topic.id
    ]


def test_回答しなければ予定は残る(service, topic, database):
    assert SqlReminderScheduleStore(database).get(topic.id) is not None


# --- 失敗と入力の保持（要件 7.5） ------------------------------------------


@pytest.mark.parametrize("body", ["", "   ", "　\n"])
def test_内容が空なら記録しない(service, topic, body):
    result = service.submit(topic_id=topic.id, body=body, at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "empty_body"


def test_内容が空でも入力を保持して再試行できる(service, topic):
    result = service.submit(topic_id=topic.id, body="  ", at=NOW)

    assert result.submitted_body == "  "


def test_記録しなかった回答は対象を回答済みにしない(service, topic, database):
    service.submit(topic_id=topic.id, body="  ", at=NOW)

    assert SqlThoughtTopicStore(database).get(topic.id).status is not TopicStatus.ANSWERED


def test_保存に失敗したら記録せず入力を保持する(database, topic):
    failing = AnswerRecordingService(
        answers=_FailingAnswerStore(SqlAnswerStore(database)),
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
    )

    result = failing.submit(topic_id=topic.id, body="和食にする", at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "storage_failure"
    assert result.submitted_body == "和食にする"


def test_保存に失敗したら対象は未回答のまま残る(database, topic):
    # 記録されていないのに回答済みになると、考えごとが黙って消える
    failing = AnswerRecordingService(
        answers=_FailingAnswerStore(SqlAnswerStore(database)),
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
    )

    failing.submit(topic_id=topic.id, body="和食にする", at=NOW)

    assert SqlThoughtTopicStore(database).get(topic.id).awaits_reminder is True
    assert SqlReminderScheduleStore(database).get(topic.id) is not None


def test_存在しない対象への回答は記録しない(service):
    result = service.submit(topic_id="存在しない", body="和食にする", at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "unknown_target"


def test_回答済みの対象への二重送信は上書きしない(service, topic, answers):
    # design.md: 同一トークンへの二重 POST は既に回答済みである旨を返す
    recorded(service.submit(topic_id=topic.id, body="和食にする", at=NOW))

    result = service.submit(topic_id=topic.id, body="やっぱり洋食", at=NOW + timedelta(minutes=1))

    assert isinstance(result, AnswerRejected)
    assert result.reason == "already_answered"
    assert [a.body for a in answers.list_for_question(topic.question_id)] == ["和食にする"]


# --- 判断の集約（完了条件） ------------------------------------------------


def test_受付経路が違っても同じ入力は同じ結果になる(service, topic):
    # Web と CLI は同じサービスを呼ぶ。ここで結果が一意に定まることが、
    # 両経路の一致を保証する唯一の根拠である
    from_web = service.submit(topic_id=topic.id, body="   ", at=NOW)
    from_cli = service.submit(topic_id=topic.id, body="   ", at=NOW)

    assert from_web == from_cli


class _FailingAnswerStore:
    def __init__(self, delegate) -> None:
        self._delegate = delegate

    def add(self, answer):
        raise RuntimeError("書き込みに失敗した")

    def __getattr__(self, name):
        return getattr(self._delegate, name)
