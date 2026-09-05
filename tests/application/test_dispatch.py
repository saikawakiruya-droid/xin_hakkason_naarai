"""配信のオーケストレーションのテスト（タスク 4.4 / 要件 1.5, 2.7, 3.1, 3.2, 3.5, 3.6）。

完了条件: 上限超過・レート制限・送信失敗・繰り延べ上限超過の各場合で、
トピックが失われず必ず次の予定または確認状態を持つ。

トピックが予定も確認状態も持たない瞬間が生まれたら、それは要件 1.5 の
「未回答の間は再通知対象として保持する」が破れたということである。
各分岐でそこを確かめる。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.support.senders import RecordingSender
from tests.support.wiring import timing_registry

from thought_recall.adapters.link_issuer import AnswerLinkIssuer
from thought_recall.adapters.persistence.repositories import (
    SqlAnswerLinkTokenStore,
    SqlDeliveryLogStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlResponseHistoryStore,
    SqlScheduleOverrideStore,
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.composer import ComposeLimits, NotificationComposer
from thought_recall.application.detection.normalizer import (
    ExactMatcher,
    QuestionResolver,
    TextQuestionNormalizer,
)
from thought_recall.application.dispatch import (
    BudgetExceeded,
    Delivered,
    DeliveryFailed,
    RateLimited,
    ReminderDispatchService,
)
from thought_recall.application.registration import TopicRegistrationService
from thought_recall.application.timing.default_policy import DefaultTimingPolicy
from thought_recall.application.timing.policy import TimingPolicyRegistry
from thought_recall.domain.entities import ReminderSchedule, TopicStatus
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import (
    RecurrenceThresholds,
    SendFailure,
    SendRateLimited,
    SendSuccess,
    TimingRationale,
)

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)  # 東京 19:00
USER = "u1"
RETRY_DELAY = timedelta(minutes=30)
MAX_DEFER = 3
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")


def preferences(**overrides) -> UserPreferences:
    base = {
        "user_id": USER, "quiet_hours": None, "daily_limit": 5,
        "max_detected_items": 2, "auto_include_enabled": True,
        "common_opt_in": False, "no_response_timeout": timedelta(hours=3),
    }
    return UserPreferences(**{**base, **overrides})


class NoDetections:
    def detect(self, *args, **kwargs):
        return []


class NoSuggestions:
    def generate(self, question_id, min_history):
        return None


@pytest.fixture()
def env(database, fixed_clock):
    """配信に必要な依存を実データベース上で組み立てる。送信のみ差し替える。"""
    fixed_clock.set(NOW)
    prefs = SqlUserPreferencesStore(database)
    prefs.save(preferences())
    schedules = SqlReminderScheduleStore(database)
    topics = SqlThoughtTopicStore(database)
    deliveries = SqlDeliveryLogStore(database)
    sender = RecordingSender(now=fixed_clock.now)

    registration = TopicRegistrationService(
        topics=topics,
        questions=QuestionResolver(
            store=SqlQuestionStore(database), normalizer=TextQuestionNormalizer(),
            matcher=ExactMatcher(), clock=fixed_clock,
        ),
        clock=fixed_clock,
        schedules=schedules,
        overrides=SqlScheduleOverrideStore(database),
            timing=timing_registry(database, fixed_clock),
    )
    timing = TimingPolicyRegistry(
        policies=[DefaultTimingPolicy(local_time=__import__("datetime").time(20, 0), timezone=TOKYO)],
        preferences=prefs,
        history=SqlResponseHistoryStore(database),
        schedules=schedules,
        fallback_delay=timedelta(hours=6),
        timezone=TOKYO,
    )
    composer = NotificationComposer(
        recurring=NoDetections(), common=NoDetections(), suggestions=NoSuggestions(),
        links=AnswerLinkIssuer(
            tokens=SqlAnswerLinkTokenStore(database),
            base_url="http://192.168.1.20:8000", ttl=timedelta(hours=12),
        ),
        thresholds=RecurrenceThresholds(
            min_occurrences=3, window_tolerance_hours=1, max_rejections=3,
            lookback=timedelta(days=30),
        ),
        min_suggestion_history=3, common_min_users=5, common_period=timedelta(days=7),
    )
    service = ReminderDispatchService(
        topics=topics,
        schedules=schedules,
        deliveries=deliveries,
        preferences=prefs,
        timing=timing,
        composer=composer,
        sender=sender,
        timezone=TOKYO,
        limits=ComposeLimits(max_detected_items=2, max_total_items=10),
        failure_retry_delay=RETRY_DELAY,
        max_defer_count=MAX_DEFER,
        budget_spread_days=3,
    )
    return {
        "service": service, "sender": sender, "schedules": schedules,
        "topics": topics, "deliveries": deliveries, "prefs": prefs,
        "registration": registration, "database": database,
    }


def due_topic(env, body="夕食の献立", at=None):
    """予定時刻に到達したトピックを1件作る。"""
    topic = env["registration"].register(user_id=USER, body=body).topic
    env["schedules"].save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=at or NOW - timedelta(minutes=1), rationale=RATIONALE,
        )
    )
    return topic


# --- 配信の成功（要件 3.1, 3.4） -------------------------------------------


def test_予定時刻に到達したトピックが配信される(env):
    due_topic(env)

    [outcome] = env["service"].dispatch_due(NOW)

    assert isinstance(outcome, Delivered)
    assert len(env["sender"].sent) == 1


def test_配信日時が記録される(env):
    due_topic(env)

    env["service"].dispatch_due(NOW)

    [record] = env["deliveries"].list_for_user(USER)
    assert record.result == "delivered"
    assert record.delivered_at is not None


def test_同一タイミングの複数トピックは1件の通知にまとまる(env):
    due_topic(env, "夕食の献立")
    due_topic(env, "明日の予定の振り返り")

    env["service"].dispatch_due(NOW)

    assert len(env["sender"].sent) == 1
    assert len(env["sender"].sent[0].items) == 2


def test_配信後のトピックは配信済みの状態になる(env):
    topic = due_topic(env)

    env["service"].dispatch_due(NOW)

    assert env["topics"].get(topic.id).status is TopicStatus.NOTIFIED


def test_配信後は同じトピックが二重に配信されない(env):
    due_topic(env)
    env["service"].dispatch_due(NOW)

    env["service"].dispatch_due(NOW + timedelta(minutes=1))

    assert len(env["sender"].sent) == 1


def test_予定時刻に達していないトピックは配信されない(env):
    due_topic(env, at=NOW + timedelta(hours=1))

    assert env["service"].dispatch_due(NOW) == []


def test_終了したトピックは配信されない(env):
    # 要件 3.3: 以後そのトピックの再通知を行わない
    topic = due_topic(env)
    env["registration"].close(topic.id)

    assert env["service"].dispatch_due(NOW) == []


# --- 1日あたりの上限（要件 2.7, 1.5） --------------------------------------


def test_上限に達している場合は配信しない(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    due_topic(env, "2件目", at=NOW + timedelta(minutes=5))

    outcomes = env["service"].dispatch_due(NOW + timedelta(minutes=10))

    assert all(isinstance(o, BudgetExceeded) for o in outcomes)
    assert len(env["sender"].sent) == 1


def test_上限超過でもトピックは破棄されず次の予定を持つ(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    topic = due_topic(env, "2件目", at=NOW + timedelta(minutes=5))

    env["service"].dispatch_due(NOW + timedelta(minutes=10))

    assert env["schedules"].get(topic.id) is not None
    assert env["topics"].get(topic.id).awaits_reminder is True


def test_上限超過による再決定は翌日以降へ送られる(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    topic = due_topic(env, "2件目", at=NOW + timedelta(minutes=5))

    later = NOW + timedelta(minutes=10)
    env["service"].dispatch_due(later)

    rescheduled = env["schedules"].get(topic.id).scheduled_at
    assert rescheduled.astimezone(TOKYO).date() > later.astimezone(TOKYO).date()


def test_上限超過の再決定は同じ日に集中しない(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    overflow = [
        due_topic(env, f"あふれ{n}", at=NOW + timedelta(minutes=5)) for n in range(3)
    ]

    env["service"].dispatch_due(NOW + timedelta(minutes=10))

    days = {
        env["schedules"].get(t.id).scheduled_at.astimezone(TOKYO).date() for t in overflow
    }
    assert len(days) > 1, "あふれたトピックが同じ日に集中している"


def test_上限超過の根拠が予定に残る(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    topic = due_topic(env, "2件目", at=NOW + timedelta(minutes=5))

    env["service"].dispatch_due(NOW + timedelta(minutes=10))

    assert env["schedules"].get(topic.id).rationale.detail


def test_上限の計数は利用者ローカル時刻の日付境界で行う(env):
    # 東京 9/5 19:00 の配信は、UTC では 9/5 だが東京では同日。
    # 東京 9/6 00:30（UTC 9/5 15:30）は翌日なので上限が回復する
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    next_local_day = datetime(2026, 9, 5, 15, 30, tzinfo=UTC)  # 東京 9/6 00:30
    due_topic(env, "翌日分", at=next_local_day - timedelta(minutes=1))

    outcomes = env["service"].dispatch_due(next_local_day)

    assert any(isinstance(o, Delivered) for o in outcomes)


def test_上限を超えた配信は記録に残らない(env):
    env["prefs"].save(preferences(daily_limit=1))
    due_topic(env, "1件目")
    env["service"].dispatch_due(NOW)
    due_topic(env, "2件目", at=NOW + timedelta(minutes=5))

    env["service"].dispatch_due(NOW + timedelta(minutes=10))

    assert len(env["deliveries"].list_for_user(USER)) == 1


# --- レート制限（要件 3.5） ------------------------------------------------


def test_レート制限は失敗ではなく遅延として扱われる(env):
    env["sender"]._results = [SendRateLimited(retry_after=timedelta(minutes=2))]
    due_topic(env)

    [outcome] = env["service"].dispatch_due(NOW)

    assert isinstance(outcome, RateLimited)


def test_レート制限では待機時間の後に再送が予定される(env):
    env["sender"]._results = [SendRateLimited(retry_after=timedelta(minutes=2))]
    topic = due_topic(env)

    env["service"].dispatch_due(NOW)

    assert env["schedules"].get(topic.id).scheduled_at == NOW + timedelta(minutes=2)


def test_レート制限を受けたトピックは配信済みにならない(env):
    env["sender"]._results = [SendRateLimited(retry_after=timedelta(minutes=2))]
    topic = due_topic(env)

    env["service"].dispatch_due(NOW)

    assert env["topics"].get(topic.id).status is not TopicStatus.NOTIFIED


def test_待機後の再送は同一のトークンを使う(env):
    env["sender"]._results = [
        SendRateLimited(retry_after=timedelta(minutes=2)),
        SendSuccess(delivered_at=NOW + timedelta(minutes=2)),
    ]
    due_topic(env)
    env["service"].dispatch_due(NOW)

    env["service"].dispatch_due(NOW + timedelta(minutes=2))

    tokens = {content.answer_link.token for content in env["sender"].sent}
    assert len(tokens) == 1, "再送のたびに入口が増えている"


# --- 送信の失敗（要件 3.5） ------------------------------------------------


def test_送信失敗が記録される(env):
    env["sender"]._results = [SendFailure(reason="送信が拒否された", retryable=True)]
    due_topic(env)

    [outcome] = env["service"].dispatch_due(NOW)

    assert isinstance(outcome, DeliveryFailed)
    assert env["deliveries"].list_for_user(USER)[0].result == "failed"


def test_送信失敗の後は次に可能な時点で再配信が予定される(env):
    env["sender"]._results = [SendFailure(reason="送信が拒否された", retryable=True)]
    topic = due_topic(env)

    env["service"].dispatch_due(NOW)

    assert env["schedules"].get(topic.id).scheduled_at == NOW + RETRY_DELAY


def test_再試行できない失敗でも予定を失わない(env):
    # 要件 1.5: 未回答である限り保持する。再送不能でもトピックを捨てない
    env["sender"]._results = [SendFailure(reason="内容が不正", retryable=False)]
    topic = due_topic(env)

    env["service"].dispatch_due(NOW)

    assert env["schedules"].get(topic.id) is not None
    assert env["topics"].get(topic.id).awaits_reminder is True


def test_失敗した配信は上限の計数に含めない(env):
    env["prefs"].save(preferences(daily_limit=1))
    env["sender"]._results = [
        SendFailure(reason="失敗", retryable=True),
        SendSuccess(delivered_at=NOW + timedelta(hours=1)),
    ]
    due_topic(env)

    env["service"].dispatch_due(NOW)
    outcomes = env["service"].dispatch_due(NOW + timedelta(hours=1))

    assert any(isinstance(o, Delivered) for o in outcomes)


# --- 後回しと繰り延べ上限（要件 3.2, 3.6） ---------------------------------


def test_後回しで予定時刻が繰り延べられる(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)

    env["service"].defer(topic.id, now=NOW + timedelta(minutes=5))

    assert env["schedules"].get(topic.id) is not None


def test_後回しの回数が記録される(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)

    env["service"].defer(topic.id, now=NOW + timedelta(minutes=5))

    assert env["schedules"].get(topic.id).defer_count == 1


def test_繰り延べ上限を超えたトピックは確認状態へ遷移する(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER + 1):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    assert env["topics"].get(topic.id).status is TopicStatus.CONFIRM_REQUIRED


def test_繰り延べ上限に達するまでは確認状態にならない(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    assert env["topics"].get(topic.id).status is not TopicStatus.CONFIRM_REQUIRED


def test_確認状態のトピックは配信対象から外れる(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER + 1):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    sent_before = len(env["sender"].sent)
    env["service"].dispatch_due(at + timedelta(days=1))

    assert len(env["sender"].sent) == sent_before


def test_確認状態のトピックも保持され続ける(env):
    # 要件 1.5: 未回答かつ終了されていない。確認待ちは終了ではない
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER + 1):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    assert env["topics"].get(topic.id).awaits_reminder is True


def test_確認で継続を選ぶと再び予定を持つ(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER + 1):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    env["service"].confirm_continue(topic.id, now=at)

    assert env["topics"].get(topic.id).status is TopicStatus.SCHEDULED
    assert env["schedules"].get(topic.id).scheduled_at > at


def test_確認で終了を選ぶと以後配信されない(env):
    topic = due_topic(env)
    env["service"].dispatch_due(NOW)
    at = NOW
    for _ in range(MAX_DEFER + 1):
        at += timedelta(minutes=5)
        env["service"].defer(topic.id, now=at)

    env["service"].confirm_close(topic.id)

    assert env["topics"].get(topic.id).status is TopicStatus.CLOSED
    assert env["topics"].get(topic.id).awaits_reminder is False
