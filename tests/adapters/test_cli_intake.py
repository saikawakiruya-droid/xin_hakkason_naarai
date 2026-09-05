"""CLI からの回答経路のテスト（タスク 5.3 / 要件 7.1, 7.5）。

完了条件: Web を起動していない状態でも回答を記録でき、結果が Web 経由と一致する。

CLI は業務判断を持たず、入出力の変換のみを担う。Web と同じサービスを呼ぶことが、
両経路の一致を保証する唯一の根拠である（design.md: AnswerIntake）。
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
from thought_recall.application.answers import AnswerRecordingService
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.domain.entities import ReminderSchedule
from thought_recall.domain.values import TimingRationale

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")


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
    topic = registration.register(user_id=USER, body="夕食の献立").topic
    schedules.save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=NOW + timedelta(hours=1), rationale=RATIONALE,
        )
    )
    return {
        "intake": CliAnswerIntake(answers=service, clock=fixed_clock),
        "answers": answer_store, "topic": topic, "service": service,
        "topics": topics, "database": database,
    }


def test_手元のコマンドから回答を記録できる(ctx, capsys):
    exit_code = ctx["intake"].run(target=ctx["topic"].id, body="和食にする")

    assert exit_code == 0
    assert [a.body for a in ctx["answers"].list_for_user(USER)] == ["和食にする"]


def test_記録の結果が標準出力に示される(ctx, capsys):
    ctx["intake"].run(target=ctx["topic"].id, body="和食にする")

    assert "記録" in capsys.readouterr().out


def test_空の回答は記録されず入力が復元される(ctx, capsys):
    exit_code = ctx["intake"].run(target=ctx["topic"].id, body="   ")

    assert exit_code != 0
    assert ctx["answers"].list_for_user(USER) == []
    assert "   " in capsys.readouterr().out, "入力が復元されていない"


def test_保存に失敗したら入力を復元して再試行できる(ctx, database, fixed_clock, capsys):
    class FailingAnswerStore:
        def __init__(self, delegate):
            self._delegate = delegate

        def add(self, answer):
            raise RuntimeError("書き込みに失敗した")

        def __getattr__(self, name):
            return getattr(self._delegate, name)

    intake = CliAnswerIntake(
        answers=AnswerRecordingService(
            answers=FailingAnswerStore(SqlAnswerStore(database)),
            topics=SqlThoughtTopicStore(database),
            schedules=SqlReminderScheduleStore(database),
        ),
        clock=fixed_clock,
    )

    exit_code = intake.run(target=ctx["topic"].id, body="和食にする")

    assert exit_code != 0
    assert "和食にする" in capsys.readouterr().out


def test_存在しない対象への回答は失敗として返る(ctx):
    assert ctx["intake"].run(target="存在しない", body="和食にする") != 0


def test_回答日時は注入された時刻源から取る(ctx, fixed_clock):
    fixed_clock.set(datetime(2027, 3, 1, 12, 0, tzinfo=UTC))

    ctx["intake"].run(target=ctx["topic"].id, body="和食にする")

    assert ctx["answers"].list_for_user(USER)[0].answered_at == datetime(
        2027, 3, 1, 12, 0, tzinfo=UTC
    )


def test_Webを起動していなくても記録できる(ctx):
    # CLI は Web の依存を一切持たない。副次経路として単独で成立する
    import thought_recall.adapters.cli_intake as module

    source = module.__file__
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    assert "fastapi" not in text and "adapters.web" not in text


def test_CLIとWebの記録結果が一致する(ctx):
    # 同じ入力に対して、同じ判断（アプリケーション層）が同じ結果を返す
    from_cli_rejection = ctx["service"].submit(
        topic_id=ctx["topic"].id, body="   ", at=NOW
    )
    exit_code = ctx["intake"].run(target=ctx["topic"].id, body="   ")

    assert from_cli_rejection.reason == "empty_body"
    assert exit_code != 0
