"""利用者データの削除のテスト（タスク 8 / 要件 9.1, 9.4）。

完了条件: 削除後にどのテーブルにも当該利用者のデータが残らない。

派生データを削除対象に含めるのが要点である。回答を消しても、そこから導いた
検出結果や提案の採否が残れば、削除は形だけのものになる。考えごとが本人の
管理下にあるという確信が崩れれば、利用者は私的な内容を登録しなくなり、
データの価値そのものが失われる（product.md）。
"""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import inspect, select, text

from thought_recall.adapters.persistence.repositories import (
    SqlAnswerLinkTokenStore,
    SqlAnswerStore,
    SqlDeliveryLogStore,
    SqlDetectionStore,
    SqlQuestionStore,
    SqlReminderScheduleStore,
    SqlScheduleOverrideStore,
    SqlSuggestionFeedbackStore,
    SqlThoughtTopicStore,
    SqlUserPreferencesStore,
)
from thought_recall.application.purge import UserDataPurgeService
from thought_recall.domain.entities import ReminderSchedule, ThoughtTopic, TopicStatus
from thought_recall.domain.preferences import UserPreferences
from thought_recall.domain.values import (
    Answer,
    AnswerLinkToken,
    DeliveryRecord,
    DetectionEvidence,
    DetectionRecord,
    QuestionRef,
    ScheduleOverride,
    SuggestionFeedbackRecord,
    TimingRationale,
)

NOW = datetime(2026, 9, 5, 10, 0, tzinfo=UTC)
USER = "u1"
OTHER = "u2"
RATIONALE = TimingRationale(kind="default_rule", policy_name="p", detail="既定")

# 利用者を識別する列を持つ全テーブル。ここに挙がったものが削除の対象になる
USER_OWNED_TABLES = (
    "thought_topic",
    "reminder_schedule",
    "answer",
    "delivery_log",
    "detection_result",
    "suggestion_feedback",
    "answer_link_token",
    "user_preferences",
    "schedule_override",
)


@pytest.fixture()
def service(database) -> UserDataPurgeService:
    return UserDataPurgeService(database=database)


def populate(database, user_id):
    """当該利用者のデータを、全テーブルへ1件ずつ作る。"""
    question_id = f"q-{user_id}"
    SqlQuestionStore(database).add(
        QuestionRef(
            id=question_id, normalized_text=f"n{user_id}",
            representative_text="夕食の献立", created_at=NOW,
        )
    )
    topic_id = f"t-{user_id}"
    SqlThoughtTopicStore(database).add(
        ThoughtTopic(
            id=topic_id, user_id=user_id, body="夕食の献立", question_id=question_id,
            status=TopicStatus.SCHEDULED, created_at=NOW,
        )
    )
    SqlReminderScheduleStore(database).save(
        ReminderSchedule(
            topic_id=topic_id, user_id=user_id,
            scheduled_at=NOW + timedelta(hours=1), rationale=RATIONALE,
        )
    )
    SqlAnswerStore(database).add(
        Answer(
            id=f"a-{user_id}", user_id=user_id, topic_id=topic_id,
            question_id=question_id, body="和食にする", answered_at=NOW,
        )
    )
    SqlDeliveryLogStore(database).add(
        DeliveryRecord(
            id=f"d-{user_id}", user_id=user_id, delivered_at=NOW, result="delivered",
            item_sources=("user_registered",), topic_ids=(topic_id,),
        )
    )
    SqlDetectionStore(database).save(
        DetectionRecord(
            id=f"det-{user_id}", user_id=user_id, question_id=question_id,
            evidence=DetectionEvidence(
                occurrence_count=5, representative_local_hour=19,
                period_start=NOW - timedelta(days=30), period_end=NOW,
            ),
            suppressed=False, created_at=NOW,
        )
    )
    SqlSuggestionFeedbackStore(database).add(
        SuggestionFeedbackRecord(
            id=f"s-{user_id}", user_id=user_id, suggestion_id="sg1",
            question_id=question_id, accepted=True, at=NOW,
        )
    )
    SqlAnswerLinkTokenStore(database).add(
        AnswerLinkToken(
            token=f"tok-{user_id}", user_id=user_id, delivery_id=f"d-{user_id}",
            topic_ids=(topic_id,), issued_at=NOW, expires_at=NOW + timedelta(hours=12),
        )
    )
    SqlUserPreferencesStore(database).save(
        UserPreferences(
            user_id=user_id, quiet_hours=None, daily_limit=5, max_detected_items=2,
            auto_include_enabled=True, common_opt_in=False,
            no_response_timeout=timedelta(hours=3),
        )
    )
    SqlScheduleOverrideStore(database).add(
        ScheduleOverride(
            id=f"ov-{user_id}", user_id=user_id, topic_id=topic_id,
            previous_at=NOW, new_at=NOW + timedelta(days=1), at=NOW,
        )
    )


