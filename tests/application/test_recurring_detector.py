"""反復的な問いの検出のテスト（タスク 6.1 / 要件 4.1, 4.2, 4.3）。

完了条件: 規則的に登録された問いが該当時間帯の候補として返り、
しきい値未満の問いは返らない。

しきい値はすべてテストから注入する。既定値を前提にしたテストは、しきい値を
動かすたびに壊れる（steering: testing.md）。境界値（しきい値ちょうど、その前後）を
明示的に検証する。
"""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from tests.support.history import build_recurring_registrations

from thought_recall.adapters.persistence.repositories import (
    SqlDetectionStore,
    SqlQuestionStore,
    SqlThoughtTopicStore,
)
from thought_recall.application.detection.recurring import RecurringQuestionDetector
from thought_recall.domain.values import QuestionRef, RecurrenceThresholds

TOKYO = ZoneInfo("Asia/Tokyo")
# 東京の 9/5 19:00。夕食の献立を思いつく時間帯
NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"


def thresholds(**overrides) -> RecurrenceThresholds:
    base = {
        "min_occurrences": 3,
        "window_tolerance_hours": 1,
        "max_rejections": 3,
        "lookback": timedelta(days=30),
    }
    return RecurrenceThresholds(**{**base, **overrides})


@pytest.fixture()
def detector(database) -> RecurringQuestionDetector:
    return RecurringQuestionDetector(
        topics=SqlThoughtTopicStore(database),
        questions=SqlQuestionStore(database),
        detections=SqlDetectionStore(database),
        timezone=TOKYO,
    )


def seed(database, *, question_id, text, local_hour, days, anchor=NOW, user_id=USER):
    """指定のローカル時間帯に `days` 日分の登録履歴を作る。"""
    SqlQuestionStore(database).add(
        QuestionRef(
            id=question_id, normalized_text=text, representative_text=text, created_at=anchor
        )
    )
    topics = build_recurring_registrations(
        user_id=user_id, body=text, local_hour=local_hour, timezone=TOKYO,
        weeks=1, anchor=anchor, question_id=question_id,
    )[:days]
    with database.session() as session:
        session.add_all(topics)
        session.commit()
    return question_id


# --- 検出とその根拠（要件 4.1, 4.4） ---------------------------------------


