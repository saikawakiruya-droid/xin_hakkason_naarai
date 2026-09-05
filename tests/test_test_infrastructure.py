"""テスト基盤そのものの検証（タスク 1.3）。

完了条件: 深夜・日付境界・異なるタイムゾーンを与えたテストが、
実行時刻に依存せず同じ結果になる。
"""
import os
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from tests.support.clock import FixedClock
from tests.support.history import build_delivery_history, build_recurring_registrations
from tests.support.senders import RecordingSender

from thought_recall.domain.ports import Clock
from thought_recall.domain.values import SendFailure, SendRateLimited, SendSuccess

TOKYO = ZoneInfo("Asia/Tokyo")


def test_固定時刻は与えた時刻をそのまま返す():
    moment = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
    clock: Clock = FixedClock(moment)

    assert clock.now() == moment
    assert clock.now() == moment, "呼び出すたびに進んではならない"


def test_固定時刻は明示的に進めたときだけ進む():
    clock = FixedClock(datetime(2026, 9, 5, 10, 0, tzinfo=UTC))

    clock.advance(timedelta(hours=3))

    assert clock.now() == datetime(2026, 9, 5, 13, 0, tzinfo=UTC)


def test_深夜と日付境界の判断が実行時刻に依存しない(fixed_clock):
    # 実行がいつであっても、与えた時刻に対する結果は一定
    midnight_utc = datetime(2026, 9, 5, 15, 30, tzinfo=UTC)
    local = fixed_clock.to_local(midnight_utc, TOKYO)

    assert (local.month, local.day, local.hour) == (9, 6, 0)


def test_数週間分の反復登録を任意の時刻で生成できる():
    # 要件 4.1 の検出は数週間分の履歴を要する。実時間を待たずに状態を作る
    registrations = build_recurring_registrations(
        user_id="u1",
        body="夕食どうする",
        local_hour=19,
        timezone=TOKYO,
        weeks=3,
        anchor=datetime(2026, 9, 5, tzinfo=UTC),
    )

    assert len(registrations) == 21
    local_hours = {r.created_at.astimezone(TOKYO).hour for r in registrations}
    assert local_hours == {19}, "生成した履歴はローカル時刻で同じ時間帯に揃う"
    assert all(r.created_at.tzinfo is not None for r in registrations)


def test_生成した履歴は実行のたびに同じ内容になる():
    kwargs = {
        "user_id": "u1", "body": "明日の予定", "local_hour": 22, "timezone": TOKYO,
        "weeks": 2, "anchor": datetime(2026, 9, 5, tzinfo=UTC),
    }

    first = build_recurring_registrations(**kwargs)
    second = build_recurring_registrations(**kwargs)

    assert [r.created_at for r in first] == [r.created_at for r in second]
    assert [r.id for r in first] == [r.id for r in second]


def test_配信履歴を応答種別つきで生成できる():
    logs = build_delivery_history(
        user_id="u1",
        local_hour=19,
        timezone=TOKYO,
        days=5,
        anchor=datetime(2026, 9, 5, tzinfo=UTC),
        response_kinds=["answered", "no_response", "no_response", "deferred", "no_response"],
    )

    assert len(logs) == 5
    assert [log.response_kind for log in logs].count("no_response") == 3


def test_送信の差し替え実装が送信内容を記録する(notification_sender):
    result = notification_sender.send("夕食どうする")

    assert isinstance(result, SendSuccess)
    assert notification_sender.sent == ["夕食どうする"]


def test_送信の差し替え実装は結果を指定できる():
    sender = RecordingSender(results=[
        SendRateLimited(retry_after=timedelta(seconds=5)),
        SendFailure(reason="network", retryable=True),
    ])

    assert isinstance(sender.send("a"), SendRateLimited)
    assert isinstance(sender.send("b"), SendFailure)
    assert sender.sent == ["a", "b"]


def test_テスト中は実際の送信先が環境から取り除かれている():
    # 実行環境に設定があっても、テストから外部へ送信が出ないことの保証
    assert os.environ.get("DISCORD_WEBHOOK_URL") is None


def test_データベースはテストごとに作り直される(database):
    from thought_recall.adapters.persistence.models import Question

    with database.session() as session:
        assert session.get(Question, "leaked") is None
        session.add(Question(id="leaked", normalized_text="n", representative_text="r"))
        session.commit()

    with database.session() as session:
        assert session.get(Question, "leaked") is not None


def test_前のテストのデータが残っていない(database):
    from thought_recall.adapters.persistence.models import Question

    with database.session() as session:
        assert session.get(Question, "leaked") is None