def rows_for(database, table, user_id) -> int:
    with database.session() as session:
        return session.scalar(
            text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :uid"),
            {"uid": user_id},
        )


# --- 全テーブルからの削除（要件 9.4） --------------------------------------


def test_削除後にどのテーブルにも当該利用者のデータが残らない(service, database):
    populate(database, USER)

    service.purge(USER)

    for table in USER_OWNED_TABLES:
        assert rows_for(database, table, USER) == 0, f"{table} にデータが残っている"


def test_削除の対象は利用者識別列を持つ全テーブルを覆う(database):
    # テーブルが増えたときに削除から漏れることを防ぐ。漏れは静かに起きる
    inspector = inspect(database.engine)
    user_owned = {
        name
        for name in inspector.get_table_names()
        if not name.startswith("apscheduler")
        and "user_id" in {c["name"] for c in inspector.get_columns(name)}
    }

    assert user_owned == set(USER_OWNED_TABLES)


@pytest.mark.parametrize("table", USER_OWNED_TABLES)
def test_各テーブルが個別に空になる(service, database, table):
    populate(database, USER)
    assert rows_for(database, table, USER) == 1

    service.purge(USER)

    assert rows_for(database, table, USER) == 0


# --- 派生データ ------------------------------------------------------------


def test_回答から導かれた派生データも削除される(service, database):
    # 回答だけ消して検出結果や提案の採否を残すと、削除が形骸化する
    populate(database, USER)

    service.purge(USER)

    assert rows_for(database, "detection_result", USER) == 0
    assert rows_for(database, "suggestion_feedback", USER) == 0


def test_回答リンクトークンも削除される(service, database):
    # 残ると、削除後も回答ページへ到達できる入口が生き続ける（要件 9.1）
    populate(database, USER)

    service.purge(USER)

    assert SqlAnswerLinkTokenStore(database).get(f"tok-{USER}") is None


# --- 他の利用者への影響 ----------------------------------------------------


def test_他の利用者のデータは残る(service, database):
    populate(database, USER)
    populate(database, OTHER)

    service.purge(USER)

    for table in USER_OWNED_TABLES:
        assert rows_for(database, table, OTHER) == 1, f"{table} で他人のデータが消えた"


def test_問いのまとまりは削除しない(service, database):
    # 問いは利用者に紐づかない。要件 5.1 が問いごとの利用者数を数えるため、
    # 一人の削除で問いそのものを消すと、他の利用者の集計が壊れる
    populate(database, USER)
    populate(database, OTHER)

    service.purge(USER)

    with database.session() as session:
        from thought_recall.adapters.persistence.models import Question

        assert session.scalars(select(Question)).all() != []


# --- 完了の提示 ------------------------------------------------------------


def test_削除の完了が件数とともに返る(service, database):
    populate(database, USER)

    result = service.purge(USER)

    assert result.user_id == USER
    assert sum(result.deleted_rows.values()) > 0
    assert set(result.deleted_rows) == set(USER_OWNED_TABLES)


def test_データがない利用者の削除も完了として返る(service):
    result = service.purge("存在しない利用者")

    assert sum(result.deleted_rows.values()) == 0


def test_繰り返し削除しても失敗しない(service, database):
    populate(database, USER)
    service.purge(USER)

    assert sum(service.purge(USER).deleted_rows.values()) == 0