def test_規則的に登録された問いが候補として返る(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    [found] = detector.detect(USER, NOW, thresholds())

    assert found.question_id == "q1"
    assert found.text == "夕食の献立"


def test_検出結果には登録回数が根拠として添えられる(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    [found] = detector.detect(USER, NOW, thresholds())

    assert found.evidence.occurrence_count == 5


def test_検出結果には代表的な時間帯が根拠として添えられる(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    [found] = detector.detect(USER, NOW, thresholds())

    assert found.evidence.representative_local_hour == 19


def test_検出結果には対象期間が根拠として添えられる(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    [found] = detector.detect(USER, NOW, thresholds())

    assert found.evidence.period_start <= found.evidence.period_end <= NOW


# --- しきい値の境界（要件 4.1） --------------------------------------------


@pytest.mark.parametrize(
    ("days", "expected"),
    [(2, False), (3, True), (4, True)],
)
def test_最小登録回数の境界で検出の有無が変わる(detector, database, days, expected):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=days)

    found = detector.detect(USER, NOW, thresholds(min_occurrences=3))

    assert bool(found) is expected


def test_最小登録回数は注入された値に従う(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=3)

    assert detector.detect(USER, NOW, thresholds(min_occurrences=4)) == []
    assert detector.detect(USER, NOW, thresholds(min_occurrences=3)) != []


def test_対象期間より前の登録は数えない(detector, database):
    # 何年も前に3回登録された問いは「繰り返している」とは言えない
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5,
         anchor=NOW - timedelta(days=200))

    assert detector.detect(USER, NOW, thresholds(lookback=timedelta(days=30))) == []


# --- 時間帯の規則性（要件 4.1, 4.2） ---------------------------------------


def test_登録時刻がばらついている問いは検出されない(detector, database):
    # 規則性が認められないものを出すと、通知が「いつも何か出る」ものになる
    SqlQuestionStore(database).add(
        QuestionRef(id="q1", normalized_text="思いつき", representative_text="思いつき",
                    created_at=NOW)
    )
    topics = []
    for offset, hour in enumerate([3, 9, 14, 19, 23]):
        topics += build_recurring_registrations(
            user_id=USER, body=f"思いつき{offset}", local_hour=hour, timezone=TOKYO,
            weeks=1, anchor=NOW - timedelta(days=offset), question_id="q1",
        )[:1]
    with database.session() as session:
        session.add_all(topics)
        session.commit()

    assert detector.detect(USER, NOW, thresholds(window_tolerance_hours=1)) == []


def test_許容幅を広げれば規則性が認められる(detector, database):
    SqlQuestionStore(database).add(
        QuestionRef(id="q1", normalized_text="夕食", representative_text="夕食",
                    created_at=NOW)
    )
    topics = []
    for offset, hour in enumerate([18, 19, 20]):
        topics += build_recurring_registrations(
            user_id=USER, body=f"夕食{offset}", local_hour=hour, timezone=TOKYO,
            weeks=1, anchor=NOW - timedelta(days=offset), question_id="q1",
        )[:1]
    with database.session() as session:
        session.add_all(topics)
        session.commit()

    assert detector.detect(USER, NOW, thresholds(window_tolerance_hours=0)) == []
    assert detector.detect(USER, NOW, thresholds(window_tolerance_hours=1)) != []


def test_対象時刻が該当の時間帯にないときは返さない(detector, database):
    # 要件 4.2: 対応する時間帯の通知に含める。朝の通知に夕食の問いは出さない
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    morning = datetime(2026, 9, 5, 23, 0, tzinfo=UTC)  # 東京 9/6 08:00

    assert detector.detect(USER, morning, thresholds()) == []


def test_日付境界をまたぐ時間帯も同じ時間帯として扱う(detector, database):
    # 23時台と0時台の登録は、24時間周期では1時間しか離れていない
    SqlQuestionStore(database).add(
        QuestionRef(id="q1", normalized_text="明日の準備", representative_text="明日の準備",
                    created_at=NOW)
    )
    topics = []
    for offset, hour in enumerate([23, 0, 23]):
        topics += build_recurring_registrations(
            user_id=USER, body=f"明日の準備{offset}", local_hour=hour, timezone=TOKYO,
            weeks=1, anchor=NOW - timedelta(days=offset), question_id="q1",
        )[:1]
    with database.session() as session:
        session.add_all(topics)
        session.commit()
    midnight = datetime(2026, 9, 5, 14, 30, tzinfo=UTC)  # 東京 9/5 23:30

    found = detector.detect(USER, midnight, thresholds(window_tolerance_hours=1))

    assert found != [], "日付境界で時間帯が分断されている"


def test_時間帯の判定は利用者ローカル時刻で行う(detector, database):
    # UTC で判定すると、東京の 19 時が 10 時として扱われる
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    [found] = detector.detect(USER, NOW, thresholds())

    assert found.evidence.representative_local_hour == 19


# --- 却下の蓄積（要件 4.3） ------------------------------------------------


def test_却下が上限に達した問いは提示対象から外れる(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    [found] = detector.detect(USER, NOW, thresholds())
    for _ in range(3):
        detector.reject(USER, found.question_id, at=NOW)

    assert detector.detect(USER, NOW, thresholds(max_rejections=3)) == []


def test_却下が上限に達するまでは提示され続ける(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    [found] = detector.detect(USER, NOW, thresholds())
    for _ in range(2):
        detector.reject(USER, found.question_id, at=NOW)

    assert detector.detect(USER, NOW, thresholds(max_rejections=3)) != []


def test_却下の上限は注入された値に従う(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    [found] = detector.detect(USER, NOW, thresholds())
    for _ in range(2):
        detector.reject(USER, found.question_id, at=NOW)

    assert detector.detect(USER, NOW, thresholds(max_rejections=2)) == []
    assert detector.detect(USER, NOW, thresholds(max_rejections=5)) != []


def test_無効化された問いは提示対象から外れる(detector, database):
    # 要件 4.4: 利用者が明示的に無効化した場合
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    detector.detect(USER, NOW, thresholds())
    [record] = SqlDetectionStore(database).list_for_user(USER)
    SqlDetectionStore(database).suppress(record.id)

    assert detector.detect(USER, NOW, thresholds()) == []


# --- 記録と分離 ------------------------------------------------------------


def test_検出結果が根拠とともに記録される(detector, database):
    # 要件 4.4: 利用者が一覧と根拠を確認できる形で保持する
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)

    detector.detect(USER, NOW, thresholds())

    [record] = SqlDetectionStore(database).list_for_user(USER)
    assert record.question_id == "q1"
    assert record.evidence.occurrence_count == 5


def test_他の利用者の登録は数えない(detector, database):
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5,
         user_id="u2")

    assert detector.detect(USER, NOW, thresholds()) == []


def test_回答済みや終了したトピックも登録回数に数える(detector, database):
    # 検出の対象は「思いついた回数」であり、その後どうしたかではない
    seed(database, question_id="q1", text="夕食の献立", local_hour=19, days=5)
    topics = SqlThoughtTopicStore(database)
    from thought_recall.domain.entities import TopicStatus

    for topic in topics.list_for_user(USER)[:3]:
        topics.update(topic.with_status(TopicStatus.ANSWERED))

    [found] = detector.detect(USER, NOW, thresholds())
    assert found.evidence.occurrence_count == 5
