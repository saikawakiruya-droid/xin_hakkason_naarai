"""登録時の予定時刻の決定のテスト（要件 2.1, 2.4, 1.5）。

要件 2.1 は「思考トピックが登録されたとき、次回の再通知予定時刻を決定し、
その予定時刻を利用者が確認できる形で提示する」ことを求める。

登録が予定を作らなければ、そのトピックは配信の対象一覧に一度も現れない。
テストで別途予定を置けば通しの検証は通ってしまうため、**登録という入口が
予定を作ること自体**をここで確かめる。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.support.wiring import seed_preferences, timing_registry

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
    TopicRegistrationService,
)

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)  # 東京 12:00
USER = "u1"


@pytest.fixture()
def schedules(database) -> SqlReminderScheduleStore:
    return SqlReminderScheduleStore(database)


@pytest.fixture()
def service(database, fixed_clock, schedules) -> TopicRegistrationService:
    fixed_clock.set(NOW)
    return TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=schedules,
        overrides=SqlScheduleOverrideStore(database),
        timing=timing_registry(database, fixed_clock),
    )


# --- 登録が予定を作る（要件 2.1） ------------------------------------------


def test_登録すると再通知予定が作られる(service, schedules):
    topic = service.register(user_id=USER, body="夕食の献立").topic

    assert schedules.get(topic.id) is not None


def test_登録した予定は配信の対象一覧に現れる(service, schedules):
    # これがなければ、登録したトピックは永久に配信されない
    service.register(user_id=USER, body="夕食の献立")

    assert schedules.list_due(NOW + timedelta(days=2)) != []


def test_決定された予定時刻が結果として返る(service):
    # 要件 2.1: 予定時刻を利用者が確認できる形で提示する
    result = service.register(user_id=USER, body="夕食の献立")

    assert isinstance(result, RegistrationAccepted)
    assert result.schedule is not None
    assert result.schedule.scheduled_at == datetime(
        2026, 9, 5, 20, tzinfo=TOKYO
    ).astimezone(UTC)


def test_予定時刻には根拠が添えられる(service, schedules):
    # 要件 2.4
    topic = service.register(user_id=USER, body="夕食の献立").topic

    rationale = schedules.get(topic.id).rationale
    assert rationale.policy_name
    assert rationale.detail


def test_希望した時期が予定時刻に反映される(database, fixed_clock, schedules):
    # 要件 1.2 / 2.2: 明示指定を優先条件として使う
    from datetime import time

    from thought_recall.application.timing.default_policy import (
        PeriodRule,
        UserSpecifiedPeriodPolicy,
    )

    fixed_clock.set(NOW)
    seed_preferences(database)
    registry = timing_registry(database, fixed_clock)
    registry._policies.insert(
        0,
        UserSpecifiedPeriodPolicy(
            rules={"明日の朝": PeriodRule(days_ahead=1, at=time(8, 0))}, timezone=TOKYO
        ),
    )
    service = TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=schedules,
        overrides=SqlScheduleOverrideStore(database),
        timing=registry,
    )

    result = service.register(
        user_id=USER, body="夕食の献立", desired_period="明日の朝"
    )

    assert result.schedule.rationale.kind == "user_specified"
    assert result.schedule.scheduled_at.astimezone(TOKYO).hour == 8


# --- 登録の成立と予定の決定を分けて扱う（要件 1.5） ------------------------


def test_予定を決められなくても登録は失われない(database, fixed_clock, schedules):
    """時刻決定が失敗しても、預かった考えごとは捨てない。

    利用者設定が未整備といった事情で決定できない場合がある。そこで登録ごと
    失敗させると、要件 1.5（未回答の間は保持する）が破れ、利用者の入力が消える。
    """
    class FailingTiming:
        def schedule(self, topic, now):
            raise RuntimeError("予定を決められない")

    fixed_clock.set(NOW)
    service = TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock, schedules=schedules,
        overrides=SqlScheduleOverrideStore(database),
        timing=FailingTiming(),
    )

    result = service.register(user_id=USER, body="夕食の献立")

    assert isinstance(result, RegistrationAccepted)
    assert result.schedule is None
    assert [t.body for t in service.list_topics(USER)] == ["夕食の献立"]
    assert service.list_awaiting_reminder(USER) != []


def test_登録に失敗したときは予定も作らない(service, schedules):
    service.register(user_id=USER, body="   ")

    assert schedules.list_due(NOW + timedelta(days=2)) == []
