"""回答受付の契約のテスト（要件 7.1, 7.5 / design.md: AnswerIntake）。

受信経路は段階的に差し替わる。モックはローカル Web、次段階は Discord Bot。
その差し替えでアプリケーション層を変えずに済ませることが、この契約を置く
唯一の目的である。実装が契約を満たしていなければ、差し替えは型の助けなしに
行われ、経路ごとに振る舞いが分かれていく。
"""
from datetime import UTC, datetime, timedelta

import pytest
from tests.support.wiring import timing_registry

from thought_recall.adapters.cli_intake import CliAnswerIntake
from thought_recall.adapters.persistence.repositories import (
    SqlAnswerStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
)
from thought_recall.adapters.web.intake import WebAnswerIntake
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
from thought_recall.domain.ports import AnswerIntake

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"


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
    service = AnswerRecordingService(
        answers=answer_store, topics=topics, schedules=schedules
    )
    return {
        "service": service, "registration": registration,
        "answers": answer_store, "clock": fixed_clock,
    }


@pytest.fixture(params=["web", "cli"])
def intake(request, ctx) -> AnswerIntake:
    """両方の受付経路を同じテストにかける。"""
    if request.param == "web":
        return WebAnswerIntake(answers=ctx["service"])
    return CliAnswerIntake(answers=ctx["service"], clock=ctx["clock"])


def make_topic(ctx, body="夕食の献立"):
    return ctx["registration"].register(user_id=USER, body=body).topic


# --- 契約への適合 ----------------------------------------------------------


def test_両方の受付経路が同一の契約を満たす(intake):
    assert isinstance(intake, AnswerIntake)


def test_契約は対象と本文と時刻を受け取る(intake):
    import inspect

    parameters = inspect.signature(intake.submit).parameters

    assert set(parameters) == {"target", "body", "at"}


# --- 同一の振る舞い（要件 7.1） --------------------------------------------


def test_どちらの経路からでも回答が記録される(intake, ctx):
    topic = make_topic(ctx)

    result = intake.submit(target=topic.id, body="和食にする", at=NOW)

    assert isinstance(result, AnswerRecorded)
    assert [a.body for a in ctx["answers"].list_for_user(USER)] == ["和食にする"]


def test_回答日時は渡された時刻になる(intake, ctx):
    topic = make_topic(ctx)
    at = NOW + timedelta(hours=5)

    result = intake.submit(target=topic.id, body="和食にする", at=at)

    assert result.answer.answered_at == at


@pytest.mark.parametrize("body", ["", "   "])
def test_どちらの経路でも空の回答は拒否され入力が保持される(intake, ctx, body):
    topic = make_topic(ctx)

    result = intake.submit(target=topic.id, body=body, at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "empty_body"
    assert result.submitted_body == body


def test_どちらの経路でも未知の対象は拒否される(intake):
    result = intake.submit(target="存在しない", body="和食にする", at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "unknown_target"


def test_どちらの経路でも二重の回答は上書きしない(intake, ctx):
    topic = make_topic(ctx)
    intake.submit(target=topic.id, body="和食にする", at=NOW)

    result = intake.submit(target=topic.id, body="やっぱり洋食", at=NOW)

    assert isinstance(result, AnswerRejected)
    assert result.reason == "already_answered"
    assert [a.body for a in ctx["answers"].list_for_user(USER)] == ["和食にする"]


def test_どちらの経路でも保存失敗で入力が保持される(request, ctx, database):
    class FailingAnswerStore:
        def __init__(self, delegate):
            self._delegate = delegate

        def add(self, answer):
            raise RuntimeError("書き込みに失敗した")

        def __getattr__(self, name):
            return getattr(self._delegate, name)

    failing = AnswerRecordingService(
        answers=FailingAnswerStore(ctx["answers"]),
        topics=SqlThoughtTopicStore(database),
        schedules=SqlReminderScheduleStore(database),
    )
    topic = make_topic(ctx)

    for candidate in (
        WebAnswerIntake(answers=failing),
        CliAnswerIntake(answers=failing, clock=ctx["clock"]),
    ):
        result = candidate.submit(target=topic.id, body="和食にする", at=NOW)
        assert isinstance(result, AnswerRejected)
        assert result.reason == "storage_failure"
        assert result.submitted_body == "和食にする"


def test_受付経路が違っても結果が一致する(ctx):
    # 完了条件そのもの（タスク 5.1）。同じ入力に同じ結果が返ること
    topic = make_topic(ctx)
    web = WebAnswerIntake(answers=ctx["service"])
    cli = CliAnswerIntake(answers=ctx["service"], clock=ctx["clock"])

    from_web = web.submit(target=topic.id, body="  ", at=NOW)
    from_cli = cli.submit(target=topic.id, body="  ", at=NOW)

    assert from_web == from_cli
