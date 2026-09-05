"""起動時の結線のテスト（タスク 9.1 / 要件 3.1, 7.1）。

完了条件: 単一のコマンドで起動し、予定時刻に通知が配信され、リンクから回答できる。

Web サーバーとスケジューラを同一プロセスで動かすのは、SQLite への書き込み主体を
1つに保つためである（design.md: LocalWebApp）。別プロセスに分けるとロック競合の
検討が要る。
"""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from tests.support.clock import FixedClock
from tests.support.senders import RecordingSender

from thought_recall.domain.entities import ReminderSchedule
from thought_recall.domain.values import TimingRationale
from thought_recall.main import build_application

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")


def env_for(tmp_path) -> dict[str, str]:
    return {
        "DISCORD_WEBHOOK_URL": "https://discord.example/api/webhooks/1/abc",
        "DATABASE_PATH": str(tmp_path / "app.db"),
        "PUBLIC_BASE_URL": "http://192.168.1.20:8000",
        "USER_TIMEZONE": "Asia/Tokyo",
        "CONSOLE_TOKEN": "console-secret",
    }


@pytest.fixture()
def application(tmp_path):
    """実データベース上で全体を組み立てる。外部への送信のみ差し替える。"""
    clock = FixedClock(NOW)
    return build_application(
        env=env_for(tmp_path), clock=clock, sender=RecordingSender(now=clock.now)
    )


# --- 組み立て --------------------------------------------------------------


def test_単一の呼び出しで全体が組み上がる(application):
    assert application.app is not None
    assert application.scheduler is not None
    assert application.dispatch is not None


def test_利用者設定が未設定でも起動できる(application):
    # 起動時に設定がないのは通常の初期状態。ここで落ちると初回起動ができない
    assert application.preferences.get(USER) is not None


def test_スキーマが作成される(application):
    from sqlalchemy import inspect

    names = set(inspect(application.database.engine).get_table_names())

    assert {"thought_topic", "reminder_schedule", "answer_link_token"} <= names


def test_スケジューラのジョブが同一データベースに置かれる(application):
    from sqlalchemy import inspect

    assert "apscheduler_jobs" in set(
        inspect(application.database.engine).get_table_names()
    )


# --- 生存期間（同一プロセス） ----------------------------------------------


def test_サーバーの起動でスケジューラが動き出す(application):
    assert application.scheduler.running is False

    with TestClient(application.app):
        assert application.scheduler.running is True


def test_サーバーの停止でスケジューラも止まる(application):
    with TestClient(application.app):
        pass

    assert application.scheduler.running is False


# --- 依存の向き ------------------------------------------------------------


def test_ドメイン層はアダプタ層を知らない():
    # 依存は常に外側から内側へ（steering: structure.md）。
    # ドメインが httpx や SQLAlchemy を import していたら境界の引き方が誤っている
    import pathlib

    from thought_recall import domain

    for path in pathlib.Path(domain.__file__).parent.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("httpx", "sqlalchemy", "fastapi", "apscheduler"):
            assert forbidden not in source, f"{path.name} が {forbidden} に依存している"
        assert "thought_recall.adapters" not in source
        assert "thought_recall.application" not in source


def test_アプリケーション層はWebとスケジューラを知らない():
    import pathlib

    from thought_recall import application

    root = pathlib.Path(application.__file__).parent
    for path in root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("fastapi", "apscheduler", "httpx"):
            assert forbidden not in source, f"{path} が {forbidden} に依存している"


# --- 再起動後の再開 --------------------------------------------------------


def test_予定時刻を過ぎたトピックから処理を再開する(tmp_path):
    # プロセスが落ちている間に予定時刻を過ぎても、起動後に拾い直される
    env = env_for(tmp_path)
    first_clock = FixedClock(NOW)
    first = build_application(
        env=env, clock=first_clock, sender=RecordingSender(now=first_clock.now)
    )
    topic = first.registration.register(user_id=USER, body="夕食の献立").topic
    first.schedules.save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=NOW + timedelta(hours=1), rationale=RATIONALE,
        )
    )

    # 別のプロセスとして組み立て直す。予定時刻はすでに過ぎている
    restarted_clock = FixedClock(NOW + timedelta(hours=2))
    sender = RecordingSender(now=restarted_clock.now)
    restarted = build_application(env=env, clock=restarted_clock, sender=sender)

    outcomes = restarted.dispatch.dispatch_due(restarted_clock.now())

    assert outcomes != []
    assert len(sender.sent) == 1


# --- 通し（完了条件） ------------------------------------------------------


def test_予定時刻に配信されリンクから回答できる(application):
    topic = application.registration.register(user_id=USER, body="夕食の献立").topic
    application.schedules.save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=NOW - timedelta(minutes=1), rationale=RATIONALE,
        )
    )

    application.dispatch.dispatch_due(NOW)

    [content] = application.sender.sent
    token = content.answer_link.token
    client = TestClient(application.app)
    assert client.get(f"/answer/{token}").status_code == 200

    response = client.post(f"/answer/{token}", data={"body": "和食にする"})

    assert response.status_code == 200
    assert [a.body for a in application.answer_store.list_for_user(USER)] == ["和食にする"]


def test_回答リンクのホストは設定から構成される(application):
    topic = application.registration.register(user_id=USER, body="夕食の献立").topic
    application.schedules.save(
        ReminderSchedule(
            topic_id=topic.id, user_id=USER,
            scheduled_at=NOW - timedelta(minutes=1), rationale=RATIONALE,
        )
    )

    application.dispatch.dispatch_due(NOW)

    assert application.sender.sent[0].answer_link.url.startswith(
        "http://192.168.1.20:8000/answer/"
    )
