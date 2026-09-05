"""一連の流れの統合検証（タスク 9.2 / 要件 1.5, 2.7, 3.5, 3.6, 7.1, 9.4）。

完了条件: 登録から回答記録までの通し、および各失敗経路でトピックが失われない
ことが自動テストとして通る。

実データベースを用い、外部への送信のみ差し替える（steering: testing.md の
Integration 区分）。永続化の振る舞いそのものが要件であるため、DB はモックしない。
"""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from tests.support.clock import FixedClock
from tests.support.senders import RecordingSender

from thought_recall.domain.entities import ReminderSchedule, TopicStatus
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import SendFailure, SendRateLimited
from thought_recall.main import MOCK_USER_ID, build_application

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)  # 東京 19:00
USER = MOCK_USER_ID
CONSOLE = {"t": "console-secret"}


def env_for(tmp_path) -> dict[str, str]:
    return {
        "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/1/abc",
        "DATABASE_PATH": str(tmp_path / "app.db"),
        "PUBLIC_BASE_URL": "http://192.168.1.20:8000",
        "USER_TIMEZONE": "Asia/Tokyo",
        "CONSOLE_TOKEN": "console-secret",
    }


@pytest.fixture()
def app(tmp_path):
    clock = FixedClock(NOW)
    sender = RecordingSender(now=clock.now)
    application = build_application(env=env_for(tmp_path), clock=clock, sender=sender)
    application.clock = clock
    return application


def set_preferences(app, **overrides):
    base = {
        "user_id": USER, "quiet_hours": None, "daily_limit": 5,
        "max_detected_items": 2, "auto_include_enabled": True,
        "common_opt_in": False, "no_response_timeout": timedelta(hours=3),
    }
    app.preferences.save(UserPreferences(**{**base, **overrides}))


def register_and_schedule(app, body="夕食の献立", desired_period=None):
    """登録し、そのトピックの再通知予定を決定させる。"""
    topic = app.registration.register(
        user_id=USER, body=body, desired_period=desired_period
    ).topic
    app.timing.schedule(topic, app.clock.now())
    return topic


# --- 登録 → 時刻決定 → 組み立て → 配信 → 回答（通し） ---------------------


def test_登録から回答記録までが通しで成立する(app):
    topic = register_and_schedule(app)

    # 予定時刻が根拠付きで決まっている（要件 2.1, 2.4）
    schedule = app.schedules.get(topic.id)
    assert schedule.scheduled_at > NOW
    assert schedule.rationale.policy_name

    # 予定時刻に到達すると配信される（要件 3.1）
    app.clock.set(schedule.scheduled_at)
    app.dispatch.dispatch_due(app.clock.now())
    [content] = app.sender.sent
    assert [item.text for item in content.items] == ["夕食の献立"]

    # 通知のリンクから回答ページへ到達し、回答できる（要件 7.1, 9.1）
    client = TestClient(app.app)
    token = content.answer_link.token
    assert client.get(f"/answer/{token}").status_code == 200
    assert client.post(f"/answer/{token}", data={"body": "和食にする"}).status_code == 200

    # 回答が記録され、対象が回答済みになる
    assert [a.body for a in app.answer_store.list_for_user(USER)] == ["和食にする"]
    assert app.registration.list_awaiting_reminder(USER) == []
    # 応答が配信の記録へ反映される（要件 10.1）
    assert app.deliveries.list_for_user(USER)[0].response_kind == "answered"


def test_希望した時期が予定時刻に反映される(app):
    # 要件 1.2 / 2.2: 明示指定を他の推定条件より優先する
    topic = register_and_schedule(app, desired_period="明日の朝")

    schedule = app.schedules.get(topic.id)
    assert schedule.rationale.kind == "user_specified"
    assert schedule.scheduled_at.astimezone(app.settings.user_timezone).hour == 8


def test_同一タイミングの複数トピックが1件の通知にまとまる(app):
    # 要件 3.4
    first = register_and_schedule(app, "夕食の献立")
    register_and_schedule(app, "明日の予定の振り返り")

    app.clock.set(app.schedules.get(first.id).scheduled_at)
    app.dispatch.dispatch_due(app.clock.now())

    assert len(app.sender.sent) == 1
    assert len(app.sender.sent[0].items) == 2


# --- 日次上限（要件 2.7, 1.5） ---------------------------------------------


def test_日次上限に達したトピックは破棄されず新しい予定を得る(app):
    set_preferences(app, daily_limit=1)
    first = register_and_schedule(app, "1件目")
    app.clock.set(app.schedules.get(first.id).scheduled_at)
    app.dispatch.dispatch_due(app.clock.now())

    overflow = register_and_schedule(app, "2件目")
    pending = app.schedules.get(overflow.id)
    # 予定時刻に到達した状態にする
    app.schedules.save(
        ReminderSchedule(
            topic_id=overflow.id, user_id=USER,
            scheduled_at=app.clock.now() - timedelta(minutes=1),
            rationale=pending.rationale,
        )
    )

    app.dispatch.dispatch_due(app.clock.now())

    rescheduled = app.schedules.get(overflow.id)
    assert rescheduled is not None, "上限超過でトピックが失われた"
    assert rescheduled.scheduled_at > app.clock.now()
    assert app.registration.list_awaiting_reminder(USER) != []
    assert len(app.sender.sent) == 1


