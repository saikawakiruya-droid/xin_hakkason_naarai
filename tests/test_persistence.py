"""永続化スキーマとリポジトリ基盤のテスト（タスク 1.2）。

完了条件: 全テーブルが作成され、各リポジトリが実データベースに対して読み書きできる。
"""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import StatementError

from thought_recall.adapters.persistence.models import (
    Answer,
    AnswerLinkToken,
    DeliveryLog,
    DetectionResult,
    Question,
    ReminderSchedule,
    SuggestionFeedback,
    ThoughtTopic,
    UserPreferences,
)
from thought_recall.adapters.persistence.repositories import (
    AnswerRepository,
    QuestionRepository,
    ThoughtTopicRepository,
)

EXPECTED_TABLES = {
    "thought_topic",
    "question",
    "reminder_schedule",
    "answer",
    "delivery_log",
    "detection_result",
    "suggestion_feedback",
    "answer_link_token",
    "user_preferences",
}


def test_設計が定める全テーブルが作成される(database):
    names = set(inspect(database.engine).get_table_names())

    assert EXPECTED_TABLES <= names


def test_利用者所有のテーブルは利用者識別列を持つ(database):
    # 要件 9.4 の削除が利用者を辿って全テーブルに及ぶための前提
    inspector = inspect(database.engine)
    user_owned = EXPECTED_TABLES - {"question"}

    for table in user_owned:
        columns = {c["name"] for c in inspector.get_columns(table)}
        assert "user_id" in columns, f"{table} に user_id がない"


def test_問いは利用者識別列を持たない(database):
    # 要件 5.1 は問いごとの利用者数を数える。問いを利用者に紐づけると成立しない
    columns = {c["name"] for c in inspect(database.engine).get_columns("question")}

    assert "user_id" not in columns


def test_予定時刻は決定根拠なしでは保存できない(database):
    # 要件 2.4 / 10.4: 根拠のない決定を残さない
    inspector = inspect(database.engine)
    columns = {c["name"]: c for c in inspector.get_columns("reminder_schedule")}

    for key in ("rationale_kind", "rationale_policy", "rationale_detail"):
        assert key in columns, f"reminder_schedule に {key} がない"
    assert not columns["rationale_kind"]["nullable"]
    assert not columns["rationale_policy"]["nullable"]


def test_検出結果は検出根拠なしでは保存できない(database):
    # 要件 4.4: 検出の根拠を利用者が確認できること
    columns = {c["name"]: c for c in inspect(database.engine).get_columns("detection_result")}

    assert "evidence" in columns
    assert not columns["evidence"]["nullable"]


def test_時刻はUTCで往復し夏時間や日付境界で崩れない(database):
    question = Question(id="q1", normalized_text="ゆうしょくのこんだて", representative_text="夕食の献立")
    stored_at = datetime(2026, 9, 5, 15, 30, tzinfo=UTC)
    topic = ThoughtTopic(
        id="t1", user_id="u1", body="夕食どうする", question_id="q1",
        status="pending", created_at=stored_at,
    )
    with database.session() as session:
        session.add_all([question, topic])
        session.commit()

    with database.session() as session:
        loaded = session.get(ThoughtTopic, "t1")
        assert loaded.created_at.tzinfo is not None, "naive な時刻を返してはならない"
        assert loaded.created_at == stored_at


def test_タイムゾーンなしの時刻は保存を拒否する(database):
    topic = ThoughtTopic(
        id="t2", user_id="u1", body="x", question_id=None,
        status="pending", created_at=datetime(2026, 9, 5, 15, 30),  # noqa: DTZ001 — 拒否されることの検証
    )
    with database.session() as session:
        session.add(topic)
        # SQLAlchemy は型変換時の例外を StatementError で包む
        with pytest.raises(StatementError) as excinfo:
            session.commit()

    assert isinstance(excinfo.value.orig, ValueError)


def test_スケジューラのジョブが同一データベースに置かれる(database):
    from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

    store = SQLAlchemyJobStore(engine=database.engine)
    store.start(None, "default")

    assert "apscheduler_jobs" in inspect(database.engine).get_table_names()


def test_各リポジトリが実データベースに読み書きできる(database):
    questions = QuestionRepository(database)
    topics = ThoughtTopicRepository(database)
    answers = AnswerRepository(database)
    now = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)

    questions.add(Question(id="q1", normalized_text="あす の よてい", representative_text="明日の予定"))
    topics.add(ThoughtTopic(
        id="t1", user_id="u1", body="明日の予定を見直す", question_id="q1",
        status="pending", created_at=now,
    ))
    answers.add(Answer(
        id="a1", user_id="u1", topic_id="t1", question_id="q1",
        body="午前は移動、午後は作業", answered_at=now + timedelta(hours=3),
    ))

    assert questions.get("q1").representative_text == "明日の予定"
    assert topics.get("t1").body == "明日の予定を見直す"
    assert answers.get("a1").question_id == "q1"
    assert [t.id for t in topics.list_for_user("u1")] == ["t1"]


def test_残りのテーブルも実データベースへ書き込める(database):
    now = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
    with database.session() as session:
        session.add_all([
            Question(id="q9", normalized_text="n", representative_text="r"),
            ThoughtTopic(id="t9", user_id="u1", body="b", question_id="q9",
                         status="pending", created_at=now),
            ReminderSchedule(topic_id="t9", user_id="u1", scheduled_at=now,
                             rationale_kind="default_rule", rationale_policy="default",
                             rationale_detail="既定", defer_count=0),
            DeliveryLog(id="d9", user_id="u1", delivered_at=now, result="delivered",
                        response_kind=None, responded_at=None, evaluated_at=None,
                        item_sources="user_registered"),
            DetectionResult(id="x9", user_id="u1", question_id="q9",
                            evidence='{"occurrence_count": 3}', suppressed=False, created_at=now),
            SuggestionFeedback(id="s9", user_id="u1", suggestion_id="sg9",
                               question_id="q9", accepted=True, at=now),
            AnswerLinkToken(token="tok9", user_id="u1", delivery_id="d9", topic_ids="t9",
                            issued_at=now, expires_at=now + timedelta(days=1), consumed_at=None),
            UserPreferences(user_id="u1", quiet_hours="23:00-07:00", daily_limit=5,
                            max_detected_items=2, auto_include_enabled=True,
                            common_opt_in=False, no_response_timeout_seconds=10800),
        ])
        session.commit()

    with database.session() as session:
        assert session.get(UserPreferences, "u1").daily_limit == 5
        assert session.get(AnswerLinkToken, "tok9").delivery_id == "d9"
