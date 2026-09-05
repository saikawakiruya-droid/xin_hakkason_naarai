"""予定時刻の利用者による変更のテスト（タスク 3.3 / 要件 2.6）。

完了条件: 変更した時刻で再通知が予定され、変更履歴が記録される。

履歴を残すのは、変更が「以後のタイミング決定における入力」であるため
（要件 2.6）。採用するだけで記録しなければ、利用者が繰り返し同じ修正を
する事実をポリシーが観測できない。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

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
    RescheduleRejected,
    TopicRegistrationService,
)
from thought_recall.domain.entities import ReminderSchedule
from thought_recall.domain.values import TimingRationale

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 3, 0, tzinfo=UTC)
USER = "u1"

RATIONALE = TimingRationale(
    kind="default_rule", policy_name="default_rule", detail="既定ルールで決めた"
)


@pytest.fixture()
def schedules(database) -> SqlReminderScheduleStore:
    return SqlReminderScheduleStore(database)


@pytest.fixture()
def overrides(database) -> SqlScheduleOverrideStore:
    return SqlScheduleOverrideStore(database)


@pytest.fixture()
def service(database, fixed_clock, schedules, overrides) -> TopicRegistrationService:
    fixed_clock.set(NOW)
    return TopicRegistrationService(
        topics=SqlThoughtTopicStore(database),
        questions=QuestionResolver(
            store=SqlQuestionStore(database),
            normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(),
            clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=schedules,
        overrides=overrides,
            timing=timing_registry(database, fixed_clock),
    )


@pytest.fixture()
def scheduled_topic(service, schedules):
    """既定の予定を1件持つトピック。変更の起点。"""
    result = service.register(user_id=USER, body="夕食の献立")
    assert isinstance(result, RegistrationAccepted)
    topic = result.topic
    schedules.save(
        ReminderSchedule(
            topic_id=topic.id,
            user_id=USER,
            scheduled_at=NOW + timedelta(hours=8),
            rationale=RATIONALE,
        )
    )
    return topic


# --- 変更の採用（要件 2.6） ------------------------------------------------


def test_変更した時刻で再通知が予定される(service, schedules, scheduled_topic):
    new_at = NOW + timedelta(days=1, hours=2)

    service.reschedule(scheduled_topic.id, new_at=new_at, now=NOW)

    assert schedules.get(scheduled_topic.id).scheduled_at == new_at


def test_変更後の根拠は利用者による変更であることを示す(service, schedules, scheduled_topic):
    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=1), now=NOW)

    rationale = schedules.get(scheduled_topic.id).rationale
    assert rationale.kind == "user_specified"
    assert rationale.detail


def test_変更しても繰り延べ回数は保持される(service, schedules, scheduled_topic):
    schedules.increment_defer_count(scheduled_topic.id)

    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=1), now=NOW)

    assert schedules.get(scheduled_topic.id).defer_count == 1


# --- 変更の履歴 ------------------------------------------------------------


def test_変更前と変更後の時刻が履歴に記録される(service, overrides, scheduled_topic):
    previous = NOW + timedelta(hours=8)
    new_at = NOW + timedelta(days=1, hours=2)

    service.reschedule(scheduled_topic.id, new_at=new_at, now=NOW)

    [record] = overrides.list_for_user(USER)
    assert record.previous_at == previous
    assert record.new_at == new_at
    assert record.at == NOW


def test_変更履歴は時系列で読み出せる(service, overrides, scheduled_topic):
    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=1), now=NOW)
    later = NOW + timedelta(hours=1)
    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=2), now=later)

    assert [r.at for r in overrides.list_for_user(USER)] == [NOW, later]


def test_変更履歴はトピックごとに絞り込める(service, overrides, schedules, scheduled_topic):
    other = service.register(user_id=USER, body="明日の予定の振り返り").topic
    schedules.save(
        ReminderSchedule(
            topic_id=other.id, user_id=USER,
            scheduled_at=NOW + timedelta(hours=8), rationale=RATIONALE,
        )
    )
    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=1), now=NOW)
    service.reschedule(other.id, new_at=NOW + timedelta(days=3), now=NOW)

    assert [r.topic_id for r in overrides.list_for_topic(scheduled_topic.id)] == [
        scheduled_topic.id
    ]


def test_変更履歴は利用者ごとに分かれる(service, overrides, scheduled_topic):
    service.reschedule(scheduled_topic.id, new_at=NOW + timedelta(days=1), now=NOW)

    assert overrides.list_for_user("u2") == []


def test_変更履歴は以後の時刻決定の入力として参照できる(service, overrides, scheduled_topic):
    # 要件 2.6 の「以後のタイミング決定における入力として保持する」。
    # ポリシーが履歴を読み、利用者が実際に選んだ時刻へ寄せられることを確かめる
    service.reschedule(
        scheduled_topic.id, new_at=NOW + timedelta(days=1, hours=5), now=NOW
    )

    history = overrides.list_for_user(USER)
    preferred_local_hour = history[-1].new_at.astimezone(TOKYO).hour

    assert preferred_local_hour == (NOW + timedelta(days=1, hours=5)).astimezone(TOKYO).hour


# --- 変更を受け付けない場合 ------------------------------------------------


def test_過去の時刻への変更は受け付けない(service, schedules, scheduled_topic):
    result = service.reschedule(
        scheduled_topic.id, new_at=NOW - timedelta(hours=1), now=NOW
    )

    assert isinstance(result, RescheduleRejected)
    assert schedules.get(scheduled_topic.id).scheduled_at == NOW + timedelta(hours=8)


def test_受け付けられなかった変更は履歴に残らない(service, overrides, scheduled_topic):
    service.reschedule(scheduled_topic.id, new_at=NOW - timedelta(hours=1), now=NOW)

    assert overrides.list_for_user(USER) == []


def test_予定を持たないトピックの変更は受け付けない(service, schedules):
    # 配信済みなどで予定が取り消された状態。変更する対象そのものがない
    topic = service.register(user_id=USER, body="予定を取り消した考えごと").topic
    schedules.delete(topic.id)

    result = service.reschedule(topic.id, new_at=NOW + timedelta(days=1), now=NOW)

    assert isinstance(result, RescheduleRejected)
    assert result.reason == "no_schedule"