# --- レート制限（要件 3.5） ------------------------------------------------


def test_レート制限を受けた配信は待機後に再送される(app):
    topic = register_and_schedule(app)
    app.sender._results = [SendRateLimited(retry_after=timedelta(minutes=2))]
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)

    app.dispatch.dispatch_due(due)

    retry_at = app.schedules.get(topic.id).scheduled_at
    assert retry_at == due + timedelta(minutes=2)

    app.clock.set(retry_at)
    app.dispatch.dispatch_due(retry_at)

    assert len(app.sender.sent) == 2
    # 再送でも入口は増えない（1つの通知に有効なトークンは高々1つ）
    assert len({c.answer_link.token for c in app.sender.sent}) == 1
    assert app.registration.list_topics(USER)[0].status is TopicStatus.NOTIFIED


def test_配信に失敗しても記録され再配信が予定される(app):
    topic = register_and_schedule(app)
    app.sender._results = [SendFailure(reason="送信が拒否された", retryable=True)]
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)

    app.dispatch.dispatch_due(due)

    assert app.deliveries.list_for_user(USER)[0].result == "failed"
    assert app.schedules.get(topic.id).scheduled_at > due


# --- 繰り延べ上限（要件 3.6） ----------------------------------------------


def test_繰り延べ上限を超えたトピックは確認状態へ遷移する(app):
    topic = register_and_schedule(app)
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)
    app.dispatch.dispatch_due(due)

    at = due
    for _ in range(4):  # 上限は3
        at += timedelta(minutes=5)
        app.dispatch.defer(topic.id, now=at)

    stored = app.registration.list_topics(USER)[0]
    assert stored.status is TopicStatus.CONFIRM_REQUIRED
    assert stored.awaits_reminder is True, "確認待ちのトピックが失われた"


def test_確認で継続を選ぶと再び予定を持つ(app):
    topic = register_and_schedule(app)
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)
    app.dispatch.dispatch_due(due)
    at = due
    for _ in range(4):
        at += timedelta(minutes=5)
        app.dispatch.defer(topic.id, now=at)

    app.dispatch.confirm_continue(topic.id, now=at)

    assert app.schedules.get(topic.id).scheduled_at > at
    assert app.registration.list_topics(USER)[0].status is TopicStatus.SCHEDULED


# --- 無応答（要件 7.2） ----------------------------------------------------


def test_無応答は確定され次の再通知が予定される(app):
    topic = register_and_schedule(app)
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)
    app.dispatch.dispatch_due(due)

    timeout_at = due + timedelta(hours=3)
    app.no_response.evaluate(timeout_at)

    assert app.deliveries.list_for_user(USER)[0].response_kind == "no_response"
    assert app.schedules.get(topic.id).scheduled_at > timeout_at
    assert app.registration.list_awaiting_reminder(USER) != []


# --- 利用者データの削除（要件 9.4） ----------------------------------------


def test_利用者データの削除が全テーブルに及ぶ(app):
    topic = register_and_schedule(app)
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)
    app.dispatch.dispatch_due(due)
    token = app.sender.sent[0].answer_link.token
    TestClient(app.app).post(f"/answer/{token}", data={"body": "和食にする"})

    result = app.purge.purge(USER)

    tables = [t.name for t in app.purge.user_owned_tables()]
    with app.database.session() as session:
        for table in tables:
            count = session.scalar(
                text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :uid"),
                {"uid": USER},
            )
            assert count == 0, f"{table} に削除漏れがある"
    assert set(result.deleted_rows) == set(tables)


def test_削除後は回答リンクからも到達できない(app):
    topic = register_and_schedule(app)
    due = app.schedules.get(topic.id).scheduled_at
    app.clock.set(due)
    app.dispatch.dispatch_due(due)
    token = app.sender.sent[0].answer_link.token

    app.purge.purge(USER)

    assert TestClient(app.app).get(f"/answer/{token}").status_code == 404


# --- 外部送信の遮断 --------------------------------------------------------


def test_統合検証でも外部へは送信されない(app):
    # 差し替えた送信口だけを通る。実送信は自動テストで行わない
    register_and_schedule(app)
    app.clock.set(app.schedules.get(app.registration.list_topics(USER)[0].id).scheduled_at)
    app.dispatch.dispatch_due(app.clock.now())

    assert isinstance(app.sender, RecordingSender)
    assert app.sender.sent != []
